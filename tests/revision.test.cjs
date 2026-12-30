const {test} = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");
const path = require("node:path");
const library = require("../insight_agent/web/vendor/diff.min.js");
const source = fs.readFileSync(path.join(__dirname, "../insight_agent/web/editor.js"), "utf8");
const delta = vm.runInNewContext(source + "\n;revisionDelta");

test("unsaved changes are compared against the selected head, retaining literal text", () => {
  const patch = delta("旧版\n<说明>\n尾行", "新版\n<说明>\n尾行", library);
  assert.equal(patch.hunks.length, 1);
  assert.equal(patch.hunks[0].lines.join("\n"), "-旧版\n+新版\n <说明>");
  assert.equal(delta("相同\r\n", "相同\n", library).same, true);
  assert.ok(delta("相同", "相同\n", library).hunks.length);
});

test("missing component or an edit beyond the limit falls back to the original", () => {
  assert.equal(delta("a", "b"), null);
  const large = "单行\n".repeat(180);
  assert.equal(delta(large, "另一行\n".repeat(180), library), null);
  assert.equal(delta("单行\n".repeat(7000), "", library), null);
  assert.equal(delta("a", "b", {structuredPatch() { return undefined; }}), null);
});
