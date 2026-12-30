# InsightAgent · 版本管理

按当前任务的明确要求工作。对仅咨询、检查、复盘或明确不提交的任务，保持工作区与提交历史不变。

1. 开始修改前运行 `git status -sb`、`git diff --stat`、`git diff --cached --stat`，确认仓库、分支和原有改动。独立功能、风险较大的修复或并行实验，优先从已确认的起点建立 `feat/主题`、`fix/主题` 或 `experiment/主题` 分支。简单文档与维护可沿用当前工作分支。
2. 一次只处理一个可独立验证的改动。本机优先运行 `& .\.venv\Scripts\python.exe -m pytest -q`。改检索或生成时记录对照集、分母与失败样例。 说明实际验证范围，未跑的测试不能记作通过。
3. 用 `git add -- 文件名` 精确选取本次内容，必要时按块暂存。排除模型、运行库、服务凭据和本机生成的报告。 提交前，先暂存本次文件，再运行 `git manifest` 按暂存区刷新 `SOURCE_MANIFEST.json`，审阅后单独暂存这份清单。
4. 运行 `git diff --cached --check` 和 `git diff --cached`。保留他人改动和原有暂存区，不混入不相关文件。若混合修改无法安全分开，保留现场并说明原因。
5. 在用户要求持续使用 Git 的本地开发任务中，每完成并验证一个独立改动就做一次真实的本地提交。标题如 `fix: 修正边界条件`，类型可用 `feat`、`fix`、`test`、`docs`、`refactor`、`chore`。不要伪造历史、时间或个人贡献。
6. 新检出没有本机别名时，用 `python scripts/manifest.py --write` 从暂存区更新清单，审查且暂存后用 `python scripts/manifest.py --check` 核验。完整离线检查见 README 的 `python scripts/check.py`，单项改动先跑对应测试。
7. 完成后查看 `git status -sb` 和 `git log -1 --oneline`，交代改动、验证、提交号和未提交项。默认仅本地管理，不自动推送或公开项目。远端操作按用户对当前任务的授权执行。
