"""GitHub Releases: скачивание всех ассетов релиза (/releases, /releases/latest, /releases/tag/<tag>)."""

from __future__ import annotations

import json
import re
from urllib.parse import urlparse

import requests

from ..constants import GITHUB_ALLOWED_HOSTS, HTTP_TIMEOUT, MAX_FILES_PER_JOB
from ..core import LinkError, RemoteFile, Resolved
from ..security import SecurityError, read_limited_bytes, safe_request, validate_url
from .base import Provider

API_BASE = "https://api.github.com"

_REL_TAG_RE = re.compile(r"^/([^/]+)/([^/]+)/releases/tag/([^/]+)")
_REL_LATEST_RE = re.compile(r"^/([^/]+)/([^/]+)/releases(?:/latest)?/?$")


class GitHubReleaseProvider(Provider):
    title = "GitHub"
    hosts = ("github.com",)

    def matches(self, url: str) -> bool:
        if not super().matches(url):
            return False
        path = urlparse(url).path
        # Прямую ссылку на один файл /releases/download/... отдаём DirectProvider
        if "/releases/download/" in path:
            return False
        return bool(_REL_TAG_RE.match(path) or _REL_LATEST_RE.match(path))

    def resolve(self, url: str, session: requests.Session, *, allow_private: bool = False) -> Resolved:
        allowed = None if allow_private else GITHUB_ALLOWED_HOSTS
        path = urlparse(url).path

        m_tag = _REL_TAG_RE.match(path)
        m_latest = _REL_LATEST_RE.match(path) if not m_tag else None
        if m_tag:
            owner, repo, tag = m_tag.groups()
            api_url = f"{API_BASE}/repos/{owner}/{repo}/releases/tags/{tag}"
        elif m_latest:
            owner, repo = m_latest.groups()
            api_url = f"{API_BASE}/repos/{owner}/{repo}/releases/latest"
        else:
            raise LinkError("неподдерживаемая ссылка GitHub Releases")

        try:
            resp = safe_request(
                session,
                "GET",
                api_url,
                allow_private=allow_private,
                allowed_hosts=allowed,
                headers={"Accept": "application/vnd.github+json"},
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
            raise LinkError("GitHub API не отвечает") from exc

        try:
            data = json.loads(raw.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            raise LinkError(f"GitHub вернул некорректный ответ (HTTP {code})") from None

        if not ok:
            if code == 404:
                raise LinkError("релиз или репозиторий GitHub не найден (или он приватный)")
            if code == 403 and "rate limit" in str(data.get("message", "")).lower():
                raise LinkError("исчерпан анонимный лимит GitHub API (60 запросов/час) — попробуйте позже")
            raise LinkError(data.get("message") or f"GitHub вернул ошибку HTTP {code}")

        tag_name = data.get("tag_name") or "release"
        project = f"{repo}-{tag_name}"
        assets = data.get("assets") or []
        if len(assets) > MAX_FILES_PER_JOB:
            raise SecurityError(f"превышен лимит файлов в одном релизе ({MAX_FILES_PER_JOB})")

        files: list[RemoteFile] = []
        for asset in assets:
            dl = asset.get("browser_download_url")
            name = asset.get("name")
            if not dl or not name:
                continue
            validate_url(dl, allow_private=allow_private, allowed_hosts=allowed, require_https=not allow_private)
            size = int(asset["size"]) if isinstance(asset.get("size"), int) else None
            files.append(
                RemoteFile(
                    rel_path=name,
                    size=size,
                    url=dl,
                    allowed_hosts=allowed,
                )
            )
        return Resolved(project, files)
