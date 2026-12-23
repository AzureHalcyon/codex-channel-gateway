from __future__ import annotations

import copy
import json
import logging
import threading
import time
import uuid
from collections import deque
from pathlib import Path

from . import __version__
from .catalog import build_catalog, describe_models, load_bundled_catalog, write_catalog
from .config import (
    CODEX_CONFIG_PATH,
    GatewayConfigError,
    bootstrap_config,
    get_env_var,
    save_config,
    validate_config,
)
from .integration import (
    IntegrationError,
    apply_codex_config,
    gateway_api_base,
    integration_status,
    set_user_env,
)
from .secrets import SecretStore


class GatewayState:
    def __init__(
        self,
        config_path: Path,
        *,
        codex_config_path: Path | None = None,
        logger: logging.Logger | None = None,
    ):
        self.config_path = Path(config_path)
        self.data_dir = self.config_path.parent
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.bundled_path = self.data_dir / "bundled-models.json"
        self.catalog_path = self.data_dir / "models.generated.json"
        self.secret_path = self.data_dir / "secrets.json"
        self.codex_path = Path(codex_config_path) if codex_config_path else CODEX_CONFIG_PATH
        self.logger = logger or logging.getLogger("codex_gateway")
        self.lock = threading.RLock()
        self.cfg = bootstrap_config(self.config_path, self.codex_path)
        self.bundled = load_bundled_catalog(self.bundled_path)
        self.secrets = SecretStore(self.secret_path)
        self.gateway_token = self.secrets.ensure_token("gateway_token")
        self.admin_token = self.secrets.ensure_token("admin_token")
        write_catalog(self.cfg, self.bundled_path, self.catalog_path)
        self.started_at = time.time()
        self.instance_id = uuid.uuid4().hex
        self.requests_total = 0
        self.errors_total = 0
        self.active_requests = 0
        self.logs: deque[dict] = deque(maxlen=200)
        self.checks: list[dict] = []
        self.last_integration_result: dict | None = None
        self.run_checks()

    # ------------------------------------------------------------------ config
    def _key_info(self, upstream: dict) -> tuple[str | None, str]:
        stored = self.secrets.upstream_key(upstream["id"])
        if stored:
            return stored, "stored"
        from_env = get_env_var(upstream.get("api_key_env"))
        if from_env:
            return from_env, "env"
        return None, "missing"

    def key_for(self, upstream: dict) -> str | None:
        key, _source = self._key_info(upstream)
        return key

    def run_checks(self) -> list[dict]:
        checks: list[dict] = []
        cfg = self.cfg
        upstreams = cfg.get("upstreams", [])
        models = cfg.get("models", [])
        checks.append(
            {
                "id": "config",
                "label": "配置文件",
                "status": "ok",
                "detail": f"语法有效 · {len(upstreams)} 个渠道 · {len(models)} 个模型",
            }
        )
        if not upstreams:
            checks.append(
                {
                    "id": "channels",
                    "label": "上游渠道",
                    "status": "warn",
                    "detail": "还没有渠道；请点击“添加渠道”",
                }
            )
        else:
            checks.append(
                {
                    "id": "channels",
                    "label": "上游渠道",
                    "status": "ok",
                    "detail": "、".join(item["id"] for item in upstreams),
                }
            )
        if not models:
            checks.append(
                {
                    "id": "models",
                    "label": "模型目录",
                    "status": "warn",
                    "detail": "还没有模型；添加渠道后请添加模型映射",
                }
            )
        else:
            checks.append(
                {
                    "id": "models",
                    "label": "模型目录",
                    "status": "ok",
                    "detail": f"{len(models)} 个模型可用于 App 选择器",
                }
            )
        missing_keys = []
        for upstream in upstreams:
            _key, source = self._key_info(upstream)
            if source == "missing":
                missing_keys.append(upstream["id"])
        if missing_keys:
            checks.append(
                {
                    "id": "keys",
                    "label": "上游凭据",
                    "status": "warn",
                    "detail": "未找到密钥：" + "、".join(missing_keys) + "（可无认证访问本地服务）",
                }
            )
        elif upstreams:
            checks.append(
                {
                    "id": "keys",
                    "label": "上游凭据",
                    "status": "ok",
                    "detail": "所有渠道均已配置密钥或环境变量",
                }
            )
        try:
            payload = json.loads(self.catalog_path.read_text(encoding="utf-8"))
            count = len(payload.get("models", []))
            if count != len(models):
                raise ValueError(f"目录条目数 {count} 与配置 {len(models)} 不一致")
            checks.append(
                {
                    "id": "catalog",
                    "label": "模型目录文件",
                    "status": "ok",
                    "detail": str(self.catalog_path),
                }
            )
        except Exception as exc:
            checks.append(
                {
                    "id": "catalog",
                    "label": "模型目录文件",
                    "status": "fail",
                    "detail": str(exc),
                }
            )
        checks.append(
            {
                "id": "tokens",
                "label": "本地认证",
                "status": "ok" if self.gateway_token and self.admin_token else "fail",
                "detail": "网关令牌与管理令牌均已生成（DPAPI 加密保存）",
            }
        )
        status = integration_status(cfg, self.codex_path, self.catalog_path)
        checks.append(
            {
                "id": "integration",
                "label": "ChatGPT 接入",
                "status": "ok" if status["applied"] else "info",
                "detail": status["message"],
            }
        )
        self.checks = checks
        return checks

    def public_state(self) -> dict:
        with self.lock:
            cfg = copy.deepcopy(self.cfg)
            upstreams = []
            for upstream in cfg["upstreams"]:
                item = dict(upstream)
                key, source = self._key_info(upstream)
                item["has_stored_key"] = self.secrets.has(f"upstream:{upstream['id']}")
                item["env_key_present"] = bool(get_env_var(upstream.get("api_key_env")))
                item["key_source"] = source
                item["has_key"] = key is not None
                item["model_count"] = sum(
                    1 for model in cfg["models"] if model["upstream"] == upstream["id"]
                )
                upstreams.append(item)
            logs = list(self.logs)[::-1]
            metadata = describe_models(cfg, self.bundled)
            models_public = []
            for model in cfg["models"]:
                item = dict(model)
                item.update(metadata.get(model["alias"], {}))
                models_public.append(item)
            return {
                "version": __version__,
                "instance_id": self.instance_id,
                "config": {
                    "gateway": cfg["gateway"],
                    "endpoint": gateway_api_base(cfg),
                    "upstreams": upstreams,
                    "models": models_public,
                    "catalog_path": str(self.catalog_path.resolve()),
                    "config_path": str(self.config_path.resolve()),
                },
                "catalog_templates": [
                    {
                        "slug": entry.get("slug"),
                        "display_name": entry.get("display_name"),
                        "default_reasoning_level": entry.get("default_reasoning_level"),
                        "supported_reasoning_levels": copy.deepcopy(
                            entry.get("supported_reasoning_levels") or []
                        ),
                        "input_modalities": list(entry.get("input_modalities") or []),
                        "context_window": entry.get("context_window"),
                        "max_context_window": entry.get("max_context_window"),
                    }
                    for entry in self.bundled
                ],
                "checks": copy.deepcopy(self.checks),
                "integration": integration_status(cfg, self.codex_path, self.catalog_path),
                "runtime": {
                    "started_at": self.started_at,
                    "uptime_seconds": int(time.time() - self.started_at),
                    "requests_total": self.requests_total,
                    "errors_total": self.errors_total,
                    "active_requests": self.active_requests,
                    "logs": logs,
                },
                "last_integration_result": copy.deepcopy(self.last_integration_result),
            }

    def update_from_panel(self, payload: dict) -> dict:
        if not isinstance(payload, dict):
            raise GatewayConfigError("请求体必须是 JSON 对象")
        with self.lock:
            old_cfg = self.cfg
            raw = {
                "gateway": old_cfg["gateway"],
                "upstreams": payload.get("upstreams", []),
                "models": payload.get("models", []),
            }
            new_cfg = validate_config(raw)
            # Validate/build the catalog before touching any live files.
            build_catalog(new_cfg, self.bundled)
            incoming_secrets: dict[str, dict] = {}
            for item in raw["upstreams"]:
                if not isinstance(item, dict):
                    continue
                upstream_id = str(item.get("id", "")).strip()
                api_key = item.get("api_key")
                clear = bool(item.get("clear_stored_key"))
                if api_key is not None:
                    if not isinstance(api_key, str):
                        raise GatewayConfigError("API Key 必须是字符串")
                    api_key = api_key.strip()
                    if any(ch in api_key for ch in ("\r", "\n", "\x00")):
                        raise GatewayConfigError("API Key 不能包含换行或控制字符")
                    if len(api_key) > 8192:
                        raise GatewayConfigError("API Key 过长")
                incoming_secrets[upstream_id] = {"api_key": api_key or None, "clear": clear}
            save_config(self.config_path, new_cfg)
            write_catalog(new_cfg, self.bundled_path, self.catalog_path)
            old_ids = {u["id"] for u in old_cfg["upstreams"]}
            new_ids = {u["id"] for u in new_cfg["upstreams"]}
            changed = False
            for removed in old_ids - new_ids:
                changed = self.secrets.delete_upstream_key(removed) or changed
            for upstream_id, action in incoming_secrets.items():
                if action["clear"]:
                    changed = self.secrets.delete_upstream_key(upstream_id) or changed
                elif action["api_key"]:
                    self.secrets.set_upstream_key(upstream_id, action["api_key"])
                    changed = True
            if changed:
                self.secrets.save()
            self.cfg = new_cfg
            self.run_checks()
            self.logger.info(
                "配置已更新：%d 个渠道，%d 个模型", len(new_cfg["upstreams"]), len(new_cfg["models"])
            )
            return self.public_state()

    def apply_to_codex(self) -> dict:
        with self.lock:
            result = apply_codex_config(
                self.cfg,
                self.codex_path,
                self.catalog_path,
                self.gateway_token,
                env_writer=set_user_env,
            )
            self.last_integration_result = result
            self.run_checks()
            return result

    # --------------------------------------------------------------- telemetry
    def begin_request(self, alias: str, upstream_id: str) -> dict:
        with self.lock:
            self.requests_total += 1
            self.active_requests += 1
            return {
                "time": time.time(),
                "model": alias,
                "upstream": upstream_id,
                "status": None,
                "duration_ms": None,
                "stream": False,
            }

    def finish_request(self, entry: dict, *, status: int, duration_ms: int, stream: bool, error: str | None = None) -> None:
        with self.lock:
            self.active_requests = max(0, self.active_requests - 1)
            entry.update(
                {
                    "status": status,
                    "duration_ms": duration_ms,
                    "stream": stream,
                    "error": error,
                }
            )
            self.logs.append(entry)
            if status >= 400 or error:
                self.errors_total += 1
            suffix = f" · {error}" if error else ""
            self.logger.info(
                "%s → %s · HTTP %s · %d ms%s",
                entry["model"],
                entry["upstream"],
                status,
                duration_ms,
                suffix,
            )


__all__ = [
    "GatewayState",
    "GatewayConfigError",
    "IntegrationError",
]
