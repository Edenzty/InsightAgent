// Execute exactly the scoring rules embedded in the offline moderator page.
const {test}=require("node:test");
const assert=require("node:assert/strict");
const fs=require("node:fs");
const vm=require("node:vm");
const path=require("node:path");
const html=fs.readFileSync(path.join(__dirname,"../docs/usability.html"),"utf8");
const scripts=Array.from(html.matchAll(/<script[^>]*>([\s\S]*?)<\/script>/g),m=>m[1]);
assert.equal(scripts.length,2);
new vm.Script(scripts.join("\n"));
const api=vm.runInNewContext(scripts[0]+"\n;({schedule,success,describe,median,mergeReport})");
function batch(){
  return Array.from({length:8},(_,person)=>api.schedule(person).map(t=>({
    ...t,person,correct:true,source:t.method!=="guard",help:false,end:"answered",
    seconds:t.method==="book"?50+person:35,ease:"skip",block:"none"
  }))).flat();
}
test("counterbalance question and method order, then check the live-data boundary",()=>{
  const rows=batch();
  for(const task of ["A","B"]) for(const method of ["book","agent"]) for(const order of [1,2]){
    assert.equal(rows.filter(t=>t.task===task&&t.order===order&&t.method===method).length,2);
  }
  assert.equal(rows.filter(t=>t.task==="C"&&t.order===3&&t.method==="guard").length,8);
  const d=api.describe(rows);
  assert.equal(d.paired,8);
  assert.equal(d.saved,18.5);
  assert.equal(d.advance,true);
  assert.equal(d.totals.book.ease_median,null);
});
test("retain assistance, timeout, missing citation, wrong answer and incomplete pairs",()=>{
  const rows=batch();
  rows[0].help=true;
  rows[0].block=rows[1].block=rows[3].block="entry";
  rows[3].source=false;
  rows[6].correct=false;
  rows[9].end="timeout";
  rows[12].seconds=180;
  const d=api.describe(rows);
  assert.equal(d.paired,3);
  assert.equal(d.advance,false);
  assert.equal(d.totals.book.n,8);
  assert.equal(d.totals.agent.n,8);
  assert.equal(d.totals.book.helped,1);
  assert.equal(d.totals.agent.timeout,1);
  assert.equal(d.friction.entry,2);
  assert.equal(api.describe(rows.slice(0,1)).saved,null);
  assert.equal(api.describe(rows.slice(0,1)).complete,0);
});
test("speed alone cannot pass a safety failure or an incomplete pilot",()=>{
  const rows=batch();
  assert.equal(api.describe(rows.slice(0,23)).advance,false);
  rows[2].correct=false;
  assert.equal(api.describe(rows).advance,false);
  rows[2].correct=true;
  for(const r of rows) r.seconds=10;
  assert.equal(api.describe(rows).advance,false);
});

function backup() {
 const rows=batch().map(r=>({...r,person:"P0"+(r.person+1),source:r.method==="guard"?null:r.source,independent:false}));
 return {protocol:"IA-handbook-v1",mode:"study",limitSeconds:180,version:"abcdef1",rows,summary:{advance:false}};
}
const empty=()=>({rows:[],version:"abcdef1"});
test("restore only validated grading fields and recompute the study",()=>{
 const file=backup(),state=empty();
 state.rows=api.mergeReport(state,"study",{...file,rows:file.rows.slice(0,2).reverse()});
 const added=api.mergeReport(state,"study",file);
 assert.equal(added.length,22);
 state.rows.push(...added);
 assert.equal("independent" in state.rows[0],false);
 assert.equal(api.describe(state.rows).advance,true);
 assert.equal(api.mergeReport(state,"study",file).length,0);
 file.rows[23].ease="1";
 assert.throws(()=>api.mergeReport(state,"study",file),/冲突/);
 assert.equal(state.rows.at(-1).ease,"skip");
});
test("keep exercise, withdrawn, invalid and out-of-order records out of the study",()=>{
 const file=backup(),state=empty();
 for(const patch of [{mode:"practice"},{version:"badbad1"},{protocol:"new"},{limitSeconds:10},
   {rows:file.rows.slice(1)},{rows:[file.rows[0],file.rows[0]]},{rows:[]}])
  assert.throws(()=>api.mergeReport(state,"study",{...file,...patch}));
 for(const patch of [{person:"P09"},{person:"练习"},{order:"1"},{source:"yes"},{method:"agent"},
   {seconds:180},{seconds:-1},{seconds:null},{ease:3},{help:true},{correct:false},
   {end:"stopped"},{block:"constructor"},{block:"timeout"},{name:"extra"}])
  assert.throws(()=>api.mergeReport(state,"study",{...file,rows:[{...file.rows[0],...patch}]}));
 assert.throws(()=>api.mergeReport({...state,active:{}},"study",file));
 assert.throws(()=>api.mergeReport({...state,removed:["P08"]},"study",file),/删除/);
 assert.equal(state.rows.length,0);
});
test("exercise backup can keep an incomplete timed-out attempt",()=>{
 const file=backup(),row={...file.rows[0],person:"练习",end:"timeout",seconds:180,correct:false,source:false,block:"timeout"};
 const restored=api.mergeReport(empty(),"practice",{...file,mode:"practice",rows:[row]});
 assert.equal(api.describe(restored).totals.book.timeout,1);
 assert.equal(api.describe(restored).paired,0);
});
