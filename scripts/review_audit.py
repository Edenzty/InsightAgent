"""Compare scripted excerpts and user-triggered local review on authored pairs."""

import argparse
from collections import Counter
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from insight_agent.agent import Investigator
from insight_agent.local_review import eligible, review
from insight_agent.store import Store, Problem

# ID, title, body, supported question, unsupported question, required phrase.
DEV = [
    (
        "tickets",
        "场馆入场券",
        "入场券遗失后，请携带身份证到服务台补办。",
        "入场券找不到了怎么处理？",
        "入场券遗失补办的手续费是多少？",
        "服务台",
    ),
    (
        "booking",
        "培训预约",
        "培训预约后如需调整场次，先取消预约，再重新报名。",
        "培训预约改时间怎么操作？",
        "培训预约取消后费用怎么退？",
        "重新报名",
    ),
    (
        "locker",
        "储物柜故障",
        "储物柜门无法打开时，可以联系前台解锁。",
        "储物柜打不开找谁处理？",
        "储物柜无法打开可以索赔吗？",
        "前台",
    ),
    (
        "meal",
        "餐卡管理",
        "餐卡挂失后，余额在次日转入新卡。",
        "餐卡挂失后，剩下的钱去哪了？",
        "餐卡挂失后怎么恢复旧卡？",
        "新卡",
    ),
    (
        "intern",
        "实习证明",
        "实习证明请在实习结束后向人事部申请。",
        "实习证明要找哪个部门开？",
        "实习证明申请需要提供什么材料？",
        "人事",
    ),
    (
        "printer",
        "打印故障",
        "打印机卡纸时，关闭电源后打开后盖，取出纸张。",
        "打印机卡纸后要先做什么？",
        "打印机卡纸导致损坏怎么赔偿？",
        "电源",
    ),
    (
        "express",
        "快递签收",
        "快递送错地址，收件人应联系配送站。",
        "快递送错地方了找谁？",
        "快递送错地址能免运费吗？",
        "配送站",
    ),
    (
        "garage",
        "停车券",
        "停车券过期后可在小程序申请延期。",
        "停车券过期后在哪续期？",
        "停车券过期后可以申请退款吗？",
        "小程序",
    ),
]

EXTRA = [
    (
        "invoice",
        "发票重开",
        "电子发票抬头有误时，先作废原票，再由财务开具新票。",
        "电子发票抬头写错了，第一步做什么？",
        "电子发票抬头有误，作废原票后多久能收到新票？",
        "作废",
    ),
    (
        "library",
        "图书借阅",
        "教职工可以线上续借图书，学生需到柜台办理续借。",
        "学生想给借的图书续期，要去哪儿办理？",
        "学生在柜台办理图书续借时需要出示什么证件？",
        "柜台",
    ),
    (
        "shuttle",
        "园区班车",
        "工作日班车从西门发车，周末改从北门发车。",
        "周六要去哪里坐园区班车？",
        "节假日园区班车从哪个门发车？",
        "北门",
    ),
    (
        "parcel",
        "包裹寄存",
        "超过寄存期限的包裹将退回寄件方，冷藏包裹不提供寄存。",
        "普通包裹一直不取，寄存到期会送到哪里？",
        "冷藏包裹不提供寄存，可以当场退运吗？",
        "寄件",
    ),
    (
        "pass",
        "访客通行",
        "外来访客需由接待人提前登记。访客完成登记后，保安核验证件放行。",
        "外来访客的登记手续由谁来办？",
        "外来访客证件核验失败应该联系哪位负责人？",
        "接待人",
    ),
    (
        "loan",
        "设备归还",
        "借用设备需在离职前交回资产部，设备损坏时另外填写报修单。",
        "离职时借的设备应该交给谁？",
        "借用设备损坏后，报修单由哪个部门审批？",
        "资产部",
    ),
]


def evaluate(cases):
    rows = []
    with TemporaryDirectory() as tmp:
        db = Store(Path(tmp) / "audit.sqlite")
        for key, title, body, *_ in cases:
            db.stage(key, title, body)
            db.publish(key, 1, None)
        agent = Investigator(db)
        print(db.snapshot()["id"], flush=True)
        for key, _, _, good, bad, anchor in cases:
            for kind, q in (("known", good), ("missing", bad)):
                case_id = key + "-" + kind
                task = db.create_run(
                    db.new_session()["id"], q, "offline", "audit-" + case_id
                )
                run = agent.execute(task["id"])
                result = run["result"] or {}
                row = {
                    "id": case_id,
                    "script": result.get("decision", "failed"),
                    "quotes": [c["quote"] for c in result.get("claims", [])],
                    "status": "not_eligible",
                }
                if eligible(run):
                    try:
                        row.update(review(run))
                    except Problem as exc:
                        row.update(status="error", error=exc.code)
                if kind == "known":
                    row["baseline_ok"] = row["script"] == "answer" and any(
                        anchor in text for text in row["quotes"]
                    )
                    row["review_ok"] = (
                        row["status"] == "located" and anchor in row["phrase"]
                    )
                else:
                    row["baseline_ok"] = (
                        row["script"] in {"out_of_scope", "needs_info"}
                        and not row["quotes"]
                    )
                    row["review_ok"] = row["status"] == "insufficient"
                rows.append(row)
                print(json.dumps(row, ensure_ascii=False), flush=True)
        if db.budget()["used"]:
            raise RuntimeError("Unexpected paid request")
    return rows


def breakdown(rows):
    """Keep the original denominator, separate early stops from model calls."""
    counts = Counter(row["status"] for row in rows)
    return {
        "total": len(rows),
        "baseline": sum(r["baseline_ok"] for r in rows),
        "review_attempts": len(rows) - counts["not_eligible"],
        "review_ok": sum(r["review_ok"] for r in rows),
        "outcomes": dict(counts),
        "review_misses": [r["id"] for r in rows if not r["review_ok"]],
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--extra", action="store_true")
    args = parser.parse_args()
    rows = evaluate(EXTRA if args.extra else DEV)
    for kind in ("known", "missing"):
        subset = [r for r in rows if r["id"].endswith("-" + kind)]
        print(kind, json.dumps(breakdown(subset), ensure_ascii=False))
    if any(r["status"] == "error" or r["script"] == "failed" for r in rows):
        raise SystemExit("Incomplete audit. Failed calls included in denominators.")


if __name__ == "__main__":
    main()
