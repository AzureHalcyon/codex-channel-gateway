from __future__ import annotations

import copy
import json
from pathlib import Path

from .config import atomic_write_text
from .profiles import apply_standard_profile


class CatalogError(ValueError):
    pass


def load_bundled_catalog(path: Path) -> list[dict]:
    try:
        payload = json.loads(path.read_text(encoding="utf-8-sig"))
    except FileNotFoundError as exc:
        raise CatalogError(
            f"找不到本地模型目录模板：{path}。"
            "请先在项目目录运行 python scripts/export_bundled_catalog.py，"
            "从已安装并启动过的 Codex 导出本机模板。"
        ) from exc
    except (OSError, json.JSONDecodeError) as exc:
        raise CatalogError(f"无法读取模型目录模板：{exc}") from exc
    models = payload.get("models") if isinstance(payload, dict) else None
    if not isinstance(models, list) or not models:
        raise CatalogError("模型目录模板不包含 models 数组")
    return [item for item in models if isinstance(item, dict) and item.get("slug")]


def _catalog_base(
    model: dict, by_slug: dict[str, dict], fallback: dict
) -> tuple[dict, str | None]:
    """Use an installed Codex template or the conservative generic profile."""

    bundled_entry = by_slug.get(model["upstream_model"])
    if bundled_entry is not None:
        return copy.deepcopy(bundled_entry), None
    profile, entry = apply_standard_profile(fallback)
    return entry, profile


def build_catalog(cfg: dict, bundled: list[dict]) -> dict:
    by_slug = {entry["slug"]: entry for entry in bundled}
    fallback = bundled[0]
    generated: list[dict] = []
    for index, model in enumerate(cfg.get("models", [])):
        entry, _profile = _catalog_base(model, by_slug, fallback)
        entry["slug"] = model["alias"]
        entry["display_name"] = model.get("display_name") or model["alias"]
        entry["description"] = model.get("description") or (
            f"{entry['display_name']} · routed by Codex Channel Gateway"
        )
        entry["priority"] = index + 1
        entry["visibility"] = "list"
        entry["supported_in_api"] = True
        if model.get("context_window"):
            entry["context_window"] = int(model["context_window"])
        if model.get("max_context_window"):
            entry["max_context_window"] = int(model["max_context_window"])
        if model.get("input_modalities"):
            entry["input_modalities"] = list(model["input_modalities"])
            if "image" not in entry["input_modalities"]:
                entry["supports_image_detail_original"] = False
                if entry.get("web_search_tool_type") == "text_and_image":
                    entry["web_search_tool_type"] = "text"
        if entry.get("context_window") and entry.get("max_context_window"):
            if entry["context_window"] > entry["max_context_window"]:
                raise CatalogError(
                    f"模型“{model['alias']}”的上下文窗口超过模板最大值 {entry['max_context_window']}"
                )
        levels = entry.get("supported_reasoning_levels") or []
        available = {
            str(level.get("effort"))
            for level in levels
            if isinstance(level, dict) and level.get("effort")
        }
        requested = model.get("reasoning_levels")
        if requested:
            kept = [
                level
                for level in levels
                if isinstance(level, dict) and level.get("effort") in requested
            ]
            if kept:
                entry["supported_reasoning_levels"] = kept
                levels = kept
                available = {str(level.get("effort")) for level in kept}
        default_level = model.get("default_reasoning_level")
        if default_level:
            if default_level not in available:
                offered = "、".join(sorted(available)) or "无"
                raise CatalogError(
                    f"模型“{model['alias']}”不支持默认推理强度“{default_level}”；可用值：{offered}"
                )
            entry["default_reasoning_level"] = default_level
        elif entry.get("default_reasoning_level") not in available and available:
            entry["default_reasoning_level"] = next(iter(available))
        generated.append(entry)
    return {"models": generated}


def describe_models(cfg: dict, bundled: list[dict]) -> dict[str, dict]:
    """Return effective catalog metadata and editable choices for the panel."""

    generated = build_catalog(cfg, bundled)["models"]
    by_slug = {entry["slug"]: entry for entry in bundled}
    fallback = bundled[0]
    result: dict[str, dict] = {}
    for model, entry in zip(cfg.get("models", []), generated):
        template, profile = _catalog_base(model, by_slug, fallback)
        levels = [
            {
                "effort": str(level.get("effort")),
                "description": str(level.get("description") or ""),
            }
            for level in (template.get("supported_reasoning_levels") or [])
            if isinstance(level, dict) and level.get("effort")
        ]
        modalities = []
        for value in list(template.get("input_modalities") or []) + list(
            model.get("input_modalities") or []
        ):
            if isinstance(value, str) and value not in modalities:
                modalities.append(value)
        for common in ("text", "image", "audio"):
            if common not in modalities:
                modalities.append(common)
        result[model["alias"]] = {
            "template": template.get("slug") or (
                profile or "unknown"
            ),
            "profile": profile,
            "available_reasoning_levels": levels,
            "available_input_modalities": modalities,
            "effective": {
                "context_window": entry.get("context_window"),
                "max_context_window": entry.get("max_context_window"),
                "default_reasoning_level": entry.get("default_reasoning_level"),
                "reasoning_levels": [
                    str(level.get("effort"))
                    for level in (entry.get("supported_reasoning_levels") or [])
                    if isinstance(level, dict) and level.get("effort")
                ],
                "input_modalities": list(entry.get("input_modalities") or []),
            },
        }
    return result


def write_catalog(cfg: dict, bundled_path: Path, output_path: Path) -> dict:
    bundled = load_bundled_catalog(bundled_path)
    catalog = build_catalog(cfg, bundled)
    # UTF-8 without BOM: Codex's JSON reader rejects a BOM.
    text = json.dumps(catalog, ensure_ascii=False, indent=2) + "\n"
    atomic_write_text(output_path, text)
    return catalog
