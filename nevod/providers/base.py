"""Базовый класс провайдера облачного хранилища."""

from __future__ import annotations

from urllib.parse import urlparse

import requests

from ..core import Resolved


class Provider:
    title = "—"
    hosts: tuple[str, ...] = ()

    def matches(self, url: str) -> bool:
        host = (urlparse(url).hostname or "").lower()
        return any(host == h or host.endswith("." + h) for h in self.hosts)

    def resolve(self, url: str, session: requests.Session, *, allow_private: bool = False) -> Resolved:
        """Разбирает ссылку на имя проекта и плоский список RemoteFile с относительными путями."""
        raise NotImplementedError
