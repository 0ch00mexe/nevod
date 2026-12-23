"""Тесты ядра, извлечения ссылок, истории проектов и CLI-самопроверки."""

from __future__ import annotations

import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory

from nevod.core import Engine, History, Job, Status, extract_links
from nevod.main import main


class CoreAndCliTest(unittest.TestCase):
    def test_extract_links_deduplicates_and_skips_comments(self) -> None:
        raw = """
        # https://cloud.mail.ru/public/ignored/1
        https://cloud.mail.ru/public/abc1/def2,
        https://mega.nz/folder/AbCdEfGh#1234567890abcdef;
        повтор https://cloud.mail.ru/public/abc1/def2
        """
        self.assertEqual(
            extract_links(raw),
            [
                "https://cloud.mail.ru/public/abc1/def2",
                "https://mega.nz/folder/AbCdEfGh#1234567890abcdef",
            ],
        )

    def test_history_separates_same_named_projects_and_reuses_same_url(self) -> None:
        with TemporaryDirectory() as tmp:
            base = Path(tmp) / "Downloads"
            base.mkdir()
            h = History(Path(tmp) / "history.json")
            p1 = h.project_dir(base, "https://cloud.mail.ru/public/A/1", "Материалы")
            p2 = h.project_dir(base, "https://cloud.mail.ru/public/B/2", "Материалы")
            p1_again = h.project_dir(base, "https://cloud.mail.ru/public/A/1", "Материалы")
            self.assertEqual(p1.name, "Материалы")
            self.assertEqual(p2.name, "Материалы (2)")
            self.assertEqual(p1_again, p1)

    def test_engine_clears_worker_session_cookies_between_tasks(self) -> None:
        cookies_seen_on_b: list[str | None] = []

        class CookieHandler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_HEAD(self) -> None:
                self.send_response(200)
                self.send_header("Content-Length", "5")
                self.end_headers()

            def do_GET(self) -> None:
                if self.path == "/a.bin":
                    self.send_response(200)
                    self.send_header("Set-Cookie", "session=LEAKED_TOKEN; Path=/")
                    self.send_header("Content-Length", "5")
                    self.end_headers()
                    self.wfile.write(b"first")
                    return
                if self.path == "/b.bin":
                    cookies_seen_on_b.append(self.headers.get("Cookie"))
                    if self.headers.get("Cookie"):
                        self.send_response(403)
                        self.end_headers()
                        return
                    self.send_response(200)
                    self.send_header("Content-Length", "5")
                    self.end_headers()
                    self.wfile.write(b"clean")
                    return
                self.send_response(404)
                self.end_headers()

        srv = ThreadingHTTPServer(("127.0.0.1", 0), CookieHandler)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        host, port = srv.server_address
        try:
            with TemporaryDirectory() as tmp:
                base = Path(tmp) / "dl"
                base.mkdir()
                eng = Engine(
                    base_dir=base,
                    file_workers=1,
                    allow_private=True,
                    history=History(Path(tmp) / "history.json"),
                )
                j1 = Job(url=f"http://{host}:{port}/a.bin")
                j2 = Job(url=f"http://{host}:{port}/b.bin")
                eng.run([j1, j2])
                self.assertEqual(j1.status, Status.DONE, msg=j1.error)
                self.assertEqual(j2.status, Status.DONE, msg=j2.error)
                self.assertEqual(cookies_seen_on_b, [None])
        finally:
            srv.shutdown()
            srv.server_close()

    def test_cli_self_test_and_version(self) -> None:
        self.assertEqual(main(["--self-test"]), 0)
        self.assertEqual(main(["--version"]), 0)


if __name__ == "__main__":
    unittest.main()
