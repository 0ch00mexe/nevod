"""Pixeldrain: одиночные файлы (/u/<id>) и альбомы/списки (/l/<id>) через официальное API."""

from __future__ import annotations

import json
import re
from urllib.parse import urlparse

import requests

from ..constants import HTTP_TIMEOUT, MAX_FILES_PER_JOB, PIXELDRAIN_ALLOWED_HOSTS
from ..core import LinkError, RemoteFile, Resolved
from ..security import SecurityError, read_limited_bytes, safe_request
from .base import Provider

API_BASE = "https://pixeldrain.com/api"
_PATH_RE = re.compile(r"^/(u|l)/([A-Za-z0-9_-]{4,})")


class PixeldrainProvider(Provider):
    title = "Pixeldrain"
    hosts = ("pixeldrain.com",)

    def resolve(self, url: str, session: requests.Session, *, allow_private: bool = False) -> Resolved:
        allowed = None if allow_private else PIXELDRAIN_ALLOWED_HOSTS
        m = _PATH_RE.match(urlparse(url).path)
        if not m:
            raise LinkError("неподдерживаемый формат ссылки Pixeldrain (ожидается /u/ID или /l/ID)")
        kind, item_id = m.groups()

        if kind == "u":
            info = self._get_json(
                session, f"{API_BASE}/file/{item_id}/info",
                allow_private=allow_private, allowed_hosts=allowed,
            )
            name = info.get("name") or f"pixeldrain_{item_id}"
            size = int(info["size"]) if isinstance(info.get("size"), int) else None
            return Resolved(
                None,
                [
                    RemoteFile(
                        rel_path=name,
                        size=size,
                        url=f"{API_BASE}/file/{item_id}?download",
                        allowed_hosts=allowed,
                    )
                ],
            )

        # Альбом/список /l/<id>
        lst = self._get_json(
            session, f"{API_BASE}/list/{item_id}",
            allow_private=allow_private, allowed_hosts=allowed,
        )
        title = lst.get("title") or f"Pixeldrain_{item_id}"
        raw_files = lst.get("files") or []
        if len(raw_files) > MAX_FILES_PER_JOB:
            raise SecurityError(f"превышен лимит файлов в одной ссылке ({MAX_FILES_PER_JOB})")

        files: list[RemoteFile] = []
        for f in raw_files:
            fid = f.get("id")
            if not fid:
                continue
            name = f.get("name") or fid
            size = int(f["size"]) if isinstance(f.get("size"), int) else None
            files.append(
                RemoteFile(
                    rel_path=name,
                    size=size,
                    url=f"{API_BASE}/file/{fid}?download",
                    allowed_hosts=allowed,
                )
            )
        return Resolved(title, files)

    def _get_json(
        self,
        session: requests.Session,
        url: str,
        *,
        allow_private: bool,
        allowed_hosts: tuple[str, ...] | None,
    ) -> dict:
        try:
            resp = safe_request(
                session,
                "GET",
                url,
                allow_private=allow_private,
                allowed_hosts=allowed_hosts,
                timeout=HTTP_TIMEOUT,
                stream=True,
            )
            with resp:
                raw = read_limited_bytes(resp)
                code = resp.status_code
                ok = resp.ok
        except SecurityError:
            raise
        except requests.RequestException as exc:
            raise LinkError("Pixeldrain не отвечает") from exc

        try:
            data = json.loads(raw.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            raise LinkError(f"Pixeldrain вернул некорректный ответ (HTTP {code})") from None

        if not ok or data.get("success") is False:
            val = str(data.get("value") or "")
            if code == 404 or "not_found" in val:
                raise LinkError("ссылка Pixeldrain удалена или не существует")
            if code == 403:
                raise LinkError("доступ к файлу Pixeldrain ограничен")
            if code == 429:
                raise LinkError("исчерпан лимит скачиваний Pixeldrain — попробуйте позже")
            raise LinkError(data.get("message") or f"ошибка Pixeldrain (HTTP {code})")
        return data
