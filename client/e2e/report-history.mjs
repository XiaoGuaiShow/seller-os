// HARNESS_PORT=5289 node e2e/report-history.mjs。打开历史只读，主动生成才落库。
import assert from "node:assert/strict";
import { mkdtemp, rm } from "node:fs/promises";
import os from "node:os";
import path from "node:path";
import { WsCDP, chromeArgs, evaluate, waitFor } from "./cdp.mjs";
import { ORIGIN, startHarness } from "./harnessServer.mjs";

const harness = await startHarness();
const profile = await mkdtemp(path.join(os.tmpdir(), "seller-os-history-"));
let chrome;
try {
  const browser = await WsCDP.launch(chromeArgs(profile));
  chrome = browser.chrome;
  const { cdp } = browser;
  const { targetId } = await cdp.send("Target.createTarget", { url: "about:blank" });
  const { sessionId } = await cdp.send("Target.attachToTarget", { targetId, flatten: true });
  const send = (method, params = {}) => cdp.send(method, params, sessionId);
  const read = (expression) => evaluate(send, expression);
  await send("Page.enable");
  await send("Emulation.setDeviceMetricsOverride", { width: 1440, height: 900, deviceScaleFactor: 1, mobile: false });
  for (const part of ["market", "playbook"]) {
    await send("Page.navigate", { url: ORIGIN + "/?r=/console" });
    await waitFor(send, 'location.pathname === "/console" && !!document.querySelector(".sb-acct")', "工作台加载", 20000);
    await read(`(() => {
      const orig = window.fetch;
      const entry = { id: "saved", mode: "keyword", query: "台灯", marketplace: "US", data_source: "sellersprite",
        provider: "历史 AI", price: "19.95", cost: "3.14", report: "原报告", elapsed_s: 1, ts: 1700000000000 };
      window.posts = [];
      window.fetch = async (url, init) => {
        if (url !== "/api/${part}/history") return orig(url, init);
        if (init?.method === "POST") window.posts.push(JSON.parse(init.body));
        return Response.json([entry]);
      };
      localStorage.setItem("seller-os-data-source", "sellersprite");
      history.pushState(null, "", "/${part}");
      dispatchEvent(new PopStateEvent("popstate"));
    })()`);
    const old = 'document.querySelector(\'.market-history-item-query[title="台灯"]\')';
    await waitFor(send, "!!" + old, "旧记录");
    await read(old + ".click()");
    await waitFor(send, 'document.querySelector(".market-report-body")?.innerText.includes("原报告")', "历史正文");
    const generate = part === "market" ? "生成报告" : "生成打法";
    await read(`[...document.querySelectorAll(".mkx-row button")].find(b => b.innerText.trim() === "${generate}").click()`);
    await waitFor(send, '!!document.querySelector(".market-progress-wrap")', "重新生成");
    assert.deepEqual(await read("window.posts"), [], part + " 打开历史不应发起保存请求");
    await waitFor(send, '!document.querySelector(".market-progress-wrap") && window.posts.length > 0', "新报告写入");
    const saved = await read("window.posts");
    assert.equal(saved.length, 1);
    assert.equal(saved[0].query, "台灯");
    assert.notEqual(saved[0].id, "saved");
    assert.match(saved[0].report, /市场概况/);
    if (part === "playbook") assert.deepEqual([saved[0].price, saved[0].cost], ["19.95", "3.14"]);
    console.log(part, "历史回看 0 次写入，主动生成 1 次写入");
  }
} finally {
  chrome?.kill("SIGTERM");
  harness.kill("SIGTERM");
  await rm(profile, { recursive: true, force: true, maxRetries: 5 }).catch(() => {});
}
