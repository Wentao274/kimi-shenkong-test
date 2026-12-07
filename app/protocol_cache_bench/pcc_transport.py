"""Serial HTTP transport with connection reuse and a whole-request deadline.

The synchronous suite owns one Transport for a run. Its private event loop lets
asyncio cancel a slow read (including a stream which keeps trickling bytes)
without a watchdog thread racing with the next request. There are no retries.
"""
from __future__ import annotations

import asyncio
import time

import httpx


SAFE_RESPONSE_HEADERS = {
    "content-type", "content-length", "content-encoding", "date", "request-id",
    "x-request-id", "anthropic-request-id", "openai-request-id", "retry-after",
    "x-tokenwoo-request-id", "msh-usage-cache-write-tokens-5m", "msh-usage-cache-write-tokens-1h",
    "msh-usage-cache-read-tokens",
}
TEXT_MARKERS = (b'"text_delta"', b"response.output_text.delta")


class Transport:
    """One serial connection pool, explicitly closed by the run's context manager.

    ``http_transport`` is an optional HTTPX transport for offline tests. No
    credentials are stored here; headers are supplied for each request. The
    caller remains responsible for redacting request/response evidence.
    """

    def __init__(self, cfg, *, http_transport=None):
        self._cfg = {name: cfg.get(name, default) for name, default in
                     (("trust_env", False), ("verify_tls", True))}
        self._http_transport = http_transport
        self._loop = None
        self._client = None
        self._closed = False
        self._busy = False
        self.last_result = None

    def __enter__(self):
        self._open()
        return self

    def __exit__(self, exc_type, exc, tb):
        self.close()

    def _open(self):
        if self._closed:
            raise RuntimeError("Transport 已关闭")
        if self._loop is None:
            self._loop = asyncio.new_event_loop()
            try:
                self._client = httpx.AsyncClient(
                    timeout=None, follow_redirects=False,
                    trust_env=self._cfg["trust_env"], verify=self._cfg["verify_tls"],
                    limits=httpx.Limits(max_connections=1, max_keepalive_connections=1,
                                        keepalive_expiry=60),
                    transport=self._http_transport,
                )
            except BaseException:
                self._loop.close()
                self._loop = None
                raise

    def _run(self, coroutine):
        task = self._loop.create_task(coroutine)
        try:
            return self._loop.run_until_complete(task)
        except BaseException:
            # SIGINT interrupts run_until_complete, not necessarily its task.
            # Drain cancellation so the open response releases its connection.
            task.cancel()
            self._loop.run_until_complete(asyncio.gather(task, return_exceptions=True))
            raise

    def close(self):
        if self._closed:
            return
        self._closed = True
        if self._loop is None:
            return
        try:
            self._run(self._client.aclose())
            self._run(self._loop.shutdown_asyncgens())
        finally:
            self._loop.close()

    async def _receive(self, url, headers, payload, out, chunks, started, max_bytes):
        # Previous single-use clients never carried cookies into the next probe.
        # Keep that property while reusing only the underlying connections.
        self._client.cookies.clear()
        async with self._client.stream("POST", url, headers=headers, content=payload) as resp:
            out["http_status"] = resp.status_code
            out["response_headers"] = {
                k.lower(): v for k, v in resp.headers.items() if k.lower() in SAFE_RESPONSE_HEADERS
            }
            rh = out["response_headers"]
            out["request_id"] = (rh.get("x-request-id") or rh.get("request-id") or
                                 rh.get("x-tokenwoo-request-id") or rh.get("anthropic-request-id") or
                                 rh.get("openai-request-id") or "")
            tail = b""
            async for data in resp.aiter_raw():
                elapsed = (time.monotonic() - started) * 1000
                if out["ttfb_ms"] is None and data:
                    out["ttfb_ms"] = elapsed
                if out["ttft_ms"] is None:
                    probe = tail + data
                    if any(marker in probe for marker in TEXT_MARKERS):
                        out["ttft_ms"] = elapsed
                    tail = probe[-64:]
                space = max_bytes - len(chunks)
                chunks.extend(data[:space])
                if len(data) > space:
                    raise OverflowError("response size limit")

    async def _bounded_receive(self, *args, timeout_s):
        await asyncio.wait_for(self._receive(*args), timeout=timeout_s)

    def post(self, url, hdrs, payload, timeout_s, max_bytes):
        self._open()
        if self._busy:
            raise RuntimeError("Transport 只支持串行请求")
        if timeout_s <= 0 or max_bytes <= 0:
            raise ValueError("timeout_s 和 max_bytes 必须为正数")
        self._busy = True
        started = time.monotonic()
        out = {
            "http_status": None, "response_body": "", "response_headers": {},
            "request_id": "", "method": "POST", "sent": True,
            "response_body_truncated": False, "latency_ms": None,
            "ttfb_ms": None, "ttft_ms": None, "error": None, "error_kind": None,
        }
        self.last_result = out
        chunks = bytearray()
        send_headers = dict(hdrs)
        send_headers.setdefault("Accept-Encoding", "identity")
        try:
            self._run(self._bounded_receive(url, send_headers, payload, out, chunks, started,
                                           max_bytes, timeout_s=timeout_s))
        except (asyncio.TimeoutError, httpx.TimeoutException):
            out.update(error="请求超过总时限", error_kind="timeout")
        except OverflowError:
            out.update(response_body_truncated=True,
                       error="响应体超过 max_response_bytes 限制", error_kind="response_too_large")
        except KeyboardInterrupt:
            out.update(error="用户中断当前请求", error_kind="interrupted")
            raise
        except Exception as exc:
            name = type(exc).__name__
            if "CERTIFICATE_VERIFY_FAILED" in str(exc):
                out.update(error="HTTPS 证书校验失败", error_kind="tls")
            elif isinstance(exc, httpx.RemoteProtocolError) or name == "IncompleteRead":
                out.update(error=f"HTTP 响应体未完整接收（{name}）", error_kind="incomplete_response")
            else:
                out.update(error=f"网络请求失败（{name}: {str(exc)[:200]}）", error_kind="network")
        finally:
            raw = bytes(chunks)
            try:
                out["response_body"] = raw.decode("utf-8")
            except UnicodeDecodeError:
                out["response_body"] = raw.decode("utf-8", errors="replace")
                if out["error"] is None:
                    out.update(error="响应体不是有效 UTF-8 文本", error_kind="invalid_utf8")
            out["latency_ms"] = (time.monotonic() - started) * 1000
            out["error_body"] = (out["response_body"] if out["http_status"] is not None
                                 and out["http_status"] >= 400 else None)
            self._busy = False
        return out
