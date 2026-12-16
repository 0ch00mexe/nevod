"""Прямые HTTP/HTTPS-ссылки на любые файлы."""

from __future__ import annotations

from urllib.parse import unquote, urlparse

import requests

from ..core import RemoteFile, Resolved
from ..security import validate_url
from .base import Provider


class DirectProvider(Provider):
    title = "Прямая"

    def matches(self, url: str) -> bool:
        return (urlparse(url).scheme or "").lower() in ("http", "https")

    def resolve(self, url: str, session: requests.Session, *, allow_private: bool = False) -> Resolved:
        validate_url(url, allow_private=allow_private)
        tail = unquote(urlparse(url).path.rstrip("/").rsplit("/", 1)[-1]) or "file"
        return Resolved(
            None,
            [
                RemoteFile(
                    rel_path=tail,
                    url=url,
                    name_from_response=True,
                )
            ],
        )
