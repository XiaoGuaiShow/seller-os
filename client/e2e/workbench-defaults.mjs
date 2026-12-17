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
  assert.equal(await read("document.querySelector('.cc-hero-title').innerText"), "今天，想先解决什么问题？");
  // 路由切换会触发选中项的背景过渡，等目标控件的过渡结束再读色。
  const color = (selector, prop = "backgroundColor") => read(`(async () => {
    const el = document.querySelector('${selector}');
    await Promise.allSettled(el.getAnimations().filter(a => a instanceof CSSTransition).map(a => a.finished));
    return getComputedStyle(el).${prop};
  })()`);
  const white = "rgb(255, 255, 255)";
  const indigo = "rgb(64, 84, 214)";
  const selected = "rgb(235, 239, 255)";
  const canvas = "rgb(243, 245, 250)";
  assert.equal(await color(".ni-action"), indigo);
  assert.equal(await color(".ni-action", "color"), white);
  assert.equal(await color(".sb"), white);
  assert.equal(await color(".sb", "backgroundImage"), "none");
  assert.equal(await color(".sb .ni.active"), selected);
  assert.equal(await color(".content"), canvas);

  await read("document.querySelector('.cc-hero .cc-input').focus()");
  assert.equal(await color(".cc-hero .cc-input", "outlineStyle"), "none");
  assert.equal(await color(".cc-hero .cc-composer", "borderTopColor"), indigo);

  // 同一屏同时出现操作、选中、正常、预警、缺货，防止某一类随主色一起变蓝。
  await open("/store", "&tab=inventory");
  await waitFor(send, "!!document.querySelector('.inv-summary .dsx-pill.warn')", "库存提示");
  assert.equal(await color(".content"), canvas);
  assert.equal(await color(".content", "backgroundImage"), "none");
  assert.equal(await color(".dsx-head"), white);
  assert.equal(await color(".dsx-tab.on"), canvas);
  assert.equal(await color(".dsx-tab.on", "color"), "rgb(48, 68, 184)");
  assert.equal(await color(".dsx-ftile.on"), selected);
  assert.equal(await color(".dsx-head-meta .dsx-dot.good"), "rgb(8, 113, 78)");
  assert.equal(await color(".inv-summary .dsx-pill.warn", "color"), "rgb(147, 80, 9)");
  assert.equal(await color(".inv-summary .dsx-pill.bad", "color"), "rgb(186, 41, 58)");
  assert.equal(await color(".inv-board thead th"), "rgb(246, 248, 252)");

  await open("/bi");
  await waitFor(send, "!!document.querySelector('.bi-daily .lc-svg')", "经营分析销售总览");
  assert.equal(await color(".bi-daily"), white);
  assert.equal(await color(".bi-daily", "backgroundImage"), "none");
  assert.equal(await color(".dsx-delta.good", "color"), "rgb(8, 113, 78)");

  // 旧版配色与经典布局不再生效。侧栏、分组仍按设备保存。
  for (const [prefix, old, version] of [
    ["ivyea-ops", "zhumo-light", "6"], ["seller-os", "dark", "6"], ["seller-os", "ivy-white", "7"],
  ]) {
    await read(`(() => {
      localStorage.clear();
      for (const [key, value] of Object.entries({
        theme: "${old}", "theme.v": "${version}", shell: "classic", "sidebar.collapsed": "1",
        "sidebar.tools-open": "0", "sidebar.width": "285"
      })) localStorage.setItem("${prefix}." + key, value);
    })()`);
    await open();
    await waitFor(send, "location.pathname === '/console'", "旧偏好仍进入任务台");
    assert.deepEqual(await appearance(), ["ivy", "light", true, true, false]);
    assert.equal(await read("!!document.querySelector('.theme-migrated-note')"), false);
    assert.equal(await read("localStorage.getItem('" + prefix + ".theme')"), old);
    assert.equal(await read("localStorage.getItem('" + prefix + ".shell')"), "classic");
    assert.equal(await read("document.getElementById('root').getBoundingClientRect().height"), 940);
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
  assert.deepEqual(labels, ["系统配置", "使用手册", "本页引导", "退出登录"]);
  await click(".sb-menu-item");
  await waitFor(send, "!!document.querySelector('.hs-in-dialog #password')", "系统配置");
  assert.deepEqual(await read(`Array.from(document.querySelectorAll(".hs-in-dialog #more > .hsf-list > .hsf[id]"), e => e.id)`),
    ["vision", "image", "search", "notify", "ai-optional", "mcp", "users", "password"]);
  assert.doesNotMatch(await read("document.querySelector('.hs-in-dialog').innerText"), /Logo 颜色|编辑器主题/);
  // 混排标签、长提示和组合输入框共用一行时，检查实际边框和键盘焦点。
  await click("#image .hsf-hd");
  await waitFor(send, "!!document.querySelector('#image .hs-model-row input')", "生图设置");
  const imageLayout = () => read(`(() => {
    const rect = selector => document.querySelector("#image " + selector).getBoundingClientRect();
    const url = rect(".hs-field > input"), key = rect(".hs-secret-row"), model = rect(".hs-model-row");
    return {
      aligned: Math.abs(url.top - key.top) < 1,
      stacked: key.top >= url.bottom && Math.abs(url.left - key.left) < 1,
      heights: [url.height, key.height, model.height],
      fullRow: Math.abs(model.left - url.left) < 1 && Math.abs(model.right - key.right) < 1,
      buttonFits: rect(".hs-model-btn").height === rect(".hs-model-row input").height,
    };
  })()`);
  const desktopForm = {
    aligned: true, stacked: false, heights: [36, 36, 36], fullRow: true, buttonFits: true,
  };
  assert.deepEqual(await imageLayout(), desktopForm);
  for (const row of ["#image .hs-model-row", "#image .hs-secret-row"]) {
    await read(`document.querySelector('${row} input').focus()`);
    assert.equal(await color(row, "borderColor"), indigo);
    assert.notEqual(await color(row, "boxShadow"), "none");
    assert.equal(await color(row + " input", "boxShadow"), "none");
    assert.equal(await color(row + " input", "outlineStyle"), "none");
    for (const type of ["keyDown", "keyUp"]) {
      await send("Input.dispatchKeyEvent", { type, key: "Tab", code: "Tab", windowsVirtualKeyCode: 9 });
    }
    assert.ok(await read(`document.activeElement.matches('${row} button:focus-visible')`));
    assert.notEqual(await color(row + " button", "outlineStyle"), "none");
  }
  for (const type of ["text", "password"]) {
    await click("#image .hs-eye");
    assert.equal(await read("document.querySelector('#image .hs-secret-row input').type"), type);
  }
  await open("/hub-settings", "&tab=more");
  await click("#image .hsf-hd");
  await waitFor(send, "!!document.querySelector('#image .hs-model-row input')", "独立设置页");
  assert.deepEqual(await imageLayout(), desktopForm);
  // 同一排含必填标记、密钥按钮和下拉框，三者的外框应等高对齐。
  const feishu = `Array.from(document.querySelectorAll(".cnx-card .cnx-name")).find(el => el.textContent === "飞书")`;
  await waitFor(send, "!!" + feishu, "飞书连接入口");
  await read(feishu + ".closest('button').click()");
  await waitFor(send, "!!document.querySelector('.cnx-panel .hs-row3 .xsel-wrap')", "飞书域名");
  assert.ok(await read(`(() => {
    const row = document.querySelector(".cnx-panel .hs-row3");
    const boxes = [...row.querySelectorAll(".hs-field > :is(.hs-input, .hs-control)")].map(el => el.getBoundingClientRect());
    return boxes.length === 3 && boxes.every(box => box.height === 36 && Math.abs(box.top - boxes[0].top) < 1);
  })()`), "必填标记或下拉框导致三栏错位");
  await send("Emulation.setDeviceMetricsOverride", { width: 390, height: 844, deviceScaleFactor: 1, mobile: true });
  await waitFor(send, "window.innerWidth === 390", "切换到手机宽度");
  assert.deepEqual(await imageLayout(), {
    aligned: false, stacked: true, heights: [36, 36, 36], fullRow: true, buttonFits: true,
  });
  await open();
  await click('[aria-label="打开侧边栏"]');
  await waitFor(send, "document.querySelector('.sb').getBoundingClientRect().left === 0", "手机抽屉展开");
  assert.deepEqual(await appearance(), defaults);
  assert.equal(await color(".sb"), white);
  assert.equal(await color(".ni-action"), indigo);
  await send("Page.navigate", { url: ORIGIN + "/?r=/login&as=anon" });
  await waitFor(send, "!!document.querySelector('.login-box button[type=submit]')", "登录页");
  assert.equal(await color(".login-wrap"), canvas);
  assert.equal(await color(".login-wrap", "backgroundImage"), "none");
  const slogan = "看清生意，找准下一步";
  assert.equal(await read("document.querySelector('.login-sub').innerText"), slogan);
  await send("Emulation.setDeviceMetricsOverride", { width: 1440, height: 900, deviceScaleFactor: 1, mobile: false });
  assert.equal(await read("document.querySelector('.login-art-title').innerText"), slogan);
  assert.notEqual(await read("document.querySelector('.login-sub').innerText"), slogan);
  console.log("workbench-defaults: OK", indigo);
} finally {
  chrome?.kill("SIGTERM");
  harness.kill("SIGTERM");
  await rm(profile, { recursive: true, force: true, maxRetries: 5 }).catch(() => {});
}
