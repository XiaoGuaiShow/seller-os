// cd client && HARNESS_PORT=5597 node e2e/asin-pulse.mjs
import assert from "node:assert/strict";
import { mkdtemp, rm } from "node:fs/promises";
import os from "node:os";
import path from "node:path";
import { WsCDP, chromeArgs, evaluate, waitFor } from "./cdp.mjs";
import { ORIGIN, startHarness } from "./harnessServer.mjs";

const harness = await startHarness();
const profile = await mkdtemp(path.join(os.tmpdir(), "seller-os-asin-"));
let chrome;
try {
  const browser = await WsCDP.launch(chromeArgs(profile));
  chrome = browser.chrome;
  const { cdp } = browser;
  const { targetId } = await cdp.send("Target.createTarget", { url: "about:blank" });
  const { sessionId } = await cdp.send("Target.attachToTarget", { targetId, flatten: true });
  const send = (method, params = {}) => cdp.send(method, params, sessionId);
  const read = expression => evaluate(send, expression);
  const wait = (expr, label) => waitFor(send, expr, label, 15000);
  const click = label => read(`[...document.querySelectorAll(".adx-actions button")].find(b => b.innerText.includes("${label}")).click()`);
  const resize = width => send("Emulation.setDeviceMetricsOverride", { width, height: 840, deviceScaleFactor: 1, mobile: false });
  await send("Page.enable");
  await resize(1366);
  const open = async params => {
    await send("Page.navigate", { url: ORIGIN + "/?r=/asin/B0DEMO0001&sb=collapsed&" + params });
    await wait('!!document.querySelector(".adx-actions .dsx-picker:not(:disabled)")', "ASIN 详情");
    await read(`(() => {
      const orig = window.fetch;
      window.calls = [];
      window.fetch = async (url, init) => {
        if (url !== "/api/home/pulse" && url !== "/api/home/watch") return orig(url, init);
        window.calls.push([url, JSON.parse(init.body)]);
        if (url === "/api/home/watch") return Response.json({id: "w1"});
        if (window.reply === "http") return new Response("Internal Server Error", {status: 500});
        if (window.reply === "key") return Response.json({detail: "Sorftime Key 未配置"}, {status: 400});
        if (window.reply === "provider") return Response.json({current: {error: "未查询到该 ASIN"}});
        return orig(url, init);
      };
    })()`);
  };
  const expectError = async text => {
    await wait(`document.querySelector('.ad-page > .dsx-notice.bad[role=alert]')?.innerText.includes("${text}")`, text);
    assert.equal(await read('!!document.querySelector(".ad-page > .dsx-notice.good")'), false);
    return read('getComputedStyle(document.querySelector(".ad-page > .dsx-notice.bad")).backgroundColor');
  };

  // 旧监控指向未配置的来源，切换选择本身不能取数或更改监控。
  await open("xc=sellersprite&pulse=empty");
  await wait('document.querySelector(".ad-page > .dsx-notice.warn")?.innerText.includes("Sorftime")', "提示缺少配置");
  assert.ok(await read('document.querySelector(".adx-actions-row > button:last-child").disabled'));
  await click("数据源");
  await click("卖家精灵");
  assert.deepEqual(await read("window.calls"), []);
  assert.ok(await read('document.querySelector(".ad-page").innerText.includes("每日记录")'));
  await read('window.reply = "provider"');
  await click("刷新行情");
  const bad = await expectError("未查询到该 ASIN");
  assert.deepEqual(await read("window.calls"), [["/api/home/pulse", { asin: "B0DEMO0001", marketplace: "US", data_source: "sellersprite" }]]);
  for (const width of [1024, 1280]) {
    await resize(width);
    assert.ok(await read(`[...document.querySelectorAll(".adx-actions button")].every(b => {
      const r = b.getBoundingClientRect(); return r.left >= 0 && r.right <= innerWidth && r.width > 0;
    })`), "窗口内可操作 " + width);
  }

  await resize(1366);
  await read('window.reply = "ok"; history.replaceState(null, "", "?xc=sellersprite&pulse=refreshed")');
  await click("刷新行情");
  await wait('document.querySelector(".adx-meta")?.innerText.includes("卖家精灵 行情")', "切换后显示新快照来源");
  assert.equal(await read('!!document.querySelector(".adx-other, .ad-page > .dsx-notice.bad")'), false);
  assert.deepEqual(await read("window.calls.map(([, body]) => body.data_source)"), ["sellersprite", "sellersprite"]);

  await open("pulse=existing");
  for (const [reply, message] of [["http", "HTTP 500"], ["key", "Sorftime Key 未配置"]]) {
    await read(`window.reply = "${reply}"`);
    await click("刷新行情");
    await expectError(message);
  }
  await read('window.reply = "ok"');
  await click("刷新行情");
  await wait('document.querySelector(".ad-page > .dsx-notice.good")?.innerText.includes("行情已更新")', "正常更新");
  assert.notEqual(bad, await read('getComputedStyle(document.querySelector(".ad-page > .dsx-notice.good")).backgroundColor'));
  await read('history.replaceState(null, "", "?pulse=reload-error")');
  await click("刷新行情");
  await expectError("无需再次刷新行情");
  assert.equal(await read("window.calls.length"), 4);

  await read('localStorage.setItem("seller-os-data-source", "sellersprite")');
  await open("pulse=new");
  await read('window.reply = "provider"');
  await click("加为自有");
  await expectError("已加入自有 ASIN 监控，首次获取行情失败");
  assert.deepEqual(await read('window.calls.map(([url, body]) => [url, body.data_source])'),
    [["/api/home/watch", "sellersprite"], ["/api/home/pulse", "sellersprite"]]);
  console.log("asin-pulse: OK");
} finally {
  chrome?.kill("SIGTERM");
  harness.kill("SIGTERM");
  await rm(profile, { recursive: true, force: true, maxRetries: 5 }).catch(() => {});
}
