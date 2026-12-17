"""Точка входа Nevod: GUI по умолчанию, CLI при передаче ссылок/файлов, --self-test для CI."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

from .constants import (
    APP_NAME,
    APP_SLUG,
    DEFAULT_MEDIA_QUALITY,
    MAX_IMPORT_FILE_BYTES,
    MEDIA_QUALITIES,
    __version__,
)
from .core import (
    STATUS_LABELS_RU,
    Engine,
    Job,
    RateLimiter,
    Status,
    default_downloads_dir,
    disk_free_bytes,
    extract_links,
    human_size,
)
from .security import SecurityError, redact_url, resolve_safe_path, safe_name, validate_url


def _self_test() -> int:
    """Оффлайн-самопроверка всех провайдеров, криптографии, лимитера и защитных инвариантов."""
    from .providers import find_provider

    checks = [
        ("https://cloud.mail.ru/public/AAAA/BBBB", "Mail.ru"),
        ("https://disk.yandex.ru/d/test123", "Яндекс Диск"),
        ("https://drive.google.com/drive/folders/1234567890abcd", "Google Диск"),
        ("https://www.dropbox.com/scl/fo/abc/def?dl=0", "Dropbox"),
        ("https://mega.nz/folder/AbCdEfGh#1234567890abcdef", "MEGA"),
        ("https://we.tl/t-AbCdEf1234", "WeTransfer"),
        ("https://www.mediafire.com/folder/abcdef123456/demo", "MediaFire"),
        ("https://pixeldrain.com/u/AbCdEf12", "Pixeldrain"),
        ("https://gofile.io/d/AbCdEf", "Gofile"),
        ("https://github.com/0ch00mexe/nevod/releases/latest", "GitHub"),
        ("https://www.youtube.com/watch?v=dQw4w9WgXcQ", "YouTube"),
        ("https://youtu.be/dQw4w9WgXcQ", "YouTube"),
        ("https://rutube.ru/video/abcdef123456/", "Rutube"),
        ("https://vkvideo.ru/video-12345_67890", "VK Видео"),
        ("https://vimeo.com/123456789", "Vimeo"),
        ("https://example.com/archive.zip", "Прямая"),
    ]
    for url, expected in checks:
        got = find_provider(url).display_title(url)
        assert got == expected, f"provider mismatch for {url}: {got} != {expected}"

    for bad_url in (
        "file:///etc/passwd",
        "http://127.0.0.1/secret",
        "http://[::ffff:127.0.0.1]/secret",
        "http://169.254.169.254/latest/meta-data/",
        "https://user:pass@cloud.mail.ru/public/a/b",
    ):
        try:
            validate_url(bad_url)
            raise AssertionError(f"SSRF check failed to block: {bad_url}")
        except SecurityError:
            pass

    with TemporaryDirectory() as tmp:
        root = Path(tmp)
        try:
            resolve_safe_path(root, "../escape.txt")
            raise AssertionError("Path traversal was not blocked")
        except SecurityError:
            pass
        assert safe_name("invoice\u202egpj.exe") == "invoicegpj.exe"
        assert safe_name("CON.txt").startswith("_")

    assert "SECRETKEY" not in redact_url("https://mega.nz/file/ABCD#SECRETKEY")
    assert RateLimiter(1024 * 1024).enabled and not RateLimiter(0).enabled

    from .junk import is_junk_file

    assert is_junk_file("[WWW.SW.BAND] Прочти перед изучением!.docx", 360_000) is not None
    assert is_junk_file("[DMC.RIP] Качай редкие курсы!.url", 106) is not None
    assert is_junk_file("[SW.BAND] Цветоводство.docx", 15_000) is None
    assert is_junk_file("[S1.SLIV.ONE] Руководство по созданию усадьбы.pdf", 86_000_000) is None

    from .providers.mega import MegaStreamDecryptor  # noqa: F401

    print(f"{APP_NAME} v{__version__} self-test: OK")
    return 0


def _run_cli(args: argparse.Namespace) -> int:
    raw: list[str] = list(args.urls)
    for fpath in args.file:
        p = Path(fpath)
        if p.stat().st_size > MAX_IMPORT_FILE_BYTES:
            print(f"[ERR] Файл {fpath} превышает лимит 10 МБ", file=sys.stderr)
            return 2
        raw.append(p.read_text("utf-8", errors="ignore"))

    links = extract_links("\n".join(raw))
    if not links:
        print("Не передано ни одной ссылки. Укажите URL или -f links.txt", file=sys.stderr)
        return 2

    base = Path(args.output).expanduser() if args.output else default_downloads_dir()
    is_project_root = bool(args.project)
    if args.project:
        base = base / safe_name(args.project)
    if not args.check:
        base.mkdir(parents=True, exist_ok=True)

    jobs = [Job(url=u) for u in links]
    seen_state: dict[int, tuple[str, int]] = {}

    def on_update(job: Job) -> None:
        state = (job.status, job.done_files)
        if seen_state.get(id(job)) == state:
            return
        seen_state[id(job)] = state
        name = job.project or job.display_url
        label = STATUS_LABELS_RU.get(job.status, job.status)
        if job.status == Status.READY:
            print(f"{label} [{job.provider}] {name}: {job.total_files} ф. ({human_size(job.total_bytes)})")
        elif job.status == Status.DOWNLOADING:
            print(f"{label} [{job.provider}] {name}: {job.done_files}/{job.total_files} ({human_size(job.done_bytes)})")
        elif job.finished:
            extra = f" — {job.error}" if job.error else ""
            print(f"{label} {name}{extra}")

    engine = Engine(
        base_dir=base,
        on_update=on_update,
        file_workers=args.threads,
        speed_limit_mbps=args.limit_mbps,
        media_quality=args.quality,
        quarantine_junk=args.quarantine_junk,
        write_manifest=args.manifest,
        is_project_root=is_project_root,
    )

    try:
        if args.check:
            engine.inspect(jobs)
        else:
            engine.run(jobs)
    except KeyboardInterrupt:
        engine.stop()
        return 130

    if args.check:
        ready = [j for j in jobs if j.status == Status.READY]
        bad = [j for j in jobs if j.status != Status.READY]
        total_bytes = sum(j.total_bytes for j in ready)
        total_files = sum(j.total_files for j in ready)
        free = disk_free_bytes(base)
        free_str = human_size(free) if free is not None else "—"
        warn = "  [!] НЕ ХВАТАЕТ МЕСТА НА ДИСКЕ" if (free is not None and total_bytes > free) else ""
        print(
            f"\nРазведка: OK {len(ready)}/{len(jobs)} | ошибок: {len(bad)} | "
            f"файлов: {total_files} | вес: {human_size(total_bytes)} | свободно: {free_str}{warn}"
        )
        return 0 if not bad else 1

    ok = sum(1 for j in jobs if j.ok)
    bad = [j for j in jobs if not j.ok]
    man = f" | manifest: {len(engine.manifest_paths)} ф." if engine.manifest_paths else ""
    print(f"\nИтого: готово {ok}/{len(jobs)} | ошибок: {len(bad)} | папка: {base}{man}")
    return 0 if not bad else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog=APP_SLUG,
        description=(
            f"{APP_NAME} v{__version__} — локальный пакетный загрузчик облаков и видео "
            "(Mail.ru, Яндекс Диск, Google Диск, Dropbox, MEGA, WeTransfer, MediaFire, Pixeldrain, Gofile, GitHub, YouTube/VK/Rutube)."
        ),
    )
    parser.add_argument("urls", nargs="*", help="Ссылки для скачивания (автоматически включает CLI-режим)")
    parser.add_argument("-f", "--file", action="append", default=[], help="Текстовый файл со ссылками")
    parser.add_argument("-o", "--output", help="Базовая папка загрузок (по умолчанию Downloads)")
    parser.add_argument("-p", "--project", help="Подпапка проекта внутри папки загрузок")
    parser.add_argument("-j", "--threads", type=int, default=3, help="Общий пул потоков скачивания файлов (1–8)")
    parser.add_argument("--limit-mbps", type=float, default=0.0, help="Лимит скорости в МБ/с (0 = без лимита)")
    parser.add_argument(
        "--quality",
        choices=MEDIA_QUALITIES,
        default=DEFAULT_MEDIA_QUALITY,
        help="Качество для видеосервисов (best, 1080p, 720p, audio)",
    )
    parser.add_argument("--check", "--dry-run", dest="check", action="store_true", help="Режим «Разведка» без скачивания")
    parser.add_argument("--quarantine-junk", action="store_true", help="Складывать рекламный/системный мусор в папку _мусор")
    parser.add_argument("--manifest", action="store_true", help="Создать MANIFEST.txt и SHA256SUMS.txt")
    parser.add_argument("--cli", action="store_true", help="Запуск в консольном режиме без окна")
    parser.add_argument("--version", action="store_true", help="Показать версию и выйти")
    parser.add_argument("--self-test", action="store_true", help="Выполнить оффлайн-самопроверку безопасности")
    args = parser.parse_args(argv)

    if args.version:
        print(f"{APP_NAME} {__version__}")
        return 0
    if args.self_test:
        return _self_test()
    if args.cli or args.urls or args.file or args.check:
        return _run_cli(args)

    from .ui.window import run_gui

    return run_gui()


if __name__ == "__main__":
    raise SystemExit(main())
