"""Protecao de credenciais: DPAPI no Windows e chave local autenticada fora dele.

Windows: DPAPI (escopo do usuario atual), prefixo ``dpapi:``.
Outros sistemas: chave mestra local (``secret.key`` na pasta de dados, permissao 0600)
com fluxo de chave derivado de SHA-256 e autenticacao HMAC-SHA256, prefixo ``lkey:v1:``.
Valores legados ``b64:`` continuam legiveis, mas protect() nunca mais os gera.

O modulo so importa ctypes/wintypes quando o DPAPI e realmente usado, para que
o restante funcione em Linux/macOS sem dependencias externas.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import os
import secrets
from pathlib import Path

_DPAPI_PREFIX = "dpapi:"
_FALLBACK_PREFIX = "b64:"
_LOCAL_PREFIX = "lkey:v1:"
_ENTROPY = b"antigravity-plugin-canalqb"
_LOCAL_NONCE_BYTES = 16
_LOCAL_TAG_BYTES = 32
_MASTER_KEY_BYTES = 32


class SecretProtectionError(OSError):
    """Falha ao proteger ou recuperar um segredo (chave ausente, adulterado, sem permissao)."""


_BLOB_CLS = None


def _blob_type():
    """Devolve a classe _DATA_BLOB criada sob demanda (so no Windows)."""
    global _BLOB_CLS
    if _BLOB_CLS is None:
        import ctypes
        import ctypes.wintypes as wt

        class _DATA_BLOB(ctypes.Structure):
            _fields_ = [("cbData", wt.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]

        _BLOB_CLS = _DATA_BLOB
    return _BLOB_CLS


class _BlobHolder:
    """Mantem o blob e o buffer vivos durante a chamada Win32."""

    def __init__(self, data: bytes):
        import ctypes

        self._buf = ctypes.create_string_buffer(data, len(data))
        self.blob = _blob_type()(len(data), ctypes.cast(self._buf, ctypes.POINTER(ctypes.c_char)))


def _make_blob(data: bytes):
    holder = _BlobHolder(data)
    return holder.blob, holder._buf


def _dpapi_available() -> bool:
    if os.name != "nt":
        return False
    try:
        import ctypes
        return hasattr(ctypes, "windll")
    except Exception:
        return False


def _master_key_path() -> Path:
    from . import paths

    return paths.data_dir() / "secret.key"


_KEY_CACHE: dict[str, bytes] = {}


def _load_master_key(create: bool = True) -> bytes:
    """Le a chave mestra local; cria atomicamente com permissao 0600 se ausente."""
    p = _master_key_path()
    cache_key = str(p)
    cached = _KEY_CACHE.get(cache_key)
    if cached and p.exists():
        return cached
    try:
        if p.exists():
            raw = p.read_bytes()
            if len(raw) >= _MASTER_KEY_BYTES:
                key = raw[:_MASTER_KEY_BYTES]
                _KEY_CACHE[cache_key] = key
                return key
    except OSError as exc:
        raise SecretProtectionError("nao foi possivel ler a chave local: %s" % exc) from exc
    if not create:
        raise SecretProtectionError("chave local ausente")
    key = secrets.token_bytes(_MASTER_KEY_BYTES)
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_name(p.name + ".tmp")
        fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        try:
            os.write(fd, key)
        finally:
            os.close(fd)
        try:
            os.chmod(tmp, 0o600)
        except OSError:
            pass
        os.replace(str(tmp), str(p))
    except OSError as exc:
        raise SecretProtectionError("nao foi possivel criar a chave local: %s" % exc) from exc
    _KEY_CACHE[cache_key] = key
    return key


def _keystream(key: bytes, nonce: bytes, length: int) -> bytes:
    out = bytearray()
    counter = 0
    while len(out) < length:
        block = hashlib.sha256(b"antigravity-plugin-canalqb/key" + key + nonce + counter.to_bytes(8, "big")).digest()
        out.extend(block)
        counter += 1
    return bytes(out[:length])


def _xor(data: bytes, stream: bytes) -> bytes:
    return bytes(a ^ b for a, b in zip(data, stream))


def _local_protect(text: str) -> str:
    key = _load_master_key(create=True)
    nonce = secrets.token_bytes(_LOCAL_NONCE_BYTES)
    plain = text.encode("utf-8")
    cipher = _xor(plain, _keystream(key, nonce, len(plain)))
    tag_key = hashlib.sha256(b"antigravity-plugin-canalqb/mac" + key).digest()
    tag = hmac.new(tag_key, nonce + cipher, hashlib.sha256).digest()
    return _LOCAL_PREFIX + base64.b64encode(nonce + cipher + tag).decode("ascii")


def _local_unprotect(value: str) -> str:
    try:
        raw = base64.b64decode(value[len(_LOCAL_PREFIX):], validate=True)
    except Exception as exc:
        raise SecretProtectionError("segredo local invalido") from exc
    if len(raw) < _LOCAL_NONCE_BYTES + _LOCAL_TAG_BYTES:
        raise SecretProtectionError("segredo local truncado")
    nonce = raw[:_LOCAL_NONCE_BYTES]
    tag = raw[-_LOCAL_TAG_BYTES:]
    cipher = raw[_LOCAL_NONCE_BYTES:-_LOCAL_TAG_BYTES]
    key = _load_master_key(create=False)
    tag_key = hashlib.sha256(b"antigravity-plugin-canalqb/mac" + key).digest()
    expected = hmac.new(tag_key, nonce + cipher, hashlib.sha256).digest()
    if not hmac.compare_digest(tag, expected):
        raise SecretProtectionError("segredo local adulterado ou chave diferente")
    return _xor(cipher, _keystream(key, nonce, len(cipher))).decode("utf-8")


def protect(text: str) -> str:
    """Criptografa um segredo (DPAPI no Windows; chave local autenticada fora dele)."""
    if not text:
        return ""
    if is_protected(text):
        return text
    if _dpapi_available():
        import ctypes

        blob_in, _keep = _make_blob(text.encode("utf-8"))
        blob_entropy, _keep2 = _make_blob(_ENTROPY)
        blob_out = _blob_type()()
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
    try:
        return _local_protect(text)
    except SecretProtectionError:
        raise
    except Exception as exc:
        raise SecretProtectionError("falha ao proteger segredo local: %s" % type(exc).__name__) from exc


def unprotect(value: str) -> str:
    """Descriptografa um segredo protegido por protect()."""
    if not value:
        return ""
    if value.startswith(_FALLBACK_PREFIX):
        return base64.b64decode(value[len(_FALLBACK_PREFIX):]).decode("utf-8")
    if value.startswith(_LOCAL_PREFIX):
        # Chave local tambem e legivel no Windows (ex.: banco copiado do Linux).
        return _local_unprotect(value)
    if not value.startswith(_DPAPI_PREFIX):
        # Valor legado em texto puro: devolve como esta (sera reprotegido ao salvar).
        return value
    if not _dpapi_available():
        raise OSError("DPAPI indisponivel neste sistema")
    import ctypes

    raw = base64.b64decode(value[len(_DPAPI_PREFIX):])
    blob_in, _keep = _make_blob(raw)
    blob_entropy, _keep2 = _make_blob(_ENTROPY)
    blob_out = _blob_type()()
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
    return bool(value) and (
        value.startswith(_DPAPI_PREFIX)
        or value.startswith(_FALLBACK_PREFIX)
        or value.startswith(_LOCAL_PREFIX)
    )
