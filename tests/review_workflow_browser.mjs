import { spawn } from "node:child_process";
import { mkdtemp, readdir, readFile, rm } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";
import { pathToFileURL } from "node:url";
import assert from "node:assert/strict";
// Optional end-to-end check using the 17-session frozen study exported to a local folder.
const [executable, directory, sandboxOption] = process.argv.slice(2);
if (!executable || !directory)
  throw new Error("Usage: node tests/review_workflow_browser.mjs CHROME REPORT_DIRECTORY [--no-sandbox]");
const base = resolve(directory),
  temp = await mkdtemp(join(tmpdir(), "scanner-review-chrome-"));
const args = [
  "--disable-gpu",
  "--disable-background-networking",
  "--host-resolver-rules=MAP * ~NOTFOUND",
  "--no-first-run",
  "--headless",
  "--user-data-dir=" + temp,
  "--remote-debugging-pipe",
  "about:blank",
];
if (sandboxOption === "--no-sandbox") args.unshift(sandboxOption);
const browser = spawn(executable, args, { stdio: ["ignore", "ignore", "pipe", "pipe", "pipe"] });
const stopped = new Promise((resolve) => browser.once("close", resolve));
let id = 0,
  buffer = "",
  sessionId,
  pageErrors = [];
const tasks = new Map();
browser.stdio[4].on("data", (chunk) => {
  buffer += chunk.toString();
  let i;
  while ((i = buffer.indexOf("\0")) >= 0) {
    const line = buffer.slice(0, i);
    buffer = buffer.slice(i + 1);
    if (!line) continue;
    const m = JSON.parse(line);
    if (m.method === "Runtime.exceptionThrown")
      pageErrors.push(m.params.exceptionDetails.exception?.description || m.params.exceptionDetails.text);
    if (tasks.has(m.id)) {
      const finish = tasks.get(m.id);
      tasks.delete(m.id);
      finish(m);
    }
  }
});
browser.stderr.on("data", (d) => {
  if (String(d).includes("FATAL")) console.error(String(d).slice(0, 350));
});
browser.stdio[3].on("error", () => {});
function send(method, params = {}, session = sessionId) {
  return new Promise((resolve, reject) => {
    const n = ++id,
      t = setTimeout(() => {
        tasks.delete(n);
        reject(new Error("Timeout on " + method));
      }, 8000);
    tasks.set(n, (m) => {
      clearTimeout(t);
      if (m.error) reject(new Error(m.error.message));
      else resolve(m.result);
    });
    browser.stdio[3].write(
      JSON.stringify({ id: n, method, params, ...(session ? { sessionId: session } : {}) }) + "\0"
    );
  });
}
async function evaluate(expression, session = sessionId) {
  const v = await send("Runtime.evaluate", { expression, returnByValue: true, awaitPromise: true }, session);
  if (v.exceptionDetails)
    throw new Error(v.exceptionDetails.exception?.description || v.exceptionDetails.text);
  return v.result.value;
}
const pause = () => new Promise((r) => setTimeout(r, 60));
async function until(expression, session = sessionId) {
  for (let i = 0; i < 80; i++) {
    try {
      if (await evaluate(expression, session)) return;
    } catch {}
    await pause();
  }
  throw new Error(
    "Didn't reach " +
      expression +
      "; page: " +
      JSON.stringify(
        await evaluate(
          "({url:location.href,ready:document.readyState,text:document.documentElement.outerHTML.slice(0,2100)})",
          session
        )
      )
  );
}
const pick = async (s) => {
  await evaluate(
    "document.querySelector('#symbol').value=" +
      JSON.stringify(s) +
      ";document.querySelector('#search').requestSubmit()"
  );
};
const day = async (d) => {
  await evaluate(
    "document.querySelector('#day').value=" +
      JSON.stringify(d) +
      ";document.querySelector('#day').dispatchEvent(new Event('change'))"
  );
  await until(
    "document.querySelector('#source-links a').href.includes(" +
      JSON.stringify(d) +
      ") && document.querySelector('#security h2')"
  );
};
try {
  const t = await send("Target.createTarget", { url: "about:blank" });
  sessionId = (await send("Target.attachToTarget", { targetId: t.targetId, flatten: true })).sessionId;
  await send("Runtime.enable");
  await send("Page.enable");
  await send("Page.bringToFront");
  await send("Browser.setDownloadBehavior", { behavior: "allow", downloadPath: temp }, null);
  await send("Page.navigate", { url: pathToFileURL(base + "/index.html").href });
  await until(
    "document.body.innerText.includes('AME') && document.body.innerText.includes('LOGI') && document.body.innerText.includes('暂停')"
  );
  await evaluate("document.querySelector('a[href*=\"mode=discovery\"]').click()");
  await until("document.querySelector('#list')?.innerText.includes('PLTR、APH、CRSR')");
  await evaluate(
    "document.querySelector('#budget').value='3';document.querySelector('#budget').dispatchEvent(new Event('change'))"
  );
  assert.equal(await evaluate("document.querySelectorAll('#list > button.item').length"), 3);
  await pick("TLN");
  assert(
    (await evaluate("document.querySelector('#security').innerText")).includes("日报 15/15 · 全池 #122")
  );
  await pick("HEI");
  assert((await evaluate("document.querySelector('#security').innerText")).includes("+8.092%"));
  await pick("ARBK");
  assert(
    (await evaluate("document.querySelector('#security').innerText")).includes("DOLLAR_VOLUME_BELOW_MIN")
  );
  await pick("ZZZZNOCOMPANY");
  assert((await evaluate("document.querySelector('#security').innerText")).includes("不在当期归档的发现池"));
  await day("2026-11-09");
  await pick("IFF");
  assert((await evaluate("document.querySelector('#security').innerText")).includes("只有估值分项变化"));
  await day("2026-11-30");
  await pick("CTAS");
  await evaluate(
    "document.querySelector('#security select').value='wait';document.querySelectorAll('#security textarea').forEach(e=>e.value='frozen-case-'+e.name);document.querySelector('#security form').requestSubmit()"
  );
  await until("document.querySelector('#status').textContent.includes('已保存')");
  await day("2026-12-01");
  await until("document.querySelector('#alerts').innerText.includes('1 项')");
  await evaluate("document.querySelector('[data-mode=personal]').click()");
  assert((await evaluate("document.querySelector('#list').innerText")).includes("原先优先复核的条件已失效"));
  const info = await evaluate("document.querySelector('#security').innerText");
  assert(info.includes("-0.276%") && info.includes("18.621%"));
  await evaluate(
    "document.querySelector('#security select').value='ack';document.querySelector('#security form').requestSubmit()"
  );
  await until(
    "document.querySelector('#alerts').textContent==='' && document.querySelector('#status').textContent.includes('已保存')"
  );
  await send("Page.reload");
  await until("document.querySelector('#list')?.textContent.includes('本期已复核')");
  assert.equal(await evaluate("document.querySelector('#budget').value"), "3");
  await evaluate("[...document.querySelectorAll('button')].find(e=>e.textContent==='导出 JSON').click()");
  for (let i = 0; i < 80 && !(await readdir(temp)).includes("scanner-personal-review.json"); i++)
    await pause();
  const file = temp + "/scanner-personal-review.json";
  assert.equal(JSON.parse(await readFile(file)).events.length, 2);
  await evaluate("localStorage.clear()");
  await send("Page.reload");
  await until("document.querySelector('#list')?.textContent.includes('截至本期没有跟踪中的证券')");
  const dom = await send("DOM.getDocument"),
    field = await send("DOM.querySelector", { nodeId: dom.root.nodeId, selector: "input[type=file]" });
  await send("DOM.setFileInputFiles", { nodeId: field.nodeId, files: [file] });
  await until("document.querySelector('#status')?.textContent.includes('已合并 2 条')");

  const other = await send("Target.createTarget", { url: "about:blank", background: true });
  const otherSession = (await send("Target.attachToTarget", { targetId: other.targetId, flatten: true }))
    .sessionId;
  const reviewURL = pathToFileURL(base + "/review.html").href;
  await send("Page.navigate", { url: reviewURL + "?day=2026-12-01" }, otherSession);
  await until("document.querySelector('#source-links a')?.href.includes('2026-12-01')", otherSession);
  const note = JSON.parse(await readFile(file)).events[0];
  const originalIssuer = {
    ...note,
    id: "expired-ctas",
    day: "2026-11-05",
    cik: "0000000001",
    conclusion: "原发行人记录",
  };
  const missingIssuer = {
    ...originalIssuer,
    id: "missing-issuer",
    symbol: "GONE-TICKER",
    conclusion: "缺席发行人记录",
  };
  const prefix = await evaluate("'scanner.review.v1/' + location.pathname + '/'");
  await evaluate(
    "window.draft = document.querySelector('#security textarea[name=conclusion]'); draft.value = 'unfinished draft'"
  );
  for (const row of [originalIssuer, missingIssuer]) {
    await evaluate(
      "localStorage.setItem(" +
        JSON.stringify(prefix + "note/" + row.id) +
        ", " +
        JSON.stringify(JSON.stringify(row)) +
        ")",
      otherSession
    );
  }
  await evaluate("localStorage.setItem(" + JSON.stringify(prefix + "budget") + ", '7')", otherSession);
  await until(
    "document.querySelector('#budget').value === '7' && document.querySelector('#alerts').innerText.includes('2 项')"
  );
  assert.equal(
    await evaluate("draft === document.querySelector('#security textarea[name=conclusion]') && draft.value"),
    "unfinished draft"
  );
  for (const row of [originalIssuer, missingIssuer]) {
    const section =
      "[...document.querySelectorAll('#list details')].find(d=>" +
      "d.querySelector('summary').textContent.startsWith(" +
      JSON.stringify(row.symbol + " · 待核验") +
      "))";
    assert.equal(await evaluate(section + ".querySelector('a[href*=\"2026-11-05\"]') === null"), true);
    await evaluate(
      "[..." + section + ".querySelectorAll('button')].find(b=>b.textContent==='停止跟踪，保留记录').click()"
    );
    await until(
      "document.querySelector('#status').textContent.includes(" +
        JSON.stringify("已停止跟踪 " + row.symbol) +
        ")"
    );
  }
  assert.equal(await evaluate("draft.value"), "unfinished draft");
  assert.equal(await evaluate("document.querySelector('#alerts').textContent"), "");
  const archive = await evaluate(
    "Object.entries(localStorage).filter(([key])=>key.startsWith(" +
      JSON.stringify(prefix + "note/") +
      ")).map(([,v])=>JSON.parse(v)).filter(x=>x.choice==='archive')"
  );
  assert.deepEqual(archive.map((row) => [row.symbol, row.cik]).sort(), [
    ["CTAS", originalIssuer.cik],
    ["GONE-TICKER", missingIssuer.cik],
  ]);
  assert.equal(
    await evaluate(
      "localStorage.getItem(" + JSON.stringify(prefix + "note/" + originalIssuer.id) + ") !== null"
    ),
    true
  );

  await evaluate(
    "document.querySelector('[data-mode=scenarios]').click();document.querySelector('#list select').value=1;document.querySelector('#list select').dispatchEvent(new Event('change'))"
  );
  assert((await evaluate("document.querySelector('#list').innerText")).includes("基线空位"));
  assert.deepEqual(pageErrors, []);
  console.log(
    "Chromium file:// acceptance passed, including cross-tab draft preservation and issuer-specific stop tracking."
  );
} finally {
  browser.kill();
  await stopped;
  await rm(temp, { recursive: true, force: true });
}
