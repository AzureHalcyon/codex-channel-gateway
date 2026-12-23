from __future__ import annotations

import json
import os
import re
import tempfile
import tomllib
from pathlib import Path
from urllib.parse import urlparse

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = PROJECT_ROOT / "data"
DEFAULT_CONFIG_PATH = DATA_DIR / "gateway.toml"
CODEX_HOME = Path(os.environ.get("CODEX_HOME", Path.home() / ".codex"))
CODEX_CONFIG_PATH = CODEX_HOME / "config.toml"
PROVIDER_ID = "localagg"

_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
# Unicode word characters are accepted so upstreams can expose localized model
# IDs such as "示例-国模auto-flash".  Keep punctuation limited to characters
# commonly found in model IDs; unsafe characters are sanitized by the panel's
# batch importer.
_ALIAS_RE = re.compile(r"^[\w.\-:/@+()\[\]#]{1,128}$", re.UNICODE)
_ENV_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_LEVEL_RE = re.compile(r"^[a-z][a-z0-9_-]{0,31}$")


class GatewayConfigError(ValueError):
    """Raised when gateway configuration is invalid or cannot be loaded."""


def get_env_var(name: str | None) -> str | None:
    """Read an environment variable without ever logging its value.

    Normally the gateway inherits the user's environment.  As a convenience
    when launched by a restricted parent process, fall back to the persisted
    Windows user/machine environment.
    """

    if not name:
        return None
    value = os.environ.get(name)
    if value:
        return value
    if os.name != "nt":
        return None
    try:
        import winreg

        for root, subkey in (
            (winreg.HKEY_CURRENT_USER, r"Environment"),
            (
                winreg.HKEY_LOCAL_MACHINE,
                r"SYSTEM\CurrentControlSet\Control\Session Manager\Environment",
            ),
        ):
            try:
                with winreg.OpenKey(root, subkey) as key:
                    raw, kind = winreg.QueryValueEx(key, name)
            except FileNotFoundError:
                continue
            if not isinstance(raw, str) or not raw:
                continue
            if kind == winreg.REG_EXPAND_SZ:
                raw = os.path.expandvars(raw)
            return raw or None
    except OSError:
        return None
    return None


def _string(value, field: str, *, required: bool = False, default: str = "") -> str:
    if value is None:
        value = default
    if not isinstance(value, str):
        raise GatewayConfigError(f"{field} 必须是字符串")
    value = value.strip()
    if required and not value:
        raise GatewayConfigError(f"{field} 不能为空")
    if any(ch in value for ch in ("\r", "\n", "\x00")):
        raise GatewayConfigError(f"{field} 不能包含换行或控制字符")
    return value


def _optional_positive_int(value, field: str, minimum: int = 1, maximum: int = 10_000_000):
    if value in (None, ""):
        return None
    if isinstance(value, bool):
        raise GatewayConfigError(f"{field} 必须是整数")
    try:
        number = int(value)
    except (TypeError, ValueError) as exc:
        raise GatewayConfigError(f"{field} 必须是整数") from exc
    if str(number) != str(value).strip() and not isinstance(value, int):
        raise GatewayConfigError(f"{field} 必须是整数")
    if not minimum <= number <= maximum:
        raise GatewayConfigError(f"{field} 必须在 {minimum}–{maximum} 之间")
    return number


def _validate_upstream(raw: dict, index: int) -> dict:
    if not isinstance(raw, dict):
        raise GatewayConfigError(f"第 {index + 1} 个渠道格式无效")
    prefix = f"channels[{index}]"
    upstream_id = _string(raw.get("id"), f"{prefix}.id", required=True)
    if not _ID_RE.fullmatch(upstream_id):
        raise GatewayConfigError(
            f"渠道 id“{upstream_id}”无效：只能使用字母、数字、点、下划线和连字符，且以字母或数字开头"
        )
    name = _string(raw.get("name"), f"{prefix}.name", default=upstream_id) or upstream_id
    base_url = _string(raw.get("base_url"), f"{prefix}.base_url", required=True).rstrip("/")
    parsed = urlparse(base_url)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise GatewayConfigError(f"渠道“{upstream_id}”的 base_url 必须是完整的 http(s) 地址")
    if parsed.username or parsed.password:
        raise GatewayConfigError("base_url 不能内嵌用户名或密码；密钥请单独填写")
    wire_api = _string(raw.get("wire_api"), f"{prefix}.wire_api", default="responses").lower()
    if wire_api != "responses":
        raise GatewayConfigError("当前网关只实现了 Responses 上游（wire_api = \"responses\"）")
    responses_path = _string(
        raw.get("responses_path"), f"{prefix}.responses_path", default="/responses"
    )
    if not responses_path.startswith("/") or "?" in responses_path or "#" in responses_path:
        raise GatewayConfigError("responses_path 必须是以 / 开头的路径，例如 /responses 或 /v1/responses")
    api_key_env = _string(raw.get("api_key_env"), f"{prefix}.api_key_env")
    if api_key_env and not _ENV_RE.fullmatch(api_key_env):
        raise GatewayConfigError(f"渠道“{upstream_id}”的环境变量名无效：{api_key_env}")
    connect_timeout = _optional_positive_int(
        raw.get("connect_timeout_seconds", 10), "connect_timeout_seconds", 1, 120
    )
    read_timeout = _optional_positive_int(
        raw.get("read_timeout_seconds", 900), "read_timeout_seconds", 10, 3600
    )
    return {
        "id": upstream_id,
        "name": name,
        "base_url": base_url,
        "api_key_env": api_key_env,
        "wire_api": wire_api,
        "responses_path": responses_path,
        "connect_timeout_seconds": connect_timeout or 10,
        "read_timeout_seconds": read_timeout or 900,
    }


def _validate_model(raw: dict, index: int, upstream_ids: set[str]) -> dict:
    if not isinstance(raw, dict):
        raise GatewayConfigError(f"第 {index + 1} 个模型格式无效")
    prefix = f"models[{index}]"
    alias = _string(raw.get("alias"), f"{prefix}.alias", required=True)
    if not _ALIAS_RE.fullmatch(alias):
        raise GatewayConfigError(
            f"模型别名“{alias}”无效：支持中文、字母、数字和 . - _ : / @ + ( ) [ ] #，最长 128 个字符"
        )
    upstream = _string(raw.get("upstream"), f"{prefix}.upstream", required=True)
    if upstream not in upstream_ids:
        raise GatewayConfigError(f"模型“{alias}”引用了不存在的渠道“{upstream}”")
    upstream_model = _string(raw.get("upstream_model"), f"{prefix}.upstream_model", required=True)
    if len(upstream_model) > 256:
        raise GatewayConfigError(f"模型“{alias}”的上游模型名过长")
    display_name = _string(raw.get("display_name"), f"{prefix}.display_name") or alias
    description = _string(raw.get("description"), f"{prefix}.description")
    if len(display_name) > 128 or len(description) > 500:
        raise GatewayConfigError(f"模型“{alias}”的名称或说明过长")
    context_window = _optional_positive_int(
        raw.get("context_window"), f"{prefix}.context_window", 1024, 10_000_000
    )
    max_context_window = _optional_positive_int(
        raw.get("max_context_window"), f"{prefix}.max_context_window", 1024, 10_000_000
    )
    if context_window and max_context_window and context_window > max_context_window:
        raise GatewayConfigError(f"模型“{alias}”的 context_window 不能大于 max_context_window")
    default_level = _string(
        raw.get("default_reasoning_level"), f"{prefix}.default_reasoning_level"
    ).lower()
    if default_level and not _LEVEL_RE.fullmatch(default_level):
        raise GatewayConfigError(f"模型“{alias}”的默认推理强度无效")
    levels_raw = raw.get("reasoning_levels")
    reasoning_levels = None
    if levels_raw not in (None, ""):
        if isinstance(levels_raw, str):
            levels_raw = [part.strip() for part in levels_raw.split(",") if part.strip()]
        if not isinstance(levels_raw, list):
            raise GatewayConfigError(f"模型“{alias}”的 reasoning_levels 必须是数组")
        reasoning_levels = []
        for level in levels_raw:
            if not isinstance(level, str) or not _LEVEL_RE.fullmatch(level.lower()):
                raise GatewayConfigError(f"模型“{alias}”包含无效的推理强度")
            if level.lower() not in reasoning_levels:
                reasoning_levels.append(level.lower())
        if not reasoning_levels:
            reasoning_levels = None
    result = {
        "alias": alias,
        "display_name": display_name,
        "upstream": upstream,
        "upstream_model": upstream_model,
        "description": description,
    }
    if context_window:
        result["context_window"] = context_window
    if max_context_window:
        result["max_context_window"] = max_context_window
    if default_level:
        result["default_reasoning_level"] = default_level
    if reasoning_levels:
        result["reasoning_levels"] = reasoning_levels
    modalities_raw = raw.get("input_modalities")
    if modalities_raw not in (None, ""):
        if not isinstance(modalities_raw, list):
            raise GatewayConfigError(f"模型“{alias}”的 input_modalities 必须是数组")
        modalities: list[str] = []
        for modality in modalities_raw:
            if not isinstance(modality, str) or modality.lower() not in {"text", "image", "audio"}:
                raise GatewayConfigError(f"模型“{alias}”包含不支持的输入类型：{modality}")
            value = modality.lower()
            if value not in modalities:
                modalities.append(value)
        if not modalities:
            raise GatewayConfigError(f"模型“{alias}”至少需要一种输入类型")
        result["input_modalities"] = modalities
    return result


def validate_config(raw: dict) -> dict:
    if not isinstance(raw, dict):
        raise GatewayConfigError("配置根节点必须是对象")
    gw = raw.get("gateway") or {}
    if not isinstance(gw, dict):
        raise GatewayConfigError("gateway 必须是对象")
    host = _string(gw.get("host"), "gateway.host", default="127.0.0.1") or "127.0.0.1"
    if host not in {"127.0.0.1", "localhost", "::1"}:
        raise GatewayConfigError("为保护本机密钥，gateway.host 只能监听回环地址（127.0.0.1 / localhost / ::1）")
    port = _optional_positive_int(gw.get("port", 8787), "gateway.port", 1, 65535) or 8787
    raw_upstreams = raw.get("upstreams") or []
    raw_models = raw.get("models") or []
    if not isinstance(raw_upstreams, list) or not isinstance(raw_models, list):
        raise GatewayConfigError("upstreams 和 models 必须是数组")
    upstreams = [_validate_upstream(item, i) for i, item in enumerate(raw_upstreams)]
    seen_upstreams: set[str] = set()
    for upstream in upstreams:
        if upstream["id"] in seen_upstreams:
            raise GatewayConfigError(f"渠道 id“{upstream['id']}”重复")
        seen_upstreams.add(upstream["id"])
    models = [_validate_model(item, i, seen_upstreams) for i, item in enumerate(raw_models)]
    seen_aliases: set[str] = set()
    for model in models:
        if model["alias"] in seen_aliases:
            raise GatewayConfigError(f"模型别名“{model['alias']}”重复")
        seen_aliases.add(model["alias"])
    return {
        "gateway": {"host": host, "port": port},
        "upstreams": upstreams,
        "models": models,
    }


def load_config(path: Path) -> dict:
    try:
        raw = tomllib.loads(path.read_text(encoding="utf-8-sig"))
    except FileNotFoundError as exc:
        raise GatewayConfigError(f"找不到配置文件：{path}") from exc
    except tomllib.TOMLDecodeError as exc:
        raise GatewayConfigError(f"gateway.toml 语法错误：{exc}") from exc
    return validate_config(raw)


def _toml_string(value: str) -> str:
    # JSON string escaping is valid TOML basic-string escaping for our values.
    return json.dumps(value, ensure_ascii=False)


def dump_config(cfg: dict) -> str:
    lines = [
        "# Codex Channel Gateway configuration",
        "# API keys are never stored here. Use the web panel (DPAPI encrypted)",
        "# or leave api_key_env pointing at an environment variable.",
        "",
        "[gateway]",
        f"host = {_toml_string(cfg['gateway']['host'])}",
        f"port = {cfg['gateway']['port']}",
    ]
    for upstream in cfg["upstreams"]:
        lines.extend(
            [
                "",
                "[[upstreams]]",
                f"id = {_toml_string(upstream['id'])}",
                f"name = {_toml_string(upstream['name'])}",
                f"base_url = {_toml_string(upstream['base_url'])}",
                f"api_key_env = {_toml_string(upstream.get('api_key_env', ''))}",
                f"wire_api = {_toml_string(upstream['wire_api'])}",
                f"responses_path = {_toml_string(upstream['responses_path'])}",
                f"connect_timeout_seconds = {upstream['connect_timeout_seconds']}",
                f"read_timeout_seconds = {upstream['read_timeout_seconds']}",
            ]
        )
    for model in cfg["models"]:
        lines.extend(
            [
                "",
                "[[models]]",
                f"alias = {_toml_string(model['alias'])}",
                f"display_name = {_toml_string(model['display_name'])}",
                f"upstream = {_toml_string(model['upstream'])}",
                f"upstream_model = {_toml_string(model['upstream_model'])}",
                f"description = {_toml_string(model.get('description', ''))}",
            ]
        )
        for field in (
            "context_window",
            "max_context_window",
            "default_reasoning_level",
        ):
            if model.get(field) is not None:
                value = model[field]
                rendered = str(value) if isinstance(value, int) else _toml_string(value)
                lines.append(f"{field} = {rendered}")
        if model.get("reasoning_levels"):
            rendered = ", ".join(_toml_string(v) for v in model["reasoning_levels"])
            lines.append(f"reasoning_levels = [{rendered}]")
        if model.get("input_modalities"):
            rendered = ", ".join(_toml_string(v) for v in model["input_modalities"])
            lines.append(f"input_modalities = [{rendered}]")
    return "\n".join(lines) + "\n"


def atomic_write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_name, path)
    finally:
        try:
            os.unlink(tmp_name)
        except FileNotFoundError:
            pass


def save_config(path: Path, cfg: dict) -> dict:
    normalized = validate_config(cfg)
    atomic_write_text(path, dump_config(normalized))
    return normalized


def _pretty_name(model_id: str) -> str:
    parts = re.split(r"[-_]", model_id)
    out = []
    for part in parts:
        if part.lower() in {"gpt", "api", "ai"}:
            out.append(part.upper())
        elif re.fullmatch(r"\d+(?:\.\d+)*", part):
            out.append(part)
        elif part:
            out.append(part[:1].upper() + part[1:])
    return " ".join(out) or model_id


def bootstrap_config(config_path: Path, codex_config_path: Path = CODEX_CONFIG_PATH) -> dict:
    """Create gateway config from the active Codex user config on first launch.

    This only reads the Codex config.  It never copies a literal credential
    into the gateway file.
    """

    if config_path.exists():
        return load_config(config_path)
    upstreams: list[dict] = []
    models: list[dict] = []
    try:
        source = tomllib.loads(codex_config_path.read_text(encoding="utf-8-sig"))
    except (FileNotFoundError, tomllib.TOMLDecodeError, OSError):
        source = {}
    provider_id = source.get("model_provider", "openai")
    provider = (source.get("model_providers") or {}).get(provider_id) or {}
    base_url = provider.get("base_url") if isinstance(provider, dict) else None
    model_id = source.get("model")
    if (
        isinstance(base_url, str)
        and base_url.startswith(("http://", "https://"))
        and isinstance(model_id, str)
        and model_id.strip()
    ):
        safe_id = re.sub(r"[^A-Za-z0-9._-]", "-", str(provider_id)).strip("-") or "upstream"
        env_key = provider.get("env_key", "") if isinstance(provider, dict) else ""
        upstreams.append(
            {
                "id": safe_id,
                "name": provider.get("name") or safe_id,
                "base_url": base_url,
                "api_key_env": env_key if isinstance(env_key, str) else "",
                "wire_api": "responses",
                "responses_path": "/responses",
                "connect_timeout_seconds": 10,
                "read_timeout_seconds": 900,
            }
        )
        model_entry = {
            "alias": model_id.strip(),
            "display_name": _pretty_name(model_id.strip()),
            "upstream": safe_id,
            "upstream_model": model_id.strip(),
            "description": f"Imported from the active Codex provider {provider_id}",
        }
        level = source.get("model_reasoning_effort")
        if isinstance(level, str) and _LEVEL_RE.fullmatch(level):
            model_entry["default_reasoning_level"] = level
        models.append(model_entry)
    cfg = validate_config(
        {"gateway": {"host": "127.0.0.1", "port": 8787}, "upstreams": upstreams, "models": models}
    )
    save_config(config_path, cfg)
    return cfg
