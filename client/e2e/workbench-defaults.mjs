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
    const { frameId } = await send("Page.navigate", { url: ORIGIN + "/?r=" + encodeURIComponent(route) + extra });
    assert.ok(frameId);
    await waitFor(send, "!!document.querySelector('.sb-acct')", "工作台加载", 20000);
  }
  const appearance = () => read(`[
    document.documentElement.dataset.family, getComputedStyle(document.documentElement).colorScheme,
    !!document.querySelector(".sb-nav-console"), !!document.querySelector(".sb.collapsed"),
    !!document.querySelector(".ni-group.open")
  ]`);
  const defaults = ["ivy", "light", true, false, true];
  const click = async (selector) => {
    await waitFor(send, `!!document.querySelector('${selector}')`, selector);
    await read(`document.querySelector('${selector}').click()`);
  };
  await open();
  await waitFor(send, "!!document.querySelector('.cc-hero-title')", "初始任务台");
  assert.deepEqual(await appearance(), defaults);
  assert.equal(await read("location.pathname"), "/console");
  assert.equal(await read("document.querySelector('.cc-hero-title').innerText"), "意念所至，行动随行");
  const green = await read("getComputedStyle(document.querySelector('.ni-action')).backgroundColor");
  const [r, g, b] = green.match(/\d+/g).map(Number);
  assert.ok(g > r && g > b, green);

  // 旧版配色与经典布局不再生效。侧栏、分组和字号是独立的设备偏好。
  for (const [prefix, old, version] of [
    ["ivyea-ops", "zhumo-light", "6"], ["seller-os", "dark", "6"], ["seller-os", "ivy-white", "7"],
  ]) {
    await read(`(() => {
      localStorage.clear();
      for (const [key, value] of Object.entries({
        theme: "${old}", "theme.v": "${version}", shell: "classic", "sidebar.collapsed": "1",
        "sidebar.tools-open": "0", "sidebar.width": "285", "ui.zoom": "1.15"
      })) localStorage.setItem("${prefix}." + key, value);
    })()`);
    await open();
    await waitFor(send, "location.pathname === '/console'", "旧偏好仍进入任务台");
    assert.deepEqual(await appearance(), ["ivy", "light", true, true, false]);
    assert.equal(await read("!!document.querySelector('.theme-migrated-note')"), false);
    assert.equal(await read("localStorage.getItem('" + prefix + ".theme')"), old);
    assert.equal(await read("localStorage.getItem('" + prefix + ".shell')"), "classic");
    assert.equal(await read("getComputedStyle(document.querySelector('#root')).zoom"), "1.15");
    await click(".sb-toggle");
    await waitFor(send, "document.querySelector('.sb').style.width === '285px'", "恢复拖动宽度");
    await click(".ni-group");
    await open("/dashboard");
    assert.equal(await read("location.pathname"), "/dashboard");
    assert.deepEqual(await appearance(), defaults);
  }
  await open("/dashboard", "&tab=profit");
  await waitFor(send, "location.pathname === '/store'", "旧利润链接跳到我的店铺");
  assert.equal(await read("new URLSearchParams(location.search).get('tab')"), "profit");
  await open("/console", "&session=s3");
  await waitFor(send, "location.pathname === '/console'", "已有会话");
  assert.equal(await read("new URLSearchParams(location.search).get('session')"), "s3");
  await click(".sb-acct");
  await waitFor(send, "!!document.querySelector('.sb-menu')", "账户菜单");
  const labels = await read(`Array.from(document.querySelectorAll(".sb-menu-label"), e => e.textContent)`);
  assert.ok(labels.includes("字体与字号") && labels.includes("退出登录"));
  assert.ok(!labels.includes("主题") && !labels.includes("布局"));
  await read(`[...document.querySelectorAll(".sb-menu-label")].find(e => e.textContent === "字体与字号").click()`);
  await waitFor(send, "!!document.querySelector('.hs-in-dialog .hs-page')", "外观设置");
  assert.doesNotMatch(await read("document.querySelector('.hs-in-dialog').innerText"), /Logo 颜色|编辑器主题/);
  await send("Emulation.setDeviceMetricsOverride", { width: 390, height: 844, deviceScaleFactor: 1, mobile: true });
  await open();
  await click('[aria-label="打开侧边栏"]');
  await waitFor(send, "document.querySelector('.sb').getBoundingClientRect().left === 0", "手机抽屉展开");
  assert.deepEqual(await appearance(), defaults);
  console.log("workbench-defaults: OK", green);
} finally {
  chrome?.kill("SIGTERM");
  harness.kill("SIGTERM");
  await rm(profile, { recursive: true, force: true, maxRetries: 5 }).catch(() => {});
}
