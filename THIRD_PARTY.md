# 来源与新增实现

实际依赖 [DeepAgents](https://github.com/langchain-ai/deepagents) 0.7.43（MIT）及 LangGraph SQLite Checkpointer。框架提供工具循环、通用 Agent 能力和图持久化基础，本项目没有修改框架核心，也不把这些表述为个人原创。

新增应用代码包括文档生命周期、任务快照、BM25/BGE/RRF 领域检索、范围过滤、向量缓存、引用检查、任务恢复/取消/代次、人工反馈、预算、工作台和评测。

本地向量基座来自 [BAAI/bge-small-zh-v1.5](https://huggingface.co/BAAI/bge-small-zh-v1.5)（MIT），采用 [Qdrant ONNX 转换](https://huggingface.co/Qdrant/bge-small-zh-v1.5) 固定修订 46fbe35fd4374a00fee7de77dfddaeb6dd6a2c59。FastEmbed 与 ONNX Runtime 负责 CPU 推理。本项目没有训练模型。模型二进制不随源码包分发，来源和逐文件摘要在 model_source.json。

其他依赖遵守各自许可，版本见 requirements-lock.txt；DeepAgents 许可副本保留在 licenses/DEEPAGENTS-MIT.txt。默认 12 篇语料、60 条检索题和离线脚本模型为本项目自编的简化样例，不是公司数据或独立第三方测评。

产品看板直接使用 [Chart.js 4.6.4](https://github.com/chartjs/Chart.js/tree/75ccd56ecb4f19b4ae28acec85cab66aa189c4d5) 的浏览器发行文件，内含 [@kurkle/color 0.6.6](https://github.com/kurkle/color)。两者遵循 MIT 许可，许可全文和校验信息见 [本地组件目录](insight_agent/web/vendor/)。图例切换、坐标轴和悬停提示由上游提供。应用只将服务器已按可见性筛选的日期和计数传给图表。

可选的检索复核直接调用 [ir_measures 0.4.3](https://github.com/terrierteam/ir_measures)（Apache-2.0）及 [pytrec-eval-terrier 0.5.11](https://github.com/terrierteam/pytrec_eval)（MIT）。采用上游指标实现，本项目只负责对齐题集、章节、名次并比对存档分数。按 [requirements-ranking.txt](requirements-ranking.txt) 独立安装，不分发其源码或二进制。

文字版 PDF 导入按需加载 [Mozilla PDF.js 6.5.438](https://github.com/mozilla/pdf.js/tree/0a4153349dc473ba950fc17941c5ca7eda43c1de) 的 pdfjs-dist 浏览器模块和 Worker，使用发行包附带的 Adobe CMap。原始文件未改动，未引入在线解析服务。保留 [Apache 2.0](insight_agent/web/vendor/PDFJS-LICENSE.txt)、[Adobe CMap 授权说明](insight_agent/web/vendor/ADOBE-CMAPS-LICENSE.txt) 和 [包及文件校验值](insight_agent/web/vendor/sources.json)。应用负责阅读确认、页码、草稿与版本冲突处理。

编辑区使用 [jsdiff 10.0.1](https://github.com/kpdecker/jsdiff/tree/d905551a8a4d252cbf553cd4fa0c445e07539acb) 的浏览器发行文件在本地对照最新修订和未保存的文字。保留 [BSD-3-Clause 许可](insight_agent/web/vendor/JSDIFF-LICENSE.txt) 和 [来源、版本与文件校验值](insight_agent/web/vendor/sources.json)。核对期间只读取手册，未保存的文字留在浏览器。

公开问答复现实验使用 [filelock 4.3.2](https://github.com/tox-dev/filelock/tree/4.3.2)（MIT）互斥写入同一报告。安装版本见 `pyproject.toml` 的 public 可选依赖，不分发其源码或构建产物。

归档问答的配对重采样使用 [SciPy 1.17.1](https://github.com/scipy/scipy/tree/v1.17.1) 的 `stats.bootstrap` 和 [NumPy 2.4.6](https://github.com/numpy/numpy/tree/v2.4.6)（均按 BSD-3-Clause 分发）。可选环境复用 `requirements-ranking.txt`，复核普通计数无需安装这些包。

项目由 Codex 辅助开发。
