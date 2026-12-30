"use strict";

// Keep the comparison local. A large rewrite falls back to the full saved text.
function revisionDelta(saved, draft, library) {
  const normalize = text => text.replace(/\r\n?/g, "\n");
  const before = normalize(saved), after = normalize(draft);
  if (before === after) return {same: true};
  if (!library?.structuredPatch || Math.max(before.length, after.length) > 200000 ||
      before.split("\n", 6001).length > 6000 || after.split("\n", 6001).length > 6000) {
    return null;
  }
  const result = library.structuredPatch("saved", "draft", before, after, "", "",
    {context: 1, maxEditLength: 300, timeout: 100});
  return result?.hunks.length ? result : null;
}

function drawRevisionDelta(box, original, updated, beforeLabel, afterLabel) {
  box.replaceChildren(element("strong", "− " + beforeLabel + "　＋ " + afterLabel));
  for (const [name, key] of [["标题", "title"], ["来源", "source"]]) {
    if (original[key] === updated[key]) continue;
    box.append(element("div", "− " + name + " · " + (original[key] || "（空）"), "remove"),
      element("div", "+ " + name + " · " + (updated[key] || "（空）"), "insert"));
  }
  const patch = revisionDelta(original.content, updated.content, window.Diff);
  if (patch?.same) {
    box.append(element("p", "正文相同（忽略换行格式）。"));
    return;
  }
  const view = element("div", undefined, "change-list");
  view.tabIndex = 0;
  if (!patch) {
    box.append(element("p", "逐行对照不可用。请依次核对下方两份全文。"));
    view.append(element("div", beforeLabel, "change-head"), element("pre", original.content),
      element("div", afterLabel, "change-head"), element("pre", updated.content));
  } else {
    let added = 0, removed = 0;
    const sameEnding = /[\r\n]$/.test(original.content) === /[\r\n]$/.test(updated.content);
    for (const part of patch.hunks) {
      view.append(element("div", beforeLabel + " 第 " + part.oldStart + " 行 · " +
        afterLabel + " 第 " + part.newStart + " 行", "change-head"));
      for (const line of part.lines) {
        if (sameEnding && line.startsWith("\\")) continue;
        const style = line.startsWith("+") ? "insert" : line.startsWith("-") ? "remove" : "";
        if (style === "insert") added++;
        if (style === "remove") removed++;
        view.append(element("div", line.startsWith("\\") ? "（末尾无换行）" : line, style));
      }
    }
    box.append(element("div", "正文新增 " + added + " 行，删除 " + removed + " 行"));
  }
  box.append(view);
}

// Refreshing the list must not silently advance an editor's base revision.
const manualEditor = (() => {
  let base = null, known = [], freshId, dirty = false, saving = false;
  let fileGeneration = 0;
  const generateId = () => "manual-" + crypto.randomUUID().slice(0, 12);
  const fields = ["doc-id", "doc-title", "doc-source", "doc-content"];

  let reviewGeneration = 0;

  function clearReview() {
    reviewGeneration++;
    $("doc-compare").hidden = true;
    $("doc-compare").replaceChildren();
  }

  function reviewReady() {
    if (saving || locked) return false;
    if ($("stage").disabled) throw Error("请先完成或取消文件读取。");
    return true;
  }

  const revisionPath = (id, rev) =>
    "/api/documents/" + encodeURIComponent(id) + "/revisions/" + rev;

  async function openRevision(id, revision) {
    if (!reviewReady() || (dirty && !confirm("载入这份修订会替换尚未保存的内容，继续吗？"))) return;
    clearReview();
    const ticket = reviewGeneration;
    const entry = await api(revisionPath(id, revision));
    // Typing, a newer load or selecting a file supersedes this response.
    if (locked || ticket !== reviewGeneration) return;
    const target = known.find(d => d.id === id);
    if (!target) return;
    target.latest_revision = Math.max(entry.latest_revision, target.latest_revision);
    base = {id, revision};
    $("doc-title").value = entry.title;
    $("doc-source").value = entry.source;
    $("doc-content").value = entry.content;
    $("preview").replaceChildren();
    dirty = false;
    showTarget();
    $("doc-content").focus();
    notice("已载入 " + entry.title + " · r" + revision + "。编辑后可单独保存草稿。");
  }

  async function compare() {
    if (!base || !reviewReady()) return;
    clearReview();
    const ticket = reviewGeneration;
    const {id, revision} = base;
    const head = known.find(d => d.id === id)?.latest_revision;
    if (!head) throw Error("请刷新手册列表。");
    const latest = await api(revisionPath(id, head));
    if (locked || ticket !== reviewGeneration) return;
    if (latest.latest_revision !== head) {
      await documents();
      throw Error("刚刚又有新修订，请再次对照。原稿已保留。");
    }
    const box = $("doc-compare");
    drawRevisionDelta(box, latest, {
      title:$("doc-title").value, source:$("doc-source").value, content:$("doc-content").value,
    }, "已保存 r" + head, "编辑区");
    const controls = element("div", undefined, "row");
    if (head !== revision) {
      box.append(element("p", "保留此稿只更新基准，不会合并或保存。请补齐要保留的改动，再生成草稿。"));
      controls.append(button("保留此稿，基于 r" + head, () => {
        if (ticket !== reviewGeneration || locked) return;
        base = {id, revision: head};
        dirty = true;
        clearReview();
        showTarget();
        $("doc-content").focus();
        notice("已改为基于 r" + head + "，仍需手动保存。");
      }, "primary"));
      controls.append(button("载入 r" + head, () => openRevision(id, head)));
    }
    controls.append(button("收起对照", () => {
      clearReview();
      $("review-draft").focus();
    }));
    box.append(controls);
    box.hidden = false;
    box.focus();
  }

  function showTarget() {
    $("review-draft").hidden = !base;
    const select = $("doc-target");
    select.replaceChildren(new Option("新建独立手册", ""));
    for (const doc of known) {
      const title = (doc.latest_title || doc.title) + " · " + doc.id + " · r" + doc.latest_revision;
      select.add(new Option(title + (doc.retired ? " · 已退役" : ""), doc.id));
    }
    const current = base && known.find(d => d.id === base.id);
    const stale = base && current?.latest_revision !== base.revision;
    if (base) select.value = base.id;
    $("doc-id").readOnly = !!base;
    $("doc-id").value = base?.id ?? freshId;
    const hint = $("target-hint");
    hint.classList.toggle("conflict", !!stale);
    hint.textContent = stale
      ? "此稿基于 r" + base.revision + "，手册已有更新。请点「与最新版对照」核对差异，或另存为新手册。"
      : base ? "将基于 r" + base.revision + " 追加草稿，已发布版本保持不变。"
             : "独立保存。要更新旧手册，请在上方选择对应的编号。";
    if (stale) {
      const keep = new Option("待核对 · " + base.id + " · r" + base.revision, "!");
      keep.disabled = true;
      select.add(keep);
      select.value = "!";
    }
  }

  function refresh(docs) {
    if (base && known.find(d => d.id === base.id)?.latest_revision !==
        docs.find(d => d.id === base.id)?.latest_revision) clearReview();
    known = docs;
    showTarget();
  }

  function changeTarget() {
    clearReview();
    const next = known.find(d => d.id === $("doc-target").value);
    base = next ? { id: next.id, revision: next.latest_revision } : null;
    if (!base) freshId = generateId();
    $("preview").replaceChildren();
    showTarget();
  }

  function putFile(draft) {
    if (dirty && !confirm("替换编辑区里尚未保存的内容？")) return false;
    clearReview();
    base = null;
    freshId = generateId();
    $("doc-title").value = draft.title;
    $("doc-content").value = draft.content;
    $("doc-source").value = draft.source;
    $("preview").replaceChildren();
    dirty = true;
    showTarget();
    return true;
  }

  async function stage() {
    if (saving || locked) return;
    const doc = {
      id: $("doc-id").value.trim(),
      title: $("doc-title").value,
      content: $("doc-content").value,
      source: $("doc-source").value,
      expected_latest: base?.revision ?? 0,
    };
    if (!/^[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}$/.test(doc.id)) {
      throw new Error("编号请用 1 至 64 位字母、数字、下划线或短横线，以字母或数字开头。");
    }
    if (!doc.title.trim() || !doc.content.trim() || [...doc.title].length > 120 ||
        [...doc.content].length > 100000 || [...doc.source].length > 300) {
      throw new Error("请核对标题、来源与正文。标题最多 120 字，来源最多 300 字，正文限 10 万字且不能为空。");
    }
    clearReview();
    saving = true;
    const controls = [...fields, "doc-target", "file"].map($);
    controls.forEach(el => el.disabled = true);
    try {
      $("preview").replaceChildren();
      const r = await api("/api/documents", doc);
      if (locked) return;
      dirty = false;
      base = { id: doc.id, revision: r.revision };
      notice(r.unchanged ? "内容未变化，仍为 r" + r.revision + "。" :
        "已保存 r" + r.revision + " 草稿。发布需单独操作，当前问答使用的资料没有变化。");
      $("preview").append(element("p", "修订 r" + r.revision +
        (r.unchanged ? " · 内容未变化" : " · 尚未发布")));
      $("preview").append(button("在版本列表中查看", () => publicationPanel.jump(doc.id, r.revision)));
      if (r.preview) {
        const box = element("div");
        evidence(r.preview, box);
        $("preview").append(box);
      }
      await documents();
    } catch (error) {
      if (!locked && error.message === errors.latest_revision_changed) await documents();
      throw error;
    } finally {
      saving = false;
      controls.forEach(el => el.disabled = false);
    }
  }

  let reader = null, timer = null, pending = null;

  function resetImport() {
    clearReview();
    fileGeneration++;
    clearTimeout(timer);
    reader?.abort();
    reader = pending = null;
    $("pdf-review").hidden = true;
    $("pdf-status").textContent = "";
    $("pdf-preview").textContent = "";
    $("pdf-warning").textContent = "";
    $("accept-pdf").hidden = true;
    $("stage").disabled = saving;
  }

  async function readFile() {
    const file = $("file").files[0];
    $("file").value = "";
    if (!file || locked || saving) return;
    resetImport();
    $("notice").hidden = true;
    const generation = fileGeneration;
    const title = file.name.replace(/\.(md|txt|pdf)$/i, "");
    const draft = {title:[...title].slice(0,120).join(""), source:"local-file:"+file.name};
    const isPdf = /\.pdf$/i.test(file.name);
    $("stage").disabled = true;
    try {
      if (!isPdf) {
        if (file.size > 300000 || !/\.(md|txt)$/i.test(file.name)) {
          throw Error("请选择 PDF 或不超过 300 KB 的 Markdown、TXT 文件。");
        }
        const bytes = await file.arrayBuffer();
        if (locked || generation !== fileGeneration) return;
        const content = new TextDecoder("utf-8", {fatal:true}).decode(bytes);
        if (!content.trim() || [...content].length > 100000) throw Error("文件内容为空或超过 10 万字，已保留原稿。");
        putFile({...draft, content});
        resetImport();
        return;
      }
      const status = $("pdf-status");
      $("pdf-review").hidden = false;
      status.textContent = "本地读取 " + file.name + "…";
      reader = new AbortController();
      const {signal} = reader;
      timer = setTimeout(() => {
        if (locked || generation !== fileGeneration) return;
        resetImport();
        notice("读取超时，请拆分 PDF。原稿已保留。", true);
      }, 30000);
      const pdf = await import("./manual_pdf.mjs");
      signal.throwIfAborted();
      const result = await pdf.readPdf(file,signal,(page,total) => {
        if (!signal.aborted) status.textContent = "正在提取第 " + page + " 页，共 " + total + " 页";
      });
      if (locked || signal.aborted || generation !== fileGeneration) return;
      clearTimeout(timer);
      pending = {...draft,content:result.content};
      status.textContent = file.name + " · 已读取 " + (result.total-result.missing.length) +
        " / " + result.total + " 页 · " + [...result.content].length + " 字";
      $("pdf-warning").textContent = result.missing.length
        ? "第 " + result.missing.join("、") + " 页无可提取文字，已跳过。继续只使用其余页。"
        : "页码按文件顺序标注。请对照原件核对表格、分栏和数字。";
      $("pdf-preview").textContent = result.content;
      $("accept-pdf").textContent = result.missing.length ? "仅填入已读取的页" : "填入编辑区";
      $("accept-pdf").hidden = false;
    } catch (error) {
      if (locked || generation !== fileGeneration) return;
      resetImport();
      notice(error instanceof TypeError ? (isPdf ? "PDF 组件不可用，请刷新后重试。" : "请使用 UTF-8 编码的文本。") : error.message, true);
    }
  }

  function bind() {
    freshId = generateId();
    showTarget();
    for (const id of fields) $(id).oninput = () => {
      clearReview();
      dirty = true;
      if (id === "doc-id" && !base) freshId = $("doc-id").value;
      $("preview").replaceChildren();
    };
    $("doc-target").onchange = changeTarget;
    $("file").onchange = readFile;
    $("accept-pdf").onclick = () => {
      if (pending && !locked && putFile(pending)) resetImport();
    };
    $("cancel-pdf").onclick = resetImport;
    $("review-draft").onclick = () => action(compare, $("review-draft"));
    $("stage").onclick = () => action(stage, $("stage"));
  }
  return { bind, refresh, resetImport, openRevision };
})();
