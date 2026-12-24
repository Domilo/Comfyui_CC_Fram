#!/usr/bin/env python3
"""汇总知识库：生成节点总览、CSV 清单、本机接口对照与版本差异报告。"""
from __future__ import annotations

import argparse
import csv
import json
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
STDLIB_HINT = {
    "os", "sys", "re", "json", "math", "time", "uuid", "io", "csv", "copy", "hashlib",
    "base64", "random", "traceback", "subprocess", "shutil", "tempfile", "glob", "pathlib",
    "typing", "collections", "itertools", "functools", "datetime", "urllib", "requests",
    "threading", "asyncio", "socket", "struct", "zipfile", "tarfile", "logging", "inspect",
    "importlib", "abc", "enum", "dataclasses", "warnings", "contextlib", "string", "unicodedata",
    "__future__", "gc", "types", "ast", "fractions", "wave", "operator", "concurrent", "ssl",
    "queue", "fnmatch", "array", "zlib", "html", "secrets", "platform", "weakref", "ctypes",
    "mimetypes",
    "contextvars", "colorsys", "xml", "http", "email", "pprint", "statistics", "unicodedata",
    "PIL", "numpy", "torch", "torchvision", "cv2", "scipy", "skimage", "transformers",
    "folder_paths", "comfy", "nodes", "comfy_extras", "safetensors", "einops", "accelerate",
    "common_utils", "node_helpers", "comfy_api", "server", "latent_preview", "vendor",
}


def is_external_dep(d: str) -> bool:
    root = d.split(".")[0]
    if root in STDLIB_HINT or root.startswith("gjj_"):
        return False
    return True


def load_json(p: Path):
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}


def local_model_names(local: dict) -> set[str]:
    """从 local_comfy 的 models 统计无法得到文件名，若存在 model_inventory 则读取。"""
    return set(local.get("model_file_names", []))


def scan_local_model_files(root: Path) -> set[str]:
    models = root / "models"
    out = set()
    if models.exists():
        for f in models.rglob("*"):
            if f.is_file():
                out.add(f.name)
    return out


def build_interface_diff(kb: dict, local: dict, comfy_root: Path) -> dict:
    runtime_nodes = local.get("nodes", {})
    local_folders = set((local.get("models") or {}).keys())
    model_files = scan_local_model_files(comfy_root)
    items = []
    for n in kb["nodes"]:
        nid = n["id"]
        present = nid in runtime_nodes
        req = n.get("model_requirements") or {}
        missing_folders = sorted(set(req.get("folders") or []) - local_folders)
        hit_files = sorted(set(req.get("files") or []) & model_files)
        ext_deps = sorted(d for d in (n.get("python_imports") or []) if d and is_external_dep(d))
        items.append({
            "id": nid,
            "display_name": n.get("normalized_display_name") or n.get("display_name"),
            "runtime_status": "present" if present else "missing",
            "runtime_category": runtime_nodes.get(nid, {}).get("category", ""),
            "runtime_input_count": len(runtime_nodes.get(nid, {}).get("input", {})),
            "static_input_count": len(n["inputs"]["required"]) + len(n["inputs"]["optional"]),
            "missing_model_folders": missing_folders,
            "local_model_hits": hit_files,
            "external_python_deps": ext_deps,
            "source_file": n["source"]["file"],
        })
    summary = {
        "total_static": len(items),
        "runtime_present": sum(1 for x in items if x["runtime_status"] == "present"),
        "runtime_missing": sum(1 for x in items if x["runtime_status"] == "missing"),
        "with_missing_model_folders": sum(1 for x in items if x["missing_model_folders"]),
        "with_local_model_hits": sum(1 for x in items if x["local_model_hits"]),
        "missing_folders_counter": dict(Counter(f for x in items for f in x["missing_model_folders"]).most_common()),
        "external_deps_counter": dict(Counter(d for x in items for d in x["external_python_deps"]).most_common()),
        "local_object_info_source": local.get("object_info_source"),
        "local_object_info_count": local.get("object_info_count"),
        "local_comfy_version": local.get("comfy_version"),
    }
    return {"generated_at": datetime.now(timezone.utc).isoformat(), "summary": summary, "items": items}


def build_version_diff(kb: dict, local: dict, history: list | None = None) -> dict:
    meta = kb["meta"]
    extra = [n for n in kb["nodes"] if not n.get("in_readme_list")]
    installed = local.get("installed_gjj") or {}
    return {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "repo": meta["repo"],
        "commit": meta["commit"],
        "readme_claimed": meta["readme_claimed_node_count"],
        "readme_rows": meta["readme_table_rows"],
        "readme_rows_covered": meta.get("readme_rows_covered"),
        "static_registered": meta["parsed_node_count"],
        "delta": meta["extra_over_readme"],
        "note": meta["difference_note"],
        "local_install": {
            "path": installed.get("path"),
            "exists": installed.get("exists"),
            "py_files": len(installed.get("py_files") or []),
            "other_files": len(installed.get("other_files") or []),
            "runtime_gjj_nodes": len(local.get("gjj_runtime_nodes") or []),
            "interpretation": (
                "本机 custom_nodes/ComfyUI_GJJ_Nodes 目录只有 presets 配置，未部署源码，"
                "因此实时 /object_info 中 GJJ 节点为 0；静态知识库以 GitHub 主线为准。"
            ),
        },
        "extra_nodes_not_in_readme": [
            {"id": n["id"], "display_name": n.get("normalized_display_name"),
             "category": n["category"], "source": n["source"]["file"]}
            for n in extra
        ],
        "readme_section_counts": meta["readme_section_counts"],
        "history": history or [],
    }


def md_escape(s):
    return str(s or "").replace("|", "\\|").replace("\n", " ").strip()


def write_overview(kb: dict, out: Path):
    lines = [
        "# ComfyUI_GJJ_Nodes 节点总览（源码静态解析）",
        "",
        f"> 仓库：`{kb['meta']['repo']}` @ `{kb['meta']['commit']}` · "
        f"扫描 {kb['meta']['python_files_scanned']} 个 Python 文件 · "
        f"静态注册 **{kb['meta']['parsed_node_count']}** 个唯一节点键"
        f"（README 标称 {kb['meta']['readme_claimed_node_count']}，多 {kb['meta']['extra_over_readme']} 个）",
        "",
        f"> 累计解析 {sum(len(n['inputs']['required']) + len(n['inputs']['optional']) for n in kb['nodes'])} 个输入参数 / "
        f"{sum(len(n['outputs']) for n in kb['nodes'])} 个输出槽；"
        f"{sum(1 for n in kb['nodes'] if n['model_requirements']['folders'])} 个节点有明确模型目录依赖。",
        "",
        "## 分类统计（源码 CATEGORY）",
        "",
        "| 分类 | 节点数 |",
        "| --- | ---: |",
    ]
    for cat, cnt in kb["categories"].items():
        lines.append(f"| {md_escape(cat)} | {cnt} |")
    lines += ["", "## 模型目录依赖统计", "", "| 模型目录 | 涉及节点数 |", "| --- | ---: |"]
    for folder, cnt in kb["model_folders"].items():
        lines.append(f"| {md_escape(folder)} | {cnt} |")
    lines += [
        "", "## 全部节点清单", "",
        "| 节点键 | 显示名 | 功能 | 输入(必/选) | 输出 | 模型需求 | 源码位置 |",
        "| --- | --- | --- | ---: | --- | --- | --- |",
    ]
    for n in kb["nodes"]:
        src = f"{n['source']['file']}:{n['source']['class_line'] or '?'}"
        outs = ", ".join(f"{o['name'] or 'out'}:{o['type']}" for o in n["outputs"]) or "—"
        models = n["model_requirements"]["summary"]
        desc = n.get("readme_description") or n["description"]
        lines.append("| " + " | ".join([
            f"`{n['id']}`",
            md_escape(n.get("normalized_display_name") or n["display_name"]),
            md_escape(desc)[:160],
            f"{len(n['inputs']['required'])}/{len(n['inputs']['optional'])}",
            md_escape(outs)[:80],
            md_escape(models)[:80],
            f"`{src}`",
        ]) + " |")
    out.write_text("\n".join(lines) + "\n", encoding="utf-8")


def write_csv(kb: dict, out: Path):
    fields = ["id", "normalized_display_name", "display_name", "category", "readme_section",
              "description", "readme_description", "function", "output_node",
              "required_inputs", "optional_inputs", "outputs", "model_folders", "model_files",
              "source_file", "class_line", "input_types_line", "function_line",
              "optional_module", "in_readme_list", "readme_match_mode"]
    with out.open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=fields)
        w.writeheader()
        for n in kb["nodes"]:
            req = "; ".join(f"{k}:{v['type']}" for k, v in n["inputs"]["required"].items())
            opt = "; ".join(f"{k}:{v['type']}" for k, v in n["inputs"]["optional"].items())
            w.writerow({
                "id": n["id"],
                "normalized_display_name": n.get("normalized_display_name", ""),
                "display_name": n["display_name"],
                "category": n["category"],
                "readme_section": n.get("readme_section", ""),
                "description": n["description"],
                "readme_description": n.get("readme_description", ""),
                "function": n["function"],
                "output_node": n["output_node"],
                "required_inputs": req,
                "optional_inputs": opt,
                "outputs": "; ".join(f"{o['name']}:{o['type']}" for o in n["outputs"]),
                "model_folders": ", ".join(n["model_requirements"]["folders"]),
                "model_files": ", ".join(n["model_requirements"]["files"]),
                "source_file": n["source"]["file"],
                "class_line": n["source"]["class_line"],
                "input_types_line": n["source"]["input_types_line"],
                "function_line": n["source"]["function_line"],
                "optional_module": n["optional_module"],
                "in_readme_list": n["in_readme_list"],
                "readme_match_mode": n.get("readme_match_mode", ""),
            })


def write_interface_md(diff: dict, out: Path):
    s = diff["summary"]
    lines = [
        "# 接口对照：GJJ 静态定义 vs 本机 ComfyUI",
        "",
        f"> 本机 ComfyUI `{s['local_comfy_version']}` · 节点来源：{s['local_object_info_source']}"
        f"（{s['local_object_info_count']} 个节点）",
        "",
        f"- 静态注册节点：**{s['total_static']}**",
        f"- 本机运行时已注册：**{s['runtime_present']}**",
        f"- 本机运行时缺失：**{s['runtime_missing']}**",
        f"- 依赖本机缺失模型目录的节点：**{s['with_missing_model_folders']}**",
        f"- 已命中本机已有模型文件的节点：**{s['with_local_model_hits']}**",
        "",
        "## 缺失模型目录分布",
        "",
        "| 模型目录 | 涉及节点数 |",
        "| --- | ---: |",
    ]
    for k, v in s["missing_folders_counter"].items():
        lines.append(f"| {md_escape(k)} | {v} |")
    lines += ["", "## 外部 Python 依赖分布", "", "| 依赖包 | 涉及节点数 |", "| --- | ---: |"]
    for k, v in s["external_deps_counter"].items():
        lines.append(f"| {md_escape(k)} | {v} |")
    lines += [
        "", "## 节点逐项对照", "",
        "| 节点键 | 运行时 | 静态/运行时输入数 | 缺失模型目录 | 命中本机模型 | 源码 |",
        "| --- | --- | ---: | --- | --- | --- |",
    ]
    for x in diff["items"]:
        lines.append("| " + " | ".join([
            f"`{x['id']}`",
            "在线" if x["runtime_status"] == "present" else "未安装",
            f"{x['static_input_count']}/{x['runtime_input_count']}",
            md_escape(", ".join(x["missing_model_folders"]) or "—"),
            md_escape(", ".join(x["local_model_hits"][:2]) or "—"),
            f"`{x['source_file']}`",
        ]) + " |")
    out.write_text("\n".join(lines) + "\n", encoding="utf-8")


def write_version_md(vd: dict, out: Path):
    lines = [
        "# 版本差异与安装状态",
        "",
        f"> 仓库：`{vd['repo']}` @ `{vd['commit']}`",
        "",
        "## 1. README 标称 vs 源码静态注册",
        "",
        f"- README 标称唯一节点键：**{vd['readme_claimed']}**（11 个分类合计；表格 {vd['readme_rows']} 行，覆盖 {vd['readme_rows_covered']} 行）",
        f"- AST 静态解析唯一节点键：**{vd['static_registered']}**",
        f"- 差值：**+{vd['delta']}** — {vd['note']}",
        "",
        "## 2. 本机安装状态",
        "",
        f"- 目录：`{vd['local_install']['path']}`",
        f"- Python 源码文件数：**{vd['local_install']['py_files']}**，其他文件数：**{vd['local_install']['other_files']}**",
        f"- 运行时 `/object_info` 中的 GJJ 节点数：**{vd['local_install']['runtime_gjj_nodes']}**",
        f"- 说明：{vd['local_install']['interpretation']}",
        "",
        "## 3. README 分类统计",
        "",
        "| 分类 | 节点数 |",
        "| --- | ---: |",
    ]
    for s in vd["readme_section_counts"]:
        lines.append(f"| {md_escape(s['name'])} | {s['count']} |")
    if vd["history"]:
        lines += ["", "## 4. 历史版本节点规模演进", "", "| 提交 | 日期 | README 标称节点数 | 说明 |", "| --- | --- | ---: | --- |"]
        for h in vd["history"]:
            lines.append(f"| `{h['sha'][:8]}` | {h['date'][:10]} | {h['node_count']} | {md_escape(h['message'])} |")
    lines += ["", "## 5. README 未列出的源码节点（近期新增 / 兼容别名）", "",
              "| 节点键 | 显示名 | 分类 | 源码 |", "| --- | --- | --- | --- |"]
    for x in vd["extra_nodes_not_in_readme"]:
        lines.append("| " + " | ".join([
            f"`{x['id']}`", md_escape(x["display_name"]), md_escape(x["category"]), f"`{x['source']}`"
        ]) + " |")
    out.write_text("\n".join(lines) + "\n", encoding="utf-8")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--kb", default="data/knowledge_base.json")
    ap.add_argument("--local", default="data/local_comfy.json")
    ap.add_argument("--comfy-root", default=r"M:/ComfyUI_Mie_2026_V9.0_Large/ComfyUI")
    ap.add_argument("--history", default="data/history.json")
    args = ap.parse_args()
    kb = load_json(BASE / args.kb)
    local = load_json(BASE / args.local)
    history = load_json(BASE / args.history).get("history", [])
    diff = build_interface_diff(kb, local, Path(args.comfy_root))
    vd = build_version_diff(kb, local, history)
    (BASE / "data" / "interface_diff.json").write_text(json.dumps(diff, ensure_ascii=False, indent=2), encoding="utf-8")
    (BASE / "data" / "version_diff.json").write_text(json.dumps(vd, ensure_ascii=False, indent=2), encoding="utf-8")
    write_overview(kb, BASE / "docs" / "节点总览.md")
    write_csv(kb, BASE / "docs" / "节点清单.csv")
    write_interface_md(diff, BASE / "docs" / "接口对照.md")
    write_version_md(vd, BASE / "docs" / "版本差异.md")
    print(json.dumps({"summary": diff["summary"], "version_delta": vd["delta"]}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
