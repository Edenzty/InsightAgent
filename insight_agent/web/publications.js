"use strict";

// The content revision and the publication state can change independently.
const publicationPanel = (() => {
  const labels = {publish:"发布", retire:"退役", restore:"恢复", rollback:"回滚"};
  const time = new Intl.DateTimeFormat("zh-CN", {
    timeZone:"Asia/Shanghai", dateStyle:"short", timeStyle:"medium",
  });
  const rev = value => value == null ? "未发布" : "r" + value;

  function history(doc, path) {
    const details = element("details", undefined, "publication-log");
    const events = element("ol");
    const summary = element("summary", "发布记录 · " + doc.publication_version);
    details.append(summary, element("small", "北京时间 · 仅列出启用记录后的变更"), events);
    const more = button("更早的记录", read);
    details.append(more);
    let cursor = null, loading = false;
    async function read() {
      if (loading) return;
      loading = true;
      more.hidden = true;
      try {
        const page = await api(path + "/publications" + (cursor ? "?before=" + cursor : ""));
        if (locked || !details.isConnected) return;
        if (!cursor && page.items[0]?.version !== doc.publication_version) {
          events.replaceChildren(element("li", "发布状态已变化，请刷新列表。"));
          return;
        }
        for (const event of page.items) {
          const item = element("li");
          const from = event.action === "restore" ? "已退役" : rev(event.before_revision);
          const to = event.action === "retire" ? "已退役" : rev(event.after_revision);
          item.append(element("span", labels[event.action] + " · " + from + " → " + to),
            element("small", time.format(new Date(event.changed_at))));
          events.append(item);
        }
        cursor = page.next_before;
        more.textContent = "更早的记录";
        more.hidden = !cursor;
      } catch (error) {
        more.textContent = "重试读取";
        more.hidden = false;
        throw error;
      } finally {
        loading = false;
      }
    }
    details.ontoggle = () => {
      if (details.open && !events.childElementCount) action(read);
    };
    return details;
  }

  function render(doc) {
    const path = "/api/documents/" + encodeURIComponent(doc.id);
    const card = element("div", undefined, "item manual-card");
    const title = doc.latest_title || doc.title;
    const status = doc.retired ? "已退役" : doc.active_revision === null ? "未发布" : "已发布 " + rev(doc.active_revision);
    card.append(element("strong", title), element("small", doc.id + " · " + status + " · 最新修订 " + rev(doc.latest_revision)));
    if (doc.title !== title && doc.active_revision !== null && !doc.retired) {
      card.append(element("small", "当前发布标题 · " + doc.title));
    }
    const row = element("div", undefined, "row"), select = element("select");
    select.setAttribute("aria-label", title + " 修订");
    for (let i = doc.latest_revision; i >= 1; i--) {
      select.add(new Option("修订 r" + i, i));
    }
    const diff = element("div", undefined, "doc-compare publication-compare"), error = element("p", undefined, "publication-warning");
    error.hidden = true;
    error.setAttribute("role","alert");
    const publish = button("", () => update(false), "primary");
    const retire = button("退役", () => update(true));
    retire.disabled = doc.retired || doc.active_revision === null;

    async function update(removing) {
      const target = Number(select.value);
      const operation = removing ? "退役 " + rev(doc.active_revision) : publish.textContent;
      if ((removing || doc.retired || doc.active_revision !== null) &&
          !confirm("手册 " + doc.id + " 将" + operation + "。这会改变后续问答可用的资料，继续吗？")) return;
      error.hidden = true;
      const body = {expected_active:doc.active_revision, expected_publication:doc.publication_version};
      if (!removing) body.revision = target;
      try {
        await api(path + (removing ? "/retire" : "/publish"), body);
      } catch (e) {
        if (!locked && card.isConnected) {
          error.textContent = e.message;
          error.hidden = false;
        }
        throw e;
      }
      if (locked) return;
      changed();
      await documents();
      if (!locked) notice("手册 " + doc.id + " · " + operation + " 成功。");
    }

    let comparison = 0;
    function hideChanges() {
      comparison++;
      diff.hidden = true;
      diff.replaceChildren();
    }
    async function inspect(againstPublished) {
      hideChanges();
      const serial = comparison, to = Number(select.value);
      const from = againstPublished ? doc.active_revision : to - 1;
      const [previous, proposed] = await Promise.all(
        [from, to].map(n => api(path + "/revisions/" + n))
      );
      if (locked || !card.isConnected || serial !== comparison) return;
      if (againstPublished && [previous, proposed].some(entry => entry.publication_version !== doc.publication_version)) {
        error.textContent = "发布版已有变化，请刷新后重新对照。";
        error.hidden = false;
        return;
      }
      drawRevisionDelta(diff, previous, proposed, (againstPublished ? "发布版 " : "前版 ") + rev(from), "选中 " + rev(to));
      diff.append(button("收起对照", () => {
        hideChanges();
        (againstPublished ? compareLive : compare).focus();
      }));
      diff.hidden = false;
    }
    const compareLive = button("与发布版比较", () => inspect(true));
    const compare = button("与前版比较", () => inspect(false));
    select.onchange = () => {
      const to = Number(select.value);
      const current = !doc.retired && to === doc.active_revision;
      publish.textContent = (doc.retired ? "恢复并发布 " : current ? "已发布 " :
        to < doc.active_revision ? "回滚至 " : "发布 ") + rev(to);
      publish.disabled = current;
      compareLive.hidden = !!doc.retired || doc.active_revision === null || current;
      compare.hidden = to < 2 || (!compareLive.hidden && doc.active_revision === to-1);
      hideChanges();
    };
    select.onchange();
    row.append(select, button("载入修订", () => manualEditor.openRevision(doc.id, Number(select.value))),
      publish, retire, compareLive, compare);
    card.append(row, error, diff);
    if (doc.publication_version) card.append(history(doc, path));
    return card;
  }
  const normalize = value => value.normalize("NFKC").trim().toLowerCase();
  function index(card, doc) {
    card.dataset.manualId = doc.id;
    card.dataset.search = normalize([doc.id, doc.title, doc.latest_title || ""].join(" "));
    card.dataset.state = doc.retired ? "retired" : doc.active_revision === null ? "draft" :
      doc.latest_revision === doc.active_revision ? "current" : "pending";
    return card;
  }

  function filter() {
    const query = normalize($("manual-search").value);
    const status = $("manual-status");
    const state = status.hidden ? "all" : status.value;
    const cards = $("documents").children;
    let matches = 0;
    for (const card of cards) {
      card.hidden = (state !== "all" && state !== card.dataset.state) || !card.dataset.search.includes(query);
      if (!card.hidden) matches++;
    }
    $("manual-count").textContent = !cards.length ? "暂无可查看的手册" :
      matches ? "显示 " + matches + " / " + cards.length + " 份手册" : "没有匹配的手册，请调整筛选。";
    $("manual-clear").hidden = !query && state === "all";
  }

  function reset() {
    $("manual-search").value = "";
    $("manual-status").value = "all";
    filter();
  }

  function bind() {
    $("manual-search").oninput = filter;
    $("manual-status").onchange = filter;
    $("manual-clear").onclick = () => { reset(); $("manual-search").focus(); };
  }

  function jump(id, revision) {
    const card = Array.from($("documents").children).find(c => c.dataset.manualId === id);
    if (!card) throw Error("请刷新版本列表后重试。");
    if (card.hidden) reset();
    const select = card.querySelector("select");
    select.value = String(revision);
    select.onchange();
    select.focus({preventScroll:true});
    card.scrollIntoView({block:"center"});
  }

  return {render, bind, index, filter, jump};
})();
