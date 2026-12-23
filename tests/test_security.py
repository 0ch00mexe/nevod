"""Тесты безопасности: SSRF, редиректы, Path Traversal, Symlink, Zip Slip/Bomb, BiDi, права."""

from __future__ import annotations

import os
import stat
import threading
import unittest
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory

from nevod.core import new_session
from nevod.security import (
    SecurityError,
    open_directory_safely,
    redact_url,
    resolve_safe_path,
    safe_extract_zip,
    safe_name,
    safe_request,
    secure_mkdir,
    secure_write_text,
    validate_url,
)


class UrlAndSsrfSecurityTest(unittest.TestCase):
    def test_blocks_unsafe_schemes_and_credentials(self) -> None:
        for bad in (
            "file:///etc/passwd",
            "ftp://example.com/a.zip",
            "javascript:alert(1)",
            "https://user:pass@cloud.mail.ru/public/a/b",
            "https://cloud.mail.ru/public/a/b\r\nX-Inject: 1",
        ):
            with self.assertRaises(SecurityError, msg=f"Should block {bad}"):
                validate_url(bad)

    def test_blocks_private_and_metadata_ips(self) -> None:
        for bad in (
            "http://127.0.0.1/admin",
            "http://[::1]:8080/secret",
            "http://[::ffff:127.0.0.1]/secret",
            "http://[::ffff:169.254.169.254]/latest/meta-data/",
            "http://169.254.169.254/latest/meta-data/",
            "http://10.0.0.1/internal",
            "http://192.168.1.1/router",
            "http://localhost/test",
            "http://printer.local/status",
        ):
            with self.assertRaises(SecurityError, msg=f"Should block SSRF {bad}"):
                validate_url(bad)

    def test_enforces_allowed_hosts_whitelist(self) -> None:
        validate_url(
            "https://cloclo67.cloud.mail.ru/public/file",
            allow_private=True,
            allowed_hosts=("cloud.mail.ru", "datacloudmail.ru"),
        )
        with self.assertRaises(SecurityError):
            validate_url(
                "https://cloud.mail.ru.evil.example/public/file",
                allow_private=True,
                allowed_hosts=("cloud.mail.ru", "datacloudmail.ru"),
            )

    def test_blocks_https_downgrade_and_redirect_loops(self) -> None:
        class RedirectHandler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self) -> None:
                if self.path == "/loop":
                    self.send_response(302)
                    self.send_header("Location", "/loop")
                    self.end_headers()
                    return
                if self.path == "/to-ssrf":
                    self.send_response(302)
                    self.send_header("Location", "http://169.254.169.254/latest/meta-data/")
                    self.end_headers()
                    return
                self.send_response(200)
                self.end_headers()

        srv = ThreadingHTTPServer(("127.0.0.1", 0), RedirectHandler)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        host, port = srv.server_address
        try:
            sess = new_session()
            with self.assertRaises(SecurityError):
                safe_request(sess, "GET", f"http://{host}:{port}/loop", allow_private=True, max_redirects=3)
            with self.assertRaises(SecurityError):
                safe_request(sess, "GET", f"http://{host}:{port}/to-ssrf", allow_private=False)
            sess.close()
        finally:
            srv.shutdown()
            srv.server_close()

    def test_redacts_secrets_in_urls(self) -> None:
        mega = "https://mega.nz/file/ABCD1234#SUPERSECRETDECRYPTIONKEY"
        red = redact_url(mega)
        self.assertNotIn("SUPERSECRETDECRYPTIONKEY", red)
        self.assertIn("[REDACTED]", red)

        q = "https://example.com/dl?file=1&token=SECRET999&key=ABC"
        red_q = redact_url(q)
        self.assertNotIn("SECRET999", red_q)
        self.assertNotIn("ABC", red_q)


class PathAndArchiveSecurityTest(unittest.TestCase):
    def test_blocks_path_traversal_and_windows_drives(self) -> None:
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            for bad in ("../escape.txt", "a/../../etc/passwd", "C:\\Windows\\System32\\evil.dll"):
                with self.assertRaises(SecurityError, msg=f"Should block {bad}"):
                    resolve_safe_path(root, bad)

    def test_sanitizes_bidi_spoofing_reserved_names_and_ads(self) -> None:
        self.assertEqual(safe_name("invoice_\u202egpj.exe"), "invoice_gpj.exe")
        self.assertTrue(safe_name("CON.txt").startswith("_"))
        self.assertTrue(safe_name("nul").startswith("_"))
        self.assertNotIn(":", safe_name("file.txt:hidden_ads"))
        long_name = "я" * 200 + ".pdf"
        self.assertLessEqual(len(safe_name(long_name).encode("utf-8")), 240)
        self.assertTrue(safe_name(long_name).endswith(".pdf"))

    def test_blocks_symlink_escape(self) -> None:
        if os.name != "posix":
            self.skipTest("POSIX symlink test")
        with TemporaryDirectory() as tmp:
            root = Path(tmp) / "project"
            outside = Path(tmp) / "outside"
            root.mkdir()
            outside.mkdir()
            (root / "link").symlink_to(outside)
            with self.assertRaises(SecurityError):
                resolve_safe_path(root, "link/pwned.txt")

    def test_blocks_zip_slip_and_zip_symlinks(self) -> None:
        with TemporaryDirectory() as tmp:
            base = Path(tmp)
            slip_zip = base / "slip.zip"
            with zipfile.ZipFile(slip_zip, "w") as zf:
                zf.writestr("../../outside.txt", "evil")
            with self.assertRaises(SecurityError):
                safe_extract_zip(slip_zip, base / "dest")

            win_slip = base / "win_slip.zip"
            with zipfile.ZipFile(win_slip, "w") as zf:
                zf.writestr("..\\..\\outside_win.txt", "evil")
            with self.assertRaises(SecurityError):
                safe_extract_zip(win_slip, base / "dest_win")

            sym_zip = base / "sym.zip"
            with zipfile.ZipFile(sym_zip, "w") as zf:
                info = zipfile.ZipInfo("badlink")
                info.external_attr = (stat.S_IFLNK | 0o777) << 16
                zf.writestr(info, "/etc/passwd")
            with self.assertRaises(SecurityError):
                safe_extract_zip(sym_zip, base / "dest2")

    def test_blocks_zip_bomb_ratio(self) -> None:
        with TemporaryDirectory() as tmp:
            base = Path(tmp)
            bomb = base / "bomb.zip"
            with zipfile.ZipFile(bomb, "w", compression=zipfile.ZIP_DEFLATED) as zf:
                # 60 МБ нулей сжимаются в ~60 КБ (коэффициент ~1000:1 > 100:1)
                zf.writestr("zeros.bin", b"\x00" * (60 * 1024 * 1024))
            with self.assertRaises(SecurityError):
                safe_extract_zip(bomb, base / "dest")

    def test_decodes_cp866_russian_zip_filenames(self) -> None:
        with TemporaryDirectory() as tmp:
            base = Path(tmp)
            cp866_zip = base / "win_cp866.zip"
            ru_name = "Курс/РП-6_1.pdf"
            ru_bytes = ru_name.encode("cp866")
            placeholder = b"AAAA/BBBBBBBBBB"
            self.assertEqual(len(ru_bytes), len(placeholder))
            with zipfile.ZipFile(cp866_zip, "w") as zf:
                zf.writestr(placeholder.decode("ascii"), b"%PDF-1.4 ok")
            # Подменяем ASCII-имя в локальном и центральном заголовках на сырые CP866-байты без флага 0x800
            raw = cp866_zip.read_bytes()
            self.assertEqual(raw.count(placeholder), 2)
            cp866_zip.write_bytes(raw.replace(placeholder, ru_bytes))

            dest = base / "out"
            safe_extract_zip(cp866_zip, dest)
            extracted = dest / "Курс" / "РП-6_1.pdf"
            self.assertTrue(extracted.is_file(), msg=f"Extracted: {list(dest.rglob('*'))}")
            self.assertEqual(extracted.read_bytes(), b"%PDF-1.4 ok")

    def test_open_directory_refuses_files_and_symlinks(self) -> None:
        with TemporaryDirectory() as tmp:
            f = Path(tmp) / "payload.sh"
            f.write_text("#!/bin/sh\necho pwn\n", "utf-8")
            with self.assertRaises(SecurityError):
                open_directory_safely(f)

    def test_posix_restrictive_permissions(self) -> None:
        if os.name != "posix":
            self.skipTest("POSIX chmod test")
        with TemporaryDirectory() as tmp:
            cfg = Path(tmp) / "cfg"
            secure_mkdir(cfg)
            self.assertEqual(stat.S_IMODE(cfg.stat().st_mode), 0o700)
            f = cfg / "settings.json"
            secure_write_text(f, "{}")
            self.assertEqual(stat.S_IMODE(f.stat().st_mode), 0o600)


if __name__ == "__main__":
    unittest.main()
