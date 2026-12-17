"""Сохранение и восстановление сессии очереди Nevod (с правами 0600 на POSIX)."""

from __future__ import annotations

import json
import threading
from pathlib import Path

from .core import Job, Status, config_dir
from .security import secure_write_text

MAX_STORED_FILE_ERRORS = 100
_IN_FLIGHT_STATUSES = {Status.DOWNLOADING, Status.RESOLVING}


def job_to_dict(job: Job) -> dict:
    """Сериализует задачу очереди. Незавершённые в полёте задачи помечаются как WAIT для докачки."""
    status = Status.QUEUED if job.status in _IN_FLIGHT_STATUSES else job.status
    return {
        "url": job.url,
        "provider": job.provider,
        "status": status,
        "project": job.project,
        "dest": str(job.dest) if job.dest else None,
        "total_files": job.total_files,
        "done_files": job.done_files,
        "skipped_files": job.skipped_files,
        "failed_files": job.failed_files,
        "junk_files": job.junk_files,
        "junk_dest": str(job.junk_dest) if job.junk_dest else None,
        "junk_items": list(job.junk_items[:MAX_STORED_FILE_ERRORS]),
        "total_bytes": job.total_bytes,
        "done_bytes": job.done_bytes,
        "error": job.error,
        "file_errors": list(job.file_errors[:MAX_STORED_FILE_ERRORS]),
    }


def job_from_dict(data: dict) -> Job | None:
    """Восстанавливает Job из словаря сессии."""
    url = str(data.get("url") or "").strip()
    if not url:
        return None
    raw_status = str(data.get("status") or Status.QUEUED)
    status = Status.QUEUED if raw_status in _IN_FLIGHT_STATUSES else raw_status
    dest_raw = data.get("dest")
    dest = Path(dest_raw) if isinstance(dest_raw, str) and dest_raw else None
    junk_dest_raw = data.get("junk_dest")
    junk_dest = Path(junk_dest_raw) if isinstance(junk_dest_raw, str) and junk_dest_raw else None
    return Job(
        url=url,
        provider=str(data.get("provider") or "—"),
        status=status,
        project=str(data["project"]) if data.get("project") else None,
        dest=dest,
        total_files=int(data.get("total_files") or 0),
        done_files=int(data.get("done_files") or 0),
        skipped_files=int(data.get("skipped_files") or 0),
        failed_files=int(data.get("failed_files") or 0),
        junk_files=int(data.get("junk_files") or 0),
        junk_dest=junk_dest,
        junk_items=[str(e) for e in (data.get("junk_items") or [])[:MAX_STORED_FILE_ERRORS]],
        total_bytes=int(data.get("total_bytes") or 0),
        done_bytes=int(data.get("done_bytes") or 0),
        error=str(data.get("error") or ""),
        file_errors=[str(e) for e in (data.get("file_errors") or [])[:MAX_STORED_FILE_ERRORS]],
    )


class SessionStore:
    """Атомарное и потокобезопасное хранилище последней сессии (очередь + прогресс)."""

    def __init__(self, path: Path | None = None) -> None:
        self.path = path or (config_dir() / "session.json")
        self._lock = threading.Lock()

    def save(
        self,
        *,
        links_text: str,
        base_dir: str,
        project_name: str,
        mode: str,
        jobs: list[Job],
        interrupted: bool = False,
    ) -> None:
        payload = {
            "version": 1,
            "links_text": links_text,
            "base_dir": base_dir,
            "project_name": project_name,
            "mode": mode,
            "interrupted": bool(interrupted),
            "jobs": [job_to_dict(j) for j in jobs],
        }
        with self._lock:
            try:
                secure_write_text(self.path, json.dumps(payload, ensure_ascii=False, indent=2))
            except OSError:
                pass

    def load(self) -> dict | None:
        with self._lock:
            try:
                raw = json.loads(self.path.read_text("utf-8"))
            except (OSError, ValueError):
                return None
        if not isinstance(raw, dict):
            return None
        jobs: list[Job] = []
        for item in raw.get("jobs") or []:
            if isinstance(item, dict):
                job = job_from_dict(item)
                if job is not None:
                    jobs.append(job)
        return {
            "links_text": str(raw.get("links_text") or ""),
            "base_dir": str(raw.get("base_dir") or ""),
            "project_name": str(raw.get("project_name") or ""),
            "mode": str(raw.get("mode") or "idle"),
            "interrupted": bool(raw.get("interrupted", False)),
            "jobs": jobs,
        }

    def clear(self) -> None:
        with self._lock:
            try:
                self.path.unlink(missing_ok=True)
            except OSError:
                pass
