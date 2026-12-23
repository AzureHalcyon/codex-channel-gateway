#!/usr/bin/env python3
"""Export model metadata already present in the local Codex installation.

The output is runtime data, not source code.  It is ignored by Git because it
contains vendor-supplied instructions and may reveal which model catalog a
particular Codex account has cached.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from codex_gateway.config import atomic_write_text  # noqa: E402


def default_cache_path() -> Path:
    codex_home = Path(os.environ.get("CODEX_HOME", Path.home() / ".codex"))
    return codex_home / "models_cache.json"


def load_models(source: Path) -> dict:
    try:
        payload = json.loads(source.read_text(encoding="utf-8-sig"))
    except FileNotFoundError as exc:
        raise ValueError(f"找不到 Codex 模型缓存：{source}") from exc
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError(f"无法读取 Codex 模型缓存 {source}：{exc}") from exc

    raw = payload.get("models") if isinstance(payload, dict) else None
    if not isinstance(raw, list):
        raise ValueError("Codex 模型缓存不包含 models 数组")
    models = [
        entry
        for entry in raw
        if isinstance(entry, dict)
        and isinstance(entry.get("slug"), str)
        and entry["slug"].strip()
    ]
    if not models:
        raise ValueError("Codex 模型缓存中没有可用的模型条目")
    return {"models": models}


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace", line_buffering=True)
        except Exception:
            pass
    parser = argparse.ArgumentParser(
        description="从本机 Codex 模型缓存导出网关运行所需的本地模板"
    )
    parser.add_argument(
        "--source",
        type=Path,
        default=default_cache_path(),
        help="Codex 的 models_cache.json；默认 $CODEX_HOME/models_cache.json",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=ROOT / "data" / "bundled-models.json",
        help="导出位置；默认 data/bundled-models.json",
    )
    args = parser.parse_args(argv)
    try:
        catalog = load_models(args.source.expanduser())
    except ValueError as exc:
        print(f"[FAIL] {exc}", file=sys.stderr)
        print("       请先启动一次 Codex/ChatGPT 桌面端，或用 --source 指定缓存文件。", file=sys.stderr)
        return 2

    output = args.output.expanduser().resolve()
    text = json.dumps(catalog, ensure_ascii=False, separators=(",", ":")) + "\n"
    atomic_write_text(output, text)
    print(f"已导出 {len(catalog['models'])} 个本地模型模板：{output}")
    print("该文件仅用于本机运行，已由 .gitignore 排除，请勿提交或打包发布。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
