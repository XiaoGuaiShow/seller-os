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
  const primaryColor = "rgb(0, 102, 204)";
  const selected = "rgb(237, 245, 255)";
  const canvas = "rgb(246, 246, 247)";
  assert.equal(await color(".ni-action"), primaryColor);
  assert.equal(await color(".ni-action", "color"), white);
  assert.equal(await color(".sb"), white);
  assert.equal(await color(".sb", "backgroundImage"), "none");
  assert.equal(await color(".sb .ni.active"), selected);
  assert.equal(await color(".content"), canvas);

  await read("document.querySelector('.cc-hero .cc-input').focus()");
  assert.equal(await color(".cc-hero .cc-input", "outlineStyle"), "none");
  assert.equal(await color(".cc-hero .cc-composer", "borderTopColor"), primaryColor);

  // 已核验店铺保留选中态、预警与缺货三种视觉语义。运行中的绿点在自动化页面验证。
  await open("/store", "&tab=inventory&as=workspace&bi=verified");
  await waitFor(send, "!!document.querySelector('.inv-summary .dsx-pill.warn')", "库存提示");
  assert.equal(await color(".content"), canvas);
  assert.equal(await color(".content", "backgroundImage"), "none");
  assert.equal(await color(".dsx-head"), white);
  assert.equal(await color(".dsx-tab.on", "borderBottomColor"), primaryColor);
  assert.equal(await color(".dsx-tab.on", "color"), "rgb(0, 91, 182)");
  assert.equal(await color(".dsx-ftile.on"), selected);
  assert.equal(await color(".inv-summary .dsx-pill.warn", "color"), "rgb(134, 82, 23)");
  assert.equal(await color(".inv-summary .dsx-pill.bad", "color"), "rgb(171, 53, 64)");
  assert.equal(await color(".inv-board thead th"), "rgb(250, 250, 250)");

  await open("/bi", "&as=workspace&bi=verified");
  await waitFor(send, "!!document.querySelector('.bi-daily .lc-svg')", "经营分析销售总览");
  assert.equal(await color(".bi-daily"), white);
  assert.equal(await color(".bi-daily", "backgroundImage"), "none");
  assert.equal(await color(".dsx-delta.good", "color"), "rgb(33, 104, 79)");

  assert.equal(await color(".dsx-delta.good"), "rgb(237, 247, 242)");

  const dimensions = () => read(`[
    document.documentElement.dataset.density, document.querySelector(".sb").offsetWidth,
    document.querySelector(".sb-logo").offsetHeight, document.querySelector(".sb-logo-img").offsetWidth,
    document.querySelector(".sb-toggle").offsetWidth, document.querySelector(".ni-action").offsetHeight,
    document.querySelector(".dsx-head").offsetHeight, document.querySelector(".dsx-range").offsetHeight,
    document.querySelector(".bi-store-summary th").offsetHeight,
    getComputedStyle(document.querySelector(".bi-store-summary td")).fontSize
  ]`);
  assert.deepEqual(await dimensions(), ["standard", 224, 52, 24, 28, 36, 52, 32, 40, "13px"]);
  await click(".sb-acct");
  await click(".sb-density button:last-child");
  await waitFor(send, 'document.documentElement.dataset.density === "compact"', "切换紧凑布局");
  assert.deepEqual(await dimensions(), ["compact", 224, 52, 24, 28, 36, 52, 28, 34, "13px"]);
  await open("/bi", "&as=workspace&bi=verified");
  await waitFor(send, "!!document.querySelector('.bi-store-summary th')", "刷新后恢复密度");
  assert.equal((await dimensions())[0], "compact");
  await click(".sb-acct");
  await click(".sb-density button:first-child");
  await waitFor(send, 'document.documentElement.dataset.density === "standard"', "恢复标准布局");
  await click(".sb-toggle");
  await waitFor(send, 'document.querySelector(".sb").offsetWidth === 60', "侧栏收起后保留展开按钮");
  await click(".sb-toggle");
  await waitFor(send, 'document.querySelector(".sb").offsetWidth === 224', "展开后恢复宽度");
  await read('document.querySelector(".sb-resizer").dispatchEvent(new KeyboardEvent("keydown", { key: "ArrowRight", bubbles: true }))');
  await waitFor(send, 'document.querySelector(".sb").offsetWidth === 232', "用键盘拓宽侧栏");
  await read('document.querySelector(".sb-resizer").dispatchEvent(new MouseEvent("dblclick", { bubbles: true }))');
  await waitFor(send, 'document.querySelector(".sb").offsetWidth === 224', "双击恢复默认宽度");

  await open("/automation");
  await waitFor(send, "!!document.querySelector('.dsx-head-meta .dsx-dot.good')", "自动化运行状态");
  assert.equal(await color(".dsx-head-meta .dsx-dot.good"), "rgb(33, 104, 79)");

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
  assert.deepEqual(labels, ["个人配置", "主机管理", "使用手册", "本页引导", "退出登录"]);
  await click(".sb-menu-item[data-settings=host]");
  await waitFor(send, "!!document.querySelector('.hs-in-dialog #mcp')", "主机管理");
  assert.deepEqual(await read(`Array.from(document.querySelectorAll(".hs-in-dialog #more > .hsf-list > .hsf[id]"), e => e.id)`),
    ["vision", "image", "search", "notify", "ai-optional", "mcp"]);
  assert.ok(await read(`!!document.querySelector('.hs-in-dialog a[href="/permissions"]')`));
  assert.doesNotMatch(await read("document.querySelector('.hs-in-dialog').innerText"), /重置密码|修改密码|账号安全|添加用户/);
  assert.doesNotMatch(await read("document.querySelector('.hs-in-dialog').innerText"), /Logo 颜色|编辑器主题/);
  // 混排标签、长提示和组合输入框共用一行时，检查实际边框和键盘焦点。
  await click("#image .hsf-hd");
  await waitFor(send, "!!document.querySelector('#image .hs-model-row input')", "生图设置");
  // 入场缩放会改变 getBoundingClientRect() 的读数。等弹窗动画结束，再精确核对 32px。
  await waitFor(send, `document.querySelector(".hs-in-dialog").closest(".app-dialog")
    .getAnimations().every(a => a.animationName !== "app-dialog-in" || a.playState === "finished")`, "系统配置入场完成");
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
    aligned: true, stacked: false, heights: [32, 32, 32], fullRow: true, buttonFits: true,
  };
  assert.deepEqual(await imageLayout(), desktopForm);
  for (const row of ["#image .hs-model-row", "#image .hs-secret-row"]) {
    await read(`document.querySelector('${row} input').focus()`);
    assert.equal(await color(row, "borderColor"), primaryColor);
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
    return boxes.length === 3 && boxes.every(box => box.height === 32 && Math.abs(box.top - boxes[0].top) < 1);
  })()`), "必填标记或下拉框导致三栏错位");
  await send("Emulation.setDeviceMetricsOverride", { width: 390, height: 844, deviceScaleFactor: 1, mobile: true });
  await send("Page.navigate", { url: ORIGIN + "/?r=/login&as=anon" });
  await waitFor(send, "!!document.querySelector('.login-box button[type=submit]')", "登录页");
  assert.equal(await color(".login-wrap"), white);
  assert.equal(await read("document.querySelector('.login-submit').innerText.trim()"), "使用 TradeOS 登录");
  assert.equal(await read("document.querySelector('.login-box').getAttribute('action')"), "/api/auth/tradeos/start");
  assert.ok(await read("!document.querySelector('.login-box :is(input, a)')"), "只有统一登录入口");
  for (const width of [320, 390, 430]) {
    await send("Emulation.setDeviceMetricsOverride", { width, height: 568, deviceScaleFactor: 1, mobile: true });
    await waitFor(send, "window.innerWidth === " + width, "登录窗口调整");
    assert.ok(await read(`(() => {
      const wrap = document.querySelector(".login-wrap");
      const controls = [...wrap.querySelectorAll("input, button, a")];
      return !wrap.querySelector(".login-art").offsetWidth &&
        wrap.querySelector(".login-box .login-logo").offsetWidth > 0 &&
        wrap.scrollWidth === innerWidth && controls.some(el => el.type === "submit") &&
        controls.every(el => {
          const r = el.getBoundingClientRect();
          return r.height >= 44 && r.left >= 0 && r.right <= innerWidth;
        });
    })()`), "登录页入口、表单和标志适应 " + width + "px");
  }
  await send("Emulation.setDeviceMetricsOverride", { width: 1440, height: 900, deviceScaleFactor: 1, mobile: false });
  await waitFor(send, 'document.querySelector(".login-store")?.naturalWidth > 0', "店铺模型加载");
  assert.deepEqual(await read(`[".login-art", ".login-box", ".login-submit"].map(s =>
    document.querySelector(s).offsetWidth)`), [720, 400, 400]);
  assert.equal(await color(".login-store", "mixBlendMode"), "multiply");
  assert.equal(await color(".login-submit", "borderRadius"), "10px");
  console.log("workbench-defaults: OK", primaryColor);
} finally {
  chrome?.kill("SIGTERM");
  harness.kill("SIGTERM");
  await rm(profile, { recursive: true, force: true, maxRetries: 5 }).catch(() => {});
}
