# 代码导览

## 从一次提问看调用关系

1. [FastAPI 入口](../insight_agent/app.py)接收问题、会话和资料范围。个人模式使用本机数据库。团队模式先从登录会话确认账号、部门和角色，再进入对应的[工作空间](../insight_agent/team.py)。
2. [Store.create_run](../insight_agent/store.py)固定本次可用的已发布手册版本，保存问题和检索方式。若指定手册已失效，服务端拒绝该范围。部门筛选在检索之前完成。
3. [Deep Agents 工具循环](../insight_agent/agent.py)只允许读取会话、搜索手册、读取证据。默认由离线脚本决定调用顺序。信息不足时可先追问。个人模式显式启用并选择在线模型后，才由模型决定工具调用。
4. [检索器](../insight_agent/semantic.py)默认用 [BM25](../insight_agent/retrieval.py)。准备好本地 BGE 后还可选向量检索或 RRF 混合检索。混合模式按通道排名计算 `1 / (60 + 排名)` 并求和，关键词信号过弱时跳过该通道。
5. [离线摘录](../insight_agent/excerpts.py)检查问题中的对象、条件等约束。[check_answer](../insight_agent/agent.py)核对答复结构，以及引文是否来自本次已读取的片段。用户仍需展开原文，确认引文是否支持结论。

## 为什么换手册要新建任务

在「网络连接与 TLS 排查」中问 HTTP 403，可能有候选但缺少足够依据。[工作台](../insight_agent/web/app.js)的 `canWidenSearch` 确认当前问题、会话、资料修订和离线检索设置仍与原任务匹配，且还有其他可见手册，才为符合条件的答复显示「改查全部可见手册」。

用户点击后，`submitQuestion` 重新检查手册状态，保留原问题与检索方式，用新请求编号提交任务。服务端按当前权限重新选择已发布手册。后续提问沿用页面的新范围。原任务保留原快照。资料快照改变时，旧问答不会带入新任务。参见[浏览器演练](../tests/manual_smoke.py)和[会话边界用例](../tests/test_scope_history.py)。

## 任务中断后如何继续

同一任务的「从检查点继续」会沿用原快照。[LangGraph 检查点](../insight_agent/agent.py)通过 `SqliteSaver` 保存，以任务编号和图代次组成的 `thread_id` 定位进度。恢复时调用 `invoke(None, config)`。工具轨迹另存于业务数据库，恢复时用于重建检索结果和已读证据。

两个数据库的写入有时间差，故障时只读工具可能重复执行。在线请求在发送前登记预算，失败重试可能再次计费。「从头重新运行」增加图代次，保留历史尝试。写回结果前会核对任务状态和本次尝试编号。参见[中断与恢复用例](../tests/test_recovery.py)。

## 手册退役后谁还能看原文

| 模式 | 手册、任务和笔记的可见范围 |
| --- | --- |
| 个人 | 新任务不再检索退役手册。旧任务和笔记保留当时的引文，查看时提示版本变化。 |
| 团队 | 同部门共享已发布手册，个人问答和笔记分开。任务依赖的修订失效时，相关任务、笔记和再次导出会被隐藏。已下载的文件无法收回。 |

[账号目录](../insight_agent/directory.py)管理授权与登录。[团队工作空间](../insight_agent/team.py)在领取任务、执行和交付时复查权限。历史访问还可能依赖候选片段和上文涉及的版本。具体规则见[三账号演练与授权变更](TEAM_ACCESS.md)和[权限回归用例](../tests/test_team.py)。

## 其他入口

| 需要核对的功能 | 代码与记录 |
| --- | --- |
| 手册导入、修订与发布 | [PDF 提取](../insight_agent/web/manual_pdf.mjs)、[编辑与对照](../insight_agent/web/editor.js)、[发布记录](../insight_agent/web/publications.js) |
| 回答用途和采纳率 | [任务分类](../insight_agent/insights.py)、[看板计算与展示](../insight_agent/web/app.js)、[统计用例](../tests/test_insights.py) |
| 向量模型与检索指标 | [模型来源](../insight_agent/model_source.json)、[下载校验](../insight_agent/model_download.py)、[检索评测](../insight_agent/benchmark.py) |
| 公开阅读题与引文校验 | [CMRC 2018 结果与复现](PUBLIC_RETRIEVAL.md)、[XQuAD 中文复测](XQUAD_ZH.md) |
