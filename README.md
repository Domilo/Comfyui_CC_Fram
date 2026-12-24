# Comfyui_CC_Fram

面向 [`guojijun/ComfyUI_GJJ_Nodes`](https://github.com/guojijun/ComfyUI_GJJ_Nodes) 的**源码静态知识库与可操作工作台**：把节点检索、工作流规划、本机接口对照、新节点设计串成一条链路。

## 核心结论（数量核对）

| 口径 | 节点数 | 说明 |
| --- | ---: | --- |
| README 标称 | **328** | 11 个分类合计；README 表格 325 行，覆盖 319 行 |
| 源码 AST 静态注册 | **359** | 以 `nodes/__init__.py` 的自动导入规则模拟得出，含 2 个兼容别名键和 1 个内部引用键 |
| 差值 | **+31** | README 统计自 2026-08 起未更新，期间新增 MiniMax H3 / Krea2 / RelayVSR / Bernini / SAM3.1 / YuE2 等节点；知识库 **完整覆盖 328 并多出 31 个** |
| 本机 ComfyUI 实时接口 | **0** | 本机 `custom_nodes/ComfyUI_GJJ_Nodes` 仅有 `presets/gjj_user_settings.json`，未部署源码 |

解析范围：`c24a235a`（main 分支最新提交，2026-11-28），扫描 **1064 个 Python 文件**、**476 个生效节点模块**，累计 **3323 个输入参数 / 723 个输出槽**，零类定义缺失。

## 快速启动

```bash
python server.py 3091
# 浏览器打开 http://127.0.0.1:3091/
```

运行服务只需 `fastapi` + `uvicorn` + `pydantic`（知识库已预生成，不需要解析依赖）。

## 四个功能

1. **节点检索**：按节点键 / 显示名 / 功能 / 参数 / 模型文件 / 源码即时搜索，支持分类、模型目录、本机运行状态筛选；详情展示全部输入（类型、默认值、约束、中文 tooltip、动态表达式）、输出、模型需求、源码行号、README 对照。
2. **工作流规划**：输入自然语言目标（如「视频去水印与放大」），先按关键词打分选种子节点，再按输入/输出类型家族严格兼容扩展下游，产出步骤链、建议连线与 ComfyUI API Prompt 草案，并标注模型就绪/缺失与运行时状态。
3. **接口对照**：359 个静态定义 vs 本机 ComfyUI（v0.49.0，6275 个运行时节点）逐项对照，标出未安装节点、缺失模型目录（`fonts` 3 / `unet_gguf` 2 / `clip_gguf` 1）、命中本机已有模型的节点（58 个）与外部 Python 依赖（`aiohttp` 20 / `av` 3 / `tqdm` 1 / `torchaudio` 1）。
4. **新节点设计**：表单化定义节点键、输入输出、模型目录，自动做重名冲突检测、本机类型兼容性提示与模型目录检查，生成符合 GJJ 规范（中文 tooltip、`INPUT_TYPES`、`NODE_CLASS_MAPPINGS`）的 `.py` 模板并支持下载。

## 重新解析 / 更新数据

解析源需要 **Python 3.12+**（GJJ 源码含 PEP 701 嵌套引号 f-string）。把仓库 `.py` 与关键元数据放到源码目录后：

```bash
python analyzer/parse_nodes.py --src <源码目录> --out data/knowledge_base.json --commit <sha>
python analyzer/local_comfy.py --out data/local_comfy.json
python analyzer/fetch_history.py
python analyzer/build_kb.py
```

`analyzer/parse_nodes.py` 用纯 AST 静态求值，不导入插件、不需要 ComfyUI 运行时；动态模型列表标记为 `$models_folder` / `$dynamic` 并保留源码表达式。

## 目录结构

```
analyzer/
  parse_nodes.py     # AST 静态解析全部节点 + README 328 清单交叉对照
  local_comfy.py     # 采集本机 /object_info、插件清单、模型目录
  build_kb.py        # 生成接口对照、版本差异、Markdown/CSV 报告
  fetch_history.py   # 采集提交历史与 README 标称节点规模演进
data/
  knowledge_base.json  # 359 节点完整结构化知识库
  local_comfy.json     # 本机 ComfyUI 摘要（6275 节点）
  interface_diff.json  # 静态 vs 本机逐项对照
  version_diff.json    # 328 vs 359 差异与安装状态
  history.json         # 提交历史与版本演进
docs/
  节点总览.md / 节点清单.csv / 接口对照.md / 版本差异.md / 新节点开发指南.md
web/index.html       # 单页工作台前端
server.py            # FastAPI 服务与规划/生成接口
```

## 说明

- 所有解析均只读，不修改 ComfyUI 原目录、不提交任何出图任务。
- 要把本知识库用于实际出图，需将 `ComfyUI_GJJ_Nodes` 源码部署到 `ComfyUI/custom_nodes/` 并安装 `requirements.txt` 后重启 ComfyUI；工作台右上角「刷新本机接口」可立即更新对照状态。
