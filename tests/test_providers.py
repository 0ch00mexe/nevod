"""Тесты провайдеров: Mail.ru (мок), MEGA (полный цикл AES-CTR + CBC-MAC), матчинг и целостность."""

from __future__ import annotations

import base64
import json
import os
import struct
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import parse_qs, unquote, urlparse

from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

from nevod.core import Engine, History, Job, Status
from nevod.providers import find_provider
from nevod.providers import mailru as mailru_mod
from nevod.providers import mega as mega_mod


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode("ascii").rstrip("=")


def _mega_encrypt_file(plaintext: bytes, aes_key: bytes, nonce: bytes) -> tuple[bytes, bytes]:
    """Шифрует файл по спецификации MEGA (AES-128-CTR) и возвращает (ciphertext, 32-byte file_key)."""
    ctr = Cipher(algorithms.AES(aes_key), modes.CTR(nonce + b"\x00" * 8)).encryptor()
    ciphertext = ctr.update(plaintext) + ctr.finalize()

    # Вычисляем chunked CBC-MAC по спецификации MEGA
    outer = Cipher(algorithms.AES(aes_key), modes.CBC(b"\x00" * 16)).encryptor()
    last_outer = b"\x00" * 16
    pos = 0
    idx = 0
    total = len(plaintext)
    while pos < total:
        size = (idx + 1) * 131072 if idx < 7 else 1048576
        chunk = plaintext[pos : pos + size]
        pos += len(chunk)
        idx += 1
        pad = (-len(chunk)) % 16
        if pad:
            chunk += b"\x00" * pad
        cbc = Cipher(algorithms.AES(aes_key), modes.CBC(nonce + nonce)).encryptor()
        enc = cbc.update(chunk) + cbc.finalize()
        chunk_mac = enc[-16:]
        last_outer = outer.update(chunk_mac)[-16:]
    outer.finalize()

    if total > 0:
        m0, m1, m2, m3 = struct.unpack(">4I", last_outer)
        meta_mac = struct.pack(">2I", m0 ^ m1, m2 ^ m3)
    else:
        meta_mac = b"\x00" * 8

    a0, a1, a2, a3 = struct.unpack(">4I", aes_key)
    n0, n1 = struct.unpack(">2I", nonce)
    mm0, mm1 = struct.unpack(">2I", meta_mac)
    full_key = struct.pack(">8I", a0 ^ n0, a1 ^ n1, a2 ^ mm0, a3 ^ mm1, n0, n1, mm0, mm1)
    return ciphertext, full_key


def _mega_encrypt_attrs(name: str, aes_key: bytes) -> str:
    raw = b"MEGA" + json.dumps({"n": name}, ensure_ascii=False).encode("utf-8")
    pad = (-len(raw)) % 16 or 16
    raw += b"\x00" * pad
    enc = Cipher(algorithms.AES(aes_key), modes.CBC(b"\x00" * 16)).encryptor()
    return _b64url(enc.update(raw) + enc.finalize())


def _mega_encrypt_node_key(node_key: bytes, folder_key: bytes) -> str:
    enc = Cipher(algorithms.AES(folder_key), modes.ECB()).encryptor()
    return "owner:" + _b64url(enc.update(node_key) + enc.finalize())


class ProviderMatchingTest(unittest.TestCase):
    def test_matches_all_supported_clouds(self) -> None:
        self.assertEqual(find_provider("https://cloud.mail.ru/public/A/B").title, "Mail.ru")
        self.assertEqual(find_provider("https://disk.yandex.ru/d/abc").title, "Яндекс Диск")
        self.assertEqual(find_provider("https://yadi.sk/i/abc").title, "Яндекс Диск")
        self.assertEqual(find_provider("https://drive.google.com/drive/folders/1234567890").title, "Google Диск")
        self.assertEqual(find_provider("https://www.dropbox.com/scl/fo/abc/def?dl=0").title, "Dropbox")
        self.assertEqual(find_provider("https://mega.nz/folder/AbCdEfGh#1234567890abcdef").title, "MEGA")
        self.assertEqual(find_provider("https://mega.co.nz/#!AbCd!123456").title, "MEGA")
        self.assertEqual(find_provider("https://example.com/archive.zip").title, "Прямая")


class MockMailRuProviderTest(unittest.TestCase):
    def setUp(self) -> None:
        self.files = {
            "P1/ROOT/doc.txt": b"hello root",
            "P1/ROOT/Макеты/v1/design.txt": "привет макет".encode("utf-8"),
            "P1/ROOT/Исходники/photo.bin": b"\x00\x01\x02" * 1000,
        }
        self.dispatcher_calls = 0
        self.fail_first_dispatcher_429 = False
        files = self.files
        test_case = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def _json(self, payload: dict, code: int = 200) -> None:
                raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_GET(self) -> None:
                parsed = urlparse(self.path)
                qs = parse_qs(parsed.query)
                if parsed.path == "/api/v2/dispatcher":
                    test_case.dispatcher_calls += 1
                    if test_case.fail_first_dispatcher_429 and test_case.dispatcher_calls == 1:
                        self._json({"status": 429, "body": {}}, code=429)
                        return
                    host, port = self.server.server_address
                    self._json({"status": 200, "body": {"weblink_get": [{"url": f"http://{host}:{port}/dl"}]}})
                    return
                if parsed.path == "/api/v2/folder":
                    wl = qs.get("weblink", [""])[0]
                    tree = {
                        "P1/ROOT": {
                            "name": "Проект Альфа",
                            "kind": "folder",
                            "count": {"folders": 2, "files": 1},
                            "list": [
                                {"kind": "file", "name": "doc.txt", "weblink": "P1/ROOT/doc.txt", "size": len(files["P1/ROOT/doc.txt"])},
                                {"kind": "folder", "name": "Макеты", "weblink": "P1/ROOT/Макеты"},
                                {"kind": "folder", "name": "Исходники", "weblink": "P1/ROOT/Исходники"},
                            ],
                        },
                        "P1/ROOT/Макеты": {
                            "name": "Макеты",
                            "kind": "folder",
                            "count": {"folders": 1, "files": 0},
                            "list": [{"kind": "folder", "name": "v1", "weblink": "P1/ROOT/Макеты/v1"}],
                        },
                        "P1/ROOT/Макеты/v1": {
                            "name": "v1",
                            "kind": "folder",
                            "count": {"folders": 0, "files": 1},
                            "list": [{"kind": "file", "name": "design.txt", "weblink": "P1/ROOT/Макеты/v1/design.txt", "size": len(files["P1/ROOT/Макеты/v1/design.txt"])}],
                        },
                        "P1/ROOT/Исходники": {
                            "name": "Исходники",
                            "kind": "folder",
                            "count": {"folders": 0, "files": 1},
                            "list": [{"kind": "file", "name": "photo.bin", "weblink": "P1/ROOT/Исходники/photo.bin", "size": len(files["P1/ROOT/Исходники/photo.bin"])}],
                        },
                    }
                    if wl not in tree:
                        self._json({"status": 404, "body": {"weblink": {"error": "not_exists"}}}, code=404)
                        return
                    self._json({"status": 200, "body": tree[wl]})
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

    def test_recursive_download_skip_and_broken_link(self) -> None:
        with TemporaryDirectory() as tmp:
            base = Path(tmp) / "dl"
            hist = History(Path(tmp) / "history.json")
            jobs = [
                Job(url="https://cloud.mail.ru/public/P1/ROOT"),
                Job(url="https://cloud.mail.ru/public/BROKEN/404"),
            ]
            engine = Engine(base_dir=base, link_workers=2, file_workers=2, allow_private=True, history=hist)
            engine.run(jobs)

            good, bad = jobs
            self.assertEqual(good.status, Status.DONE)
            self.assertEqual(good.done_files, 3)
            self.assertEqual((base / "Проект Альфа" / "Макеты" / "v1" / "design.txt").read_text("utf-8"), "привет макет")
            self.assertEqual(bad.status, Status.FAILED)
            self.assertIn("не существует", bad.error)

            again = Job(url="https://cloud.mail.ru/public/P1/ROOT")
            engine.run([again])
            self.assertEqual(again.status, Status.DONE)
            self.assertEqual(again.skipped_files, 3)

    def test_dispatcher_cache_and_transient_429_retry(self) -> None:
        # Сбросим кэш провайдера и заставим первый вызов dispatcher вернуть 429
        prov = find_provider("https://cloud.mail.ru/public/P1/ROOT")
        assert isinstance(prov, mailru_mod.MailRuProvider)
        prov.invalidate_dispatcher()
        self.dispatcher_calls = 0
        self.fail_first_dispatcher_429 = True

        with TemporaryDirectory() as tmp:
            base = Path(tmp) / "dl"
            hist = History(Path(tmp) / "history.json")
            # 1 поток, чтобы гарантировать 1 первичный 429 + 1 успешный dispatcher, затем кэш для остальных 2 файлов
            engine = Engine(base_dir=base, file_workers=1, allow_private=True, history=hist)
            job = Job(url="https://cloud.mail.ru/public/P1/ROOT")
            engine.run([job])

            self.assertEqual(job.status, Status.DONE, msg=job.error)
            self.assertEqual(job.done_files, 3)
            # 1-й вызов получил 429, 2-й успешен и закэширован для остальных 2 файлов => всего 2 вызова вместо 4
            self.assertEqual(self.dispatcher_calls, 2)


class MockMegaCryptoProviderTest(unittest.TestCase):
    """Полный криптотест MEGA: AES-128-ECB ключи, AES-128-CBC атрибуты, AES-128-CTR поток, CBC-MAC."""

    def setUp(self) -> None:
        self.folder_key = os.urandom(16)
        self.sub_key = os.urandom(16)

        # Файл > 300 КБ (пересекает границы 128 КБ + 256 КБ MEGA CBC-MAC чанков!)
        self.big_plain = os.urandom(400_000)
        self.big_ct, self.big_fkey = _mega_encrypt_file(self.big_plain, os.urandom(16), os.urandom(8))

        self.small_plain = "секретный документ проекта".encode("utf-8")
        self.small_ct, self.small_fkey = _mega_encrypt_file(self.small_plain, os.urandom(16), os.urandom(8))

        # Подменённый файл (1 изменённый бит — CBC-MAC обязан заблокировать!)
        self.tampered_ct = bytearray(self.small_ct)
        self.tampered_ct[0] ^= 0x01

        folder_key = self.folder_key
        sub_key = self.sub_key
        big_ct, big_fkey, big_len = self.big_ct, self.big_fkey, len(self.big_plain)
        small_ct, small_fkey, small_len = self.small_ct, self.small_fkey, len(self.small_plain)
        tampered_ct = bytes(self.tampered_ct)

        big_aes = struct.pack(
            ">4I",
            *(a ^ b for a, b in zip(struct.unpack(">4I", big_fkey[:16]), struct.unpack(">4I", big_fkey[16:]))),
        )
        small_aes = struct.pack(
            ">4I",
            *(a ^ b for a, b in zip(struct.unpack(">4I", small_fkey[:16]), struct.unpack(">4I", small_fkey[16:]))),
        )

        class MegaHandler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def _json(self, payload) -> None:
                raw = json.dumps(payload).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_POST(self) -> None:
                length = int(self.headers.get("Content-Length", "0"))
                req = json.loads(self.rfile.read(length).decode("utf-8"))[0]
                qs = parse_qs(urlparse(self.path).query)
                host, port = self.server.server_address
                action = req.get("a")

                if action == "f":
                    if qs.get("n") == ["BADFOLDER"]:
                        self._json([-9])
                        return
                    self._json(
                        [
                            {
                                "f": [
                                    {"h": "ROOT", "p": "OUTSIDE", "t": 1, "k": _mega_encrypt_node_key(folder_key, folder_key), "a": _mega_encrypt_attrs("МегаПроект", folder_key)},
                                    {"h": "SUB1", "p": "ROOT", "t": 1, "k": _mega_encrypt_node_key(sub_key, folder_key), "a": _mega_encrypt_attrs("Документы", sub_key)},
                                    {"h": "F_BIG", "p": "ROOT", "t": 0, "s": big_len, "k": _mega_encrypt_node_key(big_fkey, folder_key), "a": _mega_encrypt_attrs("archive.bin", big_aes)},
                                    {"h": "F_SMALL", "p": "SUB1", "t": 0, "s": small_len, "k": _mega_encrypt_node_key(small_fkey, folder_key), "a": _mega_encrypt_attrs("readme.txt", small_aes)},
                                ]
                            }
                        ]
                    )
                    return

                if action == "g":
                    fid = req.get("n") or req.get("p")
                    if fid == "F_BIG":
                        self._json([{"g": f"http://{host}:{port}/mega/big", "s": big_len, "at": _mega_encrypt_attrs("archive.bin", big_aes)}])
                        return
                    if fid == "F_SMALL":
                        self._json([{"g": f"http://{host}:{port}/mega/small", "s": small_len, "at": _mega_encrypt_attrs("readme.txt", small_aes)}])
                        return
                    if fid == "F_TAMPER":
                        self._json([{"g": f"http://{host}:{port}/mega/tampered", "s": small_len, "at": _mega_encrypt_attrs("tampered.txt", small_aes)}])
                        return
                    self._json([-9])
                    return

                self.send_error(404)

            def do_GET(self) -> None:
                blobs = {"/mega/big": big_ct, "/mega/small": small_ct, "/mega/tampered": tampered_ct}
                data = blobs.get(self.path)
                if data is None:
                    self.send_error(404)
                    return
                self.send_response(200)
                self.send_header("Content-Type", "application/octet-stream")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), MegaHandler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        host, port = self.server.server_address
        self._orig_api = mega_mod.API_URL
        mega_mod.API_URL = f"http://{host}:{port}/cs"

    def tearDown(self) -> None:
        mega_mod.API_URL = self._orig_api
        self.server.shutdown()
        self.server.server_close()

    def test_mega_folder_single_file_and_mac_tamper_detection(self) -> None:
        with TemporaryDirectory() as tmp:
            base = Path(tmp) / "dl"
            hist = History(Path(tmp) / "history.json")
            engine = Engine(base_dir=base, link_workers=2, file_workers=2, allow_private=True, history=hist)

            folder_url = f"https://mega.nz/folder/OKFOLDER#{_b64url(self.folder_key)}"
            tamper_url = f"https://mega.nz/file/F_TAMPER#{_b64url(self.small_fkey)}"
            missing_url = f"https://mega.nz/folder/BADFOLDER#{_b64url(self.folder_key)}"

            jobs = [Job(url=folder_url), Job(url=tamper_url), Job(url=missing_url)]
            engine.run(jobs)

            j_ok, j_tamper, j_404 = jobs
            self.assertEqual(j_ok.status, Status.DONE, msg=j_ok.error)
            self.assertEqual(j_ok.done_files, 2)
            self.assertEqual((base / "МегаПроект" / "archive.bin").read_bytes(), self.big_plain)
            self.assertEqual((base / "МегаПроект" / "Документы" / "readme.txt").read_bytes(), self.small_plain)

            # Подменённый файл отклонён проверкой CBC-MAC и не сохранён на диск
            self.assertEqual(j_tamper.status, Status.FAILED)
            self.assertIn("CBC-MAC", j_tamper.error)
            self.assertFalse((base / "tampered.txt").exists())

            # Битая ссылка MEGA
            self.assertEqual(j_404.status, Status.FAILED)
            self.assertIn("не существует", j_404.error)


if __name__ == "__main__":
    unittest.main()
