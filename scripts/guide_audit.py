"""Replay a scoped local handbook, separating development and additional probes."""

import argparse
from pathlib import Path
from tempfile import TemporaryDirectory

from insight_agent.agent import Investigator
from insight_agent.citations import citation_checks
from insight_agent.semantic import LocalEncoder, Retriever
from insight_agent.store import Store


GUIDE = Path(__file__).resolve().parents[1] / "docs" / "TEAM_ACCESS.md"
DEV = [
    ("M1", "团队模式可以调用在线 DeepSeek 吗？", ["DeepSeek", "离线"]),
    ("M2", "团队命令是否允许在线模型？", ["关闭在线模型"]),
    ("M3", "团队模式支持企业 SSO 吗？", ["未接入企业 SSO"]),
    ("M4", "同部门调整角色是否保留个人空间？", ["部门相同", "保留个人空间"]),
    ("M5", "转岗后能不能看到原部门历史？", ["不继承原部门历史"]),
    ("M6", "新登录的会话凭据有效期多久？", ["一小时会话凭据"]),
    ("M7", "临时演练退出后如何清理？", ["正常退出时清理临时库"]),
    ("M8", "只读成员能读取草稿吗？", ["只读成员无法", "草稿"]),
    ("M9", "团队模式支持指纹登录吗？", []),
    ("M10", "临时账号姓名能否改成中文？", []),
]

# Written after dc2021b and the guide edits. Do not use these for tuning.
EXTRA = [
    ("N1", "管理员发的密钥丢了怎么办？", ["遗失时换发"]),
    ("N2", "只关掉网页，演练服务会跟着停止吗？", ["关闭网页不会关闭服务"]),
    ("N3", "用户名最长允许几个字符？", ["最多 32 个字符"]),
    ("N4", "持久数据备份时要一起保存哪些内容？", ["账号库、部门资料和个人空间"]),
    ("N5", "刷新浏览器后本页还持有凭据吗？", ["刷新后本页不再持有凭据"]),
    (
        "N6",
        "同一任职下原版本再次发布，之前隐藏的记录怎么办？",
        ["原版本再次发布后", "可恢复"],
    ),
    ("N7", "团队模式中一个部门最多能添加多少个成员？", []),
    ("N8", "账号连续输错几次密钥会被锁定？", []),
]


def setup_guide(path, encoder=None):
    db = Store(path)
    db.stage("team", "团队工作台", GUIDE.read_text("utf-8"), "local")
    db.publish("team", 1, None)
    return db, Investigator(db, retriever=Retriever(db, encoder))


def check_case(db, agent, mode, case):
    case_id, question, terms = case
    task = db.create_run(
        db.new_session()["id"],
        question,
        "offline",
        f"guide-{mode}-{case_id}",
        retrieval_mode=mode,
        document_ids=["team"],
    )
    run = agent.execute(task["id"])
    if run["status"] != "SUCCEEDED":
        return False, "failed", [run["error"]]
    result = run["result"]
    quotes = [claim["quote"] for claim in result["claims"]]
    decision = result["decision"]
    valid = all(check.get("quote_lines") for check in citation_checks(result))
    if terms:
        matched = decision == "answer" and any(
            all(term in quote for term in terms) for quote in quotes
        )
    else:
        matched = decision in {"out_of_scope", "needs_info"} and not quotes
    return valid and matched, decision, quotes


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--model-directory",
        type=Path,
        help="本机已备好的 BGE 目录，提供时追加向量和混合检索",
    )
    parser.add_argument("--extra", action="store_true", help="单独运行新增的 8 题")
    args = parser.parse_args()
    cases = EXTRA if args.extra else DEV
    encoder = LocalEncoder(args.model_directory) if args.model_directory else None
    if encoder and not encoder.ready:
        parser.error("请指定已准备好模型的目录")
    with TemporaryDirectory() as tmp:
        db, agent = setup_guide(Path(tmp) / "manual.db", encoder)
        print(
            db.snapshot(document_ids=["team"])["id"], "extra" if args.extra else "dev"
        )
        incomplete = False
        for mode in ["bm25", "vector", "hybrid"] if encoder else ["bm25"]:
            failed = []
            for case in cases:
                ok, decision, quotes = check_case(db, agent, mode, case)
                incomplete |= decision == "failed"
                print(mode, case[0], decision, "OK" if ok else "MISS", flush=True)
                if not ok:
                    failed.append(case[0])
                    print(case[1], quotes)
            print(mode, f"{len(cases) - len(failed)}/{len(cases)}", failed)
        if incomplete or db.budget()["used"]:
            raise SystemExit("离线复测没有正常完成")


if __name__ == "__main__":
    main()
