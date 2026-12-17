"""Базовый класс провайдера облачного или медиа-источника."""

from __future__ import annotations

from urllib.parse import urlparse

import requests

from ..constants import DEFAULT_MEDIA_QUALITY
from ..core import Resolved


class Provider:
    title = "—"
    hosts: tuple[str, ...] = ()

    def matches(self, url: str) -> bool:
        host = (urlparse(url).hostname or "").lower()
        return any(host == h or host.endswith("." + h) for h in self.hosts)

    def display_title(self, url: str) -> str:
        """Короткое имя сервиса для отображения в таблице и логах."""
        return self.title

    def resolve(
        self,
        url: str,
        session: requests.Session,
        *,
        allow_private: bool = False,
        media_quality: str = DEFAULT_MEDIA_QUALITY,
    ) -> Resolved:
        """Разбирает ссылку на имя проекта и плоский список RemoteFile с относительными путями."""
        raise NotImplementedError
