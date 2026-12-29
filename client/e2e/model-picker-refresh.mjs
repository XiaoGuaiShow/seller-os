/** node e2e/model-picker-refresh.mjs — 真实任务台，验证模型清单刷新期间的布局和动画。 */
import assert from "node:assert/strict";
import { mkdtemp, rm } from "node:fs/promises";
import os from "node:os";
import path from "node:path";
import { WsCDP, chromeArgs, click, evaluate, waitFor } from "./cdp.mjs";
import { ORIGIN, startHarness } from "./harnessServer.mjs";

async function measureRefresh(longLabel) {
  const button = document.querySelector(".pop-model .pop-hd button");
  const header = button.parentElement;
  if (longLabel) header.querySelector("span").textContent = "很长的模型来源名称".repeat(6);
  const height = button.offsetHeight;
  button.click();
  await new Promise(requestAnimationFrame);
  const text = document.createRange();
  text.selectNodeContents(button.lastChild);
  return {
    label: button.textContent, disabled: button.disabled, width: button.offsetWidth,
    height, busyHeight: button.offsetHeight, lines: text.getClientRects().length,
    fits: button.scrollWidth <= button.clientWidth + 1 && header.scrollWidth <= header.clientWidth + 1,
    animation: getComputedStyle(button).animationName,
    icon: getComputedStyle(button.querySelector("svg")).animationName,
  };
}

const harness = await startHarness();
const profile = await mkdtemp(path.join(os.tmpdir(), "seller-model-refresh-"));
let chrome;
try {
  const browser = await WsCDP.launch(chromeArgs(profile));
  chrome = browser.chrome;
  const { cdp } = browser;
  const { targetId } = await cdp.send("Target.createTarget", { url: "about:blank" });
  const { sessionId } = await cdp.send("Target.attachToTarget", { targetId, flatten: true });
  const send = (method, params = {}) => cdp.send(method, params, sessionId);
  await send("Page.enable");
  for (const [width, reduced] of [[1440, false], [1024, false], [1024, true]]) {
    await send("Emulation.setDeviceMetricsOverride", { width, height: 900, deviceScaleFactor: 1, mobile: false });
    await send("Emulation.setEmulatedMedia", { features: [{ name: "prefers-reduced-motion", value: reduced ? "reduce" : "no-preference" }] });
    await send("Page.navigate", { url: ORIGIN + "/?r=/console" });
    await waitFor(send, '!!document.querySelector(".cc-chip-model .cc-chip-chev")', "任务台模型入口", 45000);
    await click(send, ".cc-chip-model");
    await waitFor(send, '!!document.querySelector(".pop-model .pop-hd button")', "模型来源");
    const state = await evaluate(send, "(" + measureRefresh.toString() + ")(" + (width === 1024) + ")");
    console.log(width, state);
    assert.equal(state.label, "刷新中…");
    assert.equal(state.disabled, true);
    assert.equal(state.animation, "none");
    assert.equal(state.icon, reduced ? "none" : "auto-spin");
    assert.equal(state.height, state.busyHeight);
    assert.equal(state.lines, 1);
    assert.ok(state.fits);
    await waitFor(send, `document.querySelector(".pop-model")?.innerText.includes("刷新到的-模型-1")
      && document.querySelector(".pop-model .pop-hd button:enabled")?.textContent === "刷新"`, "清单更新后按钮恢复可用");
    assert.equal(await evaluate(send, 'getComputedStyle(document.querySelector(".pop-model .pop-hd button svg")).animationName'), "none");
  }
} finally {
  chrome?.kill("SIGTERM");
  harness.kill("SIGTERM");
  await rm(profile, { recursive: true, force: true, maxRetries: 5 }).catch(() => {});
}
