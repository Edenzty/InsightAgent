# InsightAgent · 技术知识与笔记工作台

Python 3.11 / FastAPI / DeepAgents 0.7.43 / LangGraph SQLite 检查点 / BGE 中文向量 / BM25 / RRF。

导入技术手册，管理文档修订与发布，选择关键词、向量或混合检索，生成带原文引用的回答；任务失败后可继续检查点，完成后人工复核、保存和导出笔记。与外卖项目独立运行、独立存储。

## 本机打开

双击 **start-demo.cmd**，访问 http://127.0.0.1:8782/ ，本地单用户，无需登录。

v0.3 使用 data/insight-v3.sqlite3，保留旧 8781 服务和旧数据。默认回答是明确标注的脚本摘录，实际经过 DeepAgents 工具调用；检索向量是本机 CPU 上真实运行的 BGE，不是随机向量。

## 本轮完成的升级

| 能力 | 实现 |
|---|---|
| 三路检索 | BM25、BGE-small-zh-v1.5 512维向量、RRF；显示原始分数、排名、查询术语补充与耗时 |
| 索引与范围 | SQLite 持久向量缓存，绑定模型指纹、片段编号和正文摘要；先按资料范围过滤再排序 |
| 文档生命周期 | Markdown/TXT 草稿、发布、回滚、退役、逐行版本差异；任务固定历史资料快照 |
| 图恢复 | 使用真实 LangGraph SQLite Checkpointer，失败后接续已完成节点，另可明确从头重跑 |
| 执行控制 | 排队、阶段事件、尝试记录、取消、图代次和迟到写回控制；任务预算与共享请求账本 |
| 证据与反馈 | 每条主张绑定本轮已读原文，摘录可按精确位置生成引文，人工复核绑定结果摘要 |
| 工作台 | 会话、限定文档问答、三种检索并排对比、评测报告和错误题、笔记与 Markdown 导出 |

运行时只开放会话、搜索和证据读取三个领域工具。程序不授权 Agent 执行 shell、写任意文件或创建子 Agent。

## 真实评测结果

默认 12 篇自编手册，46 个片段。20 条开发题用于规则与门控选择，40 条冻结测试题用于报告；测试集为 35 条有标注证据题和 5 条库外题。

| 方法 | 正例宏平均章节 Recall@5 | MRR | nDCG@5 | 库外误接收 |
|---|---:|---:|---:|---:|
| BM25 | 95.7% | 0.914 | 0.918 | 0/5 |
| BGE向量 | 94.3% | 0.850 | 0.870 | 1/5 |
| RRF混合 | 95.7% | 0.888 | 0.898 | 1/5 |

在这组自编题中，BM25 和混合检索的章节召回率相同，BM25 的 MRR 更高。因此工作台默认使用 BM25，仍可按问题切换和对比。评测报告保留逐题结果和失败案例。

公开数据补测在 848 个 CMRC 2018 候选段上固定 200 道标注题，比较 BM25、BGE 和 RRF 的检索效果，并用本地 Qwen3.5 4B 对照问答和引用结果。[公开评测与复现步骤](docs/PUBLIC_RETRIEVAL.md)

**当前回归通过 50 项自动化测试。** 测试包括引用定位、虚构引文拒绝、检查点恢复和 SDK 协议模拟。[验证记录](docs/VERIFICATION.md)包含指标定义、数据摘要与故障场景。

## 使用与验证

- 检索对比、文档版本、故障恢复、人工复核和笔记见 [验收步骤](docs/ACCEPTANCE.md)。
- 检索、任务恢复和文档版本的处理流程见 [代码导览](docs/PROJECT_MAP.md)。

## 安装与复现

本机隔离环境已经准备好。新机器：

~~~powershell
py -3.11 -m venv .venv
& '.\.venv\Scripts\python.exe' -m pip install -e '.[dev,semantic]'
& '.\.venv\Scripts\python.exe' -m insight_agent prepare-model
& '.\.venv\Scripts\python.exe' -m insight_agent serve
& '.\.venv\Scripts\python.exe' -m pytest -q
& '.\.venv\Scripts\python.exe' -m insight_agent benchmark --split test --output data/evaluations/EVAL-my-test
~~~

模型准备命令显式下载固定修订，并逐文件核对 SHA-256。默认查询只读取本地模型，不联网下载。prepare-model 需要系统 curl；镜像下载也必须匹配相同摘要。Python 依赖版本记录在 requirements-lock.txt。

## 模型与运行方式

| 使用场景 | 模型与输出 | 核对入口 |
|---|---|---|
| 工作台默认模式 | 用脚本从检索结果中摘录原文。BGE 在本机负责向量检索，回答由脚本生成。 | [工作台验收](docs/ACCEPTANCE.md) |
| 工作台在线问答 | 启用在线模式后调用 DeepSeek。生成失败时保留失败状态，供用户查看或重试。 | [8 条在线验收记录](docs/LIVE_ACCEPTANCE.md) |
| CMRC 2018 本地评测 | 独立运行 [问答评测脚本](insight_agent/answer_benchmark.py)，通过本机 Ollama 调用 Qwen3.5 4B。 | [200 道题的对照结果与复现步骤](docs/PUBLIC_RETRIEVAL.md) |

工作台目前没有 Ollama 问答选项。200 道中文阅读理解题的结果仅适用于上述本地评测，DeepSeek 在线验收使用单独的自编题集。

### DeepSeek

已完成 8 条自编 DeepSeek 真实在线验收，含失败与修正重测共 35 次模型请求；不能据此宣称通用回答准确率。见 [真实验收记录](docs/LIVE_ACCEPTANCE.md)。只有显式设置 DEEPSEEK_API_KEY、INSIGHT_MODEL，使用 serve --live 并在页面选择真实模型才会发起请求。

单任务上限 8 个模型步骤和 10 次业务工具调用；真实请求使用持久化 40 次预算账本，失败和超时也登记。取消不能撤回已发出的请求；继续检查点仍可能重发失败的模型步骤。不要把恢复理解为模型 API 的恰好一次计费保证。

当前没有联网搜索、PDF/OCR、多用户权限或生产部署。真实生成失败保留失败状态，不会自动换成脚本答案冒充成功。

## 来源

实际基于 [DeepAgents](https://github.com/langchain-ai/deepagents) 与 [LangGraph 持久化](https://docs.langchain.com/oss/python/langgraph/persistence)，应用层生命周期、检索、证据、任务和页面为本项目新增。

向量使用 [BAAI BGE-small-zh-v1.5](https://huggingface.co/BAAI/bge-small-zh-v1.5) 的 [Qdrant ONNX 转换](https://huggingface.co/Qdrant/bge-small-zh-v1.5)，通过 FastEmbed/ONNX CPU 运行；本项目未训练模型或修改框架核心。详见 [THIRD_PARTY.md](THIRD_PARTY.md)。

项目由 Codex 辅助开发。源码包含应用、测试、评测报告与来源说明；数据库、模型、凭据与运行日志不随源码发布。

[2026-12-02 发布前复核](docs/release/RELEASE_CHECK.md)记录本次重新执行的检查，以及历史在线验收的范围。

## 验证范围与来源

[2026-12-01 验证记录](docs/AUDIT_20261201.md)包含模型接口测试与框架源码比对。
