/** HARNESS_PORT=53258 node e2e/session-isolation.mjs — 在真实任务台控制请求的返回顺序。 */
import assert from "node:assert/strict";
import { mkdtemp, rm } from "node:fs/promises";
import os from "node:os";
import path from "node:path";
import { WsCDP, chromeArgs, click, delay, evaluate, waitFor } from "./cdp.mjs";
import { ORIGIN, startHarness } from "./harnessServer.mjs";

async function installCases() {
  const url = performance.getEntriesByType("resource").find(e => e.name.includes("/src/api/client.ts")).name;
  const { api } = await import(url);
  const mock = api.defaults.adapter;
  const originalFetch = window.fetch;
  const test = window.test = { chats: [], polls: 0, cancels: 0 };
  const hold = key => new Promise(resolve => { test[key] = resolve; });
  api.defaults.adapter = async config => {
    const { url, params, signal } = config;
    const reply = data => ({ config, status: 200, headers: {}, data });
    if (url.endsWith("/vision/describe")) {
      test.vision = signal;
      await hold("finishVision");
      return reply({ text: "测试图片" });
    }
    if (url.endsWith("/console/agent") && params.session_id === "queued-test") await hold("modelReady");
    if (url.endsWith("/chat/cancel")) {
      test.cancels++;
      return reply({ ok: true, cancelled: true });
    }
    if (url.includes("/chat/sessions/")) {
      const id = url.split("/").at(-1);
      const earlier = !!params?.before;
      if (id === "slow-test") await hold("finishSlow");
      if (earlier) {
        test.page = signal;
        await hold("finishPage");
      }
      if (params?.turns === 1) test.polls++;
      const content = earlier ? "A的历史页" : id + "的当前页";
      const more = id === "test-a" && !earlier;
      return reply({ ok: true, session: { id, updated: 0,
        turns: { from: more ? 10 : 0, total: 11, has_more: more },
        messages: [{ role: "user", content }, { role: "assistant", content: "回复" }],
      } });
    }
    return mock(config);
  };
  window.fetch = async (url, init) => {
    if (String(url).includes("/assistant/image/ref")) return Response.json({ ref: "ivyea-ref://0000000000000abcd" });
    if (String(url).includes("/chat/stream")) {
      const body = JSON.parse(init.body);
      test.chats.push(body);
      if (body.session_id === "test-stop") throw new TypeError("offline");
      return new Response('event: final\ndata: {"text":""}\n\n', { headers: { "Content-Type": "text/event-stream" } });
    }
    if (String(url).includes("/sessions/test-stop/live")) return Response.json({}, { status: 404 });
    return originalFetch(url, init);
  };
}

async function attachImage() {
  const blob = await new Promise(resolve => document.createElement("canvas").toBlob(resolve));
  const input = document.querySelector(".cc-composer input[type=file]");
  const dt = new DataTransfer();
  dt.items.add(new File([blob], "sample.png", { type: "image/png" }));
  input.files = dt.files;
  input.dispatchEvent(new Event("change", { bubbles: true }));
}

const harness = await startHarness();
const profile = await mkdtemp(path.join(os.tmpdir(), "seller-session-"));
let chrome;
try {
  const browser = await WsCDP.launch(chromeArgs(profile));
  chrome = browser.chrome;
  const { cdp } = browser;
  const { targetId } = await cdp.send("Target.createTarget", { url: "about:blank" });
  const { sessionId } = await cdp.send("Target.attachToTarget", { targetId, flatten: true });
  const send = (method, params = {}) => cdp.send(method, params, sessionId);
  const read = expr => evaluate(send, expr);
  const wait = (expr, title) => waitFor(send, expr, title);
  const go = id => read('history.pushState({}, "", "/console?session=' + id + '"); window.dispatchEvent(new PopStateEvent("popstate"))');
  const type = async text => {
    await click(send, ".cc-input");
    await send("Input.insertText", { text });
  };
  const attach = async () => {
    await read("(" + attachImage.toString() + ")()");
    await wait('!!document.querySelector(".cc-img img")', "待发图片");
  };
  const model = '!!document.querySelector(".cc-chip-model .cc-chip-chev")';
  const idle = '!document.querySelector(".cc-stop-secondary")';
  await send("Page.enable");
  await send("Emulation.setDeviceMetricsOverride", { width: 1440, height: 900, deviceScaleFactor: 1, mobile: false });
  await send("Page.navigate", { url: ORIGIN + "/?r=/console" });
  await waitFor(send, model, "任务台模型就绪", 45000);
  await read("(" + installCases.toString() + ")()");

  await go("test-a");
  await wait('!!document.querySelector(".cc-earlier button")', "A 可以翻页");
  await attach();
  await type("A 的草稿");
  await click(send, "[data-tour='console-new']");
  await wait('!location.search && !!document.querySelector(".cc-input")', "新建任务");
  assert.deepEqual(await read('[document.querySelector(".cc-input").value,document.querySelectorAll(".cc-img").length]'), ["", 0]);

  await go("test-a");
  await wait('!!document.querySelector(".cc-earlier button")', "回到 A");
  await read('document.querySelector(".cc-earlier button").click()');
  await wait("!!test.finishPage", "A 请求更早消息");
  await go("test-b");
  await wait('document.querySelector(".cc-thread")?.innerText.includes("test-b的当前页")', "B 已打开");
  await read("test.finishPage()");
  await delay(100);
  assert.equal(await read('test.page.aborted && !document.querySelector(".cc-thread").innerText.includes("A的历史页")'), true);

  await go("slow-test");
  await wait("!!test.finishSlow", "历史会话尚未返回");
  await click(send, "[data-tour='console-new']");
  await read("test.finishSlow()");
  await wait(model, "打开中切到新任务");
  assert.equal(await read('!!document.querySelector(".cc-input") && !document.querySelector(".cc-thread")'), true);

  await attach();
  await type("读图时停止");
  await click(send, ".cc-send");
  await wait('!!test.finishVision && document.body.innerText.includes("正在读取 1 张图片")', "读图进度");
  await click(send, ".cc-stop-secondary");
  assert.equal(await read("test.vision.aborted"), true);
  await wait(idle, "旧读图尚未返回，输入框立即恢复");
  await read("test.finishVision()");
  await delay(100);
  assert.deepEqual(await read("[test.chats.length,test.cancels]"), [0, 0]);

  await read('test.key="ivyea-ops.console.queue:queued-test";localStorage.setItem(test.key,JSON.stringify([{text:"补发一次",state:"queued"}]))');
  await go("queued-test");
  await wait('!!test.modelReady && document.body.innerText.includes("queued-test的当前页")', "等待模型");
  assert.equal(await read("JSON.parse(localStorage.getItem(test.key))[0].text"), "补发一次");
  await attach();
  await type("另一个草稿");
  await read("test.modelReady()");
  await wait("test.chats.length === 1 && !localStorage.getItem(test.key)", "补发成功");
  assert.deepEqual(await read('test.chats.map(x => [x.session_id,x.message,!!x.attachments])'), [["queued-test", "补发一次", false]]);
  assert.deepEqual(await read('[document.querySelector(".cc-input").value,document.querySelectorAll(".cc-img").length]'), ["另一个草稿", 1]);

  await go("test-stop");
  await wait('document.body.innerText.includes("test-stop的当前页") && ' + model, "断线测试");
  await type("断线后停止");
  await click(send, ".cc-send");
  await wait('document.body.innerText.includes("正在等待结果")', "已进入断线轮询");
  await click(send, ".cc-stop-secondary");
  await wait(idle, "服务端确认停止后退出轮询");
  await delay(5200);
  assert.deepEqual(await read('[test.polls,test.cancels,test.chats.length,document.body.innerText.includes("正在等待结果")]'), [0, 1, 2, false]);
  await read('history.pushState({}, "", "/bi"); window.dispatchEvent(new PopStateEvent("popstate"))');
  await wait('!!document.querySelector(".ivyea-agent-fab") && !document.querySelector(".cc-page:not(.cc-embedded)")', "任务台卸载，显示悬浮窗入口");
  await click(send, ".ivyea-agent-fab");
  await wait('!!document.querySelector(".cc-embedded .cc-chip-model .cc-chip-chev")', "悬浮窗模型就绪");
  await attach();
  await type("悬浮窗草稿");
  await click(send, ".ivyea-agent-head button[title='新对话']");
  await wait('document.querySelector(".cc-embedded .cc-input")?.value === "" && !document.querySelector(".cc-img")', "悬浮窗独立重置");
  assert.equal(await read("location.pathname"), "/bi");
  console.log("session-isolation: OK");
} finally {
  chrome?.kill("SIGTERM");
  harness.kill("SIGTERM");
  await rm(profile, { recursive: true, force: true, maxRetries: 5 }).catch(() => {});
}
