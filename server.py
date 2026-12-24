#!/usr/bin/env python3
"""Comfyui_CC_Fram · GJJ 节点知识库工作台（FastAPI）。

四条主线：
  1. 节点检索       /api/nodes
  2. 工作流规划     /api/plan
  3. 接口对照       /api/diff
  4. 新节点设计     /api/generate-node
"""
from __future__ import annotations

import json
import re
import sys
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

BASE = Path(__file__).resolve().parent
sys.path.insert(0, str(BASE))
from analyzer.local_comfy import collect as collect_local  # noqa: E402

DATA = BASE / "data"
WEB = BASE / "web"
app = FastAPI(title="Comfyui_CC_Fram · GJJ 节点工作台", version="1.0.0")
app.mount("/static", StaticFiles(directory=str(WEB)), name="static")


def load(name: str):
    p = DATA / name
    if not p.exists():
        raise HTTPException(503, f"数据文件缺失：{name}，请先运行 analyzer 脚本")
    return json.loads(p.read_text(encoding="utf-8"))


@app.get("/")
def index():
    return FileResponse(WEB / "index.html", headers={"Cache-Control": "no-store"})


@app.get("/api/overview")
def overview():
    kb = load("knowledge_base.json")
    local = load("local_comfy.json")
    diff = load("interface_diff.json")
    ver = load("version_diff.json")
    return {
        "kb_meta": kb["meta"],
        "categories": kb["categories"],
        "model_folders": kb["model_folders"],
        "local": {
            "comfy_root": local.get("comfy_root"),
            "comfy_version": local.get("comfy_version"),
            "object_info_source": local.get("object_info_source"),
            "object_info_count": local.get("object_info_count"),
            "custom_nodes_enabled": local["custom_nodes"]["enabled_count"],
            "custom_nodes_disabled": local["custom_nodes"]["disabled_count"],
            "gjj_runtime_nodes": len(local.get("gjj_runtime_nodes") or []),
            "installed_gjj_py_files": len((local.get("installed_gjj") or {}).get("py_files") or []),
            "generated_at": local.get("generated_at"),
        },
        "diff_summary": diff["summary"],
        "version": {
            "readme_claimed": ver["readme_claimed"],
            "static_registered": ver["static_registered"],
            "delta": ver["delta"],
            "commit": ver["commit"],
            "note": ver["note"],
        },
    }


@app.get("/api/nodes")
def nodes():
    kb = load("knowledge_base.json")
    diff = load("interface_diff.json")
    dmap = {x["id"]: x for x in diff["items"]}
    return {
        "nodes": kb["nodes"],
        "diff": dmap,
        "categories": kb["categories"],
        "model_folders": kb["model_folders"],
        "meta": kb["meta"],
    }


@app.get("/api/node/{node_id}")
def node_detail(node_id: str):
    kb = load("knowledge_base.json")
    diff = {x["id"]: x for x in load("interface_diff.json")["items"]}
    n = next((x for x in kb["nodes"] if x["id"] == node_id), None)
    if not n:
        raise HTTPException(404, f"未找到节点 {node_id}")
    return {"node": n, "diff": diff.get(node_id)}


@app.get("/api/diff")
def diff_api():
    return load("interface_diff.json")


@app.get("/api/version")
def version_api():
    return load("version_diff.json")


@app.post("/api/refresh-local")
def refresh_local():
    data = collect_local()
    (DATA / "local_comfy.json").write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    import subprocess
    r = subprocess.run([sys.executable, str(BASE / "analyzer" / "build_kb.py")],
                       cwd=str(BASE), capture_output=True, text=True)
    return {"ok": r.returncode == 0, "object_info_count": data["object_info_count"],
            "source": data["object_info_source"], "gjj_runtime_nodes": len(data["gjj_runtime_nodes"]),
            "stderr": r.stderr[-500:] if r.returncode else ""}


# ---------------- 工作流规划 ----------------

class PlanRequest(BaseModel):
    goal: str
    max_steps: int = Field(default=5, ge=1, le=10)
    include_draft: bool = True


STOPWORDS = {"的", "了", "和", "与", "及", "在", "用", "做", "生成", "处理", "一个", "节点", "工作流", "comfyui", "the", "a", "of", "for", "to", "and"}


def tokenize(text: str):
    text = text.lower()
    en = re.findall(r"[a-z0-9][a-z0-9_\-]{1,}", text)
    zh = re.findall(r"[\u4e00-\u9fff]{2,}", text)
    grams = []
    for seg in zh:
        grams.append(seg)
        for i in range(len(seg) - 1):
            grams.append(seg[i:i + 2])
    return [t for t in en + grams if t not in STOPWORDS and len(t) >= 2]


def type_family(t: str) -> str:
    t = (t or "").upper()
    if "GJJ_BATCH" in t or t.startswith("IMAGE"):
        return "IMAGE"
    if "CONDITIONING" in t:
        return "CONDITIONING"
    if t.startswith(("MODEL", "COMFY_MATCHTYPE")):
        return "MODEL"
    if t.startswith("LATENT"):
        return "LATENT"
    if t.startswith("AUDIO"):
        return "AUDIO"
    if t.startswith("VIDEO"):
        return "VIDEO"
    if t.startswith("MASK"):
        return "MASK"
    if t.startswith("STRING"):
        return "STRING"
    return t or "*"


def type_variants(t: str) -> list[str]:
    out = []
    for part in str(t or "").split(","):
        part = part.strip()
        if not part or "$dynamic" in part:
            continue
        out.append(type_family(part))
    return out


def compatible(out_type: str, in_type: str) -> bool:
    """严格类型兼容：只认明确家族相同或 * / ANY 通配，不把 DYNAMIC/COMBO 当万能口。"""
    wild = {"*", "ANY", "ANYTYPE"}
    for a in type_variants(out_type):
        if a in wild or a.startswith("COMBO"):
            continue
        for b in type_variants(in_type):
            if b in wild or b.startswith("COMBO"):
                continue
            if a == b:
                return True
    return False


def affinity(n: dict, toks: list[str]):
    text_id = n["id"].lower()
    text_name = (n.get("normalized_display_name") or n["display_name"]).lower()
    text_desc = ((n.get("readme_description") or "") + " " + (n["description"] or "")).lower()
    text_cat = n["category"].lower()
    text_model = " ".join(n["model_requirements"]["folders"] + n["model_requirements"]["files"]).lower()
    s, hits = 0.0, []
    for t in set(toks):
        w = 0
        if t in text_name:
            w += 4
        if t in text_id:
            w += 3
        if t in text_desc:
            w += 2
        if t in text_cat:
            w += 1.5
        if t in text_model:
            w += 1.5
        if w:
            s += w
            hits.append(t)
    return s, hits


def score_nodes(kb_nodes, diff_map, goal: str):
    toks = tokenize(goal)
    scored = []
    for n in kb_nodes:
        s, hits = affinity(n, toks)
        if s > 0:
            if n.get("outputs"):
                s += 0.5
            scored.append((s, n, hits))
    scored.sort(key=lambda x: -x[0])
    return scored


def build_plan(req: PlanRequest):
    kb = load("knowledge_base.json")
    diff = {x["id"]: x for x in load("interface_diff.json")["items"]}
    local = load("local_comfy.json")
    ranked = score_nodes(kb["nodes"], diff, req.goal)
    if not ranked:
        return {"goal": req.goal, "steps": [], "links": [], "warnings": ["未匹配到相关节点，请换更具体的关键词（如：视频放大、音频转帧数、抠图、提示词）"], "prompt_draft": {}}

    # 选种子：留出 2 个名额给类型兼容的下游链路
    chosen = []
    max_steps = req.max_steps
    seed_limit = max(1, max_steps - 2)
    for s, n, hits in ranked:
        if len(chosen) >= seed_limit:
            break
        if not chosen or s >= ranked[0][0] * 0.42:
            chosen.append({"score": round(s, 1), "hits": hits[:6], "node": n, "role": "seed"})
    if len(chosen) < 2 and len(ranked) > 1:
        chosen.append({"score": round(ranked[1][0], 1), "hits": ranked[1][2][:6], "node": ranked[1][1], "role": "seed"})

    # 类型链路扩展：在全量节点中按「类型兼容 + 目标相关性」找下游
    toks = tokenize(req.goal)
    used = {c["node"]["id"] for c in chosen}
    links = []
    for idx in range(min(len(chosen), 3)):
        n = chosen[idx]["node"]
        if len(chosen) >= max_steps or len(links) >= max_steps:
            break
        for o in n["outputs"]:
            out_type = o["type"]
            if "$dynamic" in out_type or not out_type:
                continue
            best = None
            for cand in kb["nodes"]:
                if cand["id"] in used or cand["id"] == n["id"]:
                    continue
                aff, _ = affinity(cand, toks)
                for sec in ("required", "optional"):
                    for fname, spec in cand["inputs"][sec].items():
                        if compatible(out_type, spec["type"]):
                            score = aff + (4 if sec == "required" else 1) + (1 if cand.get("outputs") else 0)
                            if best is None or score > best[0]:
                                best = (score, cand, fname, sec, spec["type"])
                            break
            if best and best[0] >= 4:
                _, cand, fname, sec, itype = best
                used.add(cand["id"])
                chosen.append({"score": round(best[0], 1), "hits": [], "node": cand,
                               "role": "downstream", "via": f"{o['name'] or out_type} → {fname}"})
                links.append({"from_step": idx, "from_slot": o["index"],
                              "to_step": len(chosen) - 1, "to_field": fname,
                              "type": out_type, "note": f"{o['name'] or out_type} → {fname} ({itype})"})
                break

    steps = []
    warnings = []
    prompt_draft = {}
    for i, c in enumerate(chosen):
        n = c["node"]
        d = diff.get(n["id"], {})
        model_hits = d.get("local_model_hits") or []
        missing_folders = d.get("missing_model_folders") or []
        step = {
            "step": i + 1,
            "id": n["id"],
            "display_name": n.get("normalized_display_name") or n["display_name"],
            "description": n.get("readme_description") or n["description"],
            "category": n["category"],
            "role": c["role"],
            "reason": c.get("via") or ("、".join(c["hits"]) if c["hits"] else "关键词匹配"),
            "score": c["score"],
            "inputs": {"required": list(n["inputs"]["required"].keys()),
                       "optional": list(n["inputs"]["optional"].keys())},
            "outputs": n["outputs"],
            "model_folders": n["model_requirements"]["folders"],
            "model_ready": bool(model_hits) or not n["model_requirements"]["folders"],
            "local_model_hits": model_hits[:4],
            "runtime_status": d.get("runtime_status", "missing"),
            "source": f"{n['source']['file']}:{n['source']['class_line']}",
        }
        steps.append(step)
        if missing_folders:
            warnings.append(f"{n['id']} 缺少本机模型目录：{', '.join(missing_folders)}")
        if req.include_draft:
            api_inputs = {}
            for sec in ("required", "optional"):
                for fname, spec in n["inputs"][sec].items():
                    if isinstance(spec.get("default"), (str, int, float, bool)):
                        api_inputs[fname] = spec["default"]
            for lk in links:
                if lk["to_step"] == i:
                    src = chosen[lk["from_step"]]["node"]["id"]
                    api_inputs[lk["to_field"]] = [src, lk["from_slot"]]
            prompt_draft[str(i + 1)] = {"class_type": n["id"], "inputs": api_inputs,
                                        "_meta": {"title": step["display_name"]}}

    missing_runtime = sum(1 for s in steps if s["runtime_status"] != "present")
    if missing_runtime:
        warnings.insert(0, f"本机 ComfyUI 实时接口中未注册 {missing_runtime}/{len(steps)} 个 GJJ 节点（需将插件源码部署到 custom_nodes 并重启）")
    return {
        "goal": req.goal,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "local_models": len(local.get("models") or {}),
        "steps": steps,
        "links": links,
        "warnings": warnings,
        "prompt_draft": prompt_draft if req.include_draft else {},
    }


@app.post("/api/plan")
def plan(req: PlanRequest):
    return build_plan(req)


# ---------------- 新节点设计 ----------------

class FieldSpec(BaseModel):
    name: str
    type: str = "STRING"
    default: str = ""
    tooltip: str = ""
    required: bool = True
    model_folder: str = ""


class OutputSpec(BaseModel):
    type: str = "IMAGE"
    name: str = ""


class NodeDesignRequest(BaseModel):
    node_id: str = "GJJ_NewNode"
    display_name: str = "GJJ · 新节点"
    category: str = "GJJ/🖼️ 图像"
    description: str = ""
    function_name: str = "run"
    inputs: list[FieldSpec] = Field(default_factory=list)
    outputs: list[OutputSpec] = Field(default_factory=list)
    output_node: bool = False
    model_folders: list[str] = Field(default_factory=list)


def py_repr(v: str):
    v = (v or "").strip()
    if v.lower() in ("true", "false"):
        return "True" if v.lower() == "true" else "False"
    if re.fullmatch(r"-?\d+", v):
        return v
    if re.fullmatch(r"-?\d+\.\d+", v):
        return v
    try:
        return json.dumps(v, ensure_ascii=False)
    except Exception:
        return '""'


def generate_node_code(d: NodeDesignRequest) -> str:
    cls = re.sub(r"[^A-Za-z0-9_]", "", d.node_id)
    if not cls or cls[0].isdigit():
        cls = "GJJ_" + cls
    req = [f for f in d.inputs if f.required]
    opt = [f for f in d.inputs if not f.required]
    out_types = ", ".join(json.dumps(o.type, ensure_ascii=False) for o in d.outputs) or '"IMAGE"'
    out_names = ", ".join(json.dumps(o.name or f"输出{i+1}", ensure_ascii=False) for i, o in enumerate(d.outputs))
    lines = [
        "from __future__ import annotations",
        "",
        "import folder_paths",
        "",
        "",
        f'NODE_NAME = "{d.node_id}"',
        "",
        "",
        f"class {cls}:",
        f'    CATEGORY = "{d.category}"',
        f'    DESCRIPTION = "{d.description.replace(chr(34), chr(39))}"',
        f'    FUNCTION = "{d.function_name}"',
        f"    RETURN_TYPES = ({out_types},)",
    ]
    if out_names:
        lines.append(f"    RETURN_NAMES = ({out_names},)")
    lines.append(f"    OUTPUT_NODE = {bool(d.output_node)}")
    lines += [
        "",
        "    @classmethod",
        "    def INPUT_TYPES(cls):",
    ]
    model_lines = []
    for folder in d.model_folders:
        if re.fullmatch(r"[A-Za-z0-9_\-]+", folder):
            model_lines.append(f'        {folder}_models = folder_paths.get_filename_list("{folder}")')
    if model_lines:
        lines += model_lines + ["", "        return {"]
    else:
        lines.append("        return {")

    def emit_field(f: FieldSpec, indent: str):
        if f.model_folder and re.fullmatch(r"[A-Za-z0-9_\-]+", f.model_folder):
            t = f"{f.model_folder}_models"
        else:
            t = json.dumps(f.type or "STRING", ensure_ascii=False)
        opts = []
        if f.default:
            opts.append(f'"default": {py_repr(f.default)}')
        if f.tooltip:
            opts.append(f'"tooltip": {json.dumps(f.tooltip, ensure_ascii=False)}')
        if (f.type or "").upper() == "STRING":
            opts.append('"multiline": True')
        if opts:
            return f'{indent}{json.dumps(f.name, ensure_ascii=False)}: ({t}, {{{", ".join(opts)}}}),'
        return f'{indent}{json.dumps(f.name, ensure_ascii=False)}: ({t},),'

    lines.append('            "required": {')
    for f in req:
        lines.append(emit_field(f, "                "))
    lines.append("            },")
    lines.append('            "optional": {')
    for f in opt:
        lines.append(emit_field(f, "                "))
    lines.append("            },")
    lines.append("        }")
    params = ", ".join(["self"] + [f.name for f in d.inputs])
    default_ret = req[0].name if req else '""'
    ret_tuple = ", ".join([default_ret] * max(1, len(d.outputs)))
    lines += [
        "",
        f"    def {d.function_name}({params}):",
        "        # TODO: 在此实现节点核心逻辑",
        "        # 提示：模型文件可通过 folder_paths.get_full_path(<folder>, <name>) 获取绝对路径",
        f"        return ({ret_tuple},)",
        "",
        "",
        f"NODE_CLASS_MAPPINGS = {{{json.dumps(d.node_id, ensure_ascii=False)}: {cls}}}",
        f"NODE_DISPLAY_NAME_MAPPINGS = {{{json.dumps(d.node_id, ensure_ascii=False)}: {json.dumps(d.display_name, ensure_ascii=False)}}}",
    ]
    return "\n".join(lines) + "\n"


@app.post("/api/generate-node")
def generate_node(req: NodeDesignRequest):
    kb = load("knowledge_base.json")
    local = load("local_comfy.json")
    existing = {n["id"] for n in kb["nodes"]}
    runtime = local.get("nodes", {})
    conflicts = []
    if req.node_id in existing:
        conflicts.append(f"节点键 {req.node_id} 已存在于 GJJ 知识库，请更换")
    if req.node_id in runtime:
        conflicts.append(f"节点键 {req.node_id} 与本机 ComfyUI 已注册节点冲突")
    if not req.node_id.startswith("GJJ_"):
        conflicts.append("GJJ 规范建议节点键以 GJJ_ 开头")

    # 兼容性提示：本机有哪些节点能产出/消费声明的输入输出类型
    producers, consumers = defaultdict(list), defaultdict(list)
    for name, spec in runtime.items():
        for ot in (spec.get("output") or []):
            producers[type_family(str(ot))].append(name)
        for inp in (spec.get("input") or {}).values():
            consumers[type_family(str(inp.get("type") or ""))].append(name)
    compat = []
    for o in req.outputs:
        fam = type_family(o.type)
        compat.append({"direction": "输出可接", "type": o.type, "family": fam,
                       "examples": consumers.get(fam, [])[:6]})
    for f in req.inputs:
        fam = type_family(f.type)
        compat.append({"direction": "输入来自", "type": f.type, "family": fam,
                       "examples": producers.get(fam, [])[:6]})
    return {
        "ok": len([c for c in conflicts if "已存在" in c or "冲突" in c]) == 0,
        "node_id": req.node_id,
        "conflicts": conflicts,
        "compatibility": compat,
        "missing_model_folders": sorted(set(req.model_folders) - set((local.get("models") or {}).keys())),
        "code": generate_node_code(req),
        "suggested_file": f"nodes/{req.node_id.lower()}.py",
    }


if __name__ == "__main__":
    import uvicorn
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 3091
    uvicorn.run(app, host="127.0.0.1", port=port, log_level="info")
