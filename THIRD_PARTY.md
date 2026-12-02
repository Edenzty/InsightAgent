# 来源与新增实现

实际依赖 [DeepAgents](https://github.com/langchain-ai/deepagents) 0.7.43（MIT）及 LangGraph SQLite Checkpointer。框架提供工具循环、通用 Agent 能力和图持久化基础，本项目没有修改框架核心，也不把这些表述为个人原创。

新增应用代码包括文档生命周期、任务快照、BM25/BGE/RRF 领域检索、范围过滤、向量缓存、引用检查、任务恢复/取消/代次、人工反馈、预算、工作台和评测。

本地向量基座来自 [BAAI/bge-small-zh-v1.5](https://huggingface.co/BAAI/bge-small-zh-v1.5)（MIT），采用 [Qdrant ONNX 转换](https://huggingface.co/Qdrant/bge-small-zh-v1.5) 固定修订 46fbe35fd4374a00fee7de77dfddaeb6dd6a2c59。FastEmbed 与 ONNX Runtime 负责 CPU 推理。本项目没有训练模型。模型二进制不随源码包分发，来源和逐文件摘要在 model_source.json。

其他依赖遵守各自许可，版本见 requirements-lock.txt；DeepAgents 许可副本保留在 licenses/DEEPAGENTS-MIT.txt。默认 12 篇语料、60 条检索题和离线脚本模型为本项目自编的简化样例，不是公司数据或独立第三方测评。

开发由 Codex 辅助，简历内容应与实际个人掌握对应。发布内容保留来源、许可副本和验证范围。
