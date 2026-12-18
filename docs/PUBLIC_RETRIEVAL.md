# CMRC 2018 公开语料检索对照

用 CMRC 2018 开发集的人工标注段落检验 InsightAgent 的 BM25、BGE 和 RRF，以及抽取式问答的原文定位。输入取自 HFL 的固定 Parquet 修订，语料采用 CC BY-SA 4.0。[数据](https://huggingface.co/datasets/hfl/cmrc2018/blob/137f2c45a24275fb68f6961c4d357f46288886aa/data/validation-00000-of-00001.parquet) · [论文](https://aclanthology.org/D19-1600/)

[样本与运行摘要](public-evaluation/summary.json)给出数据、方法和原始报告的摘要。[逐题判定表](public-evaluation/cases.csv)记录题目 ID、段落摘要、三路名次、答案匹配和引文判定。原始问题与语料从上述固定数据修订取得。

## 构造与结果

开发集的 3219 条记录形成 848 个去重候选段。先核对标注答案及字符偏移，再为每个段落选一道合格题。按问题 ID 的 SHA-256 排序固定前 200 道，三套方法共享候选池、查询与排序截断位置。

| 方法 | 前 5 位命中数 | Recall@5 | MRR@5 |
| --- | ---: | ---: | ---: |
| BM25 | 200/200 | 100% | 0.9758 |
| BGE | 193/200 | 96.5% | 0.9299 |
| RRF | 198/200 | 99.0% | 0.9677 |

这里的命中指原始标注段落进入前 5 位。适用范围为按阅读理解标注构造的封闭候选段检索。技术手册场景仍有独立的内置回归集。逐题输出保留问题 ID、候选段摘要、排名和模型指纹，便于核查漏召回。

## 本地问答对照

沿用同一批 200 道 CMRC 2018 开发集题目和同一份 BM25 排名，使用本地 Ollama 的 Qwen3.5 4B。无上下文组直接作答。模型复制引文组获得排名前 3 的段落，模型需返回答案、来源和逐字引文。原文定位组使用同样的段落，模型提供答案和来源，校验器仅对能在该来源中唯一匹配的逐字答案生成引文。

精确匹配在统一全半角、大小写和去除空格及标点之后与标注答案比较。字符 F1 取与任一标注答案比较的最高值。引用校验检查来源范围、连续原文和是否覆盖所答词句。答案匹配且来源命中一列同时要求精确匹配和通过引文校验，并引用公开标注段。

| 对照方式 | 答案精确匹配 | 字符 F1 | 通过引文校验 | 答案匹配且引文命中标注来源 |
| --- | ---: | ---: | ---: | ---: |
| 无证据直接作答 | 7/200 | 0.1309 | — | — |
| BM25 前 3 段，模型复制引文 | 101/200（50.5%） | 0.6353 | 106/200 | 67/200（33.5%） |
| BM25 前 3 段，程序定位原文 | 135/200（67.5%） | 0.8654 | 143/200 | 92/200（46.0%） |

第一组含检索证据的实验中，200 题的标注段均进入前 3 位。异常分类发现 40 题的模型引文无法在它指向的段落中找到，50 题留空。引文校验失败保留在逐题结果中，便于区分召回、作答和引用问题。

原文定位组有 54 题未通过摘录校验、3 题留空。工作流只在摘录能唯一对应已读片段时从原文截取证据。归纳性答案仍要求模型提交引文并校验。两版使用不同的输出约束，结果限定于这 200 道中文抽取式阅读理解题和这次本地模型运行。12 篇自编技术手册的冻结检索结果及 8 条 DeepSeek 在线验收分别见[验证记录](VERIFICATION.md)和[在线验收记录](LIVE_ACCEPTANCE.md)。

## 复现

在 InsightAgent 目录运行。已有本地 BGE 权重时，评测只读取本地文件和向量缓存。

    New-Item -ItemType Directory -Force data/evaluations/CMRC2018-PUBLIC | Out-Null
    curl.exe -fL -o data/evaluations/CMRC2018-PUBLIC/validation.parquet https://huggingface.co/datasets/hfl/cmrc2018/resolve/137f2c45a24275fb68f6961c4d357f46288886aa/data/validation-00000-of-00001.parquet
    & '.\.venv\Scripts\python.exe' -m pip install pyarrow==26.0.1
    & '.\.venv\Scripts\python.exe' -m insight_agent.public_benchmark --dataset data/evaluations/CMRC2018-PUBLIC/validation.parquet --output data/evaluations/CMRC2018-PUBLIC

输入文件 SHA-256 为 c3d3116e5845b8d3c44a863c1e2f973817c9f10a52e503b079ac49d4366f78b2。逐题报告写到评测目录的 report.json。

在本机 Ollama 已下载 `qwen3.5:4b` 后执行问答对照。调用只访问本机 Ollama，报告保存模型指纹、抽样顺序、逐题答案、引用校验和错误类型。

    & '.\.venv\Scripts\python.exe' -m insight_agent.answer_benchmark --dataset data/evaluations/CMRC2018-PUBLIC/validation.parquet --retrieval data/evaluations/CMRC2018-PUBLIC/report.json --output data/evaluations/CMRC2018-PUBLIC/answer-report-200.json --questions 200
    & '.\.venv\Scripts\python.exe' -m insight_agent.answer_benchmark --dataset data/evaluations/CMRC2018-PUBLIC/validation.parquet --retrieval data/evaluations/CMRC2018-PUBLIC/report.json --output data/evaluations/CMRC2018-PUBLIC/answer-report-200-anchored.json --questions 200 --anchor-citations
