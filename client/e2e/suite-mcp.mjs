// Run from client with node e2e/suite-mcp.mjs. Only the HTTP layer is mocked.
import assert from "node:assert/strict";
import { mkdtemp, rm } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { ORIGIN, startHarness } from "./harnessServer.mjs";
import { WsCDP, chromeArgs, click, evaluate, waitFor } from "./cdp.mjs";

const profile = await mkdtemp(join(tmpdir(), "suite-mcp-"));
let vite, chrome;
try {
  vite = await startHarness();
  const browser = await WsCDP.launch(chromeArgs(profile));
  chrome = browser.chrome;
  const { cdp } = browser;
  const { targetId } = await cdp.send("Target.createTarget", { url: "about:blank" });
  const { sessionId } = await cdp.send("Target.attachToTarget", { targetId, flatten: true });
  const send = (method, params = {}) => cdp.send(method, params, sessionId);
  const errors = [];
  cdp.on("Runtime.exceptionThrown", e => errors.push(e.exceptionDetails.text));
  await send("Runtime.enable");
  await send("Page.enable");
  const table = "document.querySelector('.cap-mcp-table')";
  const open = async (suffix, expected) => {
    await send("Page.navigate", { url: ORIGIN + "/?r=/capabilities&tab=mcp" + suffix });
    await waitFor(send, table + "?.innerText.includes('" + expected + "')", expected, 20000);
    return evaluate(send, table + ".innerText");
  };

  await open("", "已连接");
  const suite = await evaluate(send, table + ".querySelector('tbody tr').innerText");
  for (const text of ["Amazon Tools Suite", "只读", "系统同步", "重新检测"]) assert.ok(suite.includes(text));
  assert.doesNotMatch(suite, /移除|免审批|ats_mcp_/);
  assert.match(await evaluate(send, table + ".querySelector('tbody tr:nth-child(2)').innerText"), /sellersprite.*免审批.*移除/s);
  for (const width of [1440, 1080]) {
    await send("Emulation.setDeviceMetricsOverride", { width, height: 940, deviceScaleFactor: 1, mobile: false });
    const visible = await evaluate(send, `(async () => {
      await document.fonts.ready;
      await new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)));
      return [...document.querySelectorAll(".cap-mcp-table b, .cap-mcp-table button, .cap-mcp-table .dsx-pill")].every(el => {
        const r = el.getBoundingClientRect();
        return getComputedStyle(el).visibility === "visible" && r.width > 0 && r.left >= 0 && r.right <= innerWidth + 1;
      });
    })()`);
    assert.ok(visible, "MCP controls outside viewport at " + width);
  }
  assert.doesNotMatch(await open("&suite=only", "已连接"), /sellersprite|移除/);
  await open("&suite=invalid", "请检查配置");
  await open("&suite=unavailable", "连接失败");
  await evaluate(send, "history.replaceState(null, '', '/capabilities?tab=mcp')");
  await click(send, ".cap-mcp-table tbody tr:first-child button");
  await waitFor(send, table + ".innerText.includes('已连接')", "reconnected");
  assert.doesNotMatch(await open("&suite=off", "sellersprite"), /Amazon Tools Suite|重新检测/);
  for (const account of ["workspace", "user"]) {
    await send("Page.navigate", { url: ORIGIN + "/?r=/capabilities&tab=mcp&as=" + account });
    const target = account === "workspace" ? "/console" : "/inbox";
    await waitFor(send, `location.pathname === "${target}" && !document.querySelector(".cap-mcp-table")`, "个人账号不能管理主机 MCP");
  }
  assert.deepEqual(errors, []);
  console.log("Suite MCP list, widths, permissions, status and recovery passed");
} finally {
  vite?.kill();
  chrome?.kill();
  if (chrome) await new Promise(resolve => { chrome.once("exit", resolve); setTimeout(resolve, 2000); });
  await rm(profile, { recursive: true, force: true, maxRetries: 4 });
}
