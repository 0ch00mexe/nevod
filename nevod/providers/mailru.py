"""Облако Mail.ru: https://cloud.mail.ru/public/XXXX/YYYY[/подпапка]"""

from __future__ import annotations

import json
import threading
import time
from urllib.parse import quote, unquote, urlparse

import requests

from ..constants import (
    HTTP_TIMEOUT,
    MAILRU_ALLOWED_HOSTS,
    MAX_FILES_PER_JOB,
    MAX_FOLDER_DEPTH,
)
from ..core import LinkError, RemoteFile, Resolved, TransientLinkError
from ..security import SecurityError, read_limited_bytes, safe_request, validate_url
from .base import Provider

API = "https://cloud.mail.ru/api/v2"
PAGE = 500
DISPATCHER_TTL_SEC = 60.0


class MailRuProvider(Provider):
    title = "Mail.ru"
    hosts = ("cloud.mail.ru",)

    def __init__(self) -> None:
        self._disp_lock = threading.Lock()
        self._disp_api: str = ""
        self._disp_base: str = ""
        self._disp_expires: float = 0.0

    def invalidate_dispatcher(self) -> None:
        with self._disp_lock:
            self._disp_base = ""
            self._disp_expires = 0.0

    def matches(self, url: str) -> bool:
        return super().matches(url) and "/public/" in urlparse(url).path

    def resolve(self, url: str, session: requests.Session, *, allow_private: bool = False) -> Resolved:
        path = unquote(urlparse(url).path)
        weblink = path.split("/public/", 1)[1].strip("/")
        if weblink.count("/") < 1:
            raise LinkError("ссылка обрезана — не хватает части адреса")

        allowed = None if allow_private else MAILRU_ALLOWED_HOSTS
        body = self._folder_page(session, weblink, 0, allow_private=allow_private, allowed_hosts=allowed)
        lst = body.get("list") or []
        if body.get("kind") == "file" or (
            len(lst) == 1 and lst[0].get("kind") == "file" and lst[0].get("weblink") == weblink
        ):
            item = lst[0] if lst else body
            return Resolved(
                None,
                [self._file(session, item, item.get("name") or "file", allow_private=allow_private, allowed_hosts=allowed)],
            )

        files: list[RemoteFile] = []
        visited = {weblink}
        self._walk(session, weblink, "", body, files, visited, 0, allow_private=allow_private, allowed_hosts=allowed)
        return Resolved(body.get("name") or weblink.split("/")[-1], files)

    def _walk(
        self,
        session: requests.Session,
        weblink: str,
        prefix: str,
        first_page: dict,
        out: list[RemoteFile],
        visited: set[str],
        depth: int,
        *,
        allow_private: bool,
        allowed_hosts: tuple[str, ...] | None,
    ) -> None:
        if depth > MAX_FOLDER_DEPTH:
            raise SecurityError(f"превышена максимальная глубина вложенности папок ({MAX_FOLDER_DEPTH})")

        body, offset = first_page, 0
        while True:
            items = body.get("list") or []
            for it in items:
                name = it.get("name", "")
                rel = f"{prefix}{name}"
                if it.get("kind") == "folder" or it.get("type") == "folder":
                    sub_wl = it.get("weblink")
                    if not sub_wl or sub_wl in visited:
                        continue
                    visited.add(sub_wl)
                    sub = self._folder_page(session, sub_wl, 0, allow_private=allow_private, allowed_hosts=allowed_hosts)
                    self._walk(
                        session, sub_wl, rel + "/", sub, out, visited, depth + 1,
                        allow_private=allow_private, allowed_hosts=allowed_hosts,
                    )
                else:
                    if len(out) >= MAX_FILES_PER_JOB:
                        raise SecurityError(f"превышен лимит файлов в одной ссылке ({MAX_FILES_PER_JOB})")
                    out.append(self._file(session, it, rel, allow_private=allow_private, allowed_hosts=allowed_hosts))

            count = body.get("count") or {}
            total = int(count.get("folders", 0)) + int(count.get("files", 0))
            offset += len(items)
            if not items or offset >= total:
                break
            body = self._folder_page(session, weblink, offset, allow_private=allow_private, allowed_hosts=allowed_hosts)

    def _file(
        self,
        session: requests.Session,
        item: dict,
        rel: str,
        *,
        allow_private: bool,
        allowed_hosts: tuple[str, ...] | None,
    ) -> RemoteFile:
        wl = item["weblink"]
        return RemoteFile(
            rel_path=rel,
            size=item.get("size"),
            get_url=lambda s, _wl=wl: self._download_url(
                s, _wl, allow_private=allow_private, allowed_hosts=allowed_hosts
            ),
            allowed_hosts=allowed_hosts,
            on_error=self.invalidate_dispatcher,
        )

    def _api(
        self,
        session: requests.Session,
        endpoint: str,
        *,
        allow_private: bool,
        allowed_hosts: tuple[str, ...] | None,
        **params,
    ) -> dict:
        try:
            resp = safe_request(
                session,
                "GET",
                f"{API}/{endpoint}",
                allow_private=allow_private,
                allowed_hosts=allowed_hosts,
                params=params,
                timeout=HTTP_TIMEOUT,
                headers={"Accept": "application/json"},
                stream=True,
            )
            with resp:
                raw = read_limited_bytes(resp)
                http_code = resp.status_code
        except SecurityError:
            raise
        except requests.RequestException as exc:
            raise TransientLinkError("Облако Mail.ru не отвечает") from exc

        try:
            data = json.loads(raw.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            raise TransientLinkError(
                "Облако Mail.ru временно вернуло страницу проверки — повторите позже"
            ) from None

        status = data.get("status", http_code)
        if status == 200:
            return data.get("body") or {}
        err = (
            str((data.get("body") or {}).get("weblink", {}).get("error", ""))
            if isinstance(data.get("body"), dict)
            else ""
        )
        if status == 404 or err == "not_exists":
            raise LinkError("ссылка удалена или не существует")
        if status == 403:
            raise LinkError("доступ по ссылке закрыт владельцем")
        if status == 451:
            raise LinkError("файл заблокирован по требованию правообладателя/закона")
        if status == 429 or (isinstance(status, int) and status >= 500):
            raise TransientLinkError("Облако Mail.ru просит подождать (слишком много запросов)")
        raise LinkError(f"Облако Mail.ru вернуло ошибку {status} {err}".strip())

    def _folder_page(
        self,
        session: requests.Session,
        weblink: str,
        offset: int,
        *,
        allow_private: bool,
        allowed_hosts: tuple[str, ...] | None,
    ) -> dict:
        return self._api(
            session, "folder", allow_private=allow_private, allowed_hosts=allowed_hosts,
            weblink=weblink, offset=offset, limit=PAGE, api=2,
        )

    def _get_dispatcher_base(
        self,
        session: requests.Session,
        *,
        allow_private: bool,
        allowed_hosts: tuple[str, ...] | None,
    ) -> str:
        now = time.monotonic()
        with self._disp_lock:
            if self._disp_base and self._disp_api == API and now < self._disp_expires:
                return self._disp_base

        body = self._api(
            session, "dispatcher", allow_private=allow_private, allowed_hosts=allowed_hosts,
            api=2, email="anonym", _=int(time.time() * 1000),
        )
        try:
            base = str(body["weblink_get"][0]["url"]).rstrip("/")
        except (KeyError, IndexError, TypeError):
            raise TransientLinkError("Облако Mail.ru не выдало сервер для скачивания") from None

        validate_url(base, allow_private=allow_private, allowed_hosts=allowed_hosts, require_https=not allow_private)
        with self._disp_lock:
            self._disp_api = API
            self._disp_base = base
            self._disp_expires = time.monotonic() + DISPATCHER_TTL_SEC
        return base

    def _download_url(
        self,
        session: requests.Session,
        weblink: str,
        *,
        allow_private: bool,
        allowed_hosts: tuple[str, ...] | None,
    ) -> str:
        base = self._get_dispatcher_base(session, allow_private=allow_private, allowed_hosts=allowed_hosts)
        full = f"{base}/{quote(weblink, safe='/')}"
        validate_url(full, allow_private=allow_private, allowed_hosts=allowed_hosts, require_https=not allow_private)
        return full
