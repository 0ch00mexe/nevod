"""Тесты медиа-провайдера (YouTube, VK, Rutube, Vimeo, плейлисты, безопасность шаблонов, манифест)."""

from __future__ import annotations

import hashlib
import threading
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from nevod.constants import MAX_FILES_PER_JOB
from nevod.core import Cancelled, Engine, History, Job, LinkError, RateLimiter, Status, TransientLinkError, new_session
from nevod.providers import find_provider
from nevod.providers import media as media_mod
from nevod.security import SecurityError


class MediaMatchingAndSecurityTest(unittest.TestCase):
    def test_matches_and_display_titles(self) -> None:
        cases = [
            ("https://www.youtube.com/watch?v=jNQXAC9IVRw", "YouTube"),
            ("https://youtu.be/jNQXAC9IVRw", "YouTube"),
            ("https://www.youtube.com/playlist?list=PL123456", "YouTube"),
            ("https://vkvideo.ru/video-123_456", "VK Видео"),
            ("https://vk.com/video-123_456", "VK Видео"),
            ("https://rutube.ru/video/1234567890abcdef/", "Rutube"),
            ("https://dzen.ru/video/watch/123456", "Дзен"),
            ("https://vimeo.com/123456789", "Vimeo"),
            ("https://www.twitch.tv/videos/123456", "Twitch"),
            ("https://www.tiktok.com/@user/video/123456", "TikTok"),
            ("https://soundcloud.com/artist/track", "SoundCloud"),
        ]
        for url, label in cases:
            prov = find_provider(url)
            self.assertEqual(prov.display_title(url), label, msg=url)

        # Обычные не-видео страницы соцсетей не должны перехватываться MediaProvider
        self.assertEqual(find_provider("https://vk.com/durov").title, "Прямая")
        self.assertEqual(find_provider("https://x.com/home").title, "Прямая")

    def test_template_injection_escaping_and_error_translation(self) -> None:
        self.assertEqual(media_mod._escape_outtmpl("100% Free %(id)s"), "100%% Free %%(id)s")
        self.assertIsInstance(media_mod._friendly_ytdlp_error("HTTP Error 429: Too Many Requests"), TransientLinkError)
        self.assertIsInstance(media_mod._friendly_ytdlp_error("Sign in to confirm you're not a bot"), TransientLinkError)
        err = media_mod._friendly_ytdlp_error("ERROR: Private video. Sign in if you've been granted access")
        self.assertIsInstance(err, LinkError)
        self.assertNotIsInstance(err, TransientLinkError)
        self.assertIn("приват", str(err).lower())

    def test_format_options_with_and_without_ffmpeg(self) -> None:
        o_best_ff, ext1, _ = media_mod._format_opts("best", has_ffmpeg=True)
        self.assertEqual(ext1, "mp4")
        self.assertEqual(o_best_ff.get("merge_output_format"), "mp4")

        o_aud_ff, ext2, _ = media_mod._format_opts("audio", has_ffmpeg=True)
        self.assertEqual(ext2, "mp3")
        self.assertTrue(o_aud_ff.get("postprocessors"))

        o_aud_no, ext3, _ = media_mod._format_opts("audio", has_ffmpeg=False)
        self.assertEqual(ext3, "m4a")
        self.assertNotIn("postprocessors", o_aud_no)

    def test_blocks_ssrf_url_before_ytdlp(self) -> None:
        prov = media_mod.MediaProvider()
        from nevod.core import new_session
        s = new_session()
        with self.assertRaises(SecurityError):
            prov.resolve("http://127.0.0.1/watch?v=1", s, allow_private=False)
        s.close()


class MockedYtdlpWorkflowTest(unittest.TestCase):
    def test_playlist_inspect_download_skip_and_manifest(self) -> None:
        payload_1 = b"FAKE_MP4_STREAM_VIDEO_ONE" * 200
        payload_2 = b"FAKE_MP4_STREAM_VIDEO_TWO" * 200

        class FakeYDL:
            download_calls = 0

            def __init__(self, opts: dict) -> None:
                self.opts = opts

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def extract_info(self, url: str, download: bool = False):
                return {
                    "title": "Курс / Лекции 100% %(id)s",
                    "entries": [
                        {"id": "vid1", "title": "Введение ../опасное\u202eимя", "filesize_approx": len(payload_1)},
                        {"id": "vid2", "title": "Практика 100%", "filesize_approx": len(payload_2)},
                    ],
                }

            def download(self, urls: list[str]) -> int:
                FakeYDL.download_calls += 1
                u = urls[0]
                data = payload_1 if "vid1" in u else payload_2
                # Симулируем подстановку .%(ext)s из безопасного outtmpl
                out_path = Path(self.opts["outtmpl"].replace(".%(ext)s", ".mp4").replace("%%", "%"))
                out_path.parent.mkdir(parents=True, exist_ok=True)
                out_path.write_bytes(data)
                for hook in self.opts.get("progress_hooks", []):
                    hook({"status": "downloading", "filename": str(out_path), "downloaded_bytes": len(data) // 2})
                    hook({"status": "finished", "filename": str(out_path), "total_bytes": len(data)})
                return 0

        with TemporaryDirectory() as tmp, patch.object(media_mod.yt_dlp, "YoutubeDL", FakeYDL):
            base = Path(tmp) / "Downloads"
            base.mkdir()
            hist = History(Path(tmp) / "history.json")
            engine = Engine(
                base_dir=base,
                file_workers=2,
                media_quality="1080p",
                write_manifest=True,
                is_project_root=False,
                allow_private=True,
                history=hist,
            )

            job = Job(url="https://www.youtube.com/playlist?list=PLTEST123")
            engine.inspect([job])
            self.assertEqual(job.status, Status.READY, msg=job.error)
            self.assertEqual(job.provider, "YouTube")
            self.assertEqual(job.total_files, 2)
            self.assertEqual(job.total_bytes, len(payload_1) + len(payload_2))

            engine.run([job])
            self.assertEqual(job.status, Status.DONE, msg=job.error)
            self.assertEqual(job.done_files, 2)
            self.assertEqual(FakeYDL.download_calls, 2)
            assert job.dest is not None
            # Проверяем отсутствие выхода за пределы base и наличие MANIFEST + SHA256SUMS внутри папки плейлиста
            self.assertTrue(job.dest.resolve().is_relative_to(base.resolve()))
            mp4s = sorted(job.dest.glob("*.mp4"))
            self.assertEqual(len(mp4s), 2)
            self.assertTrue(mp4s[0].name.startswith("01 - "))
            self.assertTrue(mp4s[1].name.startswith("02 - "))
            self.assertNotIn("\u202e", mp4s[0].name)

            sums = (job.dest / "SHA256SUMS.txt").read_text("utf-8")
            self.assertIn(hashlib.sha256(payload_1).hexdigest(), sums)
            self.assertIn(hashlib.sha256(payload_2).hexdigest(), sums)

            # Повторный запуск по той же ссылке должен пропустить оба видео (download_calls остаётся 2)
            job2 = Job(url="https://www.youtube.com/playlist?list=PLTEST123")
            engine.run([job2])
            self.assertEqual(job2.status, Status.DONE)
            self.assertEqual(job2.skipped_files, 2)
            self.assertEqual(FakeYDL.download_calls, 2)

    def test_lazy_generator_playlist_bounded_by_max_files(self) -> None:
        consumed = 0

        def huge_entries():
            nonlocal consumed
            for i in range(MAX_FILES_PER_JOB + 500):
                consumed += 1
                yield {"id": f"v{i}", "title": f"Video {i}"}

        class FakeHugeYDL:
            def __init__(self, opts: dict) -> None:
                self.opts = opts

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def extract_info(self, url: str, download: bool = False):
                return {"title": "Huge Channel", "entries": huge_entries()}

        prov = media_mod.MediaProvider()
        sess = new_session()
        try:
            with patch.object(media_mod.yt_dlp, "YoutubeDL", FakeHugeYDL):
                with self.assertRaises(SecurityError):
                    prov.resolve("https://www.youtube.com/@huge/videos", sess, allow_private=True)
            self.assertEqual(consumed, MAX_FILES_PER_JOB + 1)
        finally:
            sess.close()

    def test_live_rate_limiter_applies_in_progress_hook(self) -> None:
        acquired: list[int] = []
        seen_opts: list[dict] = []

        class SpyLimiter(RateLimiter):
            def acquire(self, n_bytes: int, cancel: threading.Event) -> None:
                acquired.append(n_bytes)
                super().acquire(n_bytes, cancel)

        class FakeYDL:
            def __init__(self, opts: dict) -> None:
                self.opts = opts
                seen_opts.append(opts)

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def download(self, urls: list[str]) -> int:
                out_path = Path(self.opts["outtmpl"].replace(".%(ext)s", ".mp4").replace("%%", "%"))
                out_path.parent.mkdir(parents=True, exist_ok=True)
                out_path.write_bytes(b"0" * 3000)
                for hook in self.opts.get("progress_hooks", []):
                    hook({"status": "downloading", "filename": str(out_path), "downloaded_bytes": 1000})
                    hook({"status": "downloading", "filename": str(out_path), "downloaded_bytes": 3000})
                    hook({"status": "finished", "filename": str(out_path), "total_bytes": 3000})
                return 0

        with TemporaryDirectory() as tmp, patch.object(media_mod.yt_dlp, "YoutubeDL", FakeYDL):
            dest = Path(tmp) / "vid"
            job = Job(url="https://www.youtube.com/watch?v=abc")
            cancel = threading.Event()
            limiter = SpyLimiter(0.0)
            res, recs = media_mod.MediaProvider._download_media(
                entry_url="https://www.youtube.com/watch?v=abc",
                stem="demo",
                skip_exts=("mp4",),
                quality="best",
                project_dir=dest,
                job=job,
                cancel=cancel,
                rate_limiter=limiter,
                compute_hash=False,
                allow_private=True,
            )
            self.assertEqual(res, "ok")
            self.assertEqual(len(recs), 1)
            self.assertEqual(acquired, [1000, 2000])
            self.assertNotIn("ratelimit", seen_opts[0])

            # Проверяем, что отмена внутри rate_limiter.acquire корректно превращается в Cancelled
            class CancelLimiter(RateLimiter):
                def acquire(self, n_bytes: int, cancel_ev: threading.Event) -> None:
                    raise Cancelled

            dest2 = Path(tmp) / "vid2"
            with self.assertRaises(Cancelled):
                media_mod.MediaProvider._download_media(
                    entry_url="https://www.youtube.com/watch?v=abc",
                    stem="demo2",
                    skip_exts=("mp4",),
                    quality="best",
                    project_dir=dest2,
                    job=Job(url="https://www.youtube.com/watch?v=abc"),
                    cancel=threading.Event(),
                    rate_limiter=CancelLimiter(1024),
                    compute_hash=False,
                    allow_private=True,
                )


if __name__ == "__main__":
    unittest.main()
