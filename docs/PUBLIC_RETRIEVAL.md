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

## 对照同一道题的两次结果

比较模型复制引文和程序定位原文，两组使用同一批 200 道题。每道题只计一次。这里的「仅后者」是改善，「仅前者」是退步。可从[逐题变化和未定位题号](public-evaluation/paired.json)回到原始判定表。列名中的 `exact_match` 表示归一化答案匹配，`grounded_exact` 还要求通过引文校验并命中标注段落。

| 通过条件 | 两版都通过 | 仅后者 | 仅前者 | 两版都没通过 | 净变化 |
| --- | ---: | ---: | ---: | ---: | ---: |
| 答案匹配 | 86 | 49 | 15 | 50 | +34 题，+17 个百分点 |
| 答案和出处同时匹配 | 47 | 45 | 20 | 88 | +25 题，+12.5 个百分点 |

**答对却无法定位。** 后一组有 135 道答案匹配，其中 43 道未通过定位校验。用归档里的原始回答对照标注段落，25 道的回答在段内没有完全相同的字符串，18 道出现多次。旧报告没有保存校验失败时模型选择的段落，这个分布只能说明标注段内的情况。不能据此认定是模型选错了段落，也不能拿标注段落替模型补出处。

**引文通过但答案不匹配。** 模型复制引文组有 39 道，程序定位组有 51 道。原文存在、答案匹配与引用是否真的支持结论需要分开看。匹配采用上述归一化规则，未匹配也可能是与标准答案措辞不同。两组输出约束不同，不能单独归因于定位程序。

用 [SciPy 的配对重采样](https://docs.scipy.org/doc/scipy/reference/generated/scipy.stats.bootstrap.html)，每次有放回地抽取 200 个题号，保留每题两种条件的结果。随机种子 20261227，重复 20,000 次，取差值的 2.5% 和 97.5% 分位数。两行的区间分别为 +9.5 至 +24.5、+5 至 +20 个百分点。这个范围描述当前题集重采样的波动，无法代表真实客服的使用收益，也没有计入重复生成时的模型波动。

### 不调用模型的复核

1. 在项目根目录运行 `python -m scripts.verify_answers`，只需要 Python 标准库。校验公开 CSV 的文件摘要、题号唯一性、各组合计和逐题变化。
2. 原始数据和三份原始报告齐全时，用项目的 public 环境运行 `python -m scripts.verify_answers --raw-dir data/evaluations/CMRC2018-PUBLIC`。程序先核对固定文件摘要、模型与题序，再重算 600 条答案分数，并对旧报告里已接受的 106 和 143 条引文重新执行校验。未公开的原始报告不随仓库分发。单独重新生成的结果不能代替指定归档。
3. 运行 `uv run --no-project --python 3.11 --with-requirements requirements-ranking.txt python -m scripts.verify_answers --statistics` 复算区间。也可以在同一环境中提供两个选项。加 `--output 新文件.json` 保存结果，目标必须是新文件。

**续跑实测。** 在开发 `1b770da` 期间，使用与归档相同的 Ollama 模型标识，仅用抽样顺序中的前三题测试程序定位。第一道题 60 秒超时，保存结果后人为中断。恢复后完成另两题，再单独重试超时项。仅新增一次答题请求，另外两题保留原记录。三题均匹配答案，两题同时通过引文核对。DEV_633_QUERY_3 在所选段落有多处完全相同的回答，定位被拒。最后对完整报告再执行一次恢复，没有新增答题请求。这三题用于验证恢复和记录逻辑，不并入上表。

## 复现

在 InsightAgent 目录运行。先准备本地 BGE 权重。下列命令为每次实验新建目录，保留已归档的结果。已下载的验证集可以按下述校验值核对后复制到新目录。

    $run = "data/evaluations/CMRC-" + (Get-Date -Format 'yyyyMMdd-HHmmss')
    New-Item -ItemType Directory -ErrorAction Stop -Path $run | Out-Null
    curl.exe -fL -o $run/validation.parquet https://huggingface.co/datasets/hfl/cmrc2018/resolve/137f2c45a24275fb68f6961c4d357f46288886aa/data/validation-00000-of-00001.parquet
    & '.\.venv\Scripts\python.exe' -m pip install pyarrow==26.0.1 filelock==4.3.2
    & '.\.venv\Scripts\python.exe' -m insight_agent.public_benchmark --dataset $run/validation.parquet --output $run

输入文件 SHA-256 为 c3d3116e5845b8d3c44a863c1e2f973817c9f10a52e503b079ac49d4366f78b2。逐题报告写到评测目录的 report.json。

在本机 Ollama 已下载 `qwen3.5:4b` 后执行问答对照。调用只访问本机 Ollama，报告保存模型指纹、抽样顺序、逐题答案、引用校验和错误类型。

    & '.\.venv\Scripts\python.exe' -m insight_agent.answer_benchmark --dataset $run/validation.parquet --retrieval $run/report.json --output $run/answer-report-200.json --questions 200
    & '.\.venv\Scripts\python.exe' -m insight_agent.answer_benchmark --dataset $run/validation.parquet --retrieval $run/report.json --output $run/answer-report-200-anchored.json --questions 200 --anchor-citations

### 中断与失败核查

新问答报告按每道题的每种条件单独写入。中断后沿用同一个 `$run`、输出文件、模型和题数，在原答题命令末尾追加 `--resume`。如另开终端，先把 `$run` 设回原目录。无恢复参数时拒绝覆盖已有报告。断点按模型权重、题集、检索报告、条件、顺序和评分协议核对。旧报告缺少这些字段，保留作分析，另开新目录运行。

- 默认跳过已经记录的条件，包括报错项。`--resume --retry-errors` 会再请求报错项并保留原错误和耗时。本地加载模型耗时较长时，可以搭配 `--timeout-seconds 240` 延长单次等待，默认 60 秒。每次记录实际设置的等待时限。空答、答错、引文被拒均为已完成的评测结果，不能用重试替换。进程在模型已响应、检查点尚未写完时中断，最后一次请求可能重做。
- `source_index`、`selected_passage` 和 `submitted_quote` 记录最初的选择和复制文字。核验成功后才有 `cited_passage` 与 `quote`。`verbatim_match` 仅描述原始答案在所选段里是否存在和唯一，保留重叠出现的情形。归一化判对不表示原文能逐字定位。
- 每次运行限一个进程写同一份报告。保留同目录临时文件和锁的空间。报告校验值用于发现意外改动，不能认证文件来源。模型调用和原始答题内容仅留在本机。
