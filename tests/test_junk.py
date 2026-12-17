"""Тесты классификатора и карантина _мусор (нулевые ложные срабатывания + сквозная проверка)."""

from __future__ import annotations

import json
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import parse_qs, unquote, urlparse

from nevod.core import Engine, History, Job, Status
from nevod.junk import JUNK_DIR_NAME, is_junk_file
from nevod.providers import mailru as mailru_mod


class JunkClassifierTest(unittest.TestCase):
    def test_detects_promo_and_os_junk(self) -> None:
        junk_cases = [
            ("Урок 1/[WWW.SW.BAND] Прочти перед изучением!.docx", 360_518),
            ("Урок 1/[WWW.SW.BAND] 150000 курсов ждут тебя!.url", 120),
            ("Урок 1/[DMC.RIP] Качай редкие курсы!.url", 106),
            ("Open-Hide.biz.url", 120),
            ("Папка/.DS_Store", 6148),
            ("Папка/Thumbs.db", 12_000),
            ("__MACOSX/Папка/._урок.pdf", 4096),
            ("Памятка - Наш Telegram канал.txt", 450),
        ]
        for rel, sz in junk_cases:
            self.assertIsNotNone(is_junk_file(rel, sz), msg=f"Should detect junk: {rel}")

    def test_never_triggers_on_real_course_files(self) -> None:
        safe_cases = [
            ("[SW.BAND] Цветоводство.docx", 15_130),
            ("[SW.BAND] ДЗ.txt", 2169),
            ("[SW.BAND] Калькулятор.txt", 27),
            ("[S1.SLIV.ONE] Руководство по созданию усадьбы.pdf", 86_793_497),
            ("Урок 1/[SW.BAND] Террасирование дачного участка.pdf", 9_488_374),
            ("Урок 1/Прочти перед изучением.mp4", 500_000),              # видео никогда не мусор
            ("Урок 1/Прочти перед изучением.pdf", 5_000_000),            # файл >= 2 МБ никогда не мусор
            ("Урок 1/Макет.psd", 50_000),
            ("Урок 1/Таблица.xlsx", 20_000),
            ("Странный большой файл.url", 500_000),                      # слишком большой для .url
        ]
        for rel, sz in safe_cases:
            self.assertIsNone(is_junk_file(rel, sz), msg=f"False positive on real file: {rel}")


class EndToEndQuarantineTest(unittest.TestCase):
    def setUp(self) -> None:
        self.files = {
            "Q1/ROOT/Урок1/[SW.BAND] Цветоводство.docx": b"real lesson content",
            "Q1/ROOT/Урок1/[WWW.SW.BAND] Прочти перед изучением!.docx": b"promo doc",
            "Q1/ROOT/Урок1/[DMC.RIP] Качай редкие курсы!.url": b"[InternetShortcut]\nURL=http://example.com\n",
            "Q1/ROOT/.DS_Store": b"\x00\x00\x00\x01Bud1",
        }
        files = self.files

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def _json(self, payload: dict) -> None:
                raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_GET(self) -> None:
                parsed = urlparse(self.path)
                qs = parse_qs(parsed.query)
                if parsed.path == "/api/v2/dispatcher":
                    host, port = self.server.server_address
                    self._json({"status": 200, "body": {"weblink_get": [{"url": f"http://{host}:{port}/dl"}]}})
                    return
                if parsed.path == "/api/v2/folder":
                    wl = qs.get("weblink", [""])[0]
                    if wl == "Q1/ROOT":
                        self._json({
                            "status": 200,
                            "body": {
                                "name": "КурсДизайна",
                                "kind": "folder",
                                "count": {"folders": 1, "files": 1},
                                "list": [
                                    {"kind": "folder", "name": "Урок1", "weblink": "Q1/ROOT/Урок1"},
                                    {"kind": "file", "name": ".DS_Store", "weblink": "Q1/ROOT/.DS_Store", "size": len(files["Q1/ROOT/.DS_Store"])},
                                ],
                            },
                        })
                        return
                    if wl == "Q1/ROOT/Урок1":
                        self._json({
                            "status": 200,
                            "body": {
                                "name": "Урок1",
                                "kind": "folder",
                                "count": {"folders": 0, "files": 3},
                                "list": [
                                    {"kind": "file", "name": "[SW.BAND] Цветоводство.docx", "weblink": "Q1/ROOT/Урок1/[SW.BAND] Цветоводство.docx", "size": len(files["Q1/ROOT/Урок1/[SW.BAND] Цветоводство.docx"])},
                                    {"kind": "file", "name": "[WWW.SW.BAND] Прочти перед изучением!.docx", "weblink": "Q1/ROOT/Урок1/[WWW.SW.BAND] Прочти перед изучением!.docx", "size": len(files["Q1/ROOT/Урок1/[WWW.SW.BAND] Прочти перед изучением!.docx"])},
                                    {"kind": "file", "name": "[DMC.RIP] Качай редкие курсы!.url", "weblink": "Q1/ROOT/Урок1/[DMC.RIP] Качай редкие курсы!.url", "size": len(files["Q1/ROOT/Урок1/[DMC.RIP] Качай редкие курсы!.url"])},
                                ],
                            },
                        })
                        return
                if parsed.path.startswith("/dl/"):
                    wl = unquote(parsed.path.removeprefix("/dl/"))
                    data = files.get(wl)
                    if data is None:
                        self.send_error(404)
                        return
                    self.send_response(200)
                    self.send_header("Content-Type", "application/octet-stream")
                    self.send_header("Content-Length", str(len(data)))
                    self.end_headers()
                    self.wfile.write(data)
                    return
                self.send_error(404)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        host, port = self.server.server_address
        self._orig_api = mailru_mod.API
        mailru_mod.API = f"http://{host}:{port}/api/v2"

    def tearDown(self) -> None:
        mailru_mod.API = self._orig_api
        self.server.shutdown()
        self.server.server_close()

    def test_routes_junk_to_quarantine_and_keeps_course_clean(self) -> None:
        with TemporaryDirectory() as tmp:
            base = Path(tmp) / "Downloads"
            base.mkdir()
            hist = History(Path(tmp) / "history.json")
            engine = Engine(
                base_dir=base,
                file_workers=2,
                quarantine_junk=True,
                write_manifest=True,
                is_project_root=False,
                allow_private=True,
                history=hist,
            )

            job = Job(url="https://cloud.mail.ru/public/Q1/ROOT")
            engine.inspect([job])
            self.assertEqual(job.status, Status.READY)
            self.assertEqual(job.total_files, 4)
            self.assertEqual(job.junk_files, 3)

            engine.run([job])
            self.assertEqual(job.status, Status.DONE, msg=job.error)
            self.assertEqual(job.done_files, 4)
            self.assertEqual(job.junk_files, 3)

            # Основная папка курса содержит ТОЛЬКО реальный урок (+ MANIFEST/SHA256SUMS)
            course_dir = base / "КурсДизайна"
            self.assertTrue((course_dir / "Урок1" / "[SW.BAND] Цветоводство.docx").is_file())
            self.assertFalse((course_dir / "Урок1" / "[WWW.SW.BAND] Прочти перед изучением!.docx").exists())
            self.assertFalse((course_dir / "Урок1" / "[DMC.RIP] Качай редкие курсы!.url").exists())
            self.assertFalse((course_dir / ".DS_Store").exists())

            # Все 3 мусорных файла сложены в _мусор/КурсДизайна/ с исходной структурой
            q_dir = base / JUNK_DIR_NAME / "КурсДизайна"
            self.assertTrue((q_dir / "Урок1" / "[WWW.SW.BAND] Прочти перед изучением!.docx").is_file())
            self.assertTrue((q_dir / "Урок1" / "[DMC.RIP] Качай редкие курсы!.url").is_file())
            self.assertTrue((q_dir / ".DS_Store").is_file())

            # SHA256SUMS.txt в папке курса ссылается только на чистый урок (удаление _мусор не сломает хэши!)
            sums = (course_dir / "SHA256SUMS.txt").read_text("utf-8")
            self.assertIn("Урок1/[SW.BAND] Цветоводство.docx", sums)
            self.assertNotIn("Прочти перед изучением", sums)


if __name__ == "__main__":
    unittest.main()
