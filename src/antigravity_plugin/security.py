"""Protecao de credenciais no Windows (DPAPI) e mascaramento de tokens."""
from __future__ import annotations

import base64
import ctypes
import ctypes.wintypes as wt
import os

_DPAPI_PREFIX = "dpapi:"
_FALLBACK_PREFIX = "b64:"
_ENTROPY = b"antigravity-plugin-canalqb"


class _DATA_BLOB(ctypes.Structure):
    _fields_ = [("cbData", wt.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]


def _make_blob(data: bytes):
    buf = ctypes.create_string_buffer(data, len(data))
    blob = _DATA_BLOB(len(data), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char)))
    return blob, buf


def _dpapi_available() -> bool:
    return os.name == "nt" and hasattr(ctypes, "windll")


def protect(text: str) -> str:
    """Criptografa um segredo com DPAPI (escopo do usuario atual)."""
    if not text:
        return ""
    if not _dpapi_available():
        return _FALLBACK_PREFIX + base64.b64encode(text.encode("utf-8")).decode("ascii")
    blob_in, _keep = _make_blob(text.encode("utf-8"))
    blob_entropy, _keep2 = _make_blob(_ENTROPY)
    blob_out = _DATA_BLOB()
    ok = ctypes.windll.crypt32.CryptProtectData(
        ctypes.byref(blob_in),
        "antigravity-plugin-canalqb",
        ctypes.byref(blob_entropy),
        None,
        None,
        0x1,
        ctypes.byref(blob_out),
    )
    if not ok:
        raise OSError("CryptProtectData falhou: %s" % ctypes.GetLastError())
    try:
        raw = ctypes.string_at(blob_out.pbData, blob_out.cbData)
    finally:
        ctypes.windll.kernel32.LocalFree(blob_out.pbData)
    return _DPAPI_PREFIX + base64.b64encode(raw).decode("ascii")


def unprotect(value: str) -> str:
    """Descriptografa um segredo protegido por protect()."""
    if not value:
        return ""
    if value.startswith(_FALLBACK_PREFIX):
        return base64.b64decode(value[len(_FALLBACK_PREFIX):]).decode("utf-8")
    if not value.startswith(_DPAPI_PREFIX):
        # Valor legado em texto puro: devolve como esta (sera reprotegido ao salvar).
        return value
    if not _dpapi_available():
        raise OSError("DPAPI indisponivel neste sistema")
    raw = base64.b64decode(value[len(_DPAPI_PREFIX):])
    blob_in, _keep = _make_blob(raw)
    blob_entropy, _keep2 = _make_blob(_ENTROPY)
    blob_out = _DATA_BLOB()
    ok = ctypes.windll.crypt32.CryptUnprotectData(
        ctypes.byref(blob_in),
        None,
        ctypes.byref(blob_entropy),
        None,
        None,
        0x1,
        ctypes.byref(blob_out),
    )
    if not ok:
        raise OSError("CryptUnprotectData falhou: %s" % ctypes.GetLastError())
    try:
        data = ctypes.string_at(blob_out.pbData, blob_out.cbData)
    finally:
        ctypes.windll.kernel32.LocalFree(blob_out.pbData)
    return data.decode("utf-8")


def mask_secret(value: str, last: int = 4) -> str:
    """Retorna mascara segura, ex.: ...A82F. Nunca devolve o token completo."""
    if not value:
        return ""
    limpo = value.strip()
    if len(limpo) <= last:
        return "*" * len(limpo)
    return "..." + limpo[-last:]


def is_protected(value: str) -> bool:
    return bool(value) and (value.startswith(_DPAPI_PREFIX) or value.startswith(_FALLBACK_PREFIX))
