"""Тесты фич v1.1.0: Разведка, Лимит скорости, Автоманифест + SHA-256, общий пул и 5 новых провайдеров."""

from __future__ import annotations

import hashlib
import json
import os
import stat
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import parse_qs, urlparse

from nevod.core import Cancelled, Engine, History, Job, RateLimiter, Status
from nevod.providers import find_provider
from nevod.providers import github_release as gh_mod
from nevod.providers import gofile as gofile_mod
from nevod.providers import mediafire as mf_mod
from nevod.providers import pixeldrain as pd_mod
from nevod.providers import wetransfer as wt_mod


class RateLimiterTest(unittest.TestCase):
    def test_throttles_throughput_and_respects_cancel(self) -> None:
        cancel = threading.Event()
        # 100 КБ/с; просим 300 КБ (100 КБ в бакете сразу, ещё ~200 КБ нужно подождать? нет, capacity=max(CHUNK, rate))
        rl = RateLimiter(bytes_per_sec=100_000)
        # Вычерпываем начальный burst
        rl.acquire(int(rl._capacity), cancel)
        t0 = time.monotonic()
        rl.acquire(30_000, cancel)  # должно занять ~0.30 с
        dt = time.monotonic() - t0
        self.assertGreaterEqual(dt, 0.22)

        # Отмена должна прервать ожидание мгновенно
        cancel.set()
        with self.assertRaises(Cancelled):
            rl.acquire(500_000, cancel)

    def test_live_rate_change_on_the_fly(self) -> None:
        cancel = threading.Event()
        rl = RateLimiter(0.0)
        # Изначально без лимита — проходит мгновенно
        t0 = time.monotonic()
        rl.acquire(10_000_000, cancel)
        self.assertLess(time.monotonic() - t0, 0.05)

        # Включаем лимит на лету (50 КБ/с) и снимаем его из другого потока через 0.1 с
        rl.set_rate(50_000)
        rl.acquire(int(rl._capacity), cancel)
        threading.Timer(0.10, lambda: rl.set_rate(0.0)).start()
        t1 = time.monotonic()
        rl.acquire(500_000, cancel)  # без снятия лимита ждал бы 10 секунд!
        dt = time.monotonic() - t1
        self.assertGreaterEqual(dt, 0.08)
        self.assertLess(dt, 0.45)


class NewProvidersMatchingTest(unittest.TestCase):
    def test_matches_new_hostings(self) -> None:
        self.assertEqual(find_provider("https://we.tl/t-AbCdEf1234").title, "WeTransfer")
        self.assertEqual(find_provider("https://wetransfer.com/downloads/abc123/def456").title, "WeTransfer")
        self.assertEqual(find_provider("https://www.mediafire.com/file/abc123/test.zip/file").title, "MediaFire")
        self.assertEqual(find_provider("https://www.mediafire.com/folder/xyz987/MyProj").title, "MediaFire")
        self.assertEqual(find_provider("https://pixeldrain.com/u/AbCdEf12").title, "Pixeldrain")
        self.assertEqual(find_provider("https://pixeldrain.com/l/XyZ98765").title, "Pixeldrain")
        self.assertEqual(find_provider("https://gofile.io/d/AbCdEf").title, "Gofile")
        self.assertEqual(find_provider("https://github.com/0ch00mexe/nevod/releases/latest").title, "GitHub")
        self.assertEqual(find_provider("https://github.com/0ch00mexe/nevod/releases/tag/v1.0.0").title, "GitHub")
        # Прямой ассет GitHub Releases идёт через DirectProvider
        self.assertEqual(
            find_provider("https://github.com/0ch00mexe/nevod/releases/download/v1.0.0/Nevod-Linux").title,
            "Прямая",
        )


class NewProvidersInspectManifestAndPoolTest(unittest.TestCase):
    """Проверяет Разведку, Манифест + SHA-256, общий пул потоков и все 5 новых провайдеров на мок-сервере."""

    def setUp(self) -> None:
        self.blobs = {
            "pd_file": b"pixeldrain-payload-data",
            "gf_file": b"gofile-nested-payload",
            "mf_file": b"mediafire-folder-file",
            "wt_file": b"wetransfer-direct-payload",
            "gh_bin": b"github-release-binary-content",
        }
        blobs = self.blobs

        class MockMultiHostHandler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def _json(self, payload: dict, code: int = 200) -> None:
                raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def _blob(self, key: str, filename: str | None = None) -> None:
                data = blobs[key]
                self.send_response(200)
                self.send_header("Content-Type", "application/octet-stream")
                self.send_header("Content-Length", str(len(data)))
                if filename:
                    self.send_header("Content-Disposition", f'attachment; filename="{filename}"')
                self.end_headers()
                self.wfile.write(data)

            def do_POST(self) -> None:
                host, port = self.server.server_address
                if self.path == "/gofile/accounts":
                    self._json({"status": "ok", "data": {"token": "GUEST_TOK_123"}})
                    return
                if self.path == "/api/v4/transfers/WTID123/download":
                    self._json({"direct_link": f"http://{host}:{port}/blobs/wt_file"})
                    return
                self.send_error(404)

            def do_GET(self) -> None:
                parsed = urlparse(self.path)
                qs = parse_qs(parsed.query)
                host, port = self.server.server_address
                base = f"http://{host}:{port}"

                # Pixeldrain
                if parsed.path == "/pd/list/LIST01":
                    self._json({"success": True, "title": "PD_Album", "files": [{"id": "FILE01", "name": "pic.bin", "size": len(blobs["pd_file"])}]})
                    return
                if parsed.path == "/pd/file/FILE01":
                    self._blob("pd_file")
                    return

                # Gofile
                if parsed.path == "/gofile/contents/GF01":
                    if self.headers.get("Authorization") != "Bearer GUEST_TOK_123":
                        self.send_error(401)
                        return
                    self._json({
                        "status": "ok",
                        "data": {
                            "id": "GF01",
                            "name": "GofileProj",
                            "children": {
                                "sub": {
                                    "id": "GFSUB",
                                    "type": "folder",
                                    "name": "SubDir",
                                    "children": {
                                        "f1": {
                                            "id": "GFF1",
                                            "type": "file",
                                            "name": "clip.dat",
                                            "size": len(blobs["gf_file"]),
                                            "link": f"{base}/blobs/gf_file",
                                        }
                                    },
                                }
                            },
                        },
                    })
                    return

                # MediaFire
                if parsed.path == "/mf/folder/get_info.php":
                    self._json({"response": {"result": "Success", "folder_info": {"name": "MF_Proj"}}})
                    return
                if parsed.path == "/mf/folder/get_content.php":
                    if qs.get("content_type") == ["files"]:
                        self._json({
                            "response": {
                                "result": "Success",
                                "folder_content": {
                                    "more_chunks": "no",
                                    "files": [{
                                        "quickkey": "MFQ1",
                                        "filename": "notes.txt",
                                        "size": str(len(blobs["mf_file"])),
                                        "links": {"normal_download": f"{base}/mf_page/MFQ1"},
                                    }],
                                },
                            }
                        })
                    else:
                        self._json({"response": {"result": "Success", "folder_content": {"more_chunks": "no", "folders": []}}})
                    return
                if parsed.path == "/mf_page/MFQ1":
                    html = f'<a id="downloadButton" href="{base}/blobs/mf_file">Download</a>'.encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "text/html")
                    self.send_header("Content-Length", str(len(html)))
                    self.end_headers()
                    self.wfile.write(html)
                    return

                # WeTransfer
                if parsed.path == "/wt/short":
                    self.send_response(302)
                    self.send_header("Location", f"{base}/downloads/WTID123/HASH999")
                    self.end_headers()
                    return
                if parsed.path == "/downloads/WTID123/HASH999":
                    html = b'<meta name="csrf-token" content="CSRF_OK">'
                    self.send_response(200)
                    self.send_header("Content-Type", "text/html")
                    self.send_header("Content-Length", str(len(html)))
                    self.end_headers()
                    self.wfile.write(html)
                    return

                # GitHub Releases
                if parsed.path == "/gh/repos/0ch00mexe/nevod/releases/latest":
                    self._json({
                        "tag_name": "v1.1.0",
                        "assets": [{
                            "name": "Nevod-Linux",
                            "size": len(blobs["gh_bin"]),
                            "browser_download_url": f"{base}/blobs/gh_bin",
                        }],
                    })
                    return

                # Blobs
                if parsed.path == "/blobs/gf_file":
                    self._blob("gf_file")
                    return
                if parsed.path == "/blobs/mf_file":
                    self._blob("mf_file")
                    return
                if parsed.path == "/blobs/wt_file":
                    self._blob("wt_file", filename="transfer_doc.bin")
                    return
                if parsed.path == "/blobs/gh_bin":
                    self._blob("gh_bin")
                    return

                self.send_error(404)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), MockMultiHostHandler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        host, port = self.server.server_address
        self.base_url = f"http://{host}:{port}"

        self._orig_pd = pd_mod.API_BASE
        self._orig_gf = gofile_mod.API_BASE
        self._orig_mf = mf_mod.API_BASE
        self._orig_gh = gh_mod.API_BASE
        pd_mod.API_BASE = f"{self.base_url}/pd"
        gofile_mod.API_BASE = f"{self.base_url}/gofile"
        mf_mod.API_BASE = f"{self.base_url}/mf"
        gh_mod.API_BASE = f"{self.base_url}/gh"

    def tearDown(self) -> None:
        pd_mod.API_BASE = self._orig_pd
        gofile_mod.API_BASE = self._orig_gf
        mf_mod.API_BASE = self._orig_mf
        gh_mod.API_BASE = self._orig_gh
        self.server.shutdown()
        self.server.server_close()

    def test_inspect_then_download_all_new_providers_with_manifest(self) -> None:
        with TemporaryDirectory() as tmp:
            project_root = Path(tmp) / "BatchProject"
            project_root.mkdir()
            hist = History(Path(tmp) / "history.json")
            engine = Engine(
                base_dir=project_root,
                file_workers=4,
                write_manifest=True,
                is_project_root=True,
                allow_private=True,
                history=hist,
            )

            # 1. Тест WeTransfer провайдера напрямую через его resolve (URL указывает на наш мок)
            wt_prov = wt_mod.WeTransferProvider()
            from nevod.core import new_session
            s = new_session()
            wt_res = wt_prov.resolve(f"{self.base_url}/wt/short", s, allow_private=True)
            s.close()
            self.assertEqual(len(wt_res.files), 1)
            self.assertTrue(wt_res.files[0].url.endswith("/blobs/wt_file"))

            # 2. Разведка (inspect) по 4 облакам без скачивания
            jobs = [
                Job(url="https://pixeldrain.com/l/LIST01"),
                Job(url="https://gofile.io/d/GF01"),
                Job(url="https://www.mediafire.com/folder/MFKEY1/MF_Proj"),
                Job(url="https://github.com/0ch00mexe/nevod/releases/latest"),
            ]
            engine.inspect(jobs)

            for j in jobs:
                self.assertEqual(j.status, Status.READY, msg=f"{j.url}: {j.error}")
                self.assertEqual(j.total_files, 1)
                self.assertGreater(j.total_bytes, 0)
            # Во время разведки файлы НЕ скачивались
            self.assertEqual(list(project_root.iterdir()), [])

            # 3. Загрузка с переиспользованием кэша разведки + генерацией MANIFEST.txt и SHA256SUMS.txt
            engine.run(jobs)
            for j in jobs:
                self.assertEqual(j.status, Status.DONE, msg=f"{j.url}: {j.error}")

            self.assertEqual((project_root / "PD_Album" / "pic.bin").read_bytes(), self.blobs["pd_file"])
            self.assertEqual((project_root / "GofileProj" / "SubDir" / "clip.dat").read_bytes(), self.blobs["gf_file"])
            self.assertEqual((project_root / "MF_Proj" / "notes.txt").read_bytes(), self.blobs["mf_file"])
            self.assertEqual((project_root / "nevod-v1.1.0" / "Nevod-Linux").read_bytes(), self.blobs["gh_bin"])

            # Проверяем MANIFEST.txt и SHA256SUMS.txt
            manifest = project_root / "MANIFEST.txt"
            sums = project_root / "SHA256SUMS.txt"
            self.assertTrue(manifest.is_file())
            self.assertTrue(sums.is_file())
            if os.name == "posix":
                self.assertEqual(stat.S_IMODE(manifest.stat().st_mode), 0o600)
                self.assertEqual(stat.S_IMODE(sums.stat().st_mode), 0o600)

            sums_text = sums.read_text("utf-8")
            expected_gh_hash = hashlib.sha256(self.blobs["gh_bin"]).hexdigest()
            self.assertIn(f"{expected_gh_hash}  nevod-v1.1.0/Nevod-Linux", sums_text)
            expected_gf_hash = hashlib.sha256(self.blobs["gf_file"]).hexdigest()
            self.assertIn(f"{expected_gf_hash}  GofileProj/SubDir/clip.dat", sums_text)


if __name__ == "__main__":
    unittest.main()
