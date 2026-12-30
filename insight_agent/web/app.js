"use strict";
const $=id=>document.getElementById(id);
let currentRun=null,requestKey=crypto.randomUUID(),pollTimer=null,runEpoch=0,evaluationTimer=null,config=null;
const statusLabels={QUEUED:"排队中",RUNNING:"执行中",SUCCEEDED:"已完成",FAILED:"执行失败",CANCELLED:"已停止"};
const modes={bm25:"关键词 BM25",vector:"本地 BGE 向量",hybrid:"混合检索 RRF"};
const errors={
 review_unavailable:"本机模型无响应或返回异常，复核未完成。请检查 Ollama 后重试。",
 review_busy:"本机正在复核另一条摘录，请稍后再试。",
 review_model_missing:"本机 Ollama 没有可用的 qwen3.5:4b，复核未完成。",
 review_not_available:"该记录无法复核。请核对手册当前版本并用一个完整问题重新提问。",
 publication_changed:"手册的发布状态已经变化，此次操作未生效。请刷新列表后核对发布记录。",
 document_revision_not_found:"这版手册当前不可用，请刷新后重新选择。",
 latest_revision_changed:"文档编号已占用或有更新，当前内容已保留。请核对修订后选择目标，或换用新编号。",
 sign_in_required:"登录已失效，请重新登录。",
 membership_changed:"账号权限已变更，请重新登录。",
 editor_required:"只有本部门编辑可以更改手册。",
 directory_unavailable:"暂时无法核对账号权限。",
 run_not_found:"记录不存在或资料已变更。请按当前范围新建任务。",
 evaluation_capacity:"已有两项检索评测正在排队或运行，请稍后再试。",
 PermissionError:"文件暂时无法访问，请检查目录权限和文件占用情况。",
 process_interrupted:"上次评测中断，请重新发起评测。",
 status_unreadable:"状态文件无法读取，已保留原文件，请重新发起评测。",
 report_unreadable:"报告缺失或无法读取，请核对原文件或重新发起评测。",
 worker_unavailable:"评测服务不可用，请重新启动工作台。",
 semantic_model_not_ready:"本地向量模型尚未准备，请先运行 prepare-model。",live_not_enabled:"真实模型尚未开启。",run_not_cancellable:"任务已经结束，无法停止。",only_failed_runs_retry:"只有失败任务可以继续。",active_revision_changed:"发布版本已经变化，请刷新后核对。",queue_capacity:"队列已满，请等待现有任务结束。",document_scope_not_published:"所选文档尚未发布或已退役。",request_key_body_conflict:"请求编号对应的内容不同，请开启新任务。"};
function element(tag,text,cls){const node=document.createElement(tag);if(text!==undefined)node.textContent=text;if(cls)node.className=cls;return node;}
function notice(text,bad=false){$("notice").hidden=false;$("notice").textContent=text;$("notice").className=bad?"bad":"";}
// One ticket per page. No account data or credentials in browser storage.
let ticket = null, heartbeat = null, checking = false, locked = false;
function clearTeam() {
 if (locked) return;
 locked = true;
 manualEditor.resetImport();
 destroyTrend();
 ticket = null;
 currentRun = null;
 config = null;
 clearInterval(heartbeat);
 clearTimeout(pollTimer);
 clearTimeout(evaluationTimer);
 for (const el of document.querySelectorAll("textarea,input")) el.value="";
 document.body.replaceChildren();
}
function lockPage() {
 clearTeam();
 location.replace("/");
}
function signInView(message, bad=false) {
 $("access-title").textContent="登录团队工作台";
 $("access-message").textContent=message;
 $("access-message").className=bad?"bad":"";
 $("signin").hidden=false;
 $("access-key").focus();
}
async function request(path,body,key=ticket) {
 const headers={"X-Insight-Local":"1"};
 const options={headers,redirect:"error",cache:"no-store",credentials:"omit"};
 if (key) headers.Authorization="Bearer "+key;
 if (body!==undefined) {
  options.method="POST";
  headers["Content-Type"]="application/json";
  options.body=JSON.stringify(body);
 }
 const response=await fetch(path,options);
 if (ticket && [401,503].includes(response.status)) {
  lockPage();
  throw new Error("登录状态已变化。");
 }
 return response;
}
async function api(path,body) {
 const response=await request(path,body);
 const data=await response.json();
 if(!response.ok)throw new Error(errors[data.error]||data.error||"参数或服务状态异常");
 return data;
}
async function downloadTeamNote(id) {
 const response=await request("/api/runs/"+encodeURIComponent(id)+"/export");
 if (!response.ok) throw new Error("这份记录已不可用，请按当前资料新建任务。");
 const url=URL.createObjectURL(await response.blob());
 const anchor=element("a");
 anchor.href=url;
 anchor.download=id+".md";
 anchor.click();
 setTimeout(()=>URL.revokeObjectURL(url),1500);
}
async function checkTeam() {
 if (!ticket || checking || !config) return;
 checking=true;
 try {
  const next=await api("/api/config");
  if (!next.account || JSON.stringify(next.account)!==JSON.stringify(config.account)) return lockPage();
  if (next.catalog!==config.catalog) {
   config=next;
   const previous=currentRun?.id;
   metricEpoch++;
   destroyTrend();
   $("metrics").replaceChildren();
   for (const id of ["runs","documents","notes","issues","preview","search-results","answer"]) $(id).replaceChildren();
   await refreshScope();
   const visible=await switchSession();
   if (previous && visible.some(r=>r.id===previous)) await openRun(previous);
   if (!$("library-view").hidden) await documents();
   if (!$("notes-view").hidden) await notes();
   if (!$("evaluation-view").hidden) await issueList();
   if (!$("analytics-view").hidden) await analytics();
   notice("部门资料已有变化，已重新核对历史任务。请确认新提问的资料范围。");
  }
 } catch {
  lockPage();
 } finally { checking=false; }
}
function showTeam() {
 const member=config.account;
 const editor=member.role==="editor";
 $("identity").hidden=false;
 $("account-label").textContent=member.department+"  /  "+member.username+"  ·  "+(editor?"资料编辑":"只读成员");
 $("doc-editor").hidden=!editor;
 $("library-grid").classList.toggle("library-readonly",!editor);
 $("team-info").hidden=false;
 $("metric-scope").textContent="只统计当前账号、当前任职下仍可查看的生成任务。仅检索不计入。";
 $("team-info").textContent="同部门共享已发布资料。提问、复核和笔记仅自己可见。搜索结果或上文涉及的版本变更后，相关任务会隐藏。旧记录可能需要全部原版本。";
 $("history-note").textContent=editor?"发布、回滚和退役会影响全部门成员的检索和历史记录。":"你可以查看当前已发布的资料，草稿和修订管理仅向本部门编辑开放。";
 $("scope-footer").textContent="本机团队模式 · 离线问答 · 导出的文件无法随权限变化收回";
 document.querySelectorAll("input,textarea").forEach(el=>el.setAttribute("autocomplete","off"));
 $("logout").onclick=async()=>{
  const key=ticket;
  clearTeam();
  try { await request("/api/auth/logout",{},key); }
  finally {location.replace("/");}
 };
 window.addEventListener("focus",checkTeam);
 heartbeat=setInterval(checkTeam,10000);
}
async function action(fn,button){if(button?.disabled)return;if(button)button.disabled=true;try{await fn();}catch(e){notice(e.message,true);}finally{if(button)button.disabled=false;}}
function button(label,fn,cls="secondary"){const b=element("button",label,cls);b.onclick=()=>action(fn,b);return b;}
function table(head,rows){const wrap=element("div",undefined,"table-scroll"),t=element("table"),thead=element("thead"),tr=element("tr"),body=element("tbody");head.forEach(h=>tr.append(element("th",h)));thead.append(tr);t.append(thead);rows.forEach(row=>{const tr=element("tr");row.forEach(v=>tr.append(element("td",v)));body.append(tr);});t.append(body);wrap.append(t);return wrap;}
function scope() {
 const select = $("document-scope");
 if (!select.selectedOptions.length || select.selectedOptions[0].disabled) {
  throw new Error("所选资料已不可用，请重新选择资料范围。");
 }
 return select.value ? [select.value] : [];
}
function restoreScope(id) {
 const select = $("document-scope");
 if (id && ![...select.options].some(option => option.value === id)) {
  const expired = element("option", "原资料已不可用 · 请重新选择");
  expired.value = id;
  expired.disabled = true;
  select.append(expired);
 }
 select.value = id || "";
}
function searchInput(){return {query:$("question").value,mode:$("retrieval-mode").value,document_ids:scope()};}
function changed(){
 requestKey=crypto.randomUUID();
 $("scope-retry")?.remove();
 persistDraft();
}
function persistDraft(){if(ticket || locked)return;sessionStorage.setItem("insight-draft-v3",JSON.stringify({question:$("question").value,provider:$("provider").value,retrieval_mode:$("retrieval-mode").value,document:$("document-scope").value,session:$("sessions").value,requestKey}));}
async function sessions(){
 const all=await api("/api/sessions"),selected=$("sessions").value;$("sessions").replaceChildren();
 all.forEach(s=>{const o=element("option",s.title+" · "+s.id);o.value=s.id;$("sessions").append(o);});
 if(all.some(s=>s.id===selected))$("sessions").value=selected;
}
let scopeRequest = 0;
async function refreshScope(list){
 const serial=++scopeRequest;
 const docs=list ?? await api("/api/documents");
 if (locked || serial !== scopeRequest) return;
 const selected=$("document-scope").value;
 $("document-scope").replaceChildren(element("option","全部已发布资料"));$("document-scope").firstChild.value="";
 docs.filter(d=>!d.retired&&d.active_revision!==null).forEach(d=>{
  const o=element("option",d.title+" · r"+d.active_revision);
  o.value=d.id;
  o.dataset.revision=String(d.active_revision);
  $("document-scope").append(o);
 });
 restoreScope(selected);
 if (currentRun && !canWidenSearch(currentRun)) $("scope-retry")?.remove();
}
async function runs(){
 const list=await api("/api/runs?session_id="+encodeURIComponent($("sessions").value));$("runs").replaceChildren();
 if(!list.length)$("runs").append(element("p","暂无任务。输入问题后开始。","muted"));
 for(const r of list){const card=element("div",undefined,"item");card.append(element("strong",r.question),element("small",(statusLabels[r.status]||r.status)+" · "+modes[r.retrieval_mode]+" · 尝试 "+r.attempt+" 次 · "+r.id,"status-"+r.status));card.append(button("查看记录",()=>openRun(r.id)));$("runs").append(card);}
 return list;
}
function needsCitationReview(check) {
 return ["quantity", "empty"].includes(check.kind)
  || (check.quote_lines != null && check.quote_lines.length !== 1);
}
function sourceRanges(location, quoteLines) {
 if (!location) return [];
 if (quoteLines == null) return [[location.start_line, location.end_line]];
 return quoteLines.map(([start, end]) => [location.start_line + start, location.start_line + end]);
}
function sourcePosition(chunk, location, ranges) {
 const path = location?.section_path ?? [chunk.section];
 const section = path.filter((name, index) => name && (index || name !== chunk.title)).join(" › ");
 const labels = [...new Set(ranges.map(([start, end]) =>
  start === end ? `第 ${start} 行` : `第 ${start}–${end} 行`))];
 const range = labels.slice(0, 4).join("、") + (labels.length > 4 ? "…" : "");
 return [section || "正文", range, `修订 r${chunk.revision}`].filter(Boolean).join(" · ");
}
function sourceReference(chunk, { quoteLines, showRank = true } = {}) {
 const reference = element("div", undefined, "source-reference");
 const position = element("div", sourcePosition(chunk, chunk.location,
  sourceRanges(chunk.location, quoteLines)), "source-position");
 const rank = showRank && chunk.rank ? `#${chunk.rank} ` : "";
 reference.append(element("strong", rank + chunk.title), position);
 if (chunk.source) {
  const label = chunk.source.replace(/^(authored-demo:|local-file:)/, "");
  if (label) reference.append(element("small", `来源 ${label}`, "source-filename"));
 }
 const preview = element("details", undefined, "source-preview");
 const body = element("div", undefined, "source-lines");
 preview.append(element("summary", "查看原文"), body);
 let loading = false;
 let loaded = false;
 preview.addEventListener("toggle", async () => {
  if (!preview.open || loading || loaded) return;
  loading = true;
  body.replaceChildren(element("p", "正在读取原文…", "muted"));
  try {
   const documentId = encodeURIComponent(chunk.document_id);
   const chunkId = encodeURIComponent(chunk.chunk_id);
   const start = chunk.location?.start_line;
   const positionQuery = start ? `?start_line=${start}` : "";
   const excerpt = await api(`/api/documents/${documentId}/revisions/${chunk.revision}/sources/${chunkId}${positionQuery}`);
   const ranges = sourceRanges(excerpt.location, quoteLines);
   position.textContent = sourcePosition(chunk, excerpt.location, ranges);
   const rows = excerpt.lines.map((text, index) => {
    const line = excerpt.first_line + index;
    const hit = ranges.some(([start, end]) => line >= start && line <= end);
    const row = element("div", undefined, hit ? "source-line source-hit" : "source-line");
    row.append(element("span", String(line), "source-line-number"), element("span", text));
    return row;
   });
   body.replaceChildren(...rows);
   loaded = true;
  } catch (error) {
   const message = error.message === "source_location_ambiguous"
    ? "原文有多处相同片段。请重新搜索查看各处位置。"
    : "原文暂时无法打开，收起后重试。";
   body.replaceChildren(element("p", message, "muted"));
  } finally {
   loading = false;
  }
 });
 reference.append(preview);
 return reference;
}
function evidence(rows,root){
 root.replaceChildren();
 if(!rows.length){root.append(element("p","没有找到相关资料。","muted"));return;}
 for(const c of rows){const card=element("div",undefined,"item");card.append(sourceReference(c),element("p",c.text,"source-extract"));
 if(c.bm25_rank!==undefined)card.append(element("div","关键词排名 "+(c.bm25_rank??"—")+" / 分数 "+(c.bm25_score?.toFixed(3)??"—")+" · 向量排名 "+(c.vector_rank??"—")+" / 余弦 "+(c.vector_score?.toFixed(3)??"—"),"score"));
 root.append(card);}
}
function comparison(methods,root){
 const grid=element("div",undefined,"comparison-grid");
 for(const [mode,r]of Object.entries(methods)){
  const card=element("div",undefined,"comparison-card");card.append(element("h3",modes[mode]),element("p",r.results.length+" 条 · "+r.elapsed_ms+" ms · "+(r.evidence_gate?"资料可能相关":"相关性不足"),"muted"));
  if(r.effective_query!==r.query)card.append(element("p","术语补充："+r.effective_query,"score"));
  r.results.forEach(c=>{const row=element("div",undefined,"item");row.append(sourceReference(c),element("p",c.text.slice(0,120),"source-extract"),element("div","BM25 "+(c.bm25_score?.toFixed(3)??"—")+" · 余弦 "+(c.vector_score?.toFixed(3)??"—"),"score"));card.append(row);});grid.append(card);
 }
 root.replaceChildren(grid);
}
// An answer may be from history while the form contains an unrelated draft.
// Team history can also report only one *used* document after a wider search.
function canWidenSearch(run) {
 if (locked || currentRun !== run || run.status !== "SUCCEEDED" ||
     run.provider !== "offline" || $("provider").value !== "offline" ||
     run.request_key !== requestKey || run.session_id !== $("sessions").value ||
     run.question !== $("question").value || run.retrieval_mode !== $("retrieval-mode").value) return false;
 if (!["no_evidence", "weak_evidence", "missing_subject", "missing_condition",
       "missing_quantity", "missing_detail_evidence", "partial", "incomplete_quote"].includes(run.offline_reason)) return false;
 const select=$("document-scope"), selected=select.selectedOptions[0];
 const members=run.snapshot.members;
 return Boolean(selected?.value && !selected.disabled && members.length===1 &&
  selected.value===members[0].id && selected.dataset.revision===String(members[0].revision) &&
  [...select.options].some(o=>o.value && !o.disabled && o.value!==selected.value));
}
function showScopeRetry(root, run) {
 if (!canWidenSearch(run)) return;
 const panel=element("div");
 panel.id="scope-retry";
 const label=$("document-scope").selectedOptions[0].textContent;
 panel.append(element("strong", "本次只查了「"+label+"」"),
  element("p","保留原问题，改查你有权查看的全部已发布手册。后续提问也会使用新范围。"),
  button("改查全部可见手册",()=>action(()=>submitQuestion(run),$("ask"))));
 root.append(panel);
}
function showCandidates(root, run) {
 if (!["weak_evidence", "partial"].includes(run.offline_reason)) return;
 for (const step of run.trace || []) {
  if (step.status !== "ok" || step.tool !== "search_knowledge" || !step.candidates?.length) continue;
  const panel = element("details", undefined, "manual-candidates");
  panel.append(element("summary", `手动核对候选片段 · ${step.candidates.length} 条`),
   element("p", `检索问题 · ${step.args.query}`, "muted"),
   element("p", "这些片段在本次检索中相关性不足。下方保留任务当时的版本，复用前请核对最新手册。", "muted"));
  for (const chunk of step.candidates) panel.append(sourceReference(chunk));
  root.append(panel);
 }
}
function showSourceAlerts(root, alerts) {
 if (!alerts?.length) return;
 const panel = element("div", undefined, "version-alert");
 panel.setAttribute("role", "status");
 panel.append(element("strong", "引用版本有变动 · 复用前请核对"));
 for (const alert of alerts) panel.append(element("div", alert.message));
 panel.append(element("div", "下方保留原始记录。请按当前资料新建任务，重新核对结论。"));
 root.append(panel);
}
function showUsage(root, usage) {
 if (!usage) return;
 const box = element("details");
 const total = usage.estimated_cny == null ? "费用未知" : "估算 ¥" + usage.estimated_cny;
 const calls = usage.calls;
 const models = calls.filter(c => c.type === "model").length;
 box.append(element("summary", "执行明细 · 模型步骤 " + models + " · 工具 " + (calls.length - models) + " · " + total));
 const info = usage.registered
  ? "已登记在线请求 " + usage.registered + " 次，收到用量 " + usage.usage_count + " 次，已估价 " + usage.priced_count + " 次。已知输入 / 输出 Token 为 " + usage.input_tokens + " / " + usage.output_tokens + "。按记录时单价估算，未计缓存折扣，以账单为准。"
  : "未登记在线请求。离线脚本也会执行模型步骤。";
 box.append(element("p", info + " 含历次尝试，耗时可能重叠。未记录的值显示为 —。", "muted"));
 const states = {ok:"完成", error:"出错", unconfirmed:"未确认"};
 box.append(table(["尝试","步骤","状态","耗时 ms","输入 / 输出","估算 ¥"], calls.map(c => [
  c.attempt, c.name, states[c.status] || c.status, c.elapsed_ms ?? "—",
  c.input_tokens == null ? "—" : c.input_tokens + " / " + c.output_tokens,
  c.estimated_cny ?? "—",
 ])));
 root.append(box);
}
function localReview(run, epoch) {
 const panel=element("div",undefined,"local-review");
 const button=element("button","用本机模型复核");
 button.type="button";
 const status=element("p","点击后，仅将本题和上方摘录交给本机 Ollama（qwen3.5:4b）。结果仅供核对，不写入笔记或导出。","muted");
 status.setAttribute("role","status");
 button.onclick=()=>action(async()=>{
  status.className="muted";
  status.textContent="正在检查原句能否回答问题，首次加载模型可能稍慢…";
  const current=()=>epoch===runEpoch && panel.isConnected;
  try{
   const result=await api("/api/runs/"+encodeURIComponent(run.id)+"/local-review",{});
   if(!current())return;
   if(result.status==="located"){
    status.textContent="模型在第 "+result.number+" 条摘录中选出「"+result.phrase+"」。请对照原文核实对象、条件和例外。";
   }else{
    status.className="version-alert";
    status.textContent=result.status==="condition_mismatch"
     ?"原句中的日期或收费条件与提问未能对应。请核对原文，暂勿直接采用。"
     :result.status==="insufficient"
     ?"模型认为摘录不足以回答原问题。先核对资料，必要时补充手册或改写问题。"
     :"模型选出的内容未能在指定摘录中唯一定位。请查看原文，暂勿直接采用。";
   }
  }catch(error){
   if(!current())return;
   status.className="version-alert";
   status.textContent=error.message || "复核未完成，请稍后重试。";
  }
 },button);
 panel.append(button,status);
 return panel;
}
async function openRun(id){
 if(pollTimer)clearTimeout(pollTimer);const epoch=++runEpoch;
 const [r,events]=await Promise.all([api("/api/runs/"+id),api("/api/runs/"+id+"/events")]);if(epoch!==runEpoch || r.session_id!==$("sessions").value)return;
 currentRun=r;$("run-state").textContent=statusLabels[r.status]||r.status;
 $("answer").replaceChildren(element("strong",r.question,"original-question"));
 const done=r.status==="SUCCEEDED",failed=r.status==="FAILED",active=["QUEUED","RUNNING"].includes(r.status);
 $("result-actions").hidden=false;$("save-note").hidden=$("export").hidden=!done;$("retry").hidden=$("restart").hidden=!failed;$("cancel").hidden=!active;$("review-panel").hidden=!done;
 $("adoption-panel").hidden=!done || r.result?.decision!=="answer";
 $("adoption").value=r.adoption||"clear";
 $("adoption-state").textContent=r.adoption?"用途已记录。选择「暂未填写」并保存可撤回。":"可选。保存笔记不会自动记为采用。";
 if(ticket){
  $("export").href="#";
  $("export").onclick=e=>{e.preventDefault();action(()=>downloadTeamNote(id));};
 } else $("export").href="/api/runs/"+id+"/export";
 if(r.result){
  const x=r.result;
  showSourceAlerts($("answer"), r.source_alerts);
  $("answer").append(element("p",({answer:"找到资料",needs_info:"需要补充信息",out_of_scope:"未直接回答"}[x.decision]||x.decision)+" · "+x.summary),element("p",r.snapshot.id+" · "+modes[x.retrieval_mode]+" · "+x.elapsed_ms+" ms"+(x.resumed?" · 从检查点恢复":""),"source"));
  if (ticket) {
   const sources=r.snapshot.members.map(m=>m.id+" · r"+m.revision);
   const scope=element("details");
   scope.append(element("summary","影响历史访问的手册 · "+sources.length+" 份"),
    element("p",sources.join(" ／ ")||"本次未返回手册片段。","source"),
    element("p","包括搜索中返回的候选和会话上文。指定手册、早期或重试任务按原范围核对。","muted"));
   $("answer").append(scope);
  }
  showScopeRetry($("answer"), r);
  showCandidates($("answer"), r);
  const readEvidence = (x.evidence || []).map(chunk => ({
   ...chunk,
   location: r.source_locations?.[chunk.chunk_id] ?? chunk.location,
  }));
  const byId = new Map(readEvidence.map(chunk => [chunk.chunk_id, chunk]));
  for (const [index, claim] of x.claims.entries()) {
   const card = element("div", undefined, "claim");
   const exact = claim.text === claim.quote;
   if (!exact) card.append(element("p", claim.text));
   card.append(element("div", claim.quote, exact ? "quote exact-excerpt" : "quote"));
   const check = r.citation_checks?.[index];
   if (check) {
    const warn = needsCitationReview(check);
    card.append(element("div", check.message, warn ? "version-alert" : "muted"));
   }
   const source = byId.get(claim.chunk_id);
   card.append(source ? sourceReference(source, { quoteLines: check?.quote_lines, showRank: false })
    : element("small", "没有找到该引文的来源记录。", "source"));
   $("answer").append(card);
  }
  if(r.local_review_available)$("answer").append(localReview(r,epoch));
  x.questions.forEach(q=>$("answer").append(element("p",q)));
  if (readEvidence.length) {
   const detail=element("details"),body=element("div");detail.append(element("summary","本次读取的全部资料"),body);evidence(readEvidence,body);$("answer").append(detail);
  }
  $("review-question").textContent = {
   answer: "逐条核对适用条件和数字，判断引文能否支持回答。",
   needs_info: "这次追问能否补齐回答所需的信息？请根据现有资料复核。",
   out_of_scope: "结合问题和可用资料，暂不作答是否合理？请复核这一判断的依据。",
  }[x.decision] || "请核对这次任务的处理结果。";
  $("review-state").textContent=r.feedback?"已复核："+reviewLabels[r.feedback.verdict]+" · 绑定结果摘要 "+r.feedback.result_hash.slice(0,12):"尚未人工复核。";
  $("verdict").value = r.feedback?.verdict || "";
  $("review-comment").value = r.feedback?.comment || "";
  $("review").disabled = !$("verdict").value;
 }else $("answer").append(element("p",r.error||"正在读取会话、检索和核对证据…"));
 if(active)$("answer").append(element("p","停止任务可阻止后续步骤，在途模型请求仍可能计费。","muted"));
 if (r.past_feedback?.length) {
  const prior = element("details");
  prior.append(element("summary","此前的复核记录 · " + r.past_feedback.length));
  prior.append(table(["复核时间","原结论","原备注"],r.past_feedback.map(row => [
   row.created_at,reviewLabels[row.verdict],row.comment || "—"
  ])));
  $("answer").append(prior);
 }
 showUsage($("answer"), r.usage);
 const attemptBox=element("details");attemptBox.append(element("summary","执行尝试与恢复记录"),table(["尝试","状态","错误"],r.attempts.map(a=>[a.attempt,statusLabels[a.status]||a.status,a.error||"—"])));$("answer").append(attemptBox);
 const phases={graph_started:"开始工作流",graph_resumed:"从检查点继续",model_started:"调用模型",model_finished:"模型响应完成",model_failed:"模型步骤失败",tool_started:"开始工具",tool_finished:"工具完成",tool_blocked:"拦截越界工具"};
 const timeline=element("details"),items=element("ul",undefined,"timeline");timeline.append(element("summary","阶段事件 · "+events.length+" 条"),items);
 events.forEach(e=>{const li=element("li");li.append(element("strong","#"+e.sequence+" "+(phases[e.kind]||e.kind)),element("span"," · 尝试"+e.attempt+(e.payload.tool?" · "+e.payload.tool:"")+" · "+e.created_at));items.append(li);});$("answer").append(timeline);
 const trace=element("details");trace.append(element("summary","工具参数与检索排名"),element("pre",JSON.stringify(r.trace,null,2)));$("answer").append(trace);
 if(active)pollTimer=setTimeout(()=>action(()=>openRun(id)),700);else await runs();
}
let documentRequest = 0;
async function documents(){
 const serial=++documentRequest;
 const docs=await api("/api/documents");
 if (locked || serial !== documentRequest) return;
 const readOnly = config.account?.role === "reader";
 $("manual-status").hidden = readOnly;
 if (!readOnly) manualEditor.refresh(docs);
 $("documents").replaceChildren();
 for(const d of docs){
  if(readOnly){
   const card=element("details",undefined,"item");
   card.append(element("summary",d.title+" · r"+d.active_revision+" · "+d.id));
   const content=element("div");
   card.append(content);
   card.ontoggle=()=>{if(card.open)action(async()=>{
    const doc=await api("/api/documents/"+encodeURIComponent(d.id)+"/revisions/"+d.active_revision);
    if (!locked && card.isConnected) content.replaceChildren(element("pre",doc.content));
   })};
   $("documents").append(publicationPanel.index(card, d));
   continue;
  }
  $("documents").append(publicationPanel.index(publicationPanel.render(d), d));
 }
 publicationPanel.filter();
 await refreshScope(docs);
}
async function notes(){
 const list=await api("/api/notes");$("notes").replaceChildren();
 if(!list.length)$("notes").append(element("p","完成问答后，可显式保存笔记。","muted"));
 list.forEach(n => {
  const details = element("details");
  const label = n.source_alerts?.length ? "需核对版本 · " : "";
  details.append(element("summary", label + n.title + " · " + n.id));
  showSourceAlerts(details, n.source_alerts);
  n.citation_checks?.forEach((check, i) => {
   if (needsCitationReview(check)) {
    details.append(element("div", "第 " + (i+1) + " 条 · " + check.message, "version-alert"));
   }
  });
  details.append(element("pre", n.markdown));
  $("notes").append(details);
 });
}
const reviewLabels = {supported:"证据支持", partially_supported:"部分支持", unsupported:"证据不支持", failed:"执行失败"};
async function visitTask(item,stillHere=()=>true) {
 await sessions();
 if (!stillHere()) return;
 $("sessions").value=item.session_id;
 if (!$("sessions").value) throw new Error("会话已不可用，请刷新。");
 await switchSession();
 if (!stillHere() || $("sessions").value!==item.session_id) return;
 document.querySelector('[data-view="ask"]').click();
 await openRun(item.id);
 if (currentRun?.id===item.id) $("run-state").scrollIntoView({block:"center"});
}
async function issueList() {
 const list = await api("/api/issues");
 const root = $("issues");
 root.replaceChildren();
 if (!list.length) root.append(element("p","目前没有待复盘记录。","muted"));
 for (const issue of list) {
  const card = element("div", undefined, "item");
  card.append(element("strong",reviewLabels[issue.reason] + " · " + issue.question));
  card.append(element("small",issue.error || issue.comment || "未填写备注"));
  card.append(button("查看原任务",()=>visitTask(issue)));
  root.append(card);
 }
}
$("refresh-issues").onclick = () => action(issueList,$("refresh-issues"));
async function evaluationList(){
 const rows=await api("/api/evaluations");$("evaluation-list").replaceChildren();
 for(const r of rows){const card=element("div",undefined,"item");card.append(element("strong",r.id),element("small",(r.split==="test"?"冻结测试集":r.split==="dev"?"开发集":"未知题集")+" · "+statusLabels[r.status]),button("查看报告",()=>openEvaluation(r.id)));$("evaluation-list").append(card);}
}
function reportView(r,root){
 const percent=n=>(n*100).toFixed(1)+"%";
 root.replaceChildren(element("h2",(r.split==="test"?"冻结测试集":"开发集")+" · "+r.cases+" 题"));
 root.append(element("p","数据集摘要："+r.dataset_sha256+" · "+r.chunk_count+" 个片段","source"),table(["方式","章节 Recall@5","MRR","nDCG@5","库外误接收","相关误拒"],Object.entries(r.summary).map(([m,s])=>[modes[m],percent(s.section_recall_at_5),s.mrr.toFixed(3),s.ndcg_at_5.toFixed(3),s.negative_false_accepts,s.positive_false_rejects])));
 const note=element("div",r.limitations.join("；")+"。","evaluation-note");root.append(note);
 const filter=element("select");filter.setAttribute("aria-label","筛选评测案例");[["errors","只看漏召回或门控错误"],["all","全部问题"]].forEach(([v,l])=>{const o=element("option",l);o.value=v;filter.append(o);});root.append(filter);const cases=element("div");root.append(cases);
 const render=()=>{cases.replaceChildren();r.rows.filter(row=>filter.value==="all"||Object.values(row.methods).some(m=>(m.recall_at_5!==null&&m.recall_at_5<1)||!m.gate_matches_relevance)).forEach(row=>{
  const card=element("details",undefined,"bad-case");card.append(element("summary",row.id+" · "+row.question));
  card.append(element("p","标注证据："+(row.gold.map(g=>g.document_id+" / "+g.section).join("；")||"知识库外问题"),"muted"));
  const box=element("div");comparison(row.methods,box);card.append(box);cases.append(card);
 });if(!cases.childNodes.length)cases.append(element("p","当前筛选没有案例。","muted"));};filter.onchange=render;render();
}
async function openEvaluation(id){
 if(evaluationTimer)clearTimeout(evaluationTimer);const r=await api("/api/evaluations/"+id);
 if(r.report)reportView(r.report,$("evaluation-report"));
 else{$("evaluation-report").replaceChildren(element("p",(statusLabels[r.status]||r.status)+(r.error?" · "+(errors[r.error]||r.error):"")));if(["QUEUED","RUNNING"].includes(r.status))evaluationTimer=setTimeout(()=>action(()=>openEvaluation(id)),1000);}
 await evaluationList();
}
document.querySelectorAll(".nav").forEach(b=>b.onclick=()=>action(async()=>{
 $("notice").hidden=true;
 ["ask","library","evaluation","analytics","notes"].forEach(v=>$(v+"-view").hidden=v!==b.dataset.view);document.querySelectorAll(".nav").forEach(x=>x.classList.toggle("selected",x===b));
 $("heading").textContent={ask:"知识问答",library:"文档与修订",evaluation:"评测与复盘",analytics:"产品看板",notes:"我的笔记"}[b.dataset.view];
 if(b.dataset.view==="analytics") await analytics();
 else {
  metricEpoch++;
  destroyTrend();
  $("metrics").replaceChildren();
 }
 if(b.dataset.view==="ask" && currentRun?.result && currentRun.session_id===$("sessions").value) await openRun(currentRun.id);
 if(b.dataset.view==="library")await documents();if(b.dataset.view==="notes")await notes();if(b.dataset.view==="evaluation")await Promise.all([issueList(), evaluationList()]);
}));
function switchSession() {
 clearTimeout(pollTimer);
 runEpoch++;
 currentRun = null;
 $("answer").replaceChildren(element("div", "请选择当前会话的记录或提出新问题。", "empty"));
 $("run-state").textContent = "等待提问";
 $("result-actions").hidden = $("review-panel").hidden = $("adoption-panel").hidden = true;
 $("adoption").value="clear";
 $("adoption-state").textContent="";
 $("search-results").replaceChildren();
 $("verdict").value = $("review-comment").value = "";
 $("review").disabled = true;
 changed();
 return runs();
}
$("new-session").onclick = () => action(async () => {
 const session = await api("/api/sessions", {title:"知识任务 "+new Date().toLocaleTimeString("zh-CN")});
 await sessions();
 $("sessions").value = session.id;
 await switchSession();
}, $("new-session"));
$("sessions").onchange = () => action(switchSession);
$("question").oninput=changed;$("provider").onchange=$("retrieval-mode").onchange=$("document-scope").onchange=changed;
$("search").onclick=()=>action(async()=>{if(ticket)await checkTeam();const r=await api("/api/search",searchInput());evidence(r.results,$("search-results"));notice(modes[r.mode]+(r.gate_reason==="single_numeric_match"?" · 单段数值匹配，需核对原文":"")+" · "+r.results.length+" 条 · "+r.elapsed_ms+" ms"+(r.evidence_gate?"":" · 相关性不足"));},$("search"));
$("compare").onclick=()=>action(async()=>{if(ticket)await checkTeam();const r=await api("/api/search/compare",searchInput());comparison(r.methods,$("search-results"));},$("compare"));
async function submitQuestion(retryFrom=null) {
 const epoch=runEpoch;
 if (retryFrom && checking) throw new Error("正在核对团队资料，请稍后重试。");
 if (ticket) await checkTeam();
 if (locked) return;
 if (retryFrom) {
  if (epoch!==runEpoch || !canWidenSearch(retryFrom)) return;
  const docs=await api("/api/documents");
  // The question, selected manual or session can change during the refresh.
  if (epoch!==runEpoch || !canWidenSearch(retryFrom)) return;
  const active=docs.filter(d=>!d.retired && d.active_revision!==null);
  const original=retryFrom.snapshot.members[0];
  if (active.length<2 || !active.some(d=>d.id===original.id && d.active_revision===original.revision)) {
   await refreshScope(docs);
   notice("可用手册已变化，请重新确认资料范围。",true);
   return;
  }
  $("document-scope").value="";
  $("search-results").replaceChildren();
  changed();
 } else persistDraft();
 const input={session_id:$("sessions").value,question:$("question").value,provider:$("provider").value,
  request_key:requestKey,retrieval_mode:$("retrieval-mode").value,document_ids:scope()};
 const r=await api("/api/runs",input);
 if (!locked && input.session_id===$("sessions").value) await openRun(r.id);
}
$("ask").onclick=()=>action(()=>submitQuestion(),$("ask"));
$("save-note").onclick=()=>action(async()=>{const n=await api("/api/runs/"+currentRun.id+"/note",{});notice((n.replayed?"复用笔记 ":"已保存笔记 ")+n.id);},$("save-note"));
$("retry").onclick=()=>action(async()=>{await api("/api/runs/"+currentRun.id+"/retry",{});await openRun(currentRun.id);},$("retry"));
$("restart").onclick=()=>action(async()=>{await api("/api/runs/"+currentRun.id+"/retry",{restart:true});await openRun(currentRun.id);},$("restart"));
$("cancel").onclick=()=>action(async()=>{await api("/api/runs/"+currentRun.id+"/cancel",{});await openRun(currentRun.id);},$("cancel"));
$("verdict").onchange = () => { $("review").disabled = !$("verdict").value; };
$("review").onclick = async () => {
 const id = currentRun?.id, verdict = $("verdict").value;
 if (!id || !verdict) return;
 await action(async () => {
  await api("/api/runs/"+id+"/feedback", {verdict, comment: $("review-comment").value});
  if (currentRun?.id === id) {
   await openRun(id);
   notice("人工复核已绑定此次任务结果。");
  }
 }, $("review"));
 $("review").disabled = !$("verdict").value;
};
manualEditor.bind();
publicationPanel.bind();
$("refresh-docs").onclick=()=>action(documents);$("refresh-runs").onclick=()=>action(runs);$("refresh-evaluations").onclick=()=>action(evaluationList);
$("run-evaluation").onclick=()=>action(async()=>{const r=await api("/api/evaluations",{split:$("eval-split").value});await openEvaluation(r.id);},$("run-evaluation"));
$("new-task").onclick=()=>{changed();notice("已开启新任务；再次提交会按当前资料版本检索。");};

// Only render counters. No question text, account names or run IDs are returned.
let metricEpoch=0;
function statCard(title,value,description) {
 const box=element("article",undefined,"panel metric-card");
 box.append(element("h3",title),element("strong",value),element("p",description));
 return box;
}
function metricFilters() {
 return {days:$("metric-days").value, provider:$("metric-provider").value};
}
async function metricTasks(group,key,title,expected,offset=0,trigger=document.activeElement) {
 const box=$("metric-tasks"), epoch=++metricEpoch;
 const here=()=>!locked && epoch===metricEpoch && box.isConnected;
 const close=()=>{
  metricEpoch++;
  box.replaceChildren();
  box.hidden=true;
  trigger?.focus();
 };
 box.hidden=false;
 box.replaceChildren(element("p","正在核对可见任务…"));
 let result;
 try {
  const params=new URLSearchParams({...metricFilters(),group,key,offset});
  result=await api("/api/analytics/tasks?"+params);
 } catch (error) {
  if (here()) box.replaceChildren(element("p","暂时不能读取明细。请刷新数据后重试。"),button("关闭明细",close));
  throw error;
 }
 if (!here()) return;
 const {total,items}=result;
 const head=element("div",undefined,"sectionhead");
 head.append(element("h2",title+" · "+total+" 条"),button("关闭明细",close));
 box.replaceChildren(head);
 if (total!==expected || !items.length) {
  box.append(element("p","可见任务或反馈有变化，请刷新看板后重新核对。"),
   button("重新汇总",analytics));
 } else {
  box.append(element("p","第 "+(offset+1)+"–"+(offset+items.length)+" 条，按提交顺序从新到旧排列。"));
  for (const item of items) {
   const row=element("div",undefined,"metric-item"), body=element("div");
   body.append(element("strong",item.question),
    element("small",[item.day,item.provider==="offline"?"离线摘录":"在线模型",statusLabels[item.status]].join(" · ")));
   row.append(body,button("查看原任务",()=>visitTask(item,here)));
   box.append(row);
  }
  const pager=element("div",undefined,"row");
  const go=start=>metricTasks(group,key,title,expected,start,trigger);
  if(offset>0) pager.append(button("上一页",()=>go(Math.max(0,offset-10))));
  if(offset+items.length<total) pager.append(button("下一页",()=>go(offset+items.length)));
  if (pager.childElementCount) box.append(pager);
 }
 box.focus({preventScroll:true});
 box.scrollIntoView({block:"start"});
}
function metricGroup(group,title,subtitle,counts,labels) {
 const panel=element("article",undefined,"panel metric-group");
 panel.append(element("h2",title),element("p",subtitle));
 const total=Object.values(counts).reduce((a,b)=>a+b,0);
 for (const [key,label] of Object.entries(labels)) {
  const row=element("div",undefined,"metric-row"), bar=element("progress");
  bar.max=total||1; bar.value=counts[key];
  bar.setAttribute("aria-label",label+" "+counts[key]+" 条，共 "+total+" 条");
  const count=counts[key] ? button(String(counts[key]),
   ()=>metricTasks(group,key,title+" / "+label,counts[key])) : element("b","0");
  if (counts[key]) count.setAttribute("aria-label","查看"+title+"中"+label+"的 "+counts[key]+" 条任务");
  row.append(element("span",label),bar,count);
  panel.append(row);
 }
 return panel;
}
function trend(data) {
 const panel=element("article",undefined,"panel trend");
 panel.append(element("h2","每天提交与直接回答"),element("p","两组数字按同一天提交的任务计算。图例可切换显示。"));
 const holder=element("div",undefined,"daily");
 const canvas=element("canvas");
 canvas.id="daily-chart";
 canvas.setAttribute("role","img");
 canvas.setAttribute("aria-label","每日提交和直接回答数量，具体数值见下方每日明细。");
 holder.append(canvas);
 const details=element("details");
 const rows=Object.entries(data).reverse().map(([date,row])=>[date,row.tasks,row.answers]);
 details.append(element("summary","查每日明细"),table(["日期","任务","直接回答"],rows));
 panel.append(holder,details);
 return panel;
}

let trendChart=null;
function destroyTrend() {
 trendChart?.destroy();
 trendChart=null;
}
function drawTrend(data) {
 const canvas=$("daily-chart");
 try {
  const values=Object.values(data);
  trendChart=new Chart(canvas,{
   type:"bar",
   data:{
    labels:Object.keys(data).map(date=>date.slice(5).replace("-","/")),
    datasets:[
     {label:"提交任务",data:values.map(row=>row.tasks),backgroundColor:"#416fc7"},
     {label:"直接回答",data:values.map(row=>row.answers),backgroundColor:"#168474"}
    ]
   },
   options:{
    responsive:true,maintainAspectRatio:false,animation:false,
    interaction:{mode:"index",intersect:false},
    scales:{
     x:{grid:{display:false},ticks:{maxRotation:0,maxTicksLimit:7}},
     y:{beginAtZero:true,ticks:{precision:0,maxTicksLimit:5}}
    },
    datasets:{bar:{borderRadius:3,maxBarThickness:24}},
    plugins:{legend:{position:"bottom",labels:{boxWidth:11,boxHeight:11}}}
   }
  });
 } catch {
  // The accessible table is also usable if an offline asset is unavailable.
  window.Chart?.getChart(canvas)?.destroy();
  const panel=canvas.closest(".trend");
  panel.querySelector("details").open=true;
  panel.querySelector("p").textContent="图表未能加载，请查看每日明细。";
  canvas.parentElement.remove();
 }
}
function renderMetrics(d) {
 const root=$("metrics"), s=d.status, a=d.adoption, v=d.decisions;
 const dates=Object.keys(d.daily);
 const range=element("div",undefined,"metric-range");
 range.append(element("span",dates[0]+" 至 "+dates.at(-1)+" · 北京时间"),
  element("span","离线 "+d.sources.offline+" 条 · 在线 "+d.sources.deepseek+" 条"));
 root.replaceChildren(range);
 if (!d.tasks) {
  const empty=element("article",undefined,"panel metric-empty");
  empty.append(element("h2","这段时间没有可见任务"),element("p","可以切换时间或回答来源，也可以在知识问答中提交一次「检索并生成」。"),
   button("去知识问答",()=>document.querySelector('[data-view="ask"]').click()));
  root.append(empty);
  return;
 }
 const filled=a.used+a.edited+a.unused;
 const cards=element("div",undefined,"metric-cards");
 const ratio=(n,base)=>base?(100*n/base).toFixed(1).replace(/\.0$/,"")+"%":"—";
 cards.append(
  statCard("提交任务",d.tasks+" 条","执行失败 "+s.FAILED+" · 已停止 "+s.CANCELLED+" · 进行中 "+(s.QUEUED+s.RUNNING)),
  statCard("直接回答占比",ratio(v.answer,s.SUCCEEDED),v.answer+" 条直接回答 / "+s.SUCCEEDED+" 条已完成"),
  statCard("用途填写率",ratio(filled,v.answer),filled+" 条已填写 / "+v.answer+" 条直接回答"),
  statCard("已反馈中的采纳率",ratio(a.used+a.edited,filled),(a.used+a.edited)+" 条采用 / "+filled+" 条已填写")
 );
 root.append(cards);
 const hint=element("div",undefined,"metric-hint");
 const problems=s.FAILED+d.reviews.partially_supported+d.reviews.unsupported;
 if (problems) {
  hint.append(element("span","有 "+problems+" 条执行失败或证据支持不足的记录。打开明细可核对原题和引文。"),
   button("查看待复盘任务",()=>metricTasks("attention","problems","执行失败或证据支持不足",problems)));
 } else if (a.missing) {
  hint.append(element("span","有 "+a.missing+" 条直接回答还没填写用途。采纳率只代表已反馈的 "+filled+" 条。"),
   button("查看未填用途的回答",()=>metricTasks("adoption","missing","暂未填写用途",a.missing)));
 } else if (d.reasons.weak_evidence) {
  hint.append(element("span","有 "+d.reasons.weak_evidence+" 条搜到了候选片段，相关性不足。可打开原任务核对。"),
   button("查看有候选的提问",()=>metricTasks("reasons","weak_evidence","有候选但依据不足",d.reasons.weak_evidence)));
 } else if (d.reasons.no_evidence) {
  hint.append(element("span","有 "+d.reasons.no_evidence+" 条没有检出依据。先核对手册是否已发布、是否选对范围。"),
   button("查看缺少依据的提问",()=>metricTasks("reasons","no_evidence","没有检出依据",d.reasons.no_evidence)));
 }
 if (hint.childElementCount) root.append(hint);
 const detail=element("article",undefined,"panel");
 detail.id="metric-tasks";
 detail.hidden=true;
 detail.tabIndex=-1;
 root.append(detail,element("p","点击分类右侧的数字，查看当前时段和来源下的原题。","metric-guide"));
 const grid=element("div",undefined,"metric-grid");
 grid.append(trend(d.daily),
  metricGroup("topics","问题类型","对所有任务按关键词粗分，每题归一类。",d.topics,
   {troubleshooting:"故障排查",comparison:"对比选择",status:"状态查询",procedure:"操作步骤",concept:"概念解释",other:"其他"}),
  metricGroup("decisions","回答结果","只统计执行完成的任务。直接回答可能仍有错误。",v,
   {answer:"直接回答",needs_info:"需要补充",out_of_scope:"拒绝作答",unknown:"未标注"}),
  metricGroup("reasons","为什么没有直接回答","统计需要补充和拒绝作答的 "+(v.needs_info+v.out_of_scope)+" 条。",d.reasons,
   {missing_details:"缺少问题细节",missing_subject:"所问事项或时间未覆盖",split_question:"需要拆分或缩短",rewrite_followup:"请写全追问",live_data:"需要实时数据",partial:"仅有部分依据",incomplete_quote:"缺少完整引文",missing_detail_evidence:"状态码或操作未覆盖",missing_quantity:"数值依据不足",missing_condition:"日期或收费条件未覆盖",weak_evidence:"有候选但依据不足",no_evidence:"没有检出依据",unknown:"原因未标注"}),
  metricGroup("adoption","回答用途","用户自行填写。选择「暂未填写」再保存可撤回。",a,
   {used:"直接采用",edited:"修改后采用",unused:"未采用",missing:"暂未填写"}),
  metricGroup("reviews","人工复核","按完成任务的最新意见统计。另有 "+d.notes+" 条已保存笔记。",d.reviews,
   {supported:"证据支持",partially_supported:"部分支持",unsupported:"证据不支持",missing:"未复核"})
 );
 root.append(grid);
 drawTrend(d.daily);
}
async function analytics() {
 destroyTrend();
 const epoch=++metricEpoch;
 const root=$("metrics");
 root.replaceChildren(element("p","正在汇总可见任务…"));
 try {
  const query=new URLSearchParams(metricFilters());
  const data=await api("/api/analytics?"+query);
  if (!locked && epoch===metricEpoch) renderMetrics(data);
 } catch (e) {
  if (epoch===metricEpoch) root.replaceChildren(element("p","数据暂时不可用，请刷新重试。"));
  throw e;
 }
}
$("metric-days").onchange=$("metric-provider").onchange=()=>action(analytics);
$("metric-refresh").onclick=()=>action(analytics,$("metric-refresh"));
$("record-adoption").onclick=()=>action(async()=>{
 const id=currentRun?.id,choice=$("adoption").value;
 if (!id) return;
 await api("/api/runs/"+id+"/adoption",{choice});
 if (id===currentRun?.id) {
  $("adoption-state").textContent=choice==="clear"?"已撤回，按未填写统计。":"已保存到我的产品看板，可修改或撤回。";
 }
 if (!$("analytics-view").hidden) await analytics();
},$("record-adoption"));

async function loadWorkspace(){
 $("mode").textContent="v"+config.version+" · "+(config.semantic_ready?"BGE 本地就绪":"关键词检索")+" · "+(config.live_enabled?"真实模型可选":"离线摘录");
 if(config.live_enabled){const o=element("option","真实 DeepSeek · 付费");o.value="deepseek";$("provider").append(o);}
 if(!config.semantic_ready){for(const o of $("retrieval-mode").options)if(o.value!=="bm25")o.disabled=true;$("compare").disabled=$("run-evaluation").disabled=true;}
 await sessions();if(!$("sessions").value){await api("/api/sessions",{title:"我的第一个知识会话"});await sessions();}await refreshScope();
 try{const draft=!ticket&&JSON.parse(sessionStorage.getItem("insight-draft-v3")||"null");if(draft){$("question").value=draft.question;requestKey=draft.requestKey;if([...$("sessions").options].some(o=>o.value===draft.session))$("sessions").value=draft.session;if(config.semantic_ready)$("retrieval-mode").value=draft.retrieval_mode;restoreScope(draft.document);}}catch{}
 await runs();
}
async function connect() {
 const response=await request("/api/config");
 if (response.status===401) {
  signInView("仅可访问所属部门的资料和自己的工作记录。");
  return;
 }
 if(!response.ok)throw new Error("账号服务暂不可用，请稍后刷新。");
 config=await response.json();
 if (config.account) showTeam();
 await loadWorkspace();
 $("entry").hidden=true;
 $("workspace-nav").hidden=$("workspace").hidden=false;
}
$("signin").onsubmit=async event=>{
 event.preventDefault();
 if ($("enter").disabled) return;
 const key=$("access-key").value.trim();
 $("access-key").value="";
 $("enter").disabled=true;
 try {
  const response=await request("/api/auth/login",{},key);
  if(!response.ok) {
   signInView(response.status===401?"密钥无效或账号已停用，请重新输入。":"账号服务暂不可用，请稍后再试。",true);
   return;
  }
  ticket=(await response.json()).token;
  await connect();
 } catch {
  if (ticket) lockPage();
  else signInView("连接失败，请检查团队服务。",true);
 } finally { if ($("enter")) $("enter").disabled=false; }
};
window.addEventListener("pagehide",()=>{if(ticket)clearTeam()});
window.addEventListener("pageshow",event=>{if(event.persisted && locked)location.reload()});
connect().catch(error=>{
 $("access-title").textContent="暂时无法打开工作台";
 $("access-message").textContent=error.message;
});
