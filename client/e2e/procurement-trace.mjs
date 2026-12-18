// Start a dedicated Vite harness. All API calls use its inventory fixtures.
import assert from "node:assert/strict";
import { mkdtemp, rm } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { WsCDP, chromeArgs, click, evaluate, waitFor } from "./cdp.mjs";

import { ORIGIN, startHarness } from "./harnessServer.mjs";

const profile = await mkdtemp(join(tmpdir(), "procurement-trace-"));
let vite, chrome;
try {
  vite = await startHarness();
  const browser = await WsCDP.launch(chromeArgs(profile));
  chrome = browser.chrome;
  const { cdp } = browser;
  const { targetId } = await cdp.send("Target.createTarget", { url: "about:blank" });
  const { sessionId } = await cdp.send("Target.attachToTarget", { targetId, flatten: true });
  const send = (method, params = {}) => cdp.send(method, params, sessionId);
  const read = expr => evaluate(send, expr);
  const errors = [];
  cdp.on("Runtime.exceptionThrown", e => errors.push(e.exceptionDetails.text));
  await send("Page.enable");
  await send("Runtime.enable");
  await send("Emulation.setDeviceMetricsOverride", { width: 1440, height: 970, deviceScaleFactor: 1, mobile: false });
  await send("Page.navigate", { url: ORIGIN + "/?r=/store&tab=inventory" });
  try {
    await waitFor(send, '!!document.querySelector(".inv-trace-toggle")', "inventory trace button", 20000);
  } catch (e) {
    console.error(await read("document.body.innerText.slice(0,500)"), errors);
    throw e;
  }
  await click(send, ".inv-trace-toggle");
  await waitFor(send, '!!document.querySelector(".inv-trace form")', "form");
  const pick = async index => {
    await click(send, ".inv-trace .dsx-picker");
    await waitFor(send, '!!document.querySelector(".inv-trace .dsx-menu")', "stores");
    await click(send, ".inv-trace .dsx-menu-item:nth-child(" + index + ")");
  };
  const query = async () => {
    await click(send, ".inv-trace input");
    await send("Input.insertText", { text: "PO-DEMO" });
    await click(send, ".inv-trace button[type=submit]");
    await waitFor(send, '!!document.querySelector(".inv-trace-result")', "trace receipt");
    return read('document.querySelector(".inv-trace-result").innerText');
  };
  assert.equal(await read("document.querySelector('.inv-trace input').disabled"), true);
  await pick(2);
  const first = await query();
  assert.match(first, /FBA-DEMO/);
  assert.match(first, /STAR-DEMO/);
  assert.match(first, /未交 60/);
  for (const width of [1440, 390]) {
    await send("Emulation.setDeviceMetricsOverride", { width, height: 970, deviceScaleFactor: 1, mobile: false });
    const metrics = await read(`(() => {
      const el = document.querySelector(".inv-trace");
      const grid = el.querySelector(".inv-trace-grid");
      return [el.scrollWidth - el.clientWidth, getComputedStyle(grid).display,
              getComputedStyle(grid).gridTemplateColumns, grid.getBoundingClientRect().width];
    })()`);
    console.log({ width, metrics });
    assert.ok(metrics[0] <= 1 && metrics[1] === "grid" && metrics[3] > 0 && metrics[3] <= width);
  }
  await send("Emulation.setDeviceMetricsOverride", { width: 1440, height: 970, deviceScaleFactor: 1, mobile: false });
  await pick(3);
  assert.equal(await read("!!document.querySelector('.inv-trace-result')"), false);
  const next = await query();
  assert.match(next, /待核.*未找到关联货件/);
  assert.doesNotMatch(next, /FBA-DEMO|未交 60/);
  assert.deepEqual(errors, []);
  console.log("PASS inventory trace, multi-shipment, scope switch, missing association");
} finally {
  vite?.kill();
  chrome?.kill();
  if (chrome) await new Promise(resolve => { chrome.once("exit", resolve); setTimeout(resolve, 2000); });
  await rm(profile, { recursive: true, force: true, maxRetries: 4 });
}
