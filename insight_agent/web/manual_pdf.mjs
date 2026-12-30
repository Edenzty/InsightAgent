// PDF.js reads local bytes in its own worker. The editor receives only text.
const LIMIT = 100000;
class ImportError extends Error {}
const message = "无法完整读取 PDF。请检查文件是否损坏，或另存为可复制的文本。";
export function pageText(items) {
  const rows = [];
  let row = "";
  for (const item of items) {
    if (typeof item.str !== "string") continue;
    row += item.str;
    if (item.hasEOL) {
      rows.push(row);
      row = "";
    }
  }
  rows.push(row);
  // Keep PDF text from opening Markdown sections or code fences across pages.
  return rows.join("\n").replace(/\r\n?|[\v\f\x1c-\x1e\x85\u2028\u2029]/g, "\n")
    .replace(/[\x00-\x08\x0e-\x1b\x1f]/g, "")
    .trim().split("\n").map(line => /^(?:#{1,6}\s|\x60{3}|~~~)/.test(line.trimStart())
      ? "\\" + line : line).join("\n");
}

export async function collectPages(doc, signal, progress) {
  if (!Number.isInteger(doc.numPages) || doc.numPages < 1) throw Error(message);
  if (doc.numPages > 80) throw new ImportError("最多读取 80 页。请先按章节拆分 PDF。");
  let content = "", size = 0;
  const missing = [];
  for (let i = 1; i <= doc.numPages; i++) {
    signal.throwIfAborted();
    progress(i, doc.numPages);
    const page = await doc.getPage(i);
    try {
      signal.throwIfAborted();
      const text = pageText((await page.getTextContent()).items);
      if (!text) {
        missing.push(i);
        continue;
      }
      const part = (content ? "\n\n" : "") + "## PDF 第 " + i + " 页\n" + text;
      size += [...part].length;
      if (size > LIMIT) throw new ImportError("加上页码后超过 10 万字，请拆分 PDF 后导入。");
      content += part;
    } finally {
      page.cleanup();
    }
  }
  if (!content) throw new ImportError("没有可读取的文字。扫描件需先做文字识别，原稿已保留。");
  return { content, missing, total: doc.numPages };
}

export async function readPdf(file, signal, progress) {
  if (file.size > 12 * 1024 * 1024) throw Error("PDF 最大 12 MiB，请先拆分文件。");
  const pdf = await import("./vendor/pdf.min.mjs");
  pdf.GlobalWorkerOptions.workerSrc = new URL("./vendor/pdf.worker.min.mjs", import.meta.url).href;
  const data = new Uint8Array(await file.arrayBuffer());
  signal.throwIfAborted();
  const task = pdf.getDocument({
    data, cMapUrl: new URL("./vendor/cmaps/", import.meta.url).href,
    cMapPacked: true, useWorkerFetch: true, disableFontFace: true,
    useWasm: false, isEvalSupported: false, stopAtErrors: true,
  });
  let abort;
  const cancelled = new Promise((_, reject) => {
    abort = () => reject(new ImportError("已停止读取。"));
    task.onPassword = () => reject(new ImportError("不读取加密 PDF，请改用有权使用的未加密文本。"));
  });
  signal.addEventListener("abort", abort, { once: true });
  try {
    return await Promise.race([
      task.promise.then(doc => collectPages(doc, signal, progress)),
      cancelled,
    ]);
  } catch (error) {
    if (error instanceof ImportError) throw error;
    throw Error(message, {cause:error});
  } finally {
    signal.removeEventListener("abort", abort);
    await task.destroy().catch(() => {});
  }
}
