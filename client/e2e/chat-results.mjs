/** HARNESS_PORT=5298 node e2e/chat-results.mjs。使用真实任务台、流事件解析与经营分析页。 */
import assert from "node:assert/strict";
import { mkdtemp, rm } from "node:fs/promises";
import os from "node:os";
import path from "node:path";
import { WsCDP, chromeArgs, click, evaluate, waitFor } from "./cdp.mjs";
import { ORIGIN, startHarness } from "./harnessServer.mjs";

function installStream() {
  const original = window.fetch;
  window.fetch = (input, init) => {
    if (!String(input).startsWith("/api/ivyea-agent/chat/stream")) return original(input, init);
    return Promise.resolve(new Response(new ReadableStream({
      start(ctrl) {
        const send = (type, data) => ctrl.enqueue(new TextEncoder().encode(
          "event: " + type + "\ndata: " + JSON.stringify(data) + "\n\n"));
        const sendCard = (id, amount) => {
          send("step", { id, seq: Number(id), name: "ivyea_ops_call_tool", tool: "bi_query", status: "ok" });
          send("result_card", { id, card: {
            name: "bi_query", title: "经营分析查询", kind: "table", total: 1, currency: "USD",
            page: "/bi?source=console&start=2026-11-14&end=2026-11-20&sids=102&currency=USD",
            columns: [{ key: "amount", label: "销售额", fmt: "money" }], rows: [{ amount }],
          } });
        };
        send("start", { session_id: "s-live", turn_id: "t-live" });
        sendCard("1", 1234.56);
        send("live_begin", {});
        sendCard("1", 1234.56);
        sendCard("2", 456.78);
        send("answer_reset", { reason: "tool_call" });
        const text = Array.from({ length: 10 }, (_, i) =>
          "| 项目 | 金额 |\n|---|---|\n| A\\|B | " + (120 + i) + "\n").join("\n");
        send("token", { text });
        window.finishReply = () => {
          send("final", { session_id: "s-live", text: text + "\n验收完成" });
          ctrl.close();
        };
      },
    }), { headers: { "content-type": "text/event-stream" } }));
  };
}

const harness = await startHarness();
const profile = await mkdtemp(path.join(os.tmpdir(), "seller-chat-"));
let chrome;
try {
  const browser = await WsCDP.launch(chromeArgs(profile));
  chrome = browser.chrome;
  const { cdp } = browser;
  const { targetId } = await cdp.send("Target.createTarget", { url: "about:blank" });
  const { sessionId } = await cdp.send("Target.attachToTarget", { targetId, flatten: true });
  const send = (method, params = {}) => cdp.send(method, params, sessionId);
  const read = (expr) => evaluate(send, expr);
  await send("Page.enable");
  await send("Emulation.setDeviceMetricsOverride", { width: 1440, height: 900, deviceScaleFactor: 1, mobile: false });
  await send("Page.navigate", { url: ORIGIN + "/?r=/console" });
  await waitFor(send, '!!document.querySelector(".cc-input")', "输入框", 45000);
  await read("(" + installStream.toString() + ")()");
  await click(send, ".cc-input");
  await send("Input.insertText", { text: "分析最近一周的销售" });
  for (const type of ["keyDown", "keyUp"]) {
    await send("Input.dispatchKeyEvent", { type, key: "Enter", code: "Enter", windowsVirtualKeyCode: 13,
                                         text: type === "keyDown" ? "\r" : undefined });
  }
  await waitFor(send, 'document.querySelectorAll(".md-table").length === 10', "流式表格");
  await read("window.finishReply()");
  await waitFor(send, 'document.body.innerText.includes("验收完成")', "终稿替换");
  const tables = await read('[...document.querySelectorAll(".md-table")].filter(t => t.getBoundingClientRect().height > 0).map(t => [...t.tBodies[0].rows[0].cells].map(c => c.innerText))');
  assert.deepEqual(tables, Array.from({ length: 10 }, (_, i) => ["A|B", String(120 + i)]));
  assert.deepEqual(await read('[...document.querySelectorAll(".rc-t td")].map(e => e.innerText)'), ["1,234.56", "456.78"]);
  assert.match(await read('document.querySelector(".rc-ft").innerText'), /USD/);
  const prefs = await read('localStorage.getItem("seller-os.bi.v1")');
  await read('document.querySelector(".rc-go").scrollIntoView({ block: "center", behavior: "instant" })');
  await waitFor(send, '(() => { const a = document.querySelector(".rc-go"), r = a.getBoundingClientRect(); return a.contains(document.elementFromPoint(r.x+r.width/2,r.y+r.height/2)); })()', "可点击的来源链接");
  await click(send, ".rc-go");
  await waitFor(send, '!!document.querySelector(".bi-daily")', "进入经营分析", 25000);
  const storePicker = ".bi-page .dsx-multi button.dsx-picker";
  await waitFor(send, 'document.querySelector(".bi-page .dsx-multi .dsx-picker-label")?.innerText === "Demo-UK · #102"', "结果卡指定的单店铺");
  await click(send, storePicker);
  await waitFor(send, '!!document.querySelector(".bi-page .dsx-multi .dsx-menu")', "店铺选择菜单");
  const picked = await read('[...document.querySelectorAll(".bi-page .dsx-multi .dsx-menu-item:not(.dsx-menu-group-pick) input:checked")].map(input => input.closest("label").innerText.trim())');
  assert.deepEqual(picked, ["Demo-UK · #102"]);
  await click(send, storePicker);
  assert.match(await read('document.querySelector(".bi-page").innerText'), /11[-/.]14/);
  assert.equal(await read('localStorage.getItem("seller-os.bi.v1")'), prefs);
  console.log("chat-results: OK");
} finally {
  chrome?.kill("SIGTERM");
  harness.kill("SIGTERM");
  await rm(profile, { recursive: true, force: true, maxRetries: 5 }).catch(() => {});
}
