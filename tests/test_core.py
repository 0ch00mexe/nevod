"""Тесты ядра, извлечения ссылок, истории проектов и CLI-самопроверки."""

from __future__ import annotations

import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from nevod.core import History, extract_links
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

    def test_cli_self_test_and_version(self) -> None:
        self.assertEqual(main(["--self-test"]), 0)
        self.assertEqual(main(["--version"]), 0)


if __name__ == "__main__":
    unittest.main()
