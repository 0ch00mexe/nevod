"""WeTransfer: https://we.tl/... и https://wetransfer.com/downloads/<id>[/<recipient>]/<hash>"""

from __future__ import annotations

import json
import re
from urllib.parse import urlparse

import requests

from ..constants import HTTP_TIMEOUT, WETRANSFER_ALLOWED_HOSTS
from ..core import LinkError, RemoteFile, Resolved
from ..security import SecurityError, read_limited_bytes, safe_request, validate_url
from .base import Provider

_DL_3_RE = re.compile(r"/downloads/([A-Za-z0-9]+)/([A-Za-z0-9]+)/([A-Za-z0-9]+)")
_DL_2_RE = re.compile(r"/downloads/([A-Za-z0-9]+)/([A-Za-z0-9]+)")
_CSRF_RE = re.compile(r'<meta[^>]+name="csrf-token"[^>]+content="([^"]+)"', re.I)

API_BASE = "https://wetransfer.com"


class WeTransferProvider(Provider):
    title = "WeTransfer"
    hosts = ("wetransfer.com", "we.tl")

    def resolve(self, url: str, session: requests.Session, *, allow_private: bool = False) -> Resolved:
        allowed = None if allow_private else WETRANSFER_ALLOWED_HOSTS
        try:
            page = safe_request(
                session,
                "GET",
                url,
                allow_private=allow_private,
                allowed_hosts=allowed,
                timeout=HTTP_TIMEOUT,
                stream=True,
            )
            with page:
                if page.status_code == 404:
                    raise LinkError("ссылка WeTransfer истекла или не существует")
                if not page.ok:
                    raise LinkError(f"WeTransfer вернул HTTP {page.status_code}")
                final_url = page.url
                html_text = read_limited_bytes(page).decode("utf-8", errors="replace")
        except (LinkError, SecurityError):
            raise
        except requests.RequestException as exc:
            raise LinkError("WeTransfer не отвечает") from exc

        m3 = _DL_3_RE.search(urlparse(final_url).path)
        m2 = _DL_2_RE.search(urlparse(final_url).path) if not m3 else None
        if m3:
            transfer_id, recipient_id, security_hash = m3.groups()
        elif m2:
            transfer_id, security_hash = m2.groups()
            recipient_id = None
        else:
            raise LinkError("ссылка WeTransfer истекла или имеет неподдерживаемый формат")

        csrf_m = _CSRF_RE.search(html_text)
        headers = {
            "Accept": "application/json",
            "Content-Type": "application/json",
            "X-Requested-With": "XMLHttpRequest",
            "Referer": final_url,
        }
        if csrf_m:
            headers["X-CSRF-Token"] = csrf_m.group(1)

        payload: dict[str, str] = {"security_hash": security_hash, "intent": "entire_transfer"}
        if recipient_id:
            payload["recipient_id"] = recipient_id

        base_origin = API_BASE if not allow_private else f"{urlparse(final_url).scheme}://{urlparse(final_url).netloc}"
        api_url = f"{base_origin}/api/v4/transfers/{transfer_id}/download"
        try:
            resp = safe_request(
                session,
                "POST",
                api_url,
                allow_private=allow_private,
                allowed_hosts=allowed,
                headers=headers,
                json=payload,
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
            raise LinkError("WeTransfer API не отвечает") from exc

        try:
            data = json.loads(raw.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            raise LinkError(f"WeTransfer вернул некорректный ответ (HTTP {code})") from None

        if not ok:
            msg = str(data.get("message") or data.get("error") or "")
            if code in (404, 410) or "not found" in msg.lower() or "expired" in msg.lower():
                raise LinkError("срок хранения передачи WeTransfer истёк")
            if code in (401, 403):
                raise LinkError("передача WeTransfer защищена паролем или закрыта")
            raise LinkError(msg or f"WeTransfer вернул ошибку HTTP {code}")

        direct = data.get("direct_link")
        if not direct:
            raise LinkError("WeTransfer не выдал прямую ссылку (возможно, требуется пароль)")

        validate_url(direct, allow_private=allow_private, allowed_hosts=allowed, require_https=not allow_private)

        # Проверяем, zip ли это архив с несколькими файлами
        is_zip = ".zip" in urlparse(direct).path.lower()
        project = f"WeTransfer_{transfer_id[:8]}" if is_zip else None
        return Resolved(
            project,
            [
                RemoteFile(
                    rel_path=f"{project or transfer_id}.zip" if is_zip else transfer_id,
                    url=direct,
                    name_from_response=True,
                    extract_zip=is_zip,
                    allowed_hosts=allowed,
                )
            ],
        )
