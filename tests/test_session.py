"""Тесты сохранения/восстановления сессии (session.json) и прав доступа."""

from __future__ import annotations

import os
import stat
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from nevod.core import Job, Status
from nevod.session import SessionStore


class SessionStoreTest(unittest.TestCase):
    def test_save_load_normalizes_inflight_and_sets_0600_perms(self) -> None:
        with TemporaryDirectory() as tmp:
            spath = Path(tmp) / "session.json"
            store = SessionStore(spath)

            jobs = [
                Job(
                    url="https://cloud.mail.ru/public/A/1",
                    provider="Mail.ru",
                    project="Проект_Готовый",
                    dest=Path(tmp) / "Проект_Готовый",
                    status=Status.DONE,
                    total_files=5,
                    done_files=5,
                    total_bytes=1024,
                    done_bytes=1024,
                ),
                Job(
                    url="https://mega.nz/folder/AbCd#SECRETKEY",
                    provider="MEGA",
                    project="Проект_В_Процессе",
                    dest=Path(tmp) / "Проект_В_Процессе",
                    status=Status.DOWNLOADING,
                    total_files=10,
                    done_files=4,
                    total_bytes=5000,
                    done_bytes=2000,
                ),
                Job(
                    url="https://disk.yandex.ru/d/broken",
                    provider="Яндекс Диск",
                    status=Status.FAILED,
                    error="ссылка удалена или не существует",
                    file_errors=["a.pdf: 404"],
                ),
            ]

            store.save(
                links_text="\n".join(j.url for j in jobs),
                base_dir=tmp,
                project_name="ОбщийПроект",
                mode="download",
                jobs=jobs,
                interrupted=True,
            )

            self.assertTrue(spath.is_file())
            if os.name == "posix":
                self.assertEqual(stat.S_IMODE(spath.stat().st_mode), 0o600)

            loaded = store.load()
            assert loaded is not None
            self.assertEqual(loaded["project_name"], "ОбщийПроект")
            self.assertTrue(loaded["interrupted"])
            self.assertEqual(len(loaded["jobs"]), 3)

            j_done, j_inflight, j_err = loaded["jobs"]
            self.assertEqual(j_done.status, Status.DONE)
            self.assertEqual(j_done.done_files, 5)
            # Незавершённая загрузка в полёте должна восстановиться как QUEUED (готова к докачке)
            self.assertEqual(j_inflight.status, Status.QUEUED)
            self.assertEqual(j_inflight.done_files, 4)
            self.assertEqual(j_inflight.project, "Проект_В_Процессе")
            # Ошибка сохраняется с текстом и списком файлов
            self.assertEqual(j_err.status, Status.FAILED)
            self.assertEqual(j_err.file_errors, ["a.pdf: 404"])

            store.clear()
            self.assertIsNone(store.load())


if __name__ == "__main__":
    unittest.main()
