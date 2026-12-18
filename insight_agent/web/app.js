"use strict";
const $=id=>document.getElementById(id);
let currentRun=null,requestKey=crypto.randomUUID(),pollTimer=null,runEpoch=0,evaluationTimer=null,config=null;
const statusLabels={QUEUED:"排队中",RUNNING:"执行中",SUCCEEDED:"已完成",FAILED:"执行失败",CANCELLED:"已停止"};
const modes={bm25:"关键词 BM25",vector:"本地 BGE 向量",hybrid:"混合检索 RRF"};
const errors={semantic_model_not_ready:"本地向量模型尚未准备，请先运行 prepare-model。",live_not_enabled:"真实模型尚未开启。",run_not_cancellable:"任务已经结束，无法停止。",only_failed_runs_retry:"只有失败任务可以继续。",active_revision_changed:"发布版本已经变化，请刷新后核对。",queue_capacity:"队列已满，请等待现有任务结束。",document_scope_not_published:"所选文档尚未发布或已退役。",request_key_body_conflict:"请求编号对应的内容不同，请开启新任务。"};
function element(tag,text,cls){const node=document.createElement(tag);if(text!==undefined)node.textContent=text;if(cls)node.className=cls;return node;}
function notice(text,bad=false){$("notice").hidden=false;$("notice").textContent=text;$("notice").className=bad?"bad":"";}
async function api(path,body){
 const options={headers:{"X-Insight-Local":"1"}};
 if(body!==undefined){options.method="POST";options.headers["Content-Type"]="application/json";options.body=JSON.stringify(body);}
 const response=await fetch(path,options),data=await response.json();
 if(!response.ok)throw new Error(errors[data.error]||data.error||"参数或服务状态异常");
 return data;
}
async function action(fn,button){if(button?.disabled)return;if(button)button.disabled=true;try{await fn();}catch(e){notice(e.message,true);}finally{if(button)button.disabled=false;}}
function button(label,fn,cls="secondary"){const b=element("button",label,cls);b.onclick=()=>action(fn,b);return b;}
function table(head,rows){const wrap=element("div",undefined,"table-scroll"),t=element("table"),thead=element("thead"),tr=element("tr"),body=element("tbody");head.forEach(h=>tr.append(element("th",h)));thead.append(tr);t.append(thead);rows.forEach(row=>{const tr=element("tr");row.forEach(v=>tr.append(element("td",v)));body.append(tr);});t.append(body);wrap.append(t);return wrap;}
function scope(){return $("document-scope").value?[$("document-scope").value]:[];}
function searchInput(){return {query:$("question").value,mode:$("retrieval-mode").value,document_ids:scope()};}
function changed(){requestKey=crypto.randomUUID();persistDraft();}
function persistDraft(){sessionStorage.setItem("insight-draft-v3",JSON.stringify({question:$("question").value,provider:$("provider").value,retrieval_mode:$("retrieval-mode").value,document:$("document-scope").value,session:$("sessions").value,requestKey}));}
async function sessions(){
 const all=await api("/api/sessions"),selected=$("sessions").value;$("sessions").replaceChildren();
 all.forEach(s=>{const o=element("option",s.title+" · "+s.id);o.value=s.id;$("sessions").append(o);});
 if(all.some(s=>s.id===selected))$("sessions").value=selected;
}
async function refreshScope(){
 const selected=$("document-scope").value,docs=await api("/api/documents");
 $("document-scope").replaceChildren(element("option","全部已发布资料"));$("document-scope").firstChild.value="";
 docs.filter(d=>!d.retired&&d.active_revision!==null).forEach(d=>{const o=element("option",d.title+" · r"+d.active_revision);o.value=d.id;$("document-scope").append(o);});
 if(docs.some(d=>d.id===selected&&!d.retired&&d.active_revision!==null))$("document-scope").value=selected;
}
async function runs(){
 const list=await api("/api/runs?session_id="+encodeURIComponent($("sessions").value));$("runs").replaceChildren();
 if(!list.length)$("runs").append(element("p","暂无任务。输入问题后开始。","muted"));
 for(const r of list){const card=element("div",undefined,"item");card.append(element("strong",r.question),element("small",(statusLabels[r.status]||r.status)+" · "+modes[r.retrieval_mode]+" · 尝试 "+r.attempt+" 次 · "+r.id,"status-"+r.status));card.append(button("查看记录",()=>openRun(r.id)));$("runs").append(card);}
}
function quoteLocation(chunk, quote, location = chunk.location) {
 if (!location || !quote) return location;
 const offset = chunk.text.indexOf(quote);
 if (offset === -1) return location;
 const lineAt = index => location.start_line + chunk.text.slice(0, index).split("\n").length - 1;
 return {
  ...location,
  start_line: lineAt(offset),
  end_line: lineAt(offset + quote.length - 1),
 };
}
function sourcePosition(chunk, location) {
 const path = location?.section_path ?? [chunk.section];
 const section = path.filter((name, index) => name && (index || name !== chunk.title)).join(" › ");
 const range = location ? (location.start_line === location.end_line
  ? `第 ${location.start_line} 行`
  : `第 ${location.start_line}–${location.end_line} 行`) : null;
 return [section || "正文", range, `修订 r${chunk.revision}`].filter(Boolean).join(" · ");
}
function sourceReference(chunk, { quote, showRank = true } = {}) {
 const reference = element("div", undefined, "source-reference");
 let location = quoteLocation(chunk, quote);
 const position = element("div", sourcePosition(chunk, location), "source-position");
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
   location = quoteLocation(chunk, quote, excerpt.location);
   position.textContent = sourcePosition(chunk, location);
   const rows = excerpt.lines.map((text, index) => {
    const line = excerpt.first_line + index;
    const hit = line >= location.start_line && line <= location.end_line;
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
async function openRun(id){
 if(pollTimer)clearTimeout(pollTimer);const epoch=++runEpoch;
 const [r,events]=await Promise.all([api("/api/runs/"+id),api("/api/runs/"+id+"/events")]);if(epoch!==runEpoch)return;
 currentRun=r;$("run-state").textContent=statusLabels[r.status]||r.status;$("answer").replaceChildren();
 const done=r.status==="SUCCEEDED",failed=r.status==="FAILED",active=["QUEUED","RUNNING"].includes(r.status);
 $("result-actions").hidden=false;$("save-note").hidden=$("export").hidden=!done;$("retry").hidden=$("restart").hidden=!failed;$("cancel").hidden=!active;$("review-panel").hidden=!done;
 $("export").href="/api/runs/"+id+"/export";
 if(r.result){
  const x=r.result;
  $("answer").append(element("p",({answer:"找到资料",needs_info:"需要补充信息",out_of_scope:"知识库未覆盖"}[x.decision]||x.decision)+" · "+x.summary),element("p",r.snapshot.id+" · "+modes[x.retrieval_mode]+" · "+x.elapsed_ms+" ms"+(x.resumed?" · 从检查点恢复":""),"source"));
  const readEvidence = (x.evidence || []).map(chunk => ({
   ...chunk,
   location: r.source_locations?.[chunk.chunk_id] ?? chunk.location,
  }));
  const byId = new Map(readEvidence.map(chunk => [chunk.chunk_id, chunk]));
  for (const claim of x.claims) {
   const card = element("div", undefined, "claim");
   card.append(element("p", claim.text), element("div", claim.quote, "quote"));
   const source = byId.get(claim.chunk_id);
   card.append(source ? sourceReference(source, { quote: claim.quote, showRank: false })
    : element("small", "没有找到该引文的来源记录。", "source"));
   $("answer").append(card);
  }
  x.questions.forEach(q=>$("answer").append(element("p",q)));
  if (readEvidence.length) {
   const detail=element("details"),body=element("div");detail.append(element("summary","本次读取的全部资料"),body);evidence(readEvidence,body);$("answer").append(detail);
  }
  $("review-state").textContent=r.feedback?"已复核："+({supported:"证据支持",partially_supported:"部分支持",unsupported:"证据不支持"}[r.feedback.verdict])+" · 绑定结果摘要 "+r.feedback.result_hash.slice(0,12):"尚未人工复核。";
  if(r.feedback){$("verdict").value=r.feedback.verdict;$("review-comment").value=r.feedback.comment;}
  else $("review-comment").value="";
 }else $("answer").append(element("p",r.error||"正在读取会话、检索和核对证据…"));
 if(active)$("answer").append(element("p","停止任务可阻止后续步骤，在途模型请求仍可能计费。","muted"));
 const attemptBox=element("details");attemptBox.append(element("summary","执行尝试与恢复记录"),table(["尝试","状态","错误"],r.attempts.map(a=>[a.attempt,statusLabels[a.status]||a.status,a.error||"—"])));$("answer").append(attemptBox);
 const phases={graph_started:"开始工作流",graph_resumed:"从检查点继续",model_started:"调用模型",model_finished:"模型响应完成",tool_started:"开始工具",tool_finished:"工具完成",tool_blocked:"拦截越界工具"};
 const timeline=element("details"),items=element("ul",undefined,"timeline");timeline.append(element("summary","阶段事件 · "+events.length+" 条"),items);
 events.forEach(e=>{const li=element("li");li.append(element("strong","#"+e.sequence+" "+(phases[e.kind]||e.kind)),element("span"," · 尝试"+e.attempt+(e.payload.tool?" · "+e.payload.tool:"")+" · "+e.created_at));items.append(li);});$("answer").append(timeline);
 const trace=element("details");trace.append(element("summary","工具参数与检索排名"),element("pre",JSON.stringify(r.trace,null,2)));$("answer").append(trace);
 if(active)pollTimer=setTimeout(()=>action(()=>openRun(id)),700);else await runs();
}
async function documents(){
 const docs=await api("/api/documents");$("documents").replaceChildren();
 for(const d of docs){
  const card=element("div",undefined,"item");card.append(element("strong",d.title),element("small",d.id+" · 已发布 "+(d.active_revision===null?"无":"r"+d.active_revision)+" · 最新草稿 r"+d.latest_revision+(d.retired?" · 已退役":"")));
  const row=element("div",undefined,"row"),select=element("select");select.setAttribute("aria-label",d.title+" 修订");
  for(let rev=d.latest_revision;rev>=1;rev--){const o=element("option","修订 r"+rev);o.value=rev;select.append(o);}
  row.append(select,button("发布 / 回滚",async()=>{await api("/api/documents/"+d.id+"/publish",{revision:Number(select.value),expected_active:d.active_revision});changed();await documents();notice("已切换发布版本，历史任务保持原资料。");},"primary"));
  const retire=button("退役",async()=>{await api("/api/documents/"+d.id+"/retire",{expected_active:d.active_revision});await documents();});retire.disabled=d.retired||d.active_revision===null;row.append(retire);
  const diff=element("div");
  if(d.latest_revision>1)row.append(button("与前版比较",async()=>{const to=Number(select.value),from=Math.max(1,to-1);const r=await api("/api/documents/"+d.id+"/diff?from_revision="+from+"&to_revision="+to);diff.replaceChildren(element("p","新增 "+r.added_lines+" 行 / 删除 "+r.removed_lines+" 行","muted"),element("pre",r.diff||"正文没有变化"));}));
  card.append(row,diff);$("documents").append(card);
 }
 await refreshScope();
}
async function notes(){
 const list=await api("/api/notes");$("notes").replaceChildren();
 if(!list.length)$("notes").append(element("p","完成问答后，可显式保存笔记。","muted"));
 list.forEach(n=>{const details=element("details");details.append(element("summary",n.title+" · "+n.id),element("pre",n.markdown));$("notes").append(details);});
}
async function evaluationList(){
 const rows=await api("/api/evaluations");$("evaluation-list").replaceChildren();
 for(const r of rows){const card=element("div",undefined,"item");card.append(element("strong",r.id),element("small",(r.split==="test"?"冻结测试集":"开发集")+" · "+statusLabels[r.status]),button("查看报告",()=>openEvaluation(r.id)));$("evaluation-list").append(card);}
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
 else{$("evaluation-report").replaceChildren(element("p",(statusLabels[r.status]||r.status)+(r.error?" · "+r.error:"")));if(["QUEUED","RUNNING"].includes(r.status))evaluationTimer=setTimeout(()=>action(()=>openEvaluation(id)),1000);}
 await evaluationList();
}
document.querySelectorAll(".nav").forEach(b=>b.onclick=()=>action(async()=>{
 ["ask","library","evaluation","notes"].forEach(v=>$(v+"-view").hidden=v!==b.dataset.view);document.querySelectorAll(".nav").forEach(x=>x.classList.toggle("selected",x===b));
 $("heading").textContent={ask:"知识问答",library:"文档与修订",evaluation:"检索评测",notes:"我的笔记"}[b.dataset.view];
 if(b.dataset.view==="library")await documents();if(b.dataset.view==="notes")await notes();if(b.dataset.view==="evaluation")await evaluationList();
}));
$("new-session").onclick=()=>action(async()=>{const s=await api("/api/sessions",{title:"知识任务 "+new Date().toLocaleTimeString("zh-CN")});await sessions();$("sessions").value=s.id;changed();await runs();},$("new-session"));
$("sessions").onchange=()=>{if(pollTimer)clearTimeout(pollTimer);runEpoch++;changed();action(runs);};
$("question").oninput=changed;$("provider").onchange=$("retrieval-mode").onchange=$("document-scope").onchange=changed;
$("search").onclick=()=>action(async()=>{const r=await api("/api/search",searchInput());evidence(r.results,$("search-results"));notice(modes[r.mode]+" · "+r.results.length+" 条 · "+r.elapsed_ms+" ms"+(r.evidence_gate?"":" · 相关性不足"));},$("search"));
$("compare").onclick=()=>action(async()=>{const r=await api("/api/search/compare",searchInput());comparison(r.methods,$("search-results"));},$("compare"));
$("ask").onclick=()=>action(async()=>{persistDraft();const r=await api("/api/runs",{session_id:$("sessions").value,question:$("question").value,provider:$("provider").value,request_key:requestKey,retrieval_mode:$("retrieval-mode").value,document_ids:scope()});await openRun(r.id);},$("ask"));
$("save-note").onclick=()=>action(async()=>{const n=await api("/api/runs/"+currentRun.id+"/note",{});notice((n.replayed?"复用笔记 ":"已保存笔记 ")+n.id);},$("save-note"));
$("retry").onclick=()=>action(async()=>{await api("/api/runs/"+currentRun.id+"/retry",{});await openRun(currentRun.id);},$("retry"));
$("restart").onclick=()=>action(async()=>{await api("/api/runs/"+currentRun.id+"/retry",{restart:true});await openRun(currentRun.id);},$("restart"));
$("cancel").onclick=()=>action(async()=>{await api("/api/runs/"+currentRun.id+"/cancel",{});await openRun(currentRun.id);},$("cancel"));
$("review").onclick=()=>action(async()=>{await api("/api/runs/"+currentRun.id+"/feedback",{verdict:$("verdict").value,comment:$("review-comment").value});await openRun(currentRun.id);notice("人工复核已绑定当前答案。");},$("review"));
$("file").onchange=()=>action(async()=>{const file=$("file").files[0];if(!file)return;if(file.size>300000||!/\.(md|txt)$/i.test(file.name))throw new Error("仅支持较小的 Markdown 或 TXT 文件");$("doc-content").value=await file.text();$("doc-title").value=file.name.replace(/\.(md|txt)$/i,"");$("doc-source").value="local-file:"+file.name;});
$("stage").onclick=()=>action(async()=>{const r=await api("/api/documents",{id:$("doc-id").value,title:$("doc-title").value,source:$("doc-source").value,content:$("doc-content").value});$("preview").replaceChildren(element("p","修订 r"+r.revision+(r.unchanged?" · 内容未变化":" · 尚未发布")));if(r.preview){const box=element("div");evidence(r.preview,box);$("preview").append(box);}await documents();},$("stage"));
$("refresh-docs").onclick=()=>action(documents);$("refresh-runs").onclick=()=>action(runs);$("refresh-evaluations").onclick=()=>action(evaluationList);
$("run-evaluation").onclick=()=>action(async()=>{const r=await api("/api/evaluations",{split:$("eval-split").value});await openEvaluation(r.id);},$("run-evaluation"));
$("new-task").onclick=()=>{changed();notice("已开启新任务；再次提交会按当前资料版本检索。");};
action(async()=>{
 config=await api("/api/config");$("mode").textContent="v"+config.version+" · "+(config.semantic_ready?"BGE 本地就绪":"关键词检索")+" · "+(config.live_enabled?"真实模型可选":"离线摘录");
 if(config.live_enabled){const o=element("option","真实 DeepSeek · 付费");o.value="deepseek";$("provider").append(o);}
 if(!config.semantic_ready){for(const o of $("retrieval-mode").options)if(o.value!=="bm25")o.disabled=true;$("compare").disabled=$("run-evaluation").disabled=true;}
 await sessions();if(!$("sessions").value){await api("/api/sessions",{title:"我的第一个知识会话"});await sessions();}await refreshScope();
 try{const draft=JSON.parse(sessionStorage.getItem("insight-draft-v3")||"null");if(draft){$("question").value=draft.question;requestKey=draft.requestKey;if([...$("sessions").options].some(o=>o.value===draft.session))$("sessions").value=draft.session;if(config.semantic_ready)$("retrieval-mode").value=draft.retrieval_mode;$("document-scope").value=draft.document;}}catch{}
 await runs();
});
