#!/usr/bin/env python3
"""ComfyUI_GJJ_Nodes 源码静态解析器（纯 AST，不导入插件、不需要 ComfyUI 运行时）。

解析内容：
  - NODE_CLASS_MAPPINGS / NODE_DISPLAY_NAME_MAPPINGS 全部节点键（核对 328）
  - 功能描述、输入输出、参数类型/默认值/约束/提示、模型需求、源码位置、可选依赖

用法：
  python analyzer/parse_nodes.py --src <仓库源码目录> --out data/knowledge_base.json
"""
from __future__ import annotations

import argparse
import ast
import json
import re
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path

EXPECTED_NODE_COUNT = 328
TOOL_SCRIPTS = {
    "scan_models", "scan_all_models", "merge_scanned_models",
    "analyze_official_workflows", "analyze_video_workflows",
    "fix_insightface_bug", "generate_node_docs",
}
OPTIONAL_NODE_MODULES = {
    "gjj_latentsync_node", "gjj_wanvideo_model_loader", "gjj_wanvideo_vae_loader",
    "gjj_wanvideo_text_encode_cached", "gjj_wanvideo_vace_module_select",
}
MODEL_FILE_RE = re.compile(r"[\w\-./\\ ]+\.(?:safetensors|ckpt|gguf|pth|pt|bin|onnx|fp8|fp16)", re.I)
MODEL_FOLDER_CALL_RE = re.compile(r'folder_paths\.get_filename_list\(\s*["\']([\w\-]+)["\']\s*\)')
MODEL_FOLDER_HINT_RE = re.compile(
    r'["\'](checkpoints|unet|diffusion_models|clip|clip_vision|vae|loras|upscale_models|'
    r'controlnet|embeddings|style_models|audio_encoders|wav2vec2|model_patches|text_encoders)["\']',
    re.I,
)
PY_DEP_RE = re.compile(r"^\s*(?:import|from)\s+([\w.]+)", re.M)


class Unresolved:
    """无法静态求值的表达式，仅记录源码片段。"""
    __slots__ = ("expr",)

    def __init__(self, expr: str):
        self.expr = expr

    def __repr__(self):
        return f"<dyn:{self.expr}>"


class DynamicModels:
    """运行时从模型目录枚举的动态选项。"""
    __slots__ = ("folder", "expr")

    def __init__(self, folder: str, expr: str):
        self.folder = folder
        self.expr = expr

    def __repr__(self):
        return f"<models:{self.folder}>"


def expr_src(node: ast.AST) -> str:
    try:
        return ast.unparse(node)
    except Exception:
        return type(node).__name__


def literal(node: ast.AST, env: dict | None = None, class_attrs: dict | None = None):
    """受限 AST 字面量求值。"""
    env = env or {}
    class_attrs = class_attrs or {}

    def ev(n: ast.AST):
        if isinstance(n, ast.Constant):
            return n.value
        if isinstance(n, ast.Name):
            if n.id in {"cls", "self"}:
                return class_attrs
            if n.id in env:
                return env[n.id]
            return Unresolved(n.id)
        if isinstance(n, ast.Attribute):
            base = ev(n.value)
            if isinstance(base, dict) and n.attr in base:
                return base[n.attr]
            if isinstance(base, str) and base == "os.path":
                return f"os.path.{n.attr}"
            return Unresolved(expr_src(n))
        if isinstance(n, (ast.List, ast.Tuple, ast.Set)):
            vals = [ev(e) for e in n.elts]
            return tuple(vals) if isinstance(n, ast.Tuple) else vals
        if isinstance(n, ast.Dict):
            out = {}
            for k, v in zip(n.keys, n.values):
                if k is None:
                    base = ev(v)
                    if isinstance(base, dict):
                        out.update(base)
                    continue
                key = ev(k)
                if isinstance(key, (str, int, float, bool)):
                    out[key] = ev(v)
            return out
        if isinstance(n, ast.UnaryOp):
            v = ev(n.operand)
            if isinstance(n.op, ast.USub) and isinstance(v, (int, float)):
                return -v
            if isinstance(n.op, ast.UAdd) and isinstance(v, (int, float)):
                return +v
            if isinstance(n.op, ast.Not):
                return not bool(v)
            return Unresolved(expr_src(n))
        if isinstance(n, ast.BinOp):
            a, b = ev(n.left), ev(n.right)
            if isinstance(n.op, (ast.Add, ast.BitOr)):
                if isinstance(a, (list, tuple)) and isinstance(b, (list, tuple)):
                    return (list(a) + list(b)) if isinstance(a, list) or isinstance(b, list) else (tuple(a) + tuple(b))
                if isinstance(a, str) and isinstance(b, str):
                    return a + b
                if isinstance(a, dict) and isinstance(b, dict):
                    return {**a, **b}
                if isinstance(a, (int, float)) and isinstance(b, (int, float)):
                    return a + b
            if isinstance(n.op, ast.Mult) and isinstance(a, str) and isinstance(b, int):
                return a * b
            return Unresolved(expr_src(n))
        if isinstance(n, ast.IfExp):
            a, b = ev(n.body), ev(n.orelse)
            return a if not isinstance(a, Unresolved) else b
        if isinstance(n, ast.BoolOp):
            vals = [ev(v) for v in n.values]
            if isinstance(n.op, ast.Or):
                for v in vals:
                    if not isinstance(v, Unresolved) and v not in (None, "", [], (), False):
                        return v
                return vals[-1]
            for v in vals:
                if isinstance(v, Unresolved):
                    return v
                if not v:
                    return v
            return vals[-1]
        if isinstance(n, ast.Compare) and len(n.ops) == 1 and len(n.comparators) == 1:
            a, b = ev(n.left), ev(n.comparators[0])
            if isinstance(a, Unresolved) or isinstance(b, Unresolved):
                return Unresolved(expr_src(n))
            op = n.ops[0]
            try:
                if isinstance(op, ast.In):
                    return a in b
                if isinstance(op, ast.NotIn):
                    return a not in b
                if isinstance(op, ast.Eq):
                    return a == b
                if isinstance(op, ast.NotEq):
                    return a != b
                if isinstance(op, ast.Gt):
                    return a > b
                if isinstance(op, ast.Lt):
                    return a < b
                if isinstance(op, ast.GtE):
                    return a >= b
                if isinstance(op, ast.LtE):
                    return a <= b
            except Exception:
                pass
            return Unresolved(expr_src(n))
        if isinstance(n, ast.Subscript):
            base, key = ev(n.value), ev(n.slice)
            try:
                return base[key]
            except Exception:
                return Unresolved(expr_src(n))
        if isinstance(n, ast.JoinedStr):
            parts = []
            for v in n.values:
                if isinstance(v, ast.Constant) and isinstance(v.value, str):
                    parts.append(v.value)
                elif isinstance(v, ast.FormattedValue):
                    x = ev(v.value)
                    parts.append(str(x) if not isinstance(x, Unresolved) else "{" + x.expr + "}")
            return "".join(parts)
        if isinstance(n, ast.Call):
            fn = expr_src(n.func)
            if fn == "folder_paths.get_filename_list" and n.args:
                folder = ev(n.args[0])
                if isinstance(folder, str):
                    return DynamicModels(folder, expr_src(n))
            if fn in {"list", "tuple", "set", "dict", "str", "int", "float", "bool"}:
                args = [ev(a) for a in n.args]
                kw = {k.arg: ev(k.value) for k in n.keywords if k.arg}
                if any(isinstance(x, Unresolved) for x in args) or any(isinstance(x, Unresolved) for x in kw.values()):
                    return Unresolved(expr_src(n))
                try:
                    return {"list": list, "tuple": tuple, "set": set, "dict": dict,
                            "str": str, "int": int, "float": float, "bool": bool}[fn](
                        *args, **kw)
                except Exception:
                    return Unresolved(expr_src(n))
            if fn == "getattr" and len(n.args) >= 3:
                d = ev(n.args[2])
                if not isinstance(d, Unresolved):
                    return d
            if fn in {"os.path.join", "pathlib.Path"}:
                args = [ev(a) for a in n.args]
                if all(isinstance(a, str) for a in args):
                    return "/".join(args)
            return Unresolved(expr_src(n))
        return Unresolved(expr_src(n))

    return ev(node)


def eval_function_return(fn: ast.FunctionDef, env: dict, class_attrs: dict):
    """按语句顺序求值局部赋值，拿到 return 的字典。"""
    local = dict(env)

    def walk(body):
        nonlocal local
        for stmt in body:
            if isinstance(stmt, ast.Assign):
                val = literal(stmt.value, local, class_attrs)
                for t in stmt.targets:
                    if isinstance(t, ast.Name):
                        local[t.id] = val
            elif isinstance(stmt, ast.AnnAssign) and stmt.value is not None and isinstance(stmt.target, ast.Name):
                local[stmt.target.id] = literal(stmt.value, local, class_attrs)
            elif isinstance(stmt, ast.Return) and stmt.value is not None:
                return literal(stmt.value, local, class_attrs)
            elif isinstance(stmt, (ast.Try, ast.If, ast.With, ast.For)):
                sub = getattr(stmt, "body", [])
                got = walk(sub)
                if got is not None:
                    return got
                for h in getattr(stmt, "handlers", []):
                    got = walk(h.body)
                    if got is not None:
                        return got
                got = walk(getattr(stmt, "orelse", []))
                if got is not None:
                    return got
        return None

    return walk(fn.body)


def json_safe(obj, depth=0):
    """把求值结果转为可序列化结构，动态表达式保留标记。"""
    if depth > 5:
        return "<deep>"
    if isinstance(obj, Unresolved):
        return {"$dynamic": obj.expr[:200]}
    if isinstance(obj, DynamicModels):
        return {"$models_folder": obj.folder, "$expr": obj.expr[:160]}
    if isinstance(obj, dict):
        return {str(k): json_safe(v, depth + 1) for k, v in obj.items()}
    if isinstance(obj, (list, tuple, set)):
        return [json_safe(v, depth + 1) for v in obj]
    if isinstance(obj, (str, int, float, bool)) or obj is None:
        return obj
    return str(obj)[:200]


def parse_module(path: Path, rel: str):
    """解析单个 py 文件，返回 (module_env, classes, mappings, display_mappings, imports, raw_text)。"""
    text = path.read_text(encoding="utf-8", errors="replace")
    tree = ast.parse(text, filename=str(path))
    env: dict = {}
    classes: dict[str, ast.ClassDef] = {}
    mapping: dict = {}
    display: dict = {}
    imports: list[str] = []
    from_imports: list[tuple[str, str, str]] = []

    for stmt in tree.body:
        if isinstance(stmt, ast.Import):
            for a in stmt.names:
                imports.append(a.name)
        elif isinstance(stmt, ast.ImportFrom):
            mod_name = (stmt.module or "").rsplit(".", 1)[-1]
            if stmt.module:
                imports.append(stmt.module)
            for a in stmt.names:
                if mod_name and a.name != "*":
                    from_imports.append((mod_name, a.name, a.asname or a.name))

    def normalise_ref(v):
        """把未解析的类名标识符还原成类名字符串。"""
        if isinstance(v, Unresolved) and re.fullmatch(r"[A-Za-z_][\w.]*", v.expr):
            return v.expr
        return v

    def collect_mapping(node: ast.AST, target: dict):
        d = literal(node, env)
        if isinstance(d, dict):
            for k, v in d.items():
                if isinstance(k, (str, int, float)):
                    target[str(k)] = normalise_ref(v)

    for stmt in tree.body:
        if isinstance(stmt, (ast.Import, ast.ImportFrom)):
            continue
        if isinstance(stmt, ast.ClassDef):
            classes[stmt.name] = stmt
            continue
        if isinstance(stmt, ast.Assign):
            val = literal(stmt.value, env)
            for t in stmt.targets:
                if isinstance(t, ast.Name):
                    env[t.id] = val
                    if t.id == "NODE_CLASS_MAPPINGS" and isinstance(val, dict):
                        mapping.update({str(k): normalise_ref(v) for k, v in val.items()})
                    elif t.id == "NODE_DISPLAY_NAME_MAPPINGS" and isinstance(val, dict):
                        display.update({str(k): normalise_ref(v) for k, v in val.items()})
        elif isinstance(stmt, ast.AnnAssign) and isinstance(stmt.target, ast.Name) and stmt.value is not None:
            env[stmt.target.id] = literal(stmt.value, env)
        elif isinstance(stmt, ast.Expr) and isinstance(stmt.value, ast.Call):
            call = stmt.value
            fn = expr_src(call.func)
            if fn.endswith("NODE_CLASS_MAPPINGS.update") and call.args:
                collect_mapping(call.args[0], mapping)
            elif fn.endswith("NODE_DISPLAY_NAME_MAPPINGS.update") and call.args:
                collect_mapping(call.args[0], display)

    # 兜底：用正则补抓字面量形式的映射（避免复杂动态表达式漏项）
    for m in re.finditer(r'NODE_CLASS_MAPPINGS\s*=\s*\{([^}]*)\}', text, re.S):
        for km in re.finditer(r'["\']([\w\-]+)["\']\s*:\s*([A-Za-z_][\w\.]*)', m.group(1)):
            mapping.setdefault(km.group(1), km.group(2))
    for m in re.finditer(r'NODE_DISPLAY_NAME_MAPPINGS\s*=\s*\{([^}]*)\}', text, re.S):
        for km in re.finditer(r'["\']([\w\-]+)["\']\s*:\s*(["\'][^"\']*["\'])', m.group(1)):
            try:
                display.setdefault(km.group(1), ast.literal_eval(km.group(2)))
            except Exception:
                pass

    # NODE_NAME = "..." + NODE_CLASS_MAPPINGS = {NODE_NAME: Cls} 已在 env 里解析
    return {"env": env, "classes": classes, "mapping": mapping, "display": display,
            "imports": imports, "from_imports": from_imports, "text": text, "rel": rel}


MODEL_CALL_FOLDER_MAP = [
    (r"_list_lazy_unet_models|_list_unet_models|_list_diffusion_models|get_filename_list\(\s*[\"']unet", "unet"),
    (r"list_vae_models|_list_vae_models|get_filename_list\(\s*[\"']vae", "vae"),
    (r"_list_lazy_clip_models|list_clip_models|_list_clip_models|get_filename_list\(\s*[\"']clip", "clip"),
    (r"_list_loras|list_loras|get_filename_list\(\s*[\"']loras", "loras"),
    (r"_list_pth_upscale_models|list_upscale_models|get_filename_list\(\s*[\"']upscale_models", "upscale_models"),
    (r"list_controlnet_models|_list_controlnet_models|get_filename_list\(\s*[\"']controlnet", "controlnet"),
    (r"get_filename_list\(\s*[\"']checkpoints", "checkpoints"),
    (r"get_filename_list\(\s*[\"']embeddings", "embeddings"),
    (r"get_filename_list\(\s*[\"']audio_encoders", "audio_encoders"),
    (r"get_filename_list\(\s*[\"']wav2vec2", "wav2vec2"),
]


def norm_model_file(val: str) -> str:
    val = val.replace("\\\\", "/").replace("\\", "/").strip()
    m = MODEL_FILE_RE.search(val)
    if m:
        val = m.group(0).strip().replace("\\", "/")
    return val.split("/")[-1][:160]


def infer_models(raw_text: str, inputs: dict, env: dict) -> dict:
    folders, files = set(), set()
    dyn_exprs = []
    for section in ("required", "optional"):
        for field in (inputs.get(section) or {}).values():
            opts = field.get("options")
            if isinstance(opts, dict) and "$models_folder" in opts:
                folders.add(opts["$models_folder"])
            if isinstance(opts, list):
                for o in opts[:12]:
                    if isinstance(o, str) and MODEL_FILE_RE.search(o):
                        files.add(norm_model_file(o))
            if isinstance(field.get("options_expr"), str):
                dyn_exprs.append(field["options_expr"])
            default = field.get("default")
            if isinstance(default, str) and MODEL_FILE_RE.search(default):
                files.add(norm_model_file(default))
    for m in MODEL_FOLDER_CALL_RE.finditer(raw_text):
        folders.add(m.group(1))
    code_text = "\n".join(dyn_exprs) + "\n" + raw_text
    for pattern, folder in MODEL_CALL_FOLDER_MAP:
        if re.search(pattern, code_text, re.I):
            folders.add(folder)
    for m in MODEL_FILE_RE.finditer(raw_text):
        val = m.group(0).strip()
        if not val.startswith(("http", "www", "models/")) and len(val) < 180:
            files.add(norm_model_file(val))
    for k, v in env.items():
        if k.startswith("DEFAULT_") and isinstance(v, str) and MODEL_FILE_RE.search(v):
            files.add(norm_model_file(v))
    return {
        "folders": sorted(folders),
        "files": sorted(files)[:40],
        "summary": ", ".join(sorted(folders)) if folders else ("模型文件" if files else "无明确模型依赖"),
    }


def describe_class(cls: ast.ClassDef, class_attrs: dict, display_name: str, function: str) -> str:
    for key in ("DESCRIPTION", "NODE_DESCRIPTION", "DESC"):
        v = class_attrs.get(key)
        if isinstance(v, str) and v.strip():
            return v.strip()
    doc = ast.get_docstring(cls)
    if doc and doc.strip():
        return " ".join(doc.strip().split())
    if display_name:
        return display_name
    return function or cls.name


def extract_node(node_id: str, cls_name: str, mod: dict, display_override: str | None = None) -> dict:
    cls = mod["classes"].get(cls_name)
    env = mod["env"]
    rel, text = mod["rel"], mod["text"]
    if cls is None:
        return {
            "id": node_id, "class_name": cls_name, "display_name": display_override or node_id,
            "category": "未解析", "description": "", "function": "", "output_node": False,
            "inputs": {"required": {}, "optional": {}}, "outputs": [],
            "model_requirements": {"folders": [], "files": [], "summary": ""},
            "source": {"file": rel, "class_line": None, "class_end_line": None, "input_types_line": None},
            "parse_warning": "未找到类定义（可能为动态生成或跨模块导入）",
        }
    class_attrs = {}
    input_types_node = None
    for stmt in cls.body:
        if isinstance(stmt, ast.Assign):
            v = literal(stmt.value, env, class_attrs)
            for t in stmt.targets:
                if isinstance(t, ast.Name):
                    class_attrs[t.id] = v
        elif isinstance(stmt, ast.AnnAssign) and isinstance(stmt.target, ast.Name) and stmt.value is not None:
            class_attrs[stmt.target.id] = literal(stmt.value, env, class_attrs)
        elif isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
            class_attrs[stmt.name] = stmt
            if stmt.name == "INPUT_TYPES":
                input_types_node = stmt

    raw_inputs = {}
    if isinstance(class_attrs.get("INPUT_TYPES"), dict):
        raw_inputs = class_attrs["INPUT_TYPES"]
    elif isinstance(input_types_node, (ast.FunctionDef, ast.AsyncFunctionDef)):
        raw_inputs = eval_function_return(input_types_node, env, class_attrs) or {}

    inputs = {"required": {}, "optional": {}}
    raw_inputs = raw_inputs if isinstance(raw_inputs, dict) else {}
    for section in ("required", "optional"):
        section_spec = raw_inputs.get(section)
        for field, spec in (section_spec.items() if isinstance(section_spec, dict) else []):
            ftype, opts = "UNKNOWN", {}
            if isinstance(spec, (list, tuple)) and len(spec) >= 1:
                t = json_safe(spec[0])
                if isinstance(t, dict) and "$models_folder" in t:
                    ftype = f"COMBO[models:{t['$models_folder']}]"
                    opts["options"] = t
                elif isinstance(t, list):
                    ftype = "COMBO"
                    opts["options"] = t[:60]
                    if len(t) > 60:
                        opts["options_truncated"] = len(t)
                elif isinstance(t, dict) and "$dynamic" in t:
                    ftype = "DYNAMIC"
                    opts["options_expr"] = t["$dynamic"]
                else:
                    ftype = str(t)
                if len(spec) > 1 and isinstance(spec[1], dict):
                    for k, v in spec[1].items():
                        opts[k] = json_safe(v)
            elif isinstance(spec, dict) and "$dynamic" in spec:
                ftype = "DYNAMIC"
                opts["options_expr"] = spec["$dynamic"]
            else:
                opts["$raw"] = json_safe(spec)
            inputs[section][str(field)] = {"type": ftype, **opts}

    ret_types = class_attrs.get("RETURN_TYPES") or ()
    ret_names = class_attrs.get("RETURN_NAMES") or ()
    if not isinstance(ret_types, (list, tuple)):
        ret_types = (json_safe(ret_types),)
    if not isinstance(ret_names, (list, tuple)):
        ret_names = (json_safe(ret_names),)
    outputs = [
        {"index": i, "type": str(json_safe(t)), "name": str(ret_names[i]) if i < len(ret_names) else ""}
        for i, t in enumerate(ret_types)
    ]

    display = display_override or class_attrs.get("DISPLAY_NAME") or class_attrs.get("NAME") or node_id
    if not isinstance(display, str):
        display = str(display)
    category = str(json_safe(class_attrs.get("CATEGORY") or "GJJ"))
    function = str(json_safe(class_attrs.get("FUNCTION") or ""))
    description = describe_class(cls, class_attrs, display, function)
    end_line = getattr(cls, "end_lineno", None)
    fn_line = None
    if function:
        for stmt in cls.body:
            if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)) and stmt.name == function:
                fn_line = stmt.lineno
                break

    return {
        "id": node_id,
        "class_name": cls_name,
        "display_name": display,
        "category": category,
        "description": description,
        "function": function,
        "output_node": bool(class_attrs.get("OUTPUT_NODE", False)),
        "inputs": inputs,
        "outputs": outputs,
        "model_requirements": infer_models(text, inputs, env),
        "source": {
            "file": rel,
            "class_line": cls.lineno,
            "class_end_line": end_line,
            "input_types_line": input_types_node.lineno if input_types_node else None,
            "function_line": fn_line,
        },
        "python_imports": sorted({i.split(".")[0] for i in mod["imports"]}),
        "optional_module": Path(rel).stem in OPTIONAL_NODE_MODULES,
    }


def normalize_display_name(name: str, node_id: str = "") -> str:
    """复现 nodes/__init__.py 的显示名归一化规则。"""
    def humanize(text):
        text = re.sub(r"^GJJ[_\s:-]*", "", text.strip())
        text = text.replace("_", " ")
        text = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", " ", text)
        return re.sub(r"\s+", " ", text).strip()

    text = str(name or "").strip() or "Node"
    if re.fullmatch(r"[A-Za-z0-9_:-]+", text):
        text = humanize(text)
    if str(node_id).startswith("guojijun_"):
        text = re.sub(r"^GJJ[\s·:/_-]*", "", text).strip()
        text = re.sub(r"^guojijun[\s·:/_-]*", "", text, flags=re.I).strip()
        text = re.sub(r"[（(]\s*内部引用\s*[）)]$", "", text).strip()
        return f"guojijun · {text or '内部节点'}（内部引用）"
    text = re.sub(r"^GJJ[\s·:/_-]*", "", text).strip()
    return f"GJJ · {text or 'Node'}"


def parse_readme_list(readme: Path) -> dict:
    """提取 README 里按分类列出的 328 节点清单。"""
    if not readme.exists():
        return {"sections": [], "rows": [], "total_claimed": 0}
    text = readme.read_text(encoding="utf-8", errors="replace")
    sections = re.findall(r"<summary><strong>([^<]+?)（(\d+)）</strong></summary>", text)
    rows, current = [], ""
    for line in text.splitlines():
        m = re.search(r"<summary><strong>([^<]+?)（(\d+)）</strong></summary>", line)
        if m:
            current = m.group(1).strip()
            continue
        m = re.match(r"^\|\s*((?:GJJ|guojijun)\s*·\s*[^|]+?)\s*\|\s*([^|]*?)\s*\|$", line.strip())
        if m:
            rows.append({"display_name": m.group(1).strip(), "description": m.group(2).strip(), "section": current})
    return {
        "sections": [{"name": n.strip(), "count": int(c)} for n, c in sections],
        "total_claimed": sum(int(c) for _, c in sections),
        "rows": rows,
    }


def run(src: Path, out: Path, repo: str = "guojijun/ComfyUI_GJJ_Nodes", commit: str = "main"):
    py_files = sorted(p for p in src.rglob("*.py") if ".git" not in p.parts)
    modules = {}
    for p in py_files:
        rel = p.relative_to(src).as_posix()
        try:
            modules[rel] = parse_module(p, rel)
        except SyntaxError as e:
            print(f"[WARN] syntax error {rel}:{e.lineno}: {e.msg}")

    # 跨模块常量传播（例如 from .gjj_lazy_image_studio import UNET_DTYPE_OPTIONS）
    by_stem = {Path(r).stem: m["env"] for r, m in modules.items()}
    for _ in range(2):
        for mod in modules.values():
            for src_mod, name, alias in mod["from_imports"]:
                if alias not in mod["env"] and name in by_stem.get(src_mod, {}):
                    mod["env"][alias] = by_stem[src_mod][name]

    # 模拟 nodes/__init__.py 的自动导入规则
    active_rels = []
    for rel, mod in modules.items():
        if not rel.startswith("nodes/"):
            continue
        parts = rel.split("/")
        stem = Path(rel).stem
        if len(parts) == 2 and (stem in TOOL_SCRIPTS or stem == "__init__"):
            continue
        active_rels.append(rel)

    nodes = {}
    unmapped_classes = []
    for rel in active_rels:
        mod = modules[rel]
        for node_id, cls_ref in mod["mapping"].items():
            cls_name = cls_ref if isinstance(cls_ref, str) else expr_src(cls_ref)
            cls_name = cls_name.rsplit(".", 1)[-1]
            disp = mod["display"].get(node_id)
            nodes[node_id] = extract_node(node_id, cls_name, mod, disp)

    # 与 README 的 328 节点清单交叉对照（精确 -> 去 emoji -> 描述相似度）
    import difflib

    def clean_name(s):
        s = re.sub(r"[\U0001F000-\U0001FAFF\u2600-\u27BF\uFE0F]", "", str(s or ""))
        return re.sub(r"[\s·:：\-_()（）/+]+", "", s).lower()

    readme = parse_readme_list(src / "README.md")
    for node_id, n in nodes.items():
        n["normalized_display_name"] = normalize_display_name(n["display_name"], node_id)
        n["readme_description"] = ""
        n["readme_section"] = ""
        n["in_readme_list"] = False
        n["readme_match_mode"] = ""

    used_nodes = set()
    used_rows = set()
    readme_by_name = {r["display_name"]: r for r in readme["rows"]}
    readme_by_norm = {}
    for idx, r in enumerate(readme["rows"]):
        readme_by_norm.setdefault(normalize_display_name(r["display_name"]), (idx, r))
    readme_by_clean = {clean_name(r["display_name"]): (idx, r) for idx, r in enumerate(readme["rows"])}

    def assign(node_id, idx, row, mode):
        n = nodes[node_id]
        n.update({"readme_description": row["description"], "readme_section": row["section"],
                  "in_readme_list": True, "readme_match_mode": mode})
        used_nodes.add(node_id)
        used_rows.add(idx)

    for idx, r in enumerate(readme["rows"]):
        for node_id, n in nodes.items():
            if node_id in used_nodes:
                continue
            if n["display_name"] == r["display_name"] or n["normalized_display_name"] == normalize_display_name(r["display_name"]):
                assign(node_id, idx, r, "exact")
                break
    for idx, r in enumerate(readme["rows"]):
        if idx in used_rows:
            continue
        ck = clean_name(r["display_name"])
        for node_id, n in nodes.items():
            if node_id in used_nodes:
                continue
            if clean_name(n["normalized_display_name"]) == ck:
                assign(node_id, idx, r, "clean")
                break
    # 描述相似度兜底（仅一对一、阈值 0.42）
    rem_rows = [(i, r) for i, r in enumerate(readme["rows"]) if i not in used_rows]
    rem_nodes = [(k, n) for k, n in nodes.items() if k not in used_nodes]
    pairs = []
    for i, r in rem_rows:
        for k, n in rem_nodes:
            a = (r["description"] or "") + " " + clean_name(r["display_name"])
            b = (n["description"] or "") + " " + clean_name(n["normalized_display_name"])
            score = difflib.SequenceMatcher(None, a[:300], b[:300]).ratio()
            if score >= 0.42:
                pairs.append((score, i, r, k))
    for score, i, r, k in sorted(pairs, reverse=True):
        if i not in used_rows and k not in used_nodes:
            assign(k, i, r, f"similar:{score:.2f}")
    matched = len(used_nodes)
    readme_covered = len(used_rows)

    # 汇总警告
    warnings = []
    for n in nodes.values():
        if n.get("parse_warning"):
            warnings.append({"id": n["id"], "warning": n["parse_warning"]})

    categories = Counter(n["category"] for n in nodes.values())
    folder_counts = Counter(f for n in nodes.values() for f in n["model_requirements"]["folders"])
    extra = len(nodes) - readme["total_claimed"]
    kb = {
        "meta": {
            "repo": repo,
            "commit": commit,
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "parser": "AST static analysis (no runtime import)",
            "python_files_scanned": len(py_files),
            "node_modules_active": len(active_rels),
            "expected_node_count": EXPECTED_NODE_COUNT,
            "readme_claimed_node_count": readme["total_claimed"],
            "readme_section_counts": readme["sections"],
            "readme_table_rows": len(readme["rows"]),
            "readme_matched": matched,
            "readme_rows_covered": readme_covered,
            "parsed_node_count": len(nodes),
            "extra_over_readme": extra,
            "count_match": len(nodes) == EXPECTED_NODE_COUNT,
            "difference_note": (
                f"README 标称 {readme['total_claimed']} 个唯一节点键，源码静态注册 {len(nodes)} 个"
                + (f"（多 {extra} 个，主要为近期新增节点与兼容别名；本知识库全部覆盖）" if extra > 0 else "")
            ),
        },
        "categories": dict(categories.most_common()),
        "model_folders": dict(folder_counts.most_common()),
        "warnings": warnings,
        "nodes": sorted(nodes.values(), key=lambda x: x["id"]),
    }
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(kb, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({
        "parsed": len(nodes), "expected": EXPECTED_NODE_COUNT,
        "match": kb["meta"]["count_match"], "py_files": len(py_files),
        "active_modules": len(active_rels), "warnings": len(warnings),
        "categories": len(categories), "model_folders": len(folder_counts),
        "out": str(out),
    }, ensure_ascii=False, indent=2))
    return kb


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--src", required=True)
    ap.add_argument("--out", default="data/knowledge_base.json")
    ap.add_argument("--commit", default="main")
    args = ap.parse_args()
    run(Path(args.src), Path(args.out), commit=args.commit)
