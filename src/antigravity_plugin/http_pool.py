"""Pool leve e limitado de conexoes HTTP/HTTPS com Keep-Alive, TCP_NODELAY e SSLContext em cache.

Projetado para reduzir latencia (sem refazer handshake TCP/TLS nem recarregar CA do Windows a cada
chamada) mantendo o consumo de memoria estritamente limitado.
"""
from __future__ import annotations

import http.client
import socket
import ssl
import threading
import time
import urllib.parse
from typing import Any

MAX_HOSTS = 8
MAX_CONNS_PER_HOST = 2
IDLE_TTL_SECONDS = 45.0

_SSL_LOCK = threading.Lock()
_CACHED_SSL: ssl.SSLContext | None = None


def get_ssl_context() -> ssl.SSLContext:
    """Reutiliza um unico SSLContext (evita recarregar o repositorio de CAs do Windows por chamada)."""
    global _CACHED_SSL
    ctx = _CACHED_SSL
    if ctx is None:
        with _SSL_LOCK:
            if _CACHED_SSL is None:
                _CACHED_SSL = ssl.create_default_context()
            ctx = _CACHED_SSL
    return ctx


class _FastHTTPConnection(http.client.HTTPConnection):
    def connect(self) -> None:
        super().connect()
        if self.sock is not None:
            try:
                self.sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            except OSError:
                pass


class _FastHTTPSConnection(http.client.HTTPSConnection):
    def connect(self) -> None:
        super().connect()
        if self.sock is not None:
            try:
                self.sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            except OSError:
                pass


class BoundedConnectionPool:
    """Pool thread-safe com limite rigido de hosts, conexoes ociosas e TTL."""

    def __init__(
        self,
        max_hosts: int = MAX_HOSTS,
        max_per_host: int = MAX_CONNS_PER_HOST,
        idle_ttl: float = IDLE_TTL_SECONDS,
    ) -> None:
        self.max_hosts = max(1, int(max_hosts))
        self.max_per_host = max(1, int(max_per_host))
        self.idle_ttl = max(1.0, float(idle_ttl))
        self._lock = threading.Lock()
        # key: (scheme, host, port) -> list[(conn, last_used_monotonic)]
        self._pool: dict[tuple[str, str, int], list[tuple[http.client.HTTPConnection, float]]] = {}

    @staticmethod
    def _close_quiet(conn: http.client.HTTPConnection) -> None:
        try:
            conn.close()
        except Exception:
            pass

    def _evict_expired_locked(self, now: float) -> None:
        dead_keys = []
        for key, bucket in self._pool.items():
            alive = []
            for conn, ts in bucket:
                if (now - ts) <= self.idle_ttl and conn.sock is not None:
                    alive.append((conn, ts))
                else:
                    self._close_quiet(conn)
            if alive:
                self._pool[key] = alive
            else:
                dead_keys.append(key)
        for k in dead_keys:
            self._pool.pop(k, None)

    def acquire(self, scheme: str, host: str, port: int, timeout: float) -> tuple[http.client.HTTPConnection, bool]:
        """Obtem conexao ociosa (reused=True) ou cria nova (reused=False)."""
        key = (scheme, host, port)
        now = time.monotonic()
        with self._lock:
            self._evict_expired_locked(now)
            bucket = self._pool.get(key)
            if bucket:
                conn, _ts = bucket.pop()
                if not bucket:
                    self._pool.pop(key, None)
                conn.timeout = timeout
                if conn.sock is not None:
                    try:
                        conn.sock.settimeout(timeout)
                    except OSError:
                        pass
                return conn, True
        if scheme == "https":
            conn = _FastHTTPSConnection(host, port, timeout=timeout, context=get_ssl_context())
        else:
            conn = _FastHTTPConnection(host, port, timeout=timeout)
        return conn, False

    def release(self, scheme: str, host: str, port: int, conn: http.client.HTTPConnection, reusable: bool) -> None:
        """Devolve conexao ao pool respeitando limites de memoria, ou fecha se nao reutilizavel."""
        if not reusable or conn.sock is None:
            self._close_quiet(conn)
            return
        key = (scheme, host, port)
        now = time.monotonic()
        with self._lock:
            self._evict_expired_locked(now)
            bucket = self._pool.get(key)
            if bucket is None:
                if len(self._pool) >= self.max_hosts:
                    # Remove o host menos recentemente usado para manter memoria limitada
                    oldest_key = min(
                        self._pool.keys(),
                        key=lambda k: max(ts for _, ts in self._pool[k]),
                    )
                    for old_conn, _ in self._pool.pop(oldest_key, []):
                        self._close_quiet(old_conn)
                bucket = []
                self._pool[key] = bucket
            if len(bucket) >= self.max_per_host:
                self._close_quiet(conn)
                return
            bucket.append((conn, now))

    def clear(self) -> None:
        with self._lock:
            for bucket in self._pool.values():
                for conn, _ in bucket:
                    self._close_quiet(conn)
            self._pool.clear()

    def stats(self) -> dict[str, int]:
        with self._lock:
            self._evict_expired_locked(time.monotonic())
            return {
                "hosts": len(self._pool),
                "idle_connections": sum(len(b) for b in self._pool.values()),
            }


POOL = BoundedConnectionPool()


class PooledStreamResponse:
    """Wrapper leve para streaming imediato (read1) que devolve a conexao ao pool ao fechar."""

    def __init__(
        self,
        pool: BoundedConnectionPool,
        scheme: str,
        host: str,
        port: int,
        conn: http.client.HTTPConnection,
        resp: http.client.HTTPResponse,
    ) -> None:
        self._pool = pool
        self._scheme = scheme
        self._host = host
        self._port = port
        self._conn = conn
        self._resp = resp
        self._closed = False
        self.status = int(resp.status)
        self.headers = resp.headers

    def read1(self, n: int = 8192) -> bytes:
        """Le imediatamente os bytes disponiveis sem aguardar encher o buffer (ideal para SSE)."""
        if self._closed:
            return b""
        # Em respostas chunked, ler via read1 do HTTPResponse entrega cada chunk assim que chega.
        if hasattr(self._resp, "read1"):
            return self._resp.read1(n)
        return self._resp.read(n)

    def read(self, n: int | None = None) -> bytes:
        if self._closed:
            return b""
        if n is None:
            return self._resp.read()
        return self._resp.read(n)

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        reusable = False
        try:
            conn_hdr = (self._resp.getheader("Connection") or "").lower()
            reusable = (not self._resp.will_close) and ("close" not in conn_hdr) and self._resp.isclosed()
        except Exception:
            reusable = False
        try:
            self._resp.close()
        except Exception:
            pass
        self._pool.release(self._scheme, self._host, self._port, self._conn, reusable)


def open_pooled_request(
    method: str,
    url: str,
    headers: dict[str, str] | None = None,
    body: bytes | None = None,
    timeout: float = 60.0,
    pool: BoundedConnectionPool = POOL,
    max_redirects: int = 3,
) -> PooledStreamResponse:
    """Executa requisicao usando conexao Keep-Alive com retry automatico se o socket ocioso expirou."""
    cur_method = method.upper()
    cur_url = url
    cur_body = body
    req_headers: dict[str, str] = dict(headers) if headers else {}
    if not any(k.lower() == "connection" for k in req_headers):
        req_headers["Connection"] = "keep-alive"

    for _hop in range(max_redirects + 1):
        parsed = urllib.parse.urlsplit(cur_url)
        scheme = (parsed.scheme or "https").lower()
        if scheme not in ("http", "https"):
            raise ValueError("Esquema de URL nao suportado: %s" % scheme)
        host = parsed.hostname or ""
        if not host:
            raise ValueError("URL sem host: %s" % cur_url)
        port = parsed.port or (443 if scheme == "https" else 80)
        path = parsed.path or "/"
        if parsed.query:
            path = "%s?%s" % (path, parsed.query)

        resp_obj: PooledStreamResponse | None = None
        last_exc: Exception | None = None
        for attempt in range(2):
            conn, reused = pool.acquire(scheme, host, port, timeout)
            try:
                conn.request(cur_method, path, body=cur_body, headers=req_headers)
                resp = conn.getresponse()
                resp_obj = PooledStreamResponse(pool, scheme, host, port, conn, resp)
                break
            except (http.client.RemoteDisconnected, http.client.BadStatusLine, ConnectionResetError, BrokenPipeError) as exc:
                pool.release(scheme, host, port, conn, reusable=False)
                last_exc = exc
                if reused and attempt == 0:
                    continue
                raise
            except Exception:
                pool.release(scheme, host, port, conn, reusable=False)
                raise
        if resp_obj is None:
            assert last_exc is not None
            raise last_exc

        loc = resp_obj.headers.get("Location") if resp_obj.status in (301, 302, 303, 307, 308) else None
        if loc and _hop < max_redirects:
            try:
                resp_obj.read()
            finally:
                resp_obj.close()
            cur_url = urllib.parse.urljoin(cur_url, loc)
            if resp_obj.status in (301, 302, 303) and cur_method != "HEAD":
                cur_method = "GET"
                cur_body = None
            continue
        return resp_obj
    raise ConnectionError("Muitos redirecionamentos em %s" % url)
