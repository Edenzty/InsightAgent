import { test } from "node:test";
import assert from "node:assert/strict";
import { collectPages, pageText, readPdf } from "../insight_agent/web/manual_pdf.mjs";

function documentFor(...pages) {
  return {
    numPages: pages.length, cleaned: [],
    async getPage(i) {
      return {
        getTextContent: async () => {
          if (pages[i-1] instanceof Error) throw pages[i-1];
          return {items:[{str:pages[i-1]}]};
        },
        cleanup: () => this.cleaned.push(i)
      };
    }
  };
}

const signal = new AbortController().signal;
const idle = () => {};

test("merge fragments, preserve EOL, do not treat PDF text as headings or fences", () => {
  assert.equal(pageText([{str:"售"}, {str:"后",hasEOL:true}, {str:"# 内容\r\n~~~\n\x60\x60\x60"}]),
    "售后\n\\# 内容\n\\~~~\n\\\x60\x60\x60");
});

test("a blank middle page keeps the original page numbers", async () => {
  const doc = documentFor("第一段", "  ", "第三段");
  const result = await collectPages(doc,signal,idle);
  assert.deepEqual(result,{content:"## PDF 第 1 页\n第一段\n\n## PDF 第 3 页\n第三段",missing:[2],total:3});
  assert.deepEqual(doc.cleaned,[1,2,3]);
});

test("no text layer cannot replace a draft", async () => {
  await assert.rejects(collectPages(documentFor("", " "),signal,idle), /扫描件/);
});

test("size, number of pages and final length are checked, never truncated", async () => {
  await assert.rejects(readPdf({size:12*1024*1024+1},signal,idle), /12 MiB/);
  await assert.rejects(collectPages({numPages:81},signal,idle), /80 页/);
  const doc = documentFor("文".repeat(100000));
  await assert.rejects(collectPages(doc,signal,idle), /10 万字/);
  assert.deepEqual(doc.cleaned,[1]);
});

test("a damaged second page rejects the whole import and releases both pages", async () => {
  const doc = documentFor("不要提前写入",new Error("bad page"));
  await assert.rejects(collectPages(doc,signal,idle), /bad page/);
  assert.deepEqual(doc.cleaned,[1,2]);
});

test("a cancelled import does not read the following pages", async () => {
  const controller = new AbortController();
  const doc = documentFor("one","two");
  await assert.rejects(collectPages(doc,controller.signal,()=>controller.abort()), {name:"AbortError"});
  assert.deepEqual(doc.cleaned,[1]);
});
