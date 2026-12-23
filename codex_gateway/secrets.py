from __future__ import annotations

import base64
import ctypes
import json
import os
import secrets as py_secrets
from ctypes import wintypes
from pathlib import Path

from .config import atomic_write_text


class SecretStoreError(RuntimeError):
    pass


class _DataBlob(ctypes.Structure):
    _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]


def _blob(data: bytes) -> tuple[_DataBlob, ctypes.Array]:
    buffer = ctypes.create_string_buffer(data, len(data))
    return _DataBlob(len(data), ctypes.cast(buffer, ctypes.POINTER(ctypes.c_char))), buffer


def _dpapi_protect(data: bytes) -> bytes:
    if os.name != "nt":
        raise SecretStoreError("当前平台没有 Windows DPAPI，无法保存面板密钥")
    crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    crypt32.CryptProtectData.argtypes = [
        ctypes.POINTER(_DataBlob),
        wintypes.LPCWSTR,
        ctypes.POINTER(_DataBlob),
        ctypes.c_void_p,
        ctypes.c_void_p,
        wintypes.DWORD,
        ctypes.POINTER(_DataBlob),
    ]
    crypt32.CryptProtectData.restype = wintypes.BOOL
    kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    kernel32.LocalFree.restype = ctypes.c_void_p

    source, _keep_source = _blob(data)
    entropy, _keep_entropy = _blob(b"codex-gateway-dpapi-v1")
    output = _DataBlob()
    ok = crypt32.CryptProtectData(
        ctypes.byref(source),
        "Codex Channel Gateway",
        ctypes.byref(entropy),
        None,
        None,
        0x01,  # CRYPTPROTECT_UI_FORBIDDEN
        ctypes.byref(output),
    )
    if not ok:
        raise SecretStoreError(f"DPAPI 加密失败（Windows 错误 {ctypes.get_last_error()}）")
    try:
        return ctypes.string_at(output.pbData, output.cbData)
    finally:
        kernel32.LocalFree(output.pbData)


def _dpapi_unprotect(data: bytes) -> bytes:
    if os.name != "nt":
        raise SecretStoreError("当前平台没有 Windows DPAPI，无法读取面板密钥")
    crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    crypt32.CryptUnprotectData.argtypes = [
        ctypes.POINTER(_DataBlob),
        ctypes.POINTER(wintypes.LPWSTR),
        ctypes.POINTER(_DataBlob),
        ctypes.c_void_p,
        ctypes.c_void_p,
        wintypes.DWORD,
        ctypes.POINTER(_DataBlob),
    ]
    crypt32.CryptUnprotectData.restype = wintypes.BOOL
    kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    kernel32.LocalFree.restype = ctypes.c_void_p

    source, _keep_source = _blob(data)
    entropy, _keep_entropy = _blob(b"codex-gateway-dpapi-v1")
    output = _DataBlob()
    ok = crypt32.CryptUnprotectData(
        ctypes.byref(source),
        None,
        ctypes.byref(entropy),
        None,
        None,
        0x01,
        ctypes.byref(output),
    )
    if not ok:
        raise SecretStoreError(f"DPAPI 解密失败（Windows 错误 {ctypes.get_last_error()}）")
    try:
        return ctypes.string_at(output.pbData, output.cbData)
    finally:
        kernel32.LocalFree(output.pbData)


class SecretStore:
    """Per-user DPAPI-encrypted key/value store.

    Values never leave the process except as an Authorization header sent to
    the upstream that owns them.  The web API only exposes presence/status.
    """

    def __init__(self, path: Path):
        self.path = path
        self._entries: dict[str, str] = {}
        self._load()

    def _load(self) -> None:
        if not self.path.exists():
            return
        try:
            payload = json.loads(self.path.read_text(encoding="utf-8"))
            raw_entries = payload.get("entries", {})
            if not isinstance(raw_entries, dict):
                raise ValueError("entries is not an object")
            decoded: dict[str, str] = {}
            for name, encoded in raw_entries.items():
                if not isinstance(name, str) or not isinstance(encoded, str):
                    raise ValueError("invalid entry")
                plain = _dpapi_unprotect(base64.b64decode(encoded.encode("ascii")))
                decoded[name] = plain.decode("utf-8")
            self._entries = decoded
        except Exception as exc:
            raise SecretStoreError(f"无法读取加密密钥库 {self.path}：{exc}") from exc

    def save(self) -> None:
        payload = {
            "version": 1,
            "protection": "windows-dpapi-current-user",
            "entries": {
                name: base64.b64encode(_dpapi_protect(value.encode("utf-8"))).decode("ascii")
                for name, value in sorted(self._entries.items())
            },
        }
        atomic_write_text(self.path, json.dumps(payload, ensure_ascii=False, indent=2) + "\n")

    def get(self, name: str) -> str | None:
        return self._entries.get(name)

    def has(self, name: str) -> bool:
        return name in self._entries

    def set(self, name: str, value: str) -> None:
        if not isinstance(value, str) or not value:
            raise ValueError("secret value must be a non-empty string")
        self._entries[name] = value

    def delete(self, name: str) -> bool:
        return self._entries.pop(name, None) is not None

    def ensure_token(self, name: str) -> str:
        current = self.get(name)
        if current:
            return current
        value = py_secrets.token_urlsafe(36)
        self.set(name, value)
        self.save()
        return value

    def upstream_key(self, upstream_id: str) -> str | None:
        return self.get(f"upstream:{upstream_id}")

    def set_upstream_key(self, upstream_id: str, value: str) -> None:
        self.set(f"upstream:{upstream_id}", value)

    def delete_upstream_key(self, upstream_id: str) -> bool:
        return self.delete(f"upstream:{upstream_id}")
