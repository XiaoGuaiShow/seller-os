/** HARNESS_PORT=5271 node e2e/workbench-defaults.mjs
 * 用已有浏览器偏好启动真实 App，避免验证台替产品指定主题和侧栏状态。
 */
import assert from "node:assert/strict";
import { mkdtemp, rm } from "node:fs/promises";
import os from "node:os";
import path from "node:path";
import { WsCDP, chromeArgs, evaluate, waitFor } from "./cdp.mjs";
import { ORIGIN, startHarness } from "./harnessServer.mjs";

const harness = await startHarness();
const profile = await mkdtemp(path.join(os.tmpdir(), "seller-os-defaults-"));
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
  await send("Emulation.setDeviceMetricsOverride", { width: 1440, height: 940, deviceScaleFactor: 1, mobile: false });

  async function open(route = "/", extra = "") {
    const { frameId } = await send("Page.navigate", { url: ORIGIN + "/?t=stored&r=" + route + extra });
    assert.ok(frameId);
    await waitFor(send, "!!document.querySelector('.sb-acct')", "工作台加载", 20000);
  }
  const appearance = () => read(`[
    document.documentElement.dataset.theme, document.documentElement.dataset.family,
    !!document.querySelector(".sb-nav-console"), !!document.querySelector(".sb.collapsed"),
    !!document.querySelector(".ni-group.open")
  ]`);
  const defaults = ["ivy-light", "ivy", true, false, true];
  await open();
  await waitFor(send, "!!document.querySelector('.cc-hero-title')", "初始任务台");
  assert.deepEqual(await appearance(), defaults);
  assert.equal(await read("location.pathname"), "/console");
  assert.equal(await read("document.querySelector('.cc-hero-title').innerText"), "意念所至，行动随行");
  assert.equal(await read("!!document.querySelector('.theme-migrated-note')"), false);
  const green = await read("getComputedStyle(document.querySelector('.ni-action')).backgroundColor");
  assert.match(green, /^rgb\(\d+, \d+, \d+\)$/);
  const [r, g, b] = green.match(/\d+/g).map(Number);
  assert.ok(g > r && g > b, green);

  for (const [prefix, old] of [["ivyea-ops", "zhumo-light"], ["seller-os", "dark"], ["seller-os", "ivy-light"]]) {
    await read(`(() => {
      localStorage.clear();
      const prefix = "${prefix}.";
      for (const [key, value] of Object.entries({
        theme: "${old}", "theme.v": "6", shell: "classic", "sidebar.collapsed": "1",
        "sidebar.tools-open": "0", "sidebar.width": "285"
      })) localStorage.setItem(prefix + key, value);
    })()`);
    await open("/console");
    assert.deepEqual(await appearance(), defaults);
    assert.equal(await read("localStorage.getItem('seller-os.sidebar.width')"), "285");
    assert.equal(await read("!!document.querySelector('.theme-migrated-note')"), old !== "ivy-light");
    if (old === "dark") {
      await read("document.querySelector('.theme-migrated-note button').click()");
      await open("/console");
      assert.equal((await appearance())[0], "dark");
    }
  }

  // 用户从真实菜单改主题、收起工具分组、切换经典布局，重开后仍使用这些偏好。
  const click = async (selector) => {
    await waitFor(send, `!!document.querySelector('${selector}')`, selector);
    await read(`document.querySelector('${selector}').click()`);
  };
  const choose = async (label) => {
    const button = `[...document.querySelectorAll(".sb-menu-label")].find(e => e.textContent === "${label}")?.closest("button")`;
    await waitFor(send, "!!" + button, label);
    await read(button + ".click()");
  };
  await click(".ni-group");
  await click(".sb-acct");
  await choose("主题");
  await choose("朱墨");
  await choose("布局");
  await waitFor(send, "location.pathname === '/dashboard'", "经典布局");
  await open();
  await waitFor(send, "location.pathname === '/dashboard'", "保留布局");
  assert.deepEqual((await appearance()).slice(0, 3), ["zhumo-light", "zhumo", false]);
  assert.equal(await read("localStorage.getItem('seller-os.sidebar.tools-open')"), "0");
  assert.equal(await read("!!document.querySelector('.theme-migrated-note')"), false);
  console.log("workbench-defaults: OK", green);
} finally {
  chrome?.kill("SIGTERM");
  harness.kill("SIGTERM");
  await rm(profile, { recursive: true, force: true, maxRetries: 5 }).catch(() => {});
}
