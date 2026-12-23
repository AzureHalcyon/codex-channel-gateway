from __future__ import annotations

import copy
import hmac
import json
import logging
import socket
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

import httpx

from . import __version__
from .config import GatewayConfigError, get_env_var
from .integration import IntegrationError
from .service import GatewayState

MAX_BODY = 64 * 1024 * 1024
STATIC_DIR = Path(__file__).resolve().parent / "static"


def _upstream_url(upstream: dict) -> str:
    base = upstream["base_url"].rstrip("/")
    if base.endswith("/responses"):
        return base
    return base + "/" + upstream.get("responses_path", "/responses").lstrip("/")


def _safe_upstream_headers(incoming, api_key: str | None) -> dict[str, str]:
    skip = {
        "host",
        "content-length",
        "transfer-encoding",
        "connection",
        "accept-encoding",
        "authorization",
        "cookie",
        "proxy-authorization",
        "upgrade",
        "te",
    }
    allowed_exact = {
        "content-type",
        "accept",
        "user-agent",
        "session_id",
        "conversation_id",
        "originator",
    }
    headers: dict[str, str] = {}
    for name, value in incoming.items():
        lower = name.lower()
        if lower in skip:
            continue
        if lower in allowed_exact or lower.startswith(("openai-", "x-")):
            headers[name] = value
    headers["Accept-Encoding"] = "identity"
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    return headers


def _rewrite_nonstream_model(data: bytes, alias: str) -> bytes:
    try:
        payload = json.loads(data.decode("utf-8"))
        if isinstance(payload, dict) and isinstance(payload.get("model"), str):
            payload["model"] = alias
            return json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    except (UnicodeDecodeError, json.JSONDecodeError):
        pass
    return data


def _rewrite_sse_line(line: str, alias: str) -> str:
    if not line.startswith("data:"):
        return line
    raw = line[5:].strip()
    if not raw or raw == "[DONE]":
        return line
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError:
        return line
    if not isinstance(payload, dict):
        return line
    changed = False
    if isinstance(payload.get("model"), str):
        payload["model"] = alias
        changed = True
    nested = payload.get("response")
    if isinstance(nested, dict) and isinstance(nested.get("model"), str):
        nested["model"] = alias
        changed = True
    if not changed:
        return line
    return "data: " + json.dumps(payload, ensure_ascii=False, separators=(",", ":"))


class GatewayHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True
    request_queue_size = 64

    def __init__(self, address, state: GatewayState):
        if ":" in address[0]:
            self.address_family = socket.AF_INET6
        self.state = state
        self.panel_html = (STATIC_DIR / "index.html").read_bytes()
        super().__init__(address, GatewayHandler)


class GatewayHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "CodexGateway/" + __version__
    sys_version = ""
    server: GatewayHTTPServer

    def log_message(self, format, *args):  # noqa: A002
        self.server.state.logger.debug("%s - %s", self.address_string(), format % args)

    # --------------------------------------------------------------- transport
    def _send_bytes(
        self,
        status: int,
        body: bytes,
        content_type: str,
        *,
        headers: dict[str, str] | None = None,
    ) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        for name, value in (headers or {}).items():
            self.send_header(name, value)
        self.end_headers()
        if self.command != "HEAD" and body:
            self.wfile.write(body)

    def _send_json(self, status: int, payload: dict, *, headers: dict[str, str] | None = None) -> None:
        body = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        self._send_bytes(status, body, "application/json; charset=utf-8", headers=headers)

    def _send_error_json(
        self,
        status: int,
        message: str,
        *,
        error_type: str = "invalid_request_error",
        code: str | None = None,
        param: str | None = None,
    ) -> None:
        error: dict = {"message": message, "type": error_type}
        if code:
            error["code"] = code
        if param:
            error["param"] = param
        self._send_json(status, {"error": error})

    def _bearer(self) -> str | None:
        value = self.headers.get("Authorization", "")
        if value[:7].lower() == "bearer ":
            return value[7:].strip() or None
        return None

    def _require_admin(self) -> bool:
        token = self._bearer()
        if token and hmac.compare_digest(token, self.server.state.admin_token):
            return True
        self._send_json(401, {"error": "unauthorized", "message": "需要管理令牌；请通过桌面启动脚本打开面板"})
        return False

    def _require_gateway(self) -> bool:
        token = self._bearer()
        state = self.server.state
        if token and (
            hmac.compare_digest(token, state.gateway_token)
            or hmac.compare_digest(token, state.admin_token)
        ):
            return True
        self._send_error_json(401, "Invalid local gateway token", code="invalid_api_key")
        return False

    def _read_body(self) -> bytes:
        transfer = (self.headers.get("Transfer-Encoding") or "").lower()
        if "chunked" in transfer:
            chunks: list[bytes] = []
            total = 0
            while True:
                line = self.rfile.readline(65536)
                if not line:
                    raise ValueError("不完整的 chunked 请求")
                size = int(line.split(b";", 1)[0].strip(), 16)
                if size == 0:
                    while self.rfile.readline(65536) not in (b"\r\n", b"\n", b""):
                        pass
                    break
                total += size
                if total > MAX_BODY:
                    raise OverflowError("请求体超过 64 MiB 限制")
                chunk = self.rfile.read(size)
                if len(chunk) != size:
                    raise ValueError("不完整的 chunked 请求")
                chunks.append(chunk)
                self.rfile.read(2)
            return b"".join(chunks)
        raw_length = self.headers.get("Content-Length")
        if raw_length is None:
            return b""
        try:
            length = int(raw_length)
        except ValueError as exc:
            raise ValueError("无效的 Content-Length") from exc
        if length < 0 or length > MAX_BODY:
            raise OverflowError("请求体超过 64 MiB 限制")
        data = self.rfile.read(length)
        if len(data) != length:
            raise ValueError("请求体不完整")
        return data

    def _read_json(self) -> dict:
        body = self._read_body()
        try:
            payload = json.loads(body.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise GatewayConfigError("请求体必须是合法的 UTF-8 JSON") from exc
        if not isinstance(payload, dict):
            raise GatewayConfigError("请求体必须是 JSON 对象")
        return payload

    # ------------------------------------------------------------------- routes
    def do_GET(self):  # noqa: N802
        path = urlsplit(self.path).path
        try:
            if path == "/healthz":
                state = self.server.state
                self._send_json(
                    200,
                    {
                        "status": "ok",
                        "service": "codex-gateway",
                        "version": __version__,
                        "instance_id": state.instance_id,
                    },
                )
                return
            if path in ("/", "/index.html"):
                self._send_bytes(
                    200,
                    self.server.panel_html,
                    "text/html; charset=utf-8",
                    headers={
                        "Content-Security-Policy": (
                            "default-src 'self'; style-src 'self' 'unsafe-inline'; "
                            "script-src 'self' 'unsafe-inline'; img-src 'self' data:; "
                            "connect-src 'self'; frame-ancestors 'none'; base-uri 'none'"
                        ),
                        "Referrer-Policy": "no-referrer",
                    },
                )
                return
            if path == "/favicon.ico":
                self._send_bytes(204, b"", "image/x-icon")
                return
            if path == "/api/state":
                if self._require_admin():
                    self._send_json(200, self.server.state.public_state())
                return
            if path in ("/v1/models", "/models"):
                if not self._require_gateway():
                    return
                with self.server.state.lock:
                    cfg = copy.deepcopy(self.server.state.cfg)
                now = int(time.time())
                data = [
                    {
                        "id": model["alias"],
                        "object": "model",
                        "created": now,
                        "owned_by": "localagg",
                        "display_name": model["display_name"],
                    }
                    for model in cfg["models"]
                ]
                self._send_json(200, {"object": "list", "data": data})
                return
            self._send_json(404, {"error": "not_found", "path": path})
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            self.close_connection = True
        except Exception as exc:  # pragma: no cover - defensive HTTP boundary
            self.server.state.logger.exception("GET %s failed", path)
            try:
                self._send_json(500, {"error": "internal_error", "message": str(exc)})
            except Exception:
                self.close_connection = True

    def do_POST(self):  # noqa: N802
        path = urlsplit(self.path).path
        try:
            if path in ("/v1/responses", "/responses"):
                self._handle_responses()
                return
            if path == "/api/config":
                if not self._require_admin():
                    return
                payload = self._read_json()
                state = self.server.state.update_from_panel(payload)
                self._send_json(200, state)
                return
            if path == "/api/selfcheck":
                if not self._require_admin():
                    return
                self.server.state.run_checks()
                self._send_json(200, self.server.state.public_state())
                return
            if path == "/api/apply-codex":
                if not self._require_admin():
                    return
                result = self.server.state.apply_to_codex()
                self._send_json(200, {"result": result, "state": self.server.state.public_state()})
                return
            if path == "/api/probe":
                if not self._require_admin():
                    return
                payload = self._read_json()
                self._send_json(200, self._probe(payload))
                return
            self._send_json(404, {"error": "not_found", "path": path})
        except (GatewayConfigError, IntegrationError, ValueError, OverflowError) as exc:
            self._send_json(400, {"error": "invalid_request", "message": str(exc)})
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            self.close_connection = True
        except Exception as exc:  # pragma: no cover - defensive HTTP boundary
            self.server.state.logger.exception("POST %s failed", path)
            try:
                self._send_json(500, {"error": "internal_error", "message": str(exc)})
            except Exception:
                self.close_connection = True

    def do_OPTIONS(self):  # noqa: N802
        self.send_response(204)
        self.send_header("Allow", "GET, POST, OPTIONS")
        self.send_header("Content-Length", "0")
        self.end_headers()

    # --------------------------------------------------------------- API probe
    def _probe(self, payload: dict) -> dict:
        state = self.server.state
        base_url = str(payload.get("base_url") or "").strip().rstrip("/")
        parsed = urlsplit(base_url)
        if parsed.scheme not in ("http", "https") or not parsed.netloc:
            raise GatewayConfigError("请先填写有效的 base_url")
        upstream_id = str(payload.get("id") or "").strip()
        api_key = payload.get("api_key")
        if isinstance(api_key, str):
            api_key = api_key.strip() or None
        else:
            api_key = None
        if not api_key and upstream_id:
            api_key = state.secrets.upstream_key(upstream_id)
        if not api_key:
            env_name = str(payload.get("api_key_env") or "").strip()
            api_key = get_env_var(env_name) if env_name else None
        if parsed.path.rstrip("/").endswith("/v1"):
            candidates = [base_url + "/models"]
        else:
            candidates = [base_url + "/v1/models", base_url + "/models"]
        headers = {"Accept": "application/json", "Accept-Encoding": "identity"}
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"
        last_error = "没有可尝试的地址"
        last_status: int | None = None
        with httpx.Client(timeout=httpx.Timeout(connect=6, read=10, write=10, pool=6), trust_env=False) as client:
            for url in candidates:
                try:
                    response = client.get(url, headers=headers)
                except httpx.HTTPError as exc:
                    last_error = f"{type(exc).__name__}: {exc}"[:300]
                    continue
                last_status = response.status_code
                if response.status_code != 200:
                    last_error = f"HTTP {response.status_code}"
                    if response.status_code == 404:
                        continue
                    break
                try:
                    data = response.json()
                    items = data.get("data", []) if isinstance(data, dict) else []
                    models = []
                    for item in items:
                        if isinstance(item, dict) and isinstance(item.get("id"), str):
                            models.append(item["id"])
                    return {"ok": True, "url": url, "models": models[:500], "count": len(models)}
                except Exception:
                    last_error = "返回内容不是有效的模型列表 JSON"
                    break
        return {"ok": False, "error": last_error, "status": last_status}

    # ------------------------------------------------------------- Responses API
    def _send_upstream_headers(
        self, response: httpx.Response, *, streaming: bool, content_length: int | None = None
    ) -> None:
        self.send_response(response.status_code)
        for name in ("content-type", "cache-control", "x-request-id", "openai-processing-ms", "openai-version"):
            value = response.headers.get(name)
            if value:
                self.send_header(name, value)
        if streaming:
            self.send_header("Connection", "close")
            self.close_connection = True
        elif content_length is not None:
            self.send_header("Content-Length", str(content_length))
        self.end_headers()

    def _handle_responses(self) -> None:
        state = self.server.state
        started = time.monotonic()
        if not self._require_gateway():
            return
        try:
            payload = self._read_json()
        except (GatewayConfigError, ValueError, OverflowError) as exc:
            self._send_error_json(400, str(exc))
            return
        alias = payload.get("model")
        if not isinstance(alias, str) or not alias:
            self._send_error_json(400, "请求缺少 model 字段", param="model", code="missing_model")
            return
        with state.lock:
            cfg = copy.deepcopy(state.cfg)
        model = next((item for item in cfg["models"] if item["alias"] == alias), None)
        if model is None:
            self._send_error_json(
                404,
                f"模型“{alias}”未在本地聚合网关中配置",
                code="model_not_found",
                param="model",
            )
            return
        upstream = next((item for item in cfg["upstreams"] if item["id"] == model["upstream"]), None)
        if upstream is None:
            self._send_error_json(500, "模型引用的上游不存在", error_type="server_error")
            return
        api_key = state.key_for(upstream)
        entry = state.begin_request(alias, upstream["id"])
        status = 500
        streaming_started = False
        error_label: str | None = None
        try:
            forwarded = dict(payload)
            forwarded["model"] = model["upstream_model"]
            body = json.dumps(forwarded, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
            headers = _safe_upstream_headers(self.headers, api_key)
            url = _upstream_url(upstream)
            timeout = httpx.Timeout(
                connect=float(upstream.get("connect_timeout_seconds", 10)),
                read=float(upstream.get("read_timeout_seconds", 900)),
                write=60.0,
                pool=10.0,
            )
            with httpx.Client(timeout=timeout, follow_redirects=False, trust_env=False) as client:
                with client.stream("POST", url, headers=headers, content=body) as response:
                    status = response.status_code
                    content_type = response.headers.get("content-type", "application/json")
                    is_stream = "text/event-stream" in content_type.lower()
                    if is_stream:
                        streaming_started = True
                        self._send_upstream_headers(response, streaming=True)
                        try:
                            for line in response.iter_lines():
                                rewritten = _rewrite_sse_line(line, alias)
                                self.wfile.write((rewritten + "\n").encode("utf-8"))
                                self.wfile.flush()
                        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                            error_label = "client_disconnected"
                        except httpx.HTTPError as exc:
                            error_label = f"stream_{type(exc).__name__}"
                        return
                    data = response.read()
                    if status < 400:
                        data = _rewrite_nonstream_model(data, alias)
                    self._send_upstream_headers(response, streaming=False, content_length=len(data))
                    if data:
                        self.wfile.write(data)
                    return
        except httpx.TimeoutException as exc:
            status = 504
            error_label = type(exc).__name__
            if not streaming_started:
                self._send_error_json(
                    504,
                    f"上游渠道“{upstream['name']}”响应超时",
                    error_type="server_error",
                    code="upstream_timeout",
                )
        except httpx.HTTPError as exc:
            status = 502
            error_label = type(exc).__name__
            if not streaming_started:
                self._send_error_json(
                    502,
                    f"无法连接上游渠道“{upstream['name']}”（{type(exc).__name__}）",
                    error_type="server_error",
                    code="upstream_unreachable",
                )
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            error_label = "client_disconnected"
        except Exception as exc:  # pragma: no cover - defensive boundary
            status = 500
            error_label = type(exc).__name__
            state.logger.exception("Responses proxy failed for %s", alias)
            if not streaming_started:
                try:
                    self._send_error_json(500, "网关处理请求时发生内部错误", error_type="server_error")
                except Exception:
                    pass
        finally:
            state.finish_request(
                entry,
                status=status,
                duration_ms=int((time.monotonic() - started) * 1000),
                stream=streaming_started,
                error=error_label,
            )
