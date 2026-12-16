"""MEGA (mega.nz / mega.co.nz): публичные файлы и папки со сквозной расшифровкой.

Реализует:
- разбор современных и legacy-ссылок (/file/ID#KEY, /folder/ID#KEY, #!ID!KEY, #F!ID!KEY);
- расшифровку ключей узлов (AES-128-ECB) и метаданных (AES-128-CBC);
- потоковую расшифровку файлов (AES-128-CTR) с константным расходом памяти;
- криптографическую проверку целостности каждого скачанного файла (MEGA chunked CBC-MAC).
"""

from __future__ import annotations

import base64
import hmac
import json
import random
import re
import struct
from urllib.parse import urlparse

import requests
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

from ..constants import (
    HTTP_TIMEOUT,
    MAX_FILES_PER_JOB,
    MAX_FOLDER_DEPTH,
    MEGA_ALLOWED_HOSTS,
)
from ..core import LinkError, RemoteFile, Resolved
from ..security import SecurityError, read_limited_bytes, safe_request, validate_url
from .base import Provider

API_URL = "https://g.api.mega.co.nz/cs"

_MEGA_ERRORS = {
    -1: "внутренняя ошибка MEGA",
    -2: "некорректные аргументы ссылки MEGA",
    -3: "сервер MEGA временно перегружен — повторите попытку",
    -4: "слишком много запросов к MEGA — подождите немного",
    -6: "слишком много одновременных скачиваний с MEGA",
    -9: "ссылка MEGA удалена или не существует",
    -11: "доступ к ресурсу MEGA запрещён",
    -16: "аккаунт владельца MEGA заблокирован",
    -17: "исчерпана квота трафика MEGA",
    -18: "ресурс MEGA временно недоступен",
}

_MODERN_RE = re.compile(
    r"^/(file|folder)/([A-Za-z0-9_-]{4,})"
    r"(?:/(file|folder)/([A-Za-z0-9_-]{4,}))?"
)


# --------------------------------------------------------------------------- #
# Криптография MEGA (только cryptography, без сторонних заброшенных библиотек)
# --------------------------------------------------------------------------- #
def _b64url_decode(s: str) -> bytes:
    cleaned = s.strip().replace("-", "+").replace("_", "/").replace(",", "")
    pad = (-len(cleaned)) % 4
    try:
        return base64.b64decode(cleaned + ("=" * pad), validate=True)
    except Exception as exc:
        raise LinkError("повреждённый ключ расшифровки в ссылке MEGA") from exc


def _aes_ecb_decrypt(data: bytes, key: bytes) -> bytes:
    if len(data) % 16 != 0:
        raise LinkError("некорректная длина зашифрованного ключа узла MEGA")
    dec = Cipher(algorithms.AES(key), modes.ECB()).decryptor()
    return dec.update(data) + dec.finalize()


def _decrypt_attrs(enc_b64: str, aes_key: bytes) -> dict:
    raw = _b64url_decode(enc_b64)
    if len(raw) < 16 or len(raw) % 16 != 0:
        raise LinkError("некорректный блок метаданных MEGA")
    dec = Cipher(algorithms.AES(aes_key), modes.CBC(b"\x00" * 16)).decryptor()
    plain = (dec.update(raw) + dec.finalize()).rstrip(b"\x00")
    if not plain.startswith(b"MEGA"):
        raise LinkError("неверный ключ расшифровки MEGA (метаданные не расшифрованы)")
    try:
        return json.loads(plain[4:].decode("utf-8"))
    except (ValueError, UnicodeDecodeError) as exc:
        raise LinkError("повреждённые метаданные файла MEGA") from exc


def _split_file_key(raw_key: bytes) -> tuple[bytes, bytes, bytes]:
    """Из 32-байтного ключа файла MEGA возвращает (aes_key_16, nonce_8, expected_meta_mac_8)."""
    if len(raw_key) != 32:
        raise LinkError("ожидался 32-байтный ключ файла MEGA")
    k = struct.unpack(">8I", raw_key)
    aes_key = struct.pack(">4I", k[0] ^ k[4], k[1] ^ k[5], k[2] ^ k[6], k[3] ^ k[7])
    nonce = struct.pack(">2I", k[4], k[5])
    meta_mac = struct.pack(">2I", k[6], k[7])
    return aes_key, nonce, meta_mac


class MegaStreamDecryptor:
    """Потоковый дешифратор AES-128-CTR + валидатор chunked CBC-MAC."""

    def __init__(self, aes_key: bytes, nonce: bytes, expected_meta_mac: bytes) -> None:
        self._aes_key = aes_key
        self._nonce = nonce
        self._expected_mac = expected_meta_mac

        # AES-128-CTR: 8-байтный nonce + 8-байтный big-endian счётчик блоков с 0
        self._ctr = Cipher(algorithms.AES(aes_key), modes.CTR(nonce + b"\x00" * 8)).decryptor()

        # Внешний CBC-MAC, объединяющий MAC каждого MEGA-чанка
        self._outer_cbc = Cipher(algorithms.AES(aes_key), modes.CBC(b"\x00" * 16)).encryptor()
        self._last_outer_block = b"\x00" * 16
        self._any_bytes = False

        # Состояние текущего MEGA-чанка для расчёта chunk_mac
        self._chunk_idx = 0
        self._chunk_limit = self._chunk_size_for(0)
        self._chunk_consumed = 0
        self._chunk_cbc = self._new_chunk_cbc()
        self._chunk_buf = bytearray()
        self._last_chunk_block = nonce + nonce

    @staticmethod
    def _chunk_size_for(idx: int) -> int:
        # 128KB, 256KB, 384KB, 512KB, 640KB, 768KB, 896KB, затем по 1024KB
        return (idx + 1) * 131072 if idx < 7 else 1048576

    def _new_chunk_cbc(self):
        return Cipher(algorithms.AES(self._aes_key), modes.CBC(self._nonce + self._nonce)).encryptor()

    def _finish_current_chunk(self) -> None:
        if self._chunk_buf:
            pad_len = (-len(self._chunk_buf)) % 16
            if pad_len:
                self._chunk_buf.extend(b"\x00" * pad_len)
            out = self._chunk_cbc.update(bytes(self._chunk_buf))
            self._last_chunk_block = out[-16:]
            self._chunk_buf.clear()
        self._chunk_cbc.finalize()

        outer_out = self._outer_cbc.update(self._last_chunk_block)
        if outer_out:
            self._last_outer_block = outer_out[-16:]

        self._chunk_idx += 1
        self._chunk_limit = self._chunk_size_for(self._chunk_idx)
        self._chunk_consumed = 0
        self._chunk_cbc = self._new_chunk_cbc()
        self._last_chunk_block = self._nonce + self._nonce

    def process(self, chunk: bytes) -> bytes:
        plain = self._ctr.update(chunk)
        if not plain:
            return plain
        self._any_bytes = True

        pos = 0
        mv = memoryview(plain)
        total = len(plain)
        while pos < total:
            take = min(total - pos, self._chunk_limit - self._chunk_consumed)
            self._chunk_buf.extend(mv[pos : pos + take])
            self._chunk_consumed += take
            pos += take

            full_blocks = (len(self._chunk_buf) // 16) * 16
            if full_blocks:
                enc = self._chunk_cbc.update(bytes(self._chunk_buf[:full_blocks]))
                self._last_chunk_block = enc[-16:]
                del self._chunk_buf[:full_blocks]

            if self._chunk_consumed == self._chunk_limit:
                self._finish_current_chunk()

        return plain

    def finalize(self) -> None:
        self._ctr.finalize()
        if self._any_bytes and (self._chunk_consumed > 0 or self._chunk_buf):
            self._finish_current_chunk()
        self._outer_cbc.finalize()

        if self._any_bytes:
            m0, m1, m2, m3 = struct.unpack(">4I", self._last_outer_block)
            computed = struct.pack(">2I", m0 ^ m1, m2 ^ m3)
        else:
            computed = b"\x00" * 8

        if not hmac.compare_digest(computed, self._expected_mac):
            raise SecurityError("не совпала криптографическая подпись файла MEGA (CBC-MAC) — файл повреждён или подменён")


# --------------------------------------------------------------------------- #
# Провайдер MEGA
# --------------------------------------------------------------------------- #
class MegaProvider(Provider):
    title = "MEGA"
    hosts = ("mega.nz", "mega.co.nz")

    def resolve(self, url: str, session: requests.Session, *, allow_private: bool = False) -> Resolved:
        kind, root_id, key_str, sub_kind, sub_id = self._parse_url(url)
        allowed = None if allow_private else MEGA_ALLOWED_HOSTS

        if kind == "file":
            raw_key = _b64url_decode(key_str)
            aes_key, nonce, meta_mac = _split_file_key(raw_key)
            info = self._api_call(
                session, [{"a": "g", "g": 1, "ssl": 2, "p": root_id}],
                allow_private=allow_private, allowed_hosts=allowed,
            )
            attrs = _decrypt_attrs(info["at"], aes_key)
            name = attrs.get("n") or f"mega_{root_id}"
            size = int(info.get("s", 0))
            return Resolved(
                None,
                [
                    RemoteFile(
                        rel_path=name,
                        size=size,
                        get_url=lambda: self._fetch_file_url(
                            session, {"a": "g", "g": 1, "ssl": 2, "p": root_id}, None,
                            allow_private=allow_private, allowed_hosts=allowed,
                        ),
                        allow_resume=False,
                        allowed_hosts=allowed,
                        processor_factory=lambda: MegaStreamDecryptor(aes_key, nonce, meta_mac),
                    )
                ],
            )

        # Публичная папка MEGA
        folder_key = _b64url_decode(key_str)
        if len(folder_key) != 16:
            raise LinkError("ожидался 16-байтный ключ папки MEGA")

        tree_resp = self._api_call(
            session, [{"a": "f", "c": 1, "r": 1, "ca": 1}],
            folder_id=root_id, allow_private=allow_private, allowed_hosts=allowed,
        )
        raw_nodes = tree_resp.get("f") or []
        if not raw_nodes:
            raise LinkError("папка MEGA пуста или недоступна")

        nodes: dict[str, dict] = {}
        children: dict[str, list[str]] = {}
        root_handle: str | None = None

        for node in raw_nodes:
            h = node.get("h")
            if not h:
                continue
            nodes[h] = node
            parent = node.get("p")
            if parent:
                children.setdefault(parent, []).append(h)

        # Корневой узел — тот, чей родитель отсутствует среди nodes
        for h, node in nodes.items():
            if node.get("p") not in nodes:
                root_handle = h
                break

        if not root_handle:
            raise LinkError("не удалось определить корневую папку MEGA")

        if sub_kind == "file" and sub_id and sub_id in nodes:
            node = nodes[sub_id]
            name, aes_key, nonce, meta_mac = self._decrypt_file_node(node, folder_key)
            return Resolved(
                None,
                [
                    RemoteFile(
                        rel_path=name,
                        size=int(node.get("s", 0)),
                        get_url=lambda _h=sub_id: self._fetch_file_url(
                            session, {"a": "g", "g": 1, "ssl": 2, "n": _h}, root_id,
                            allow_private=allow_private, allowed_hosts=allowed,
                        ),
                        allow_resume=False,
                        allowed_hosts=allowed,
                        processor_factory=lambda _k=aes_key, _n=nonce, _m=meta_mac: MegaStreamDecryptor(_k, _n, _m),
                    )
                ],
            )

        start_handle = sub_id if (sub_kind == "folder" and sub_id and sub_id in nodes) else root_handle
        project_name = self._decrypt_folder_name(nodes[start_handle], folder_key) or f"MEGA_{root_id}"

        files: list[RemoteFile] = []
        visited = {start_handle}
        self._walk_nodes(
            start_handle, "", nodes, children, folder_key, root_id, session, files, visited, 0,
            allow_private=allow_private, allowed_hosts=allowed,
        )
        return Resolved(project_name, files)

    def _walk_nodes(
        self,
        handle: str,
        prefix: str,
        nodes: dict[str, dict],
        children: dict[str, list[str]],
        folder_key: bytes,
        root_id: str,
        session: requests.Session,
        out: list[RemoteFile],
        visited: set[str],
        depth: int,
        *,
        allow_private: bool,
        allowed_hosts: tuple[str, ...] | None,
    ) -> None:
        if depth > MAX_FOLDER_DEPTH:
            raise SecurityError(f"превышена максимальная глубина вложенности папок ({MAX_FOLDER_DEPTH})")

        for child_h in children.get(handle, []):
            node = nodes[child_h]
            ntype = node.get("t")
            if ntype == 1:  # папка
                if child_h in visited:
                    continue
                visited.add(child_h)
                sub_name = self._decrypt_folder_name(node, folder_key) or child_h
                self._walk_nodes(
                    child_h, f"{prefix}{sub_name}/", nodes, children, folder_key, root_id,
                    session, out, visited, depth + 1,
                    allow_private=allow_private, allowed_hosts=allowed_hosts,
                )
            elif ntype == 0:  # файл
                if len(out) >= MAX_FILES_PER_JOB:
                    raise SecurityError(f"превышен лимит файлов в одной ссылке ({MAX_FILES_PER_JOB})")
                name, aes_key, nonce, meta_mac = self._decrypt_file_node(node, folder_key)
                out.append(
                    RemoteFile(
                        rel_path=f"{prefix}{name}",
                        size=int(node.get("s", 0)),
                        get_url=lambda _h=child_h: self._fetch_file_url(
                            session, {"a": "g", "g": 1, "ssl": 2, "n": _h}, root_id,
                            allow_private=allow_private, allowed_hosts=allowed_hosts,
                        ),
                        allow_resume=False,
                        allowed_hosts=allowed_hosts,
                        processor_factory=lambda _k=aes_key, _n=nonce, _m=meta_mac: MegaStreamDecryptor(_k, _n, _m),
                    )
                )

    @staticmethod
    def _decrypt_node_key(node: dict, folder_key: bytes) -> bytes:
        k_field = node.get("k", "")
        enc_b64 = k_field.split(":", 1)[1] if ":" in k_field else k_field
        enc_bytes = _b64url_decode(enc_b64)
        return _aes_ecb_decrypt(enc_bytes, folder_key)

    def _decrypt_folder_name(self, node: dict, folder_key: bytes) -> str:
        node_key = self._decrypt_node_key(node, folder_key)
        aes_key = node_key[:16]
        attrs = _decrypt_attrs(node["a"], aes_key)
        return str(attrs.get("n") or "")

    def _decrypt_file_node(self, node: dict, folder_key: bytes) -> tuple[str, bytes, bytes, bytes]:
        raw_key = self._decrypt_node_key(node, folder_key)
        aes_key, nonce, meta_mac = _split_file_key(raw_key)
        attrs = _decrypt_attrs(node["a"], aes_key)
        name = str(attrs.get("n") or node.get("h") or "file")
        return name, aes_key, nonce, meta_mac

    @staticmethod
    def _parse_url(url: str) -> tuple[str, str, str, str | None, str | None]:
        parsed = urlparse(url)
        frag = parsed.fragment or ""

        # Старый формат: #!ID!KEY или #F!ID!KEY
        if frag.startswith("!") or frag.startswith("F!"):
            parts = frag.split("!")
            if frag.startswith("F!") and len(parts) >= 3:
                return "folder", parts[1], parts[2], None, None
            if frag.startswith("!") and len(parts) >= 3:
                return "file", parts[1], parts[2], None, None
            raise LinkError("неполная ссылка MEGA (отсутствует ключ расшифровки после #)")

        # Современный формат: /file/ID#KEY или /folder/ID#KEY[/folder/SUB_ID]
        m = _MODERN_RE.match(parsed.path)
        if not m:
            raise LinkError("непонятный формат ссылки MEGA")
        kind, root_id = m.group(1), m.group(2)
        sub_kind, sub_id = m.group(3), m.group(4)

        # Иногда /folder/SUB_ID или /file/SUB_ID стоит после #KEY
        if "/" in frag:
            key_part, tail = frag.split("/", 1)
            tm = _MODERN_RE.match("/" + tail)
            if tm:
                sub_kind, sub_id = tm.group(1), tm.group(2)
            key_str = key_part
        else:
            key_str = frag

        if not key_str:
            raise LinkError("в ссылке MEGA отсутствует ключ расшифровки (#key)")
        return kind, root_id, key_str, sub_kind, sub_id

    def _api_call(
        self,
        session: requests.Session,
        payload: list[dict],
        *,
        folder_id: str | None = None,
        allow_private: bool,
        allowed_hosts: tuple[str, ...] | None,
    ) -> dict:
        params: dict[str, str | int] = {"id": random.randint(100_000, 9_999_999)}
        if folder_id:
            params["n"] = folder_id
        try:
            resp = safe_request(
                session,
                "POST",
                API_URL,
                allow_private=allow_private,
                allowed_hosts=allowed_hosts,
                params=params,
                json=payload,
                timeout=HTTP_TIMEOUT,
                stream=True,
            )
            with resp:
                if not resp.ok:
                    raise LinkError(f"MEGA API вернул HTTP {resp.status_code}")
                raw = read_limited_bytes(resp)
        except (LinkError, SecurityError):
            raise
        except requests.RequestException as exc:
            raise LinkError("сервер MEGA не отвечает") from exc

        try:
            data = json.loads(raw.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            raise LinkError("MEGA вернула некорректный ответ") from None

        if isinstance(data, int):
            raise LinkError(_MEGA_ERRORS.get(data, f"ошибка MEGA ({data})"))
        if isinstance(data, list) and data:
            first = data[0]
            if isinstance(first, int):
                raise LinkError(_MEGA_ERRORS.get(first, f"ошибка MEGA ({first})"))
            if isinstance(first, dict):
                return first
        raise LinkError("пустой ответ от MEGA API")

    def _fetch_file_url(
        self,
        session: requests.Session,
        cmd: dict,
        folder_id: str | None,
        *,
        allow_private: bool,
        allowed_hosts: tuple[str, ...] | None,
    ) -> str:
        info = self._api_call(
            session, [cmd], folder_id=folder_id, allow_private=allow_private, allowed_hosts=allowed_hosts
        )
        dl_url = info.get("g")
        if not dl_url:
            raise LinkError("MEGA не выдала ссылку на скачивание (возможно, исчерпана квота)")
        validate_url(dl_url, allow_private=allow_private, allowed_hosts=allowed_hosts, require_https=not allow_private)
        return dl_url
