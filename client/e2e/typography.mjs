/** 在真实页面检查最终字号，覆盖屏幕像素密度、浏览器控件默认样式和 Tailwind。 */
import assert from "node:assert/strict";
import { mkdtemp, rm } from "node:fs/promises";
import os from "node:os";
import path from "node:path";
import { WsCDP, chromeArgs, evaluate, waitFor } from "./cdp.mjs";
import { ORIGIN, startHarness } from "./harnessServer.mjs";

const harness = await startHarness();
const profile = await mkdtemp(path.join(os.tmpdir(), "seller-os-typography-"));
let chrome;
try {
  const browser = await WsCDP.launch(chromeArgs(profile));
  chrome = browser.chrome;
  const { cdp } = browser;
  const { targetId } = await cdp.send("Target.createTarget", { url: "about:blank" });
  const { sessionId } = await cdp.send("Target.attachToTarget", { targetId, flatten: true });
  const send = (method, params = {}) => cdp.send(method, params, sessionId);
  const read = expression => evaluate(send, expression);
  const resize = (width, deviceScaleFactor) => send("Emulation.setDeviceMetricsOverride", {
    width, height: 844, deviceScaleFactor, mobile: false,
  });
  async function check(route, expected) {
    await send("Page.navigate", { url: ORIGIN + "/?r=" + route });
    const selectors = JSON.stringify(Object.keys(expected));
    await waitFor(send, selectors + ".every(s => document.querySelector(s))", route, 20000);
    const actual = await read(`(async () => {
      await document.fonts.ready;
      return Object.fromEntries(${selectors}.map(s => {
        const style = getComputedStyle(document.querySelector(s));
        return [s, parseFloat(style.fontSize)];
      }));
    })()`);
    assert.deepEqual(actual, expected, route + " " + JSON.stringify(actual));
  }

  const conversation = {
    ".cc-bubble": 14, ".cc-answer .md-p": 14, ".cc-input": 14,
    ".cc-act": 12, ".cc-chip-ws": 13, ".cc-chip-mode": 13, ".cc-chip-model": 13,
    ".cc-dock-meta": 12, ".cc-stat": 12, ".cc-collapse-all": 12,
  };
  for (const density of [1, 2]) {
    await resize(1440, density);
    await check("/console", { ".cc-hero-title": 18, ".cc-input": 14, ".cc-scene": 13, ".cc-chip-mode": 13 });
    await check("/console&session=s3", conversation);
    assert.equal(await read("window.devicePixelRatio"), density);
    assert.equal(await read(`[".cc-input", ".cc-chip-ws", ".cc-answer .md-p"].every(s =>
      getComputedStyle(document.querySelector(s)).fontFamily === getComputedStyle(document.body).fontFamily)`), true);
    await check("/permissions", { ".dsx-title": 18, ".dsx-btn.secondary": 13, "table th": 13, "table td": 13 });
  }
  await check("/store&tab=inventory&as=workspace&bi=verified", { ".dsx-tab.on": 13, ".dsx-meta-item": 12 });
  await check("/agents", { "#agents-root h2": 18, "#agents-root .text-sm": 14 });
  await check("/console&wn=fresh", { ".tour-title": 18, ".tour-body": 14, ".tour-count": 13 });
  await resize(1024, 2);
  await check("/console&session=s3", conversation);
  assert.deepEqual(await read(`[".cc-bar", ".cc-dock-meta", ".cc-chip-menu.cc-chip-mode .cc-chip-label"]
    .filter(s => {
      const el = document.querySelector(s);
      return !el?.clientWidth || el.scrollWidth > el.clientWidth + 1;
    })`), [], "工具栏、状态行和权限选项应完整可见");
  console.log("typography: ok");
} finally {
  chrome?.kill("SIGTERM");
  harness.kill("SIGTERM");
  await rm(profile, { recursive: true, force: true, maxRetries: 5 }).catch(() => {});
}
