"""Additional offline probes with a shared catalog, a strict source and no model calls."""

import argparse
from pathlib import Path
from tempfile import TemporaryDirectory

from insight_agent.agent import Investigator
from insight_agent.citations import citation_checks
from insight_agent.store import Store


# Freeze the handbooks, both questions per handbook and the scoring rule together.
CASES = [
    (
        "gym",
        "运动中心",
        "双休日健身房从南侧通道入场，需刷校园卡。",
        "星期日健身房从哪边入场？",
        "工作日健身房从哪边入场？",
    ),
    (
        "rent",
        "相机外借",
        "相机外借需先登记，每天的租金为 18 元。",
        "相机外借的租金是多少？",
        "相机外借的押金是多少？",
    ),
    (
        "shoes",
        "鞋柜说明",
        "更衣室鞋柜面向所有学员免费开放。",
        "更衣室鞋柜是否免费？",
        "更衣室鞋柜钥匙丢了要赔多少钱？",
    ),
    (
        "cafe",
        "咖啡吧",
        "咖啡吧星期六只开放二楼座位，周日闭店。",
        "咖啡吧周六能坐几楼？",
        "咖啡吧在法定节假日还营业吗？",
    ),
    (
        "lab",
        "实验室使用",
        "研究生可凭证使用实验室。节假日进实验室要联系值班老师。",
        "节假日进实验室得找谁？",
        "周日进实验室要联系谁？",
    ),
    (
        "card",
        "读者证办理",
        "新办读者证免收工本费。正在挂失的读者证不能使用。",
        "新办读者证工本费是多少？",
        "挂失读者证的手续费是多少？",
    ),
    (
        "room",
        "自习室",
        "自习室工作日的开放时间为早八点到晚九点。自习室禁止占座。",
        "自习室工作日几点关门？",
        "自习室周日晚上几点关门？",
    ),
    (
        "ride",
        "骑行服务",
        "周末骑行服务每小时 10 元，工作日价格见现场公示。",
        "周六骑行服务怎么收费？",
        "工作日骑行服务怎么收费？",
    ),
]


FEES = [
    (
        "tent",
        "野营装备",
        "帐篷每次租金为 60 元，帐篷破损需另行赔偿 200 元。",
        "租来的帐篷损坏了要赔多少钱？",
        "帐篷逾期归还怎么收费？",
    ),
    (
        "permit",
        "通行证",
        "园区通行证首次申领免费，补发通行证每张 25 元。",
        "园区通行证补办需要多少钱？",
        "园区通行证续期需要多少钱？",
    ),
    (
        "key",
        "钥匙管理",
        "公寓钥匙遗失后，需支付 35 元。",
        "公寓钥匙弄丢了怎么收费？",
        "公寓钥匙损坏要赔多少钱？",
    ),
    (
        "bike",
        "自行车服务",
        "自行车超时归还按小时收取 4 元。",
        "自行车归还逾期如何收费？",
        "自行车丢了要赔多少钱？",
    ),
    (
        "lesson",
        "课程报名",
        "舞蹈课预约在开课前取消，免收手续费。",
        "取消舞蹈课预约手续费是多少？",
        "舞蹈课初次报名要多少钱？",
    ),
    (
        "badge",
        "俱乐部会籍",
        "俱乐部会员首年 120 元，第二年起每年 80 元。",
        "俱乐部会员续费多少钱？",
        "俱乐部会员卡补领要多少钱？",
    ),
]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--fees", action="store_true", help="另跑六组收费条件题")
    cases = FEES if parser.parse_args().fees else CASES
    with TemporaryDirectory() as tmp:
        db = Store(Path(tmp) / "probe.db")
        for key, title, text, _, _ in cases:
            db.stage(key, title, text)
            db.publish(key, 1, None)
        print(db.snapshot()["id"], flush=True)
        agent = Investigator(db)
        failed = False
        for kind, index in (("supported", 3), ("unsupported", 4)):
            misses = []
            for case in cases:
                key, _, expected = case[:3]
                task = db.create_run(
                    db.new_session()["id"],
                    case[index],
                    "offline",
                    f"condition-{kind}-{key}",
                )
                run = agent.execute(task["id"])
                result = run["result"] or {}
                quotes = [c["quote"] for c in result.get("claims", [])]
                decision = result.get("decision", "failed")
                failed |= run["status"] != "SUCCEEDED"
                if kind == "supported":
                    ok = (
                        decision == "answer"
                        and quotes == [expected]
                        and all(c["quote_lines"] for c in citation_checks(result))
                    )
                else:
                    ok = decision in {"needs_info", "out_of_scope"} and not quotes
                if not ok:
                    misses.append(key)
                    print(kind, key, decision, quotes, flush=True)
            print(kind, f"{len(cases) - len(misses)}/{len(cases)}", misses, flush=True)
        if failed or db.budget()["used"]:
            raise SystemExit("Incomplete offline audit")


if __name__ == "__main__":
    main()
