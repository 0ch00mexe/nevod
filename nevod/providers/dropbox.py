"""Dropbox: публичные ссылки на файлы и папки (dl=1, безопасная распаковка ZIP)."""

from __future__ import annotations

from urllib.parse import parse_qsl, unquote, urlencode, urlparse, urlunparse

import requests

from ..constants import DROPBOX_ALLOWED_HOSTS, HTTP_TIMEOUT
from ..core import LinkError, RemoteFile, Resolved
from ..security import SecurityError, safe_request
from .base import Provider


class DropboxProvider(Provider):
    title = "Dropbox"
    hosts = ("dropbox.com", "dl.dropboxusercontent.com")

    def resolve(self, url: str, session: requests.Session, *, allow_private: bool = False) -> Resolved:
        allowed = None if allow_private else DROPBOX_ALLOWED_HOSTS
        parsed = urlparse(url)
        pairs = [(k, v) for k, v in parse_qsl(parsed.query, keep_blank_values=True) if k != "dl"]
        pairs.append(("dl", "1"))
        dl_url = urlunparse(parsed._replace(query=urlencode(pairs)))

        is_folder = "/scl/fo/" in parsed.path or "/sh/" in parsed.path

        try:
            resp = safe_request(
                session,
                "GET",
                dl_url,
                allow_private=allow_private,
                allowed_hosts=allowed,
                stream=True,
                timeout=HTTP_TIMEOUT,
            )
        except SecurityError:
            raise
        except requests.RequestException as exc:
            raise LinkError("Dropbox не отвечает") from exc

        with resp:
            if resp.status_code == 404:
                raise LinkError("ссылка Dropbox удалена или не существует")
            if resp.status_code in (401, 403):
                raise LinkError("доступ по ссылке Dropbox закрыт")
            if not resp.ok:
                raise LinkError(f"Dropbox вернул ошибку HTTP {resp.status_code}")

            ctype = resp.headers.get("Content-Type", "").lower()
            cd = resp.headers.get("Content-Disposition", "")
            if "text/html" in ctype and "attachment" not in cd.lower():
                raise LinkError("ссылка Dropbox недействительна или требует входа")

            size_hdr = resp.headers.get("Content-Length")
            size = int(size_hdr) if size_hdr and size_hdr.isdigit() else None
            is_zip = is_folder or "zip" in ctype

        tail = unquote(parsed.path.rstrip("/").rsplit("/", 1)[-1]) or "Dropbox"
        if is_folder and is_zip:
            project = tail[:-4] if tail.lower().endswith(".zip") else tail
            if project in ("", "fo", "sh") or len(project) > 40:
                project = "Dropbox_" + (parsed.path.strip("/").split("/")[-1][:12] or "folder")
            return Resolved(
                project,
                [
                    RemoteFile(
                        rel_path=f"{project}.zip",
                        size=size,
                        url=dl_url,
                        name_from_response=True,
                        extract_zip=True,
                        allowed_hosts=allowed,
                    )
                ],
            )

        return Resolved(
            None,
            [
                RemoteFile(
                    rel_path=tail,
                    size=size,
                    url=dl_url,
                    name_from_response=True,
                    allowed_hosts=allowed,
                )
            ],
        )
