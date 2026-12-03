# 代码导览

## 请求处理流程

### 问题怎样找到证据

app.py 接收问题与范围 → Store 创建不可变快照 → Retriever 先过滤文档 → BM25 / BGE 向量排序 → RRF 融合 → 相关性门控 → DeepAgents 调用 read_evidence → Answer 结构与引文存在性检查。

向量模型输出 512 维归一化向量。文本向量存入 SQLite，缓存键包含模型指纹、chunk_id 和正文摘要。NumPy 计算精确余弦相似度，用于数十至数千个片段的检索。

RRF 计算 1/(60+通道排名) 的和。关键词通道很弱时不参与融合，避免少量公共词压过语义候选。相关性阈值只用开发题选择，测试题不用于再次调参。

### 任务失败怎样继续

Store.claim_run 取得执行权并增加 attempt → 创建以 run_id:graph_generation 为 thread_id 的图 → SQLite Checkpointer 读取最近状态 → 首次传入问题；恢复时 invoke(None) → 已保存节点被接续 → 结果写回校验 attempt 和状态。

Tools 同步保存业务轨迹，恢复时重建已检索和已读取片段池，以便继续检查引用。SDK 检查点与业务轨迹位于两个 SQLite 文件，故障窗口内只读工具可能重复执行。

模型请求在发出前登记预算。失败节点重试仍可能产生新费用；取消只能阻止后续步骤和迟到写回。重新开始增加 graph_generation，不删除历史尝试或请求账本。

### 文档更新后答案怎样追溯

原始修订不可变 → active_revision 决定新任务可用内容 → 新任务保存实际修订与片段 → 向量缓存按内容与模型身份复用 → 引文只允许来自本任务已读池 → 复核绑定结果摘要 → 笔记保存当时内容。

发布、回滚和退役不会用新资料覆盖旧任务的证据。

## 文件职责

| 文件 | 负责 |
|---|---|
| store.py | 修订、快照、任务状态、尝试、事件、取消、预算和反馈 |
| retrieval.py | 标题切分、中文词项与 BM25 |
| semantic.py | BGE 编码、持久向量缓存、精确检索、RRF与门控 |
| model_source.json / model_download.py | 固定模型修订与 SHA-256 下载检查 |
| agent.py | 真正的 DeepAgents 工具循环、检查点、调用限制、答案校验 |
| benchmark.py / benchmark_cases.json | 固定开发与测试集、逐题指标和完整错误记录 |
| app.py | FastAPI 接口、后台队列、资料差异与评测任务 |
| web/ | 问答、检索对比、版本差异、阶段事件、反馈和报告 |
