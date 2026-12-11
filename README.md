# 混合键合资料知识库 V1.0

本项目收集混合键合（hybrid bonding）相关的文献与行业资料，包括期刊与会议论文、技术演示、专利、标准与测试方法，以及厂商资料。资料按工艺阶段和多个维度分类。回答中的来源编号可以打开 PDF 物理页，未核验的引文会单独标注。

网页提供论文问答、文献库浏览、全文检索、文献入库、评测与题库、项目概况。资料和检索索引保存在本机，生成使用所选模型服务。

## 当前规模

2026 年 12 月 6 日演示快照

| 项目 | 数量 |
| --- | --- |
| 资料 | 216 份，2,805 页 PDF，发表年份 1988–2026 |
| 知识记录 | 1,463 条，均经独立模型复核（自动复核，未经领域专家审核） |
| 样品记录 | 1,320 组 |
| 分类体系 | 6 个主线工艺阶段 + 3 个专题入口，另设 9 个筛选维度；216 份全部标注 |
| RAG-Anything 索引 | 216 份全部发布，2,805 页，8,759 个图文索引片段，第 124 版 |

前四项取自 `/api/summary`，最后一项取自 `/api/native/status`，会随入库进度变化。最新数字以网页“项目概况”为准。

## 两种知识库架构

网页左栏可以切换两种架构，同名页面采用同一套布局。

- **RAG-Anything（默认）** 使用 LightRAG mix 检索片段、实体与关系，以本机 BGE-M3 计算语义向量。系统按需补入原页、裁图和表格。网页先展示正文，针对数值、工艺条件和跨研究比较核验关键证据，也可手动深度核验。
- **自建检索**：自建的混合检索，作为对照保留。检索用 SQLite FTS5 关键词检索、BGE-M3/Qdrant 语义检索加 RRF 融合，中文问题会先映射为英文领域术语；知识记录和关系图分别存放在 SQLite 和 NetworkX。

回答可以选择两种生成通道：

- **通用 API**：任意 OpenAI 兼容服务，例如并行智算云、DeepSeek、阿里云百炼。
- **CLI 订阅**：调用本机已登录的 CLI 账号。目前实现为 Codex CLI（ChatGPT 订阅，`gpt-6.2-sol`，High 推理强度）；其他 CLI 的支持还在规划中。

## 启动

在资源管理器中双击项目根目录的 [启动知识库.cmd](启动知识库.cmd)，窗口显示 `Uvicorn running on http://127.0.0.1:8600` 后，打开 <http://127.0.0.1:8600/#/ask>。

- 使用期间保持启动窗口打开。关闭服务时按 `Ctrl+C`；若询问是否终止批处理，输入 `Y`。
- 关闭浏览器不会停止服务；重启电脑后需要重新启动。
- 也可以在 PowerShell 中运行 `.\scripts\start_web.ps1`。接口文档位于 <http://127.0.0.1:8600/api/docs>。
- 本地 Qdrant 存储同一时间只允许一个客户端，不要与建库命令或旧版 Streamlit 界面（`.\scripts\start_pilot.ps1`）同时做语义检索。

启动脚本使用 Windows 自带的 Windows PowerShell 调用项目环境，不需要管理员权限。提示端口已被占用时，先检查是否已经开着一个启动窗口。

## 页面功能

| 页面 | 用途 |
| --- | --- |
| 论文问答 | 用中文或英文提问，回答句末带来源编号，点击编号可打开对应原页。会话只在当前页面保留最近 6 轮，刷新后清空 |
| 文献库 | 任选两个分类维度生成交叉表，按两层分组浏览文献。自建检索 下另有“知识记录”标签页；RAG-Anything 下是“实体与关系”标签页，可按实体查看与它相连的关系 |
| 全文检索 | 检索原文段落或索引片段，点击结果核对 PDF 原页 |
| 文献入库 | RAG-Anything 下显示入库队列、进度、待复核文献和裁图；自建检索 下可上传 PDF，用模型 API 入库 |
| 项目概况 | 技术栈、入库流程、问答链路和资料规模，供汇报展示 |

## 论文问答与模型配置

1. 打开“论文问答”，选择“通用 API”，在“模型 API 配置”中选择并行智算云预设，或填写自定义 OpenAI 兼容服务的 API 基础地址（含版本路径）、模型 ID 和 API 密钥。远端地址需使用 HTTPS，本机服务可以用回环 HTTP。
2. 点击“连接并保存”。后端会发一条简短测试消息验证连接，测试消息不含论文和对话内容。服务商支持模型列表时，模型 ID 可以留空，由系统自动选择。
3. 输入问题。系统先在本机完成中英文术语匹配和检索，再把选中的原文片段、问题和最近的对话发给所选服务。
4. 点击 `[S1]` 等引用核对原文和 PDF 页。自建检索会展示没有论文引用的回答，并标注“本回答未附论文引用。”题目给足数据时可以直接计算。若模型使用了本轮不存在的来源编号、输出被截断或服务出错，页面会报告相应错误。

模型须输出 JSON，由本地校验。只有格式或必填字段出错时，才用同一份证据自动重试一次。`pilot/runs/qa_events.jsonl` 只记录诊断元数据，不记录问题、回答或密钥。模型给出的“支持 / 部分支持 / 不足”只是它对证据的判断，不等于事实准确率或专家确认。

密钥用当前 Windows 用户的 DPAPI 加密后保存在 `pilot/llm_config.json`，浏览器不保存密钥。也可以通过环境变量配置：

- 通用服务：`KG_LLM_BASE_URL`、`KG_LLM_API_KEY`、`KG_LLM_MODEL`；
- 并行智算云：`PARATERA_API_KEY`、`PARATERA_MODEL`。

创新点生成的网页入口已于 2026 年 12 月 9 日移除，后端接口保留：沿用问答保存的服务和模型，接口为 `POST /api/ideas`，实现位于 `src/kg_pilot/innovation.py`。生成结果是待验证的研究设想，未经全领域文献或专利查重，不会写回知识库。

## 文献入库

### RAG-Anything 入库队列

队列按清单处理已登记的 216 份原始 PDF，每批 1–4 篇，经过五步：

1. 裁图审核：图、表、公式从原页裁取，由视觉模型按页审核。
2. 解析预处理：逐页解析正文，并验收页码、正文指纹和裁图。
3. 同批建索引：整批写入 RAG-Anything / LightRAG 工作区。
4. 核验：复查页码和检索结果。
5. 同批发布：整批通过后切换发布清单。

处理中断后从检查点继续，已发布的文献不会重复处理。

- 暂停与继续：双击 [暂停文献入库.cmd](暂停文献入库.cmd)，窗口显示“已暂停，可关机”后即可关机；来电或需要恢复时，双击 [继续文献入库.cmd](继续文献入库.cmd)。
- 命令行：

  ```powershell
  # 查看进度、在已发布索引中检索（不调用云端模型）
  .venv\Scripts\python.exe -X utf8 scripts/run_native_library.py --status
  .venv\Scripts\python.exe -X utf8 scripts/run_native_library.py --search "铜键合后的晶粒尺寸"
  # 全队列暂停时只处理指定文献；加 --crops-only 只做裁图验收
  .venv\Scripts\python.exe -X utf8 scripts/run_native_library.py --only <文献ID> --concurrency 1
  ```

- 通过 Codex：`scripts/ingestion_mcp.py` 加 `--native-library` 参数启动时，会额外提供 `native_library_status`、`native_library_search`、`native_library_prepare` 等工具。项目的 `.codex/config.toml` 目前没有加这个参数。

GPU 向量编码、裁图工具安装、断电恢复等细节见 [入库与断点恢复](pilot/framework/native_library/入库与断点恢复.md)。

### 自建检索入库

自建检索抽取知识记录并发布到自建索引，有两种方式：

- **网页**：在自建检索下打开“文献入库”，上传 PDF，由模型 API 抽取和复核。入库配置保存在 `pilot/ingestion_llm_config.json`，也可以用环境变量 `KG_INGEST_LLM_BASE_URL`、`KG_INGEST_LLM_API_KEY`、`KG_INGEST_LLM_MODEL` 配置。
- **Codex**：在本项目的 Codex 对话中给出本地 PDF 路径，由 MCP 工具 `ingestion_start`、`ingestion_wait` 等提交和跟踪批次。抽取和复核由本机 Codex CLI 以 `gpt-6.1-sol`、`ultra` 在独立上下文中执行。命令行入口为 `.\scripts\ingest.ps1`，可用子命令有 `create`、`status`、`run`、`publish`、`recover` 等。

两种方式使用同一套流程：去重、逐页解析（必要时用 RapidOCR）、抽取、独立复核、建索引和发布。限制如下：

- 每批最多 20 份 PDF；
- 单份最大 30 MB、最多 120 页；
- 一批合计最大 60 MB。

新数据先在隔离区构建，校验通过后才切换上线，同时保留备份；切换失败时恢复旧库。每份资料会生成按物理页分节的阅读版 `pilot/parsed/<doc_id>/fulltext.md`，可用 `scripts/build_reading_markdown.py` 重新生成。

## 评测与报告

V1.0 使用同一版 216 份资料。通用能力基准 256 题（pilot-256-v0.96）按每题四项判据计分。文献题 238 题（2026-12-02.2）含 27 道追问，共 265 轮，按必答要点评阅。两套题库合计 494 题、每条路线 521 轮。技术表现、证据覆盖和引用核验分别统计。评测采用自动双评。

网页从[项目概况](http://127.0.0.1:8600/#/report?arch=raganything)进入展示。[正式题库](http://127.0.0.1:8600/#/evaluation?view=catalog)可查看题面和判据，[历史评测](http://127.0.0.1:8600/#/evaluation?view=history)保留原批次与局部复测。每套新成绩在所有答卷完成双评并通过指纹核对后发布。

本机的[离线展示](outputs/V1.0/展示交流.html)嵌入答卷和关键 PDF 原页。[现场提纲](outputs/V1.0/现场提纲.txt)包含演示顺序与启动方法。离线文件里的外链依赖本机文献目录或网页服务。

### V1.0 复核与恢复

在项目根目录使用 `.venv\Scripts\python.exe -X utf8` 运行下列脚本。原始回答、模型调用记录与双评检查点保存在 `pilot/evaluation/private/hb_v1_20261206`。答题使用 GPT-6.2 Sol High，自动评委分别为 GPT-6.2 Sol 和 GPT-6.1 Sol，均使用 Medium。通用题取两位评委的技术分均值。文献题要求每轮的两位评委都认可全部必答项，意见分歧或无法判断时单列待判，分母仍为全部 238 题。

- 本地核对用 `scripts/verify_v1_release.py corpus`。发布后运行 `scripts/verify_v1_release.py all --live`，比对答卷、评阅、文献指纹和网页统计。两项检查均不请求模型。
- 中断后如需继续本次实验，先运行 `scripts/run_v1.py --workers 16`，在第二个终端运行 `scripts/grade_v1.py --follow --workers 7`。两者会使用订阅模型，已有检查点直接复用。只补评时运行 `scripts/grade_v1.py --workers 7`。同名批次的题面、库和关键代码须保持同版。
- 两套题的检查和发布可分别进行。先用 `scripts/verify_v1_release.py standard` 或 `professional` 核对，再用 `scripts/publish_v1.py standard` 或 `professional` 发布匹配的整套结果。仅整理题目用 `scripts/publish_v1.py catalog`。发布后在网页服务运行时用 `scripts/build_release_demo.py` 重新生成离线展示，需要本机 Poppler。

以下报告保存在本机，未纳入 Git：

| 时间 | 内容 | 报告 |
| --- | --- | --- |
| 11-06 | 中文提问检索评测（100 份资料、20 道题） | `pilot/reports/crosslingual_20261106/comparison.md` |
| 11-13–14 | 213 份基础筛查，另对 20 份做深度复核并修正 | `pilot/reports/quality_review_20261113/`、`quality_fixes_20261114/` |
| 11-16 | 三种 RAG 方案对照预跑（10 道开发题，60 道封存题未运行） | `pilot/benchmarks/rag_comparison_20261116/reports/预跑结果.md` |
| 11-18 | 两篇原始 PDF 的 RAG-Anything 原生多模态试验 | `pilot/benchmarks/gao_adeia_raw_20261118/assessment/` |
| 11-19 | 三篇原始 PDF 的建库模型对照 | `pilot/benchmarks/three_raw_sol_1017_20261119/对照结果.md` |
| 11-22 | 两条路线小批量试测（共有 93 篇、10 道开发题，DeepSeek-1017 生成）：自建混合检索内容通过 9/10，RAG-Anything 多模态 5/10 | `pilot/benchmarks/rag_formal_evaluation/small_20261122/测试报告.md` |
| 11-22 | 两套架构 60 题配对比较（93 篇，GPT-6.2 Sol High）：答全且引用页支撑，自建 42/60，RAG-Anything 37/60 | `pilot/benchmarks/rag_formal_evaluation/architecture60_20261122/两套架构比较.md` |
| 11-22 | RAG-Anything 跨文献检索修正后复测原 10 道跨文献题：严格通过 0/10 → 6/10 | `pilot/benchmarks/rag_formal_evaluation/architecture60_20261122/cross_paper_retest/跨文献复测.md` |

阶段汇报幻灯片保存在本机 `docs/汇报/`，同样未纳入 Git。以上都是小样本诊断，不代表全库准确率，也不构成专家金标准。

## 开发与测试

- 环境：Python 3.12，CPU 版 PyTorch；依赖见 `pyproject.toml`，完整版本快照见 `requirements.lock.txt`。重建环境：

  ```powershell
  .\.venv\Scripts\python.exe -m pip install -r requirements.lock.txt --extra-index-url https://download.pytorch.org/whl/cpu
  ```

- 测试：

  ```powershell
  .\.venv\Scripts\python.exe -m pytest -q -p no:cacheprovider
  Get-ChildItem tests\*_ui.cjs | ForEach-Object { node $_.FullName }
  ```

  网页界面测试需要本机安装 Chrome 或 Edge，所有接口都用模拟数据，不调用模型。
- 诊断：`scripts/diagnose_ideas.py`（`status`、`preview`、`runs`、`generate`）可以查看检索命中和实际发给模型的上下文；只有 `generate` 会调用模型。
- 前端位于 `web/static/`，无需构建，刷新页面即生效；修改 Python 后端后需重启服务。前端的设计规范见 [前端一致性规划](docs/前端一致性规划_20261122.md)。
- Codex 与 Claude Code 通过 [agent 协作 MCP](docs/agent-collaboration.md) 交换消息、认领文件范围。分工：Codex 负责后端与数据流程，Claude Code 负责前端。
- Git 只跟踪源码、测试、脚本和文档。原始 PDF、解析产物、索引、入库检查点、模型缓存和本机模型配置都由 `.gitignore` 排除，新工作区需要单独恢复这些数据。

## 目录

| 路径 | 用途 |
| --- | --- |
| `src/kg_pilot/`、`web/`、`app.py` | 文献处理与检索逻辑、FastAPI 服务与网页、旧版 Streamlit 入口 |
| `scripts/`、`tests/` | 启动、入库和维护脚本，以及回归测试 |
| `docs/` | 项目说明与交接文档；[历史记录](docs/历史记录.md)保存早期试点、各轮扩充和联调记录 |
| `pilot/collection/`、`pilot/catalog/` | 分批采集的全文与来源清单，以及去重后的目录、分类与统计 |
| `pilot/parsed/`、`pilot/annotations/` | 带页码和页面位置的证据元素，以及抽取和复核记录 |
| `pilot/indexes/`、`pilot/framework/`、`pilot/ingestion/` | 旧版索引、RAG-Anything 索引与入库检查点 |
| `pilot/reports/`、`pilot/benchmarks/` | 验收报告和对照实验 |
| `outputs/` | 导出给用户的本机文件 |
| `.cache/`、`tmp/` | 本机缓存和临时产物 |

## 数据原则

- 分别保存原始 PDF、来源 URL、下载状态和 SHA-256 校验值。
- 按文献、样品、工序、测试、结果和证据记录，不把不同工序或不同样品的数值合并。
- 原文未报告的字段留空；有歧义或解析失败时明确标记。
- 模型复核属于自动复核，不称为人工或专家确认。
- 未完成的模型调用、性能测试和问答评测不计入通过项。
- 可解析的正文全部参与检索；知识记录按每份资料的条数上限重点抽取，不代表穷尽了原文所有事实。
