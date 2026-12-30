"""Optional real-browser check. Uses only a temporary database and synthetic inputs."""

from contextlib import contextmanager
import argparse
from pathlib import Path
import re
import socket
import threading
import time
import tempfile
import uvicorn
from playwright.sync_api import sync_playwright, expect

from insight_agent.app import create_app
from insight_agent.directory import Directory


@contextmanager
def server(app):
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        srv = uvicorn.Server(uvicorn.Config(app, log_level="error", access_log=False))
        thread = threading.Thread(
            target=srv.run, kwargs={"sockets": [sock]}, daemon=True
        )
        thread.start()
        try:
            for _ in range(300):
                if srv.started:
                    break
                time.sleep(0.05)
            assert srv.started
            yield f"http://127.0.0.1:{sock.getsockname()[1]}/"
        finally:
            srv.should_exit = True
            thread.join(10)


def visit(browser, url, errors):
    p = browser.new_page(viewport={"width": 1320, "height": 960})
    p.on("pageerror", lambda err: errors.append(str(err)))
    p.goto(url)
    p.click('[data-view="library"]')
    p.wait_for_selector("#doc-target")
    p.wait_for_selector("#documents .item")
    return p


def save(p, number):
    p.click("#stage")
    expect(p.locator("#stage")).to_be_enabled(timeout=15000)
    if not p.locator("#preview").inner_text():
        raise AssertionError(p.locator("#notice").inner_text())
    expect(p.locator("#preview")).to_contain_text(f"修订 r{number}")


def publish_first(p, card):
    """Distinguish a failed write from a delayed refresh of the catalog."""
    did = card.get_attribute("data-manual-id")
    assert did
    with p.expect_response(
        lambda r: r.request.method == "POST"
        and r.url.endswith(f"/api/documents/{did}/publish"),
        timeout=15000,
    ) as published:
        card.get_by_role("button", name="发布 r1", exact=True).click()
    response = published.value
    assert response.ok, response.status
    assert response.json()["active_revision"] == 1
    expect(card.get_by_role("button", name="已发布 r1", exact=True)).to_be_disabled()


def drafts(browser, url, errors):
    p = visit(browser, url, errors)
    ids = []
    for name in ["退货流程", "配送指南"]:
        p.locator("#file").set_input_files(
            {
                "name": name + ".txt",
                "mimeType": "text/plain",
                "buffer": (name + " 测试文字").encode(),
            }
        )
        expect(p.locator("#doc-title")).to_have_value(name)
        ids.append(p.locator("#doc-id").input_value())
        save(p, 1)
    first, second = ids
    assert first != second
    q = visit(browser, url, errors)
    for tab, text in [(p, "新修订"), (q, "保留本地修改")]:
        tab.select_option("#doc-target", first)
        tab.fill("#doc-title", "退货流程")
        tab.fill("#doc-content", text)
        tab.fill("#doc-source", "manual")
    save(p, 2)
    q.click("#stage")
    expect(q.locator("#target-hint")).to_contain_text("手册已有更新")
    expect(q.locator("#doc-content")).to_have_value("保留本地修改")
    assert len(q.request.get(url + "api/documents/" + first).json()["revisions"]) == 2
    posts = []
    q.on("request", lambda req: posts.append(req.url) if req.method == "POST" else None)
    q.fill("#doc-source", "local-file:<变更>.txt")
    q.click("#review-draft")
    box = q.locator("#doc-compare")
    expect(box.locator(".change-list .remove")).to_have_text("-新修订")
    expect(box.locator(".change-list .insert")).to_have_text("+保留本地修改")
    expect(box).to_contain_text("local-file:<变更>.txt")
    q.fill("#doc-content", "两人都需要核对")
    expect(box).to_be_hidden()
    q.click("#review-draft")
    box.get_by_role("button", name="保留此稿，基于 r2").click()
    expect(q.locator("#target-hint")).to_contain_text("基于 r2")
    expect(q.locator("#doc-content")).to_have_value("两人都需要核对")
    assert not posts
    # The approval of r2 does not approve a future r3.
    p.fill("#doc-content", "同事再次保存")
    save(p, 3)
    q.click("#stage")
    expect(q.locator("#target-hint")).to_contain_text("手册已有更新")
    q.click("#review-draft")
    expect(box).to_contain_text("同事再次保存")
    box.get_by_role("button", name="保留此稿，基于 r3").click()
    q.fill("#doc-content", "同事再次保存\n两人都需要核对")
    save(q, 4)
    data = q.request.get(url + "api/documents/" + first).json()
    assert data["active_revision"] is None
    assert [r["revision"] for r in data["revisions"]] == [4, 3, 2, 1]
    entry = q.locator("#documents .item").filter(has_text=first)
    entry.locator("select").select_option("1")
    load = entry.get_by_role("button", name="载入修订")
    load.click()
    expect(q.locator("#doc-content")).to_have_value("退货流程 测试文字")
    expect(q.locator("#target-hint")).to_contain_text("此稿基于 r1")
    q.fill("#doc-title", "待确定标题")
    q.once("dialog", lambda dialog: dialog.dismiss())
    load.click()
    expect(q.locator("#doc-title")).to_have_value("待确定标题")
    q.click("#review-draft")
    q.once("dialog", lambda dialog: dialog.accept())
    box.get_by_role("button", name="载入 r4").click()
    expect(q.locator("#doc-source")).to_have_value("local-file:<变更>.txt")
    expect(q.locator("#doc-content")).to_have_value("同事再次保存\n两人都需要核对")

    # Hold the real server response until the user has started another edit.
    q.evaluate("""() => {
        const real = window.fetch;
        window.fetch = async (...args) => {
            const response = await real(...args);
            if (String(args[0]).endsWith("/revisions/1")) {
                window.fetch = real;
                await new Promise(resolve => { window.resumeRevision = resolve; });
            }
            return response;
        };
    }""")
    load.click()
    q.wait_for_function("() => !!window.resumeRevision")
    q.fill("#doc-content", "晚到的旧稿不能覆盖我")
    q.evaluate("window.resumeRevision()")
    expect(load).to_be_enabled()
    expect(q.locator("#doc-content")).to_have_value("晚到的旧稿不能覆盖我")
    print("Compare before save, new conflicts, loading and stale responses OK")
    q.select_option("#doc-target", "")
    save(q, 1)
    assert q.locator("#doc-id").input_value() not in ids
    save(q, 1)
    expect(q.locator("#preview")).to_contain_text("内容未变化")
    p.close()
    q.close()
    print("Independent IDs, concurrent edit, save as new, repeat OK")


def pdf_input(browser, url, errors):
    p = visit(browser, url, errors)
    source = browser.new_page()
    source.set_content(
        '<meta charset="UTF-8"><p style="page-break-after:always">客户服务登记手册</p><p>技术支持收到故障登记后应在 16 分钟内处理。</p>'
    )
    payload = source.pdf()
    source.close()
    sent = []
    p.on("request", lambda req: sent.append(req.url) if req.method == "POST" else None)
    p.locator("#file").set_input_files(
        {"name": "支持手册.pdf", "mimeType": "application/pdf", "buffer": payload}
    )
    expect(p.locator("#pdf-status")).to_contain_text("2 / 2", timeout=15000)
    expect(p.locator("#pdf-preview")).to_contain_text("16")
    expect(p.locator("#stage")).to_be_disabled()
    p.click("#accept-pdf")
    assert not sent, sent
    text = p.locator("#doc-content").input_value()
    assert "## PDF 第 2 页" in text
    did = p.locator("#doc-id").input_value()
    save(p, 1)
    entry = p.locator("#documents .item").filter(has_text=did)
    publish_first(p, entry)
    p.click('[data-view="ask"]')
    p.select_option("#document-scope", did)
    p.fill("#question", "技术支持收到故障登记后应在几分钟内处理？")
    p.click("#ask")
    expect(p.locator("#run-state")).to_have_text("已完成", timeout=40000)
    expect(p.locator("#answer")).to_contain_text("16")
    expect(p.locator("#review-question")).to_contain_text("引文能否支持")
    claim = p.locator("#answer .claim").filter(has_text="16 分钟")
    expect(claim.locator(".quote")).to_have_count(1)
    assert claim.inner_text().count("技术支持收到故障登记后应在 16 分钟内处理。") == 1
    ref = p.locator("#answer .source-reference").filter(has_text="第 2 页").first
    ref.locator("summary").click()
    expect(ref.locator(".source-hit").first).to_contain_text("16")
    print("PDF: two Chinese pages, preview, publish, cited answer, source OK")
    p.close()


def duplicate_quotes(browser, url, errors):
    p = visit(browser, url, errors)
    # A repeated 160-character line still has two distinct source locations.
    paragraph = (
        "故障登记后需在 24 小时内提交复核申请。请附上处理记录、设备编号和故障"
        "现象，注明每一步操作与对应时间。值班人员应核对设备状态和处理结果，必要时"
        "联系现场人员，补充缺失的日志。复核期间请保留原始记录。涉及多个工单时，需"
        "逐一核对编号，并为每条记录附上处理说明。信息不全时，联系提交人补齐材料，"
        "再安排复核。完成后通知相关人员。"
    )
    assert len(paragraph) == 160
    content = (
        f"## 复核时限\n{paragraph}\n请区分办理场景。\n{paragraph}\n## 附录\n编写说明。"
    )
    p.locator("#file").set_input_files(
        {"name": "复核时限.md", "mimeType": "text/markdown", "buffer": content.encode()}
    )
    expect(p.locator("#doc-title")).to_have_value("复核时限")
    did = p.locator("#doc-id").input_value()
    save(p, 1)
    entry = p.locator("#documents .item").filter(has_text=did)
    publish_first(p, entry)
    p.click('[data-view="ask"]')
    p.select_option("#document-scope", did)
    p.fill("#question", "故障登记后应在多久内提交复核申请，需要附上哪些处理记录？")
    p.click("#ask")
    expect(p.locator("#run-state")).to_have_text("已完成", timeout=40000)
    claim = p.locator("#answer .claim").filter(has_text="故障登记后需在 24 小时")
    expect(claim.locator(".version-alert")).to_contain_text("2 处相同引文")
    expect(claim.locator(".source-position")).to_contain_text("第 2 行、第 4 行")
    claim.locator("summary").click()
    expect(claim.locator(".source-hit .source-line-number")).to_have_text(["2", "4"])
    expect(claim.locator(".source-line:not(.source-hit)")).to_contain_text(
        ["请区分办理场景。"]
    )
    p.click("#save-note")
    expect(p.locator("#notice")).to_contain_text("已保存笔记")
    p.click('[data-view="notes"]')
    note = p.locator("#notes details").filter(has_text="故障登记后应在多久")
    note.locator("summary").click()
    expect(note.locator(".version-alert")).to_contain_text("2 处相同引文")
    print("Repeated quote: both lines highlighted, gap excluded, note warning OK")
    p.close()


def widen_search(browser, url, errors):
    """A retry is a deliberate new offline run, never an implicit scope change."""
    p = browser.new_page()
    p.on("pageerror", lambda err: errors.append(str(err)))
    posts = []
    p.on(
        "request",
        lambda req: posts.append(req.post_data_json)
        if req.method == "POST" and req.url.endswith("/api/runs")
        else None,
    )
    p.goto(url)
    p.select_option("#document-scope", "network")
    query = "HTTP 403 权限不足怎么排查？"
    p.fill("#question", query)
    p.click("#ask")
    answer = p.locator("#answer")
    retry = answer.get_by_role("button", name="改查全部可见手册")
    expect(p.locator("#run-state")).to_have_text("已完成", timeout=40000)
    expect(answer.locator(".claim")).to_have_count(0)
    expect(retry).to_be_visible()
    expect(answer).to_contain_text("网络连接与 TLS 排查")
    assert len(posts) == 1 and posts[0]["document_ids"] == ["network"]
    retry.click()
    expect(answer.locator(".claim .quote").first).to_contain_text(
        "HTTP 403", timeout=40000
    )
    expect(p.locator("#question")).to_have_value(query)
    expect(p.locator("#document-scope")).to_have_value("")
    expect(retry).to_have_count(0)
    assert len(posts) == 2 and posts[1]["document_ids"] == []
    assert posts[1]["request_key"] != posts[0]["request_key"]
    for field in ("provider", "retrieval_mode", "question", "session_id"):
        assert posts[1][field] == posts[0][field]
    assert posts[1]["provider"] == "offline"
    answer.locator(".claim summary").first.click()
    expect(answer.locator(".source-hit").first).to_contain_text("账号角色")
    # Opening the previous failed result must not broaden a different draft.
    expect(p.locator("#runs .item")).to_have_count(2)
    p.locator("#runs .item").nth(1).get_by_role("button").click()
    expect(answer.locator(".claim")).to_have_count(0)
    expect(retry).to_have_count(0)
    p.select_option("#document-scope", "network")
    p.click("#ask")
    expect(retry).to_be_visible(timeout=40000)
    held = []
    p.route("**/api/documents", lambda route: held.append(route))
    with p.expect_request("**/api/documents"):
        retry.click()
    p.fill("#question", "刚编辑的新问题")
    held[0].continue_()
    expect(p.locator("#ask")).to_be_enabled()
    expect(retry).to_have_count(0)
    expect(p.locator("#document-scope")).to_have_value("network")
    assert len(posts) == 3
    p.close()
    print(
        "Scope: offline retry keeps the question, verifies source, ignores stale drafts"
    )


def missing_status_code(browser, url, errors):
    p = browser.new_page()
    p.on("pageerror", lambda err: errors.append(str(err)))
    p.goto(url)
    p.fill("#question", "HTTP 404 权限不足怎么排查？")
    p.click("#ask")
    answer = p.locator("#answer")
    expect(answer).to_contain_text("请核对「HTTP 404」", timeout=40000)
    expect(answer.locator(".claim")).to_have_count(0)
    expect(p.locator("#adoption-panel")).to_be_hidden()
    p.click('[data-view="analytics"]')
    p.get_by_role(
        "button", name="查看为什么没有直接回答中状态码或操作未覆盖的 1 条任务"
    ).click()
    p.locator("#metric-tasks").get_by_role("button", name="查看原任务").click()
    expect(answer).to_contain_text("请核对「HTTP 404」")
    p.fill("#question", "HTTP 403 权限不足怎么排查？")
    p.click("#ask")
    expect(answer.locator(".claim .quote")).to_contain_text("HTTP 403", timeout=40000)
    answer.locator(".claim summary").click()
    expect(answer.locator(".source-hit")).to_contain_text("账号角色")
    p.close()
    print("Uncovered code: no borrowed answer, metric drill-down and retry OK")


def weak_candidates(browser, url, errors):
    p = visit(browser, url, errors)
    p.locator("#file").set_input_files(
        {
            "name": "凭证领用.md",
            "mimeType": "text/markdown",
            "buffer": "## 领用\nBLUEVALID 凭证凭号领取。".encode(),
        }
    )
    expect(p.locator("#doc-title")).to_have_value("凭证领用")
    did = p.locator("#doc-id").input_value()
    save(p, 1)
    entry = p.locator("#documents .item").filter(has_text=did)
    publish_first(p, entry)
    p.click('[data-view="ask"]')
    p.select_option("#document-scope", did)
    p.fill("#question", "BLUEVALID 能否续期？")
    p.click("#ask")
    box = p.locator("#answer .manual-candidates")
    expect(box).to_contain_text("手动核对候选片段", timeout=40000)
    expect(p.locator("#answer")).to_contain_text("相关性不足，暂不作答")
    expect(p.locator("#answer .claim")).to_have_count(0)
    expect(p.locator("#adoption-panel")).to_be_hidden()
    expect(p.locator("#review-question")).to_contain_text("暂不作答是否合理")
    p.select_option("#verdict", "supported")
    p.click("#review")
    expect(p.locator("#review-state")).to_contain_text("已复核")
    expect(p.locator("#review-question")).to_contain_text("暂不作答是否合理")
    expect(box).not_to_contain_text("凭号领取")
    box.locator(":scope > summary").click()
    box.locator(".source-preview summary").click()
    expect(box.locator(".source-hit")).to_contain_text("凭号领取")
    p.click('[data-view="analytics"]')
    p.get_by_role(
        "button", name="查看为什么没有直接回答中有候选但依据不足的 1 条任务"
    ).click()
    detail = p.locator("#metric-tasks")
    expect(detail).to_contain_text("BLUEVALID 能否续期")
    detail.get_by_role("button", name="查看原任务").click()
    expect(box).to_be_visible()
    p.fill("#question", "哪里能领到 ZXCQMMX？")
    p.click("#ask")
    expect(p.locator("#answer")).to_contain_text("没有检索到相关资料", timeout=40000)
    expect(box).to_have_count(0)
    expect(p.locator("#review-question")).to_contain_text("暂不作答是否合理")
    p.fill("#question", "报错了怎么办")
    p.click("#ask")
    expect(p.locator("#review-question")).to_contain_text("追问能否补齐", timeout=40000)
    expect(box).to_have_count(0)
    print("Low score: inspect source without an answer, dashboard and no match OK")
    p.close()


def pdf_errors(browser, url, errors):
    p = visit(browser, url, errors)
    p.set_viewport_size({"width": 375, "height": 830})
    source = browser.new_page()
    source.set_content("<p> </p>")
    blank = source.pdf()
    source.set_content(
        '<div style="break-after:page;height:10px"></div><p>page two</p>'
    )
    mixed = source.pdf()
    source.close()
    p.fill("#doc-content", "保留我刚写的内容")

    def choose(raw):
        p.locator("#file").set_input_files(
            {"name": "混合.pdf", "mimeType": "application/pdf", "buffer": raw}
        )

    for data, message in [(blank, "扫描件"), (b"not a PDF", "无法完整读取")]:
        choose(data)
        expect(p.locator("#notice")).to_contain_text(message, timeout=12000)
        expect(p.locator("#doc-content")).to_have_value("保留我刚写的内容")
        expect(p.locator("#stage")).to_be_enabled()
    choose(mixed)
    expect(p.locator("#pdf-warning")).to_contain_text("第 1 页")
    expect(p.locator("#pdf-preview")).to_contain_text("第 2 页")
    assert p.evaluate("document.documentElement.scrollWidth<=innerWidth")
    p.click("#accept-pdf")  # Playwright dismisses the unsaved-content confirmation
    expect(p.locator("#doc-content")).to_have_value("保留我刚写的内容")
    p.click("#cancel-pdf")
    expect(p.locator("#pdf-review")).to_be_hidden()
    expect(p.locator("#stage")).to_be_enabled()
    p.close()
    print("Blank, invalid, mixed pages, 375px, unsaved edits and cancel OK")


def superseded_file(browser, url, errors):
    """Delay loading PDF.js until another choice has replaced its input."""
    p = visit(browser, url, errors)
    p.evaluate("""() => {
        const read = File.prototype.arrayBuffer;
        File.prototype.arrayBuffer = function () {
          if (this.name !== "slow.pdf") return read.call(this);
          document.querySelector("#file").dataset.reading = "paused";
          return new Promise(resolve => {
            window.continueRead = async () => {
              resolve(await read.call(this));
              await new Promise(requestAnimationFrame);
            };
          });
        };
    }""")
    p.locator("#file").set_input_files(
        {
            "name": "slow.pdf",
            "mimeType": "application/pdf",
            "buffer": b"invalid old choice",
        }
    )
    expect(p.locator("#file")).to_have_attribute("data-reading", "paused")
    p.locator("#file").set_input_files(
        {"name": "latest.txt", "mimeType": "text/plain", "buffer": b"keep this draft"}
    )
    expect(p.locator("#doc-title")).to_have_value("latest")
    p.evaluate("window.continueRead()")
    expect(p.locator("#doc-content")).to_have_value("keep this draft")
    expect(p.locator("#pdf-review")).to_be_hidden()
    expect(p.locator("#notice")).to_be_hidden()
    expect(p.locator("#stage")).to_be_enabled()
    p.close()
    print("Late PDF read cannot overwrite the next text file")


def publication_changes(browser, url, errors):
    p = visit(browser, url, errors)
    p.fill("#doc-id", "replace-scanner")
    p.fill("#doc-title", "扫码器换货说明")
    p.fill("#doc-content", "第一版，已核对")
    save(p, 1)
    card = p.locator("#documents .item").filter(has_text="replace-scanner")
    publish_first(p, card)
    p.fill("#doc-title", "扫码器换货时限说明")
    p.fill("#doc-content", "仍等确认的草稿")
    save(p, 2)
    expect(card).to_contain_text("当前发布标题 · 扫码器换货说明")
    other = visit(browser, url, errors)
    other_card = other.locator("#documents .item").filter(has_text="replace-scanner")
    other.once("dialog", lambda d: d.accept())
    other_card.get_by_role("button", name="退役", exact=True).click()
    expect(other_card).to_contain_text("已退役")
    p.once("dialog", lambda d: d.accept())
    with p.expect_response(
        lambda r: r.url.endswith("/replace-scanner/publish")
    ) as response:
        card.get_by_role("button", name="发布 r2", exact=True).click()
    assert response.value.status == 409
    expect(card.get_by_role("alert")).to_contain_text("此次操作未生效")
    path = url + "api/documents/replace-scanner"
    assert p.request.get(path).json()["retired"]
    p.click("#refresh-docs")
    expect(card).to_contain_text("已退役")
    card.locator(".publication-log summary").click()
    expect(card.locator(".publication-log li")).to_have_count(2)
    expect(card.locator(".publication-log li").first).to_contain_text(
        "退役 · r1 → 已退役"
    )
    restore = card.get_by_role("button", name="恢复并发布 r2")
    p.once("dialog", lambda d: d.dismiss())
    restore.click()
    assert p.request.get(path).json()["retired"]
    p.once("dialog", lambda d: d.accept())
    restore.click()
    expect(card).to_contain_text("已发布 r2")
    card.locator("select").select_option("1")
    p.once("dialog", lambda d: d.accept())
    card.get_by_role("button", name="回滚至 r1").click()
    expect(card).to_contain_text("已发布 r1")
    card.locator(".publication-log summary").click()
    items = card.locator(".publication-log li")
    expect(items).to_have_count(4)
    expect(items.first).to_contain_text("回滚 · r2 → r1")
    expect(items.nth(1)).to_contain_text("恢复 · 已退役 → r2")
    # The same r1 is live again. A very old r1 state must still fail.
    old = p.request.post(
        path + "/retire",
        headers={"X-Insight-Local": "1"},
        data={"expected_active": 1, "expected_publication": 1},
    )
    assert old.status == 409
    assert not p.request.get(path).json()["retired"]
    p.close()
    other.close()
    print(
        "Stale publication and retirement rejected; explicit restore and rollback recorded"
    )


def release_review(browser, url, errors):
    p = visit(browser, url, errors)
    p.fill("#doc-id", "oncall")
    p.fill("#doc-title", "客服响应时限")
    p.fill("#doc-source", "支持一组")
    p.fill("#doc-content", "需在 30 分钟内回复。\n标记工单状态。")
    save(p, 1)
    card = p.locator("#documents .item").filter(has_text="oncall")
    publish_first(p, card)
    p.fill("#doc-title", "首响规范")
    p.fill("#doc-content", "需在 15 分钟内回复。\n标记工单状态。")
    save(p, 2)
    p.fill("#doc-source", "支持二组")
    p.fill("#doc-content", "需在 15 分钟内回复。\n复核工单状态。")
    save(p, 3)
    sent = []
    p.on("request", lambda r: sent.append(r.url) if r.method == "POST" else None)
    current = card.get_by_role("button", name="与发布版比较")
    expect(current).to_be_visible()
    expect(p.locator("#notice")).to_contain_text("已保存 r3 草稿")
    search = p.locator("#manual-search")
    status = p.locator("#manual-status")
    search.fill("客服响应")
    status.select_option("pending")
    expect(card).to_be_visible()
    expect(p.locator("#documents .item:visible")).to_have_count(1)
    search.fill("首响")
    expect(card).to_be_visible()
    search.fill("ＯＮＣＡＬＬ")
    expect(card).to_be_visible()
    p.click("#refresh-docs")
    expect(search).to_have_value("ＯＮＣＡＬＬ")
    expect(card).to_be_visible()
    current.click()
    change = card.locator(".publication-compare")
    expect(change).to_contain_text("发布版 r1")
    expect(change).to_contain_text("选中 r3")
    expect(change).not_to_contain_text("末尾无换行")
    for value in [
        "30 分钟",
        "15 分钟",
        "复核工单状态",
        "标题 · 客服响应时限",
        "来源 · 支持二组",
    ]:
        expect(change).to_contain_text(value)
    card.get_by_role("button", name="与前版比较").click()
    expect(change).to_contain_text("前版 r2")
    expect(change).not_to_contain_text("30 分钟")
    card.locator("select").select_option("2")
    expect(change).to_be_hidden()
    expect(card.get_by_role("button", name="与前版比较")).to_be_hidden()
    current.click()
    expect(change).to_contain_text("选中 r2")
    p.set_viewport_size({"width": 375, "height": 820})
    assert p.evaluate("document.documentElement.scrollWidth<=innerWidth")
    search.fill("找不到的名称")
    expect(p.locator("#manual-count")).to_contain_text("没有匹配")
    expect(card).to_be_hidden()
    p.locator("#preview").get_by_role("button", name="在版本列表中查看").click()
    expect(card).to_be_visible()
    expect(search).to_have_value("")
    expect(status).to_have_value("all")
    expect(card.locator("select")).to_have_value("3")
    expect(p.locator("#doc-content")).to_have_value(
        "需在 15 分钟内回复。\n复核工单状态。"
    )
    assert not sent, sent
    assert p.request.get(url + "api/documents/oncall").json()["active_revision"] == 1
    p.close()
    print("Published r1 vs selected r3, r2 diff, manual filters and 375px OK")


def team_revisions(browser, root, errors):
    directory = Directory(root)
    keys = [
        directory.grant("anna", "support", "editor"),
        directory.grant("ben", "support", "reader"),
        directory.grant("carl", "finance", "reader"),
    ]
    with server(create_app(team_root=root)) as url:

        def login(key):
            p = browser.new_page()
            p.on("pageerror", lambda err: errors.append(str(err)))
            p.goto(url)
            p.fill("#access-key", key)
            p.click("#enter")
            p.click('[data-view="library"]')
            return p

        editor = login(keys[0])
        editor.fill("#doc-id", "dept-policy")
        editor.fill("#doc-title", "部门手册")
        editor.fill("#doc-content", "部门正式答复")
        save(editor, 1)
        card = editor.locator("#documents .item").filter(has_text="dept-policy")
        publish_first(editor, card)
        editor.fill("#doc-content", "未发布草稿")
        save(editor, 2)
        reader = login(keys[1])
        expect(reader.locator("#doc-editor")).to_be_hidden()
        expect(reader.locator("#manual-status")).to_be_hidden()
        reader.fill("#manual-search", "dept-policy")
        seen = reader.locator("#documents .item").filter(has_text="部门手册")
        seen.locator("summary").click()
        expect(seen.locator("pre")).to_have_text("部门正式答复")
        expect(seen).not_to_contain_text("未发布草稿")
        expect(seen).not_to_contain_text("r2")
        reader.fill("#manual-search", "未发布草稿")
        expect(reader.locator("#manual-count")).to_contain_text("没有匹配")
        reader.fill("#manual-search", "部门手册")
        other = login(keys[2])
        with other.expect_response(
            lambda r: r.url.endswith("/api/documents")
        ) as response:
            other.click("#refresh-docs")
        assert "dept-policy" not in response.value.text()
        expect(other.locator("#documents")).not_to_contain_text("部门手册")
        # A wider search is still limited to this account's department.
        other.click('[data-view="ask"]')
        other.select_option("#document-scope", "network")
        other.fill("#question", "HTTP 403 权限不足怎么排查？")
        other.click("#ask")
        widen = other.get_by_role("button", name="改查全部可见手册")
        expect(widen).to_be_visible(timeout=40000)
        widen.click()
        expect(other.locator("#answer .claim .quote").first).to_contain_text(
            "HTTP 403", timeout=40000
        )
        expect(other.locator("#document-scope")).not_to_contain_text("部门手册")
        expect(other.locator("#answer")).not_to_contain_text("部门正式答复")
        expect(widen).to_have_count(0)
        expect(reader.locator(".publication-log")).to_have_count(0)
        editor.once("dialog", lambda d: d.accept())
        card.get_by_role("button", name="退役").click()
        expect(card).to_contain_text("已退役")
        reader.click("#refresh-docs")
        expect(seen).to_have_count(0)
        for p in (editor, reader, other):
            p.close()
    print("Team: active body only, draft and department isolation, retired hidden")


def guide_check(browser, url, errors):
    p = visit(browser, url, errors)
    p.locator("#file").set_input_files(
        Path(__file__).parents[1] / "docs" / "TEAM_ACCESS.md"
    )
    expect(p.locator("#doc-content")).to_have_value(re.compile("不能调用在线 DeepSeek"))
    p.fill("#doc-id", "team")
    p.fill("#doc-title", "团队工作台")
    save(p, 1)
    publish_first(p, p.locator('[data-manual-id="team"]'))
    p.click('[data-view="ask"]')
    p.select_option("#document-scope", "team")
    p.fill("#question", "团队模式可以调用在线 DeepSeek 吗？")
    p.click("#ask")
    claim = p.locator("#answer .claim").filter(has_text="不能调用在线 DeepSeek")
    expect(claim.locator(".quote")).to_contain_text("离线问答", timeout=40000)
    claim.locator("summary").click()
    expect(claim.locator(".source-hit").first).to_contain_text("不能调用在线 DeepSeek")
    exported = p.request.get(
        url.rstrip("/") + p.locator("#export").get_attribute("href")
    )
    assert exported.ok and "不能调用在线 DeepSeek" in exported.text()
    p.close()
    print("Team guide: import, publish, scoped answer, matching source and export OK")


def quantity_check(browser, url, errors):
    p = visit(browser, url, errors)
    p.fill("#doc-id", "equipment")
    p.fill("#doc-title", "机房设备")
    p.fill("#doc-content", "每间机房最多能容纳二十台交换机。服务器必须登记。")
    save(p, 1)
    publish_first(p, p.locator('[data-manual-id="equipment"]'))
    p.click('[data-view="ask"]')
    p.select_option("#document-scope", "")
    p.fill("#question", "每间机房最多能容纳多少台服务器？")
    p.click("#ask")
    answer = p.locator("#answer")
    expect(answer).to_contain_text(
        "没有找到同时符合所问对象和单位的数值", timeout=40000
    )
    expect(answer.locator(".claim")).to_have_count(0)
    expect(p.locator("#adoption-panel")).to_be_hidden()
    p.click('[data-view="analytics"]')
    p.get_by_role(
        "button", name="查看为什么没有直接回答中数值依据不足的 1 条任务"
    ).click()
    p.locator("#metric-tasks").get_by_role("button", name="查看原任务").click()
    expect(answer).to_contain_text("没有找到同时符合所问对象和单位的数值")
    p.select_option("#document-scope", "equipment")
    p.fill("#question", "每间机房最多能容纳多少台交换机？")
    p.click("#ask")
    expect(answer.locator(".claim .quote")).to_contain_text(
        "二十台交换机", timeout=40000
    )
    answer.locator(".claim summary").click()
    expect(answer.locator(".source-hit")).to_contain_text("二十台交换机")
    p.close()
    print("Quantity: wrong object rejected, metric drill-down and cited retry OK")


def review_check(browser, url, errors):
    """Optional real Qwen invocation, synthetic data only."""
    p = visit(browser, url, errors)
    p.fill("#doc-id", "tickets")
    p.fill("#doc-title", "场馆入场券")
    p.fill("#doc-content", "入场券遗失后，请携带身份证到服务台补办。")
    save(p, 1)
    publish_first(p, p.locator('[data-manual-id="tickets"]'))
    p.click('[data-view="ask"]')
    p.set_viewport_size({"width": 375, "height": 812})
    p.fill("#question", "入场券遗失补办的手续费是多少？")
    p.click("#ask")
    expect(p.locator("#answer")).to_contain_text(
        "没有明确覆盖所问日期或收费条件", timeout=40000
    )
    expect(p.locator(".local-review")).to_have_count(0)
    expect(p.locator("#answer .claim")).to_have_count(0)
    for query, expected in [
        ("入场券遗失补办需要预约吗？", "模型认为摘录不足以回答原问题"),
        ("入场券找不到了怎么处理？", "服务台"),
    ]:
        p.fill("#question", query)
        p.click("#ask")
        expect(p.locator("#answer .original-question")).to_have_text(
            query, timeout=40000
        )
        check = p.get_by_role("button", name="用本机模型复核")
        expect(check).to_be_visible(timeout=40000)
        expect(p.locator("#answer .claim .quote")).to_contain_text("服务台")
        check.click()
        expect(p.locator(".local-review [role=status]")).to_contain_text(
            expected, timeout=100000
        )
        expect(check).to_be_enabled()
        exported = p.request.get(
            url.rstrip("/") + p.locator("#export").get_attribute("href")
        )
        assert exported.ok and query in exported.text()
        assert "模型认为" not in exported.text() and "模型在第" not in exported.text()
    p.close()
    print("Local review: unsupported fee, lost ticket source and unchanged export OK")


def main():
    cli = argparse.ArgumentParser()
    cli.add_argument("--executable")
    cli.add_argument(
        "--review-only",
        action="store_true",
        help="只跑两条真实本机 Ollama 复核，需事先备好 qwen3.5:4b",
    )
    args = cli.parse_args()
    errors = []
    with (
        tempfile.TemporaryDirectory() as tmp,
        server(
            create_app(Path(tmp) / "db.sqlite", local_review=args.review_only)
        ) as url,
        sync_playwright() as pw,
    ):
        browser = pw.chromium.launch(executable_path=args.executable, headless=True)
        if args.review_only:
            review_check(browser, url, errors)
            browser.close()
            assert not errors, errors
            return
        with server(create_app(Path(tmp) / "scope.sqlite")) as scope_url:
            widen_search(browser, scope_url, errors)
        drafts(browser, url, errors)
        publication_changes(browser, url, errors)
        release_review(browser, url, errors)
        pdf_errors(browser, url, errors)
        superseded_file(browser, url, errors)
        pdf_input(browser, url, errors)
        duplicate_quotes(browser, url, errors)
        weak_candidates(browser, url, errors)
        missing_status_code(browser, url, errors)
        guide_check(browser, url, errors)
        quantity_check(browser, url, errors)
        team_revisions(browser, Path(tmp) / "departments", errors)
        browser.close()
    assert not errors, errors


if __name__ == "__main__":
    main()
