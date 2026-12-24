#!/usr/bin/env python3
"""采集本机 ComfyUI 运行环境：运行时节点接口、插件清单、模型库。

输出 data/local_comfy.json，用作「接口对照」与「工作流规划」的本地基线。
"""
from __future__ import annotations

import json
import os
import re
import urllib.request
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path

DEFAULT_COMFY_ROOT = Path(r"M:/ComfyUI_Mie_2026_V9.0_Large/ComfyUI")
DEFAULT_OBJECT_INFO_CACHE = Path(
    r"C:/Users/Administrator/WorkBuddy/spaces/2026_12_16_14-30-47/_comfy_object_info.json"
)
DEFAULT_RUNTIME = "http://127.0.0.1:8188"
MODEL_EXTS = {
    ".safetensors", ".ckpt", ".pt", ".pth", ".bin", ".gguf", ".onnx",
    ".fp16", ".fp8", ".exr", ".png", ".jpg", ".jpeg", ".webp", ".wav",
    ".mp3", ".flac", ".json", ".txt", ".srt", ".zip",
}


def fetch_object_info(runtime: str = DEFAULT_RUNTIME, timeout: float = 3.0):
    try:
        with urllib.request.urlopen(f"{runtime}/object_info", timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            if isinstance(data, dict) and data:
                return data, "live"
    except Exception:
        pass
    if DEFAULT_OBJECT_INFO_CACHE.exists():
        data = json.loads(DEFAULT_OBJECT_INFO_CACHE.read_text(encoding="utf-8"))
        return data, "cache"
    return {}, "unavailable"


def summarize_object_info(obj: dict) -> dict:
    """压缩 /object_info，保留检索/对照所需字段。"""
    out = {}
    for name, spec in obj.items():
        if not isinstance(spec, dict):
            continue
        inp = spec.get("input") or {}
        inp_summary = {}
        for section in ("required", "optional"):
            for field, definition in (inp.get(section) or {}).items():
                if isinstance(definition, list) and definition:
                    t = definition[0]
                    if isinstance(t, list):
                        t = "COMBO:" + "|".join(str(x) for x in t[:6]) + (f"...(+{len(t)-6})" if len(t) > 6 else "")
                    opts = definition[1] if len(definition) > 1 and isinstance(definition[1], dict) else {}
                    default = opts.get("default")
                    inp_summary[field] = {
                        "type": str(t),
                        "section": section,
                        "default": default,
                        "forceInput": bool(opts.get("forceInput", False)),
                    }
                else:
                    inp_summary[field] = {"type": str(definition), "section": section}
        out[name] = {
            "category": spec.get("category", ""),
            "output": [str(x) for x in (spec.get("output") or [])],
            "output_name": [str(x) for x in (spec.get("output_name") or [])],
            "input": inp_summary,
            "output_node": bool(spec.get("output_node", False)),
            "description": (spec.get("description") or "")[:400],
            "python_module": (spec.get("python_module") or ""),
        }
    return out


def scan_custom_nodes(root: Path) -> dict:
    nodes_dir = root / "custom_nodes"
    enabled, disabled = [], []
    if nodes_dir.exists():
        for p in sorted(nodes_dir.iterdir()):
            if not p.is_dir():
                continue
            item = {"name": p.name, "has_init": (p / "__init__.py").exists()}
            if ".disabled" in p.name or (p / "disabled").exists() or (p / ".disabled").exists():
                disabled.append(item)
            else:
                enabled.append(item)
    return {"enabled_count": len(enabled), "disabled_count": len(disabled),
            "enabled": enabled, "disabled": disabled}


def scan_models(root: Path) -> dict:
    models_dir = root / "models"
    result = {}
    if not models_dir.exists():
        return result
    for p in sorted(models_dir.iterdir()):
        if not p.is_dir():
            continue
        files, exts = 0, Counter()
        for f in p.rglob("*"):
            if f.is_file():
                files += 1
                exts[f.suffix.lower() or "(none)"] += 1
        result[p.name] = {"files": files, "top_exts": dict(exts.most_common(8))}
    return result


def scan_installed_gjj(root: Path) -> dict:
    gjj = root / "custom_nodes" / "ComfyUI_GJJ_Nodes"
    out = {"path": str(gjj), "exists": gjj.exists(), "py_files": [], "other_files": []}
    if gjj.exists():
        for f in sorted(gjj.rglob("*")):
            if f.is_file():
                rel = f.relative_to(gjj).as_posix()
                (out["py_files"] if f.suffix == ".py" else out["other_files"]).append(rel)
    return out


def detect_version(root: Path) -> str:
    for rel in ("comfyui_version.py", "pyproject.toml", "requirements.txt"):
        p = root / rel
        if p.exists():
            txt = p.read_text(encoding="utf-8", errors="ignore")
            m = re.search(r'__version__\s*=\s*["\']([^"\']+)', txt) or re.search(r'version\s*=\s*["\']([^"\']+)', txt)
            if m:
                return m.group(1)
    return "unknown"


def collect(root: Path = DEFAULT_COMFY_ROOT, runtime: str = DEFAULT_RUNTIME) -> dict:
    obj, source = fetch_object_info(runtime)
    gjj_runtime = sorted(k for k in obj if "gjj" in k.lower())
    return {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "comfy_root": str(root),
        "comfy_version": detect_version(root),
        "runtime": runtime,
        "object_info_source": source,
        "object_info_count": len(obj),
        "gjj_runtime_nodes": gjj_runtime,
        "custom_nodes": scan_custom_nodes(root),
        "models": scan_models(root),
        "installed_gjj": scan_installed_gjj(root),
        "nodes": summarize_object_info(obj),
    }


if __name__ == "__main__":
    import argparse

    ap = argparse.ArgumentParser()
    ap.add_argument("--root", default=str(DEFAULT_COMFY_ROOT))
    ap.add_argument("--runtime", default=DEFAULT_RUNTIME)
    ap.add_argument("--out", default="data/local_comfy.json")
    args = ap.parse_args()
    data = collect(Path(args.root), args.runtime)
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({
        "out": str(out),
        "comfy_version": data["comfy_version"],
        "object_info_source": data["object_info_source"],
        "nodes": data["object_info_count"],
        "gjj_runtime_nodes": len(data["gjj_runtime_nodes"]),
        "custom_nodes_enabled": data["custom_nodes"]["enabled_count"],
        "custom_nodes_disabled": data["custom_nodes"]["disabled_count"],
    }, ensure_ascii=False, indent=2))
