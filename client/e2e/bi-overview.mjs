/** cd client && HARNESS_PORT=5271 node e2e/bi-overview.mjs
 * 用真实经营分析页核对图表与卡片的布局，数据限于验证台的样本。
 */
import assert from "node:assert/strict";
import { mkdtemp, rm } from "node:fs/promises";
import os from "node:os";
import path from "node:path";
import { WsCDP, chromeArgs, evaluate, waitFor } from "./cdp.mjs";
import { ORIGIN, startHarness } from "./harnessServer.mjs";

const harness = await startHarness();
const profile = await mkdtemp(path.join(os.tmpdir(), "seller-os-bi-"));
let chrome;
try {
  const browser = await WsCDP.launch(chromeArgs(profile));
  chrome = browser.chrome;
  const { cdp } = browser;
  const { targetId } = await cdp.send("Target.createTarget", { url: "about:blank" });
  const { sessionId } = await cdp.send("Target.attachToTarget", { targetId, flatten: true });
  const send = (method, params = {}) => cdp.send(method, params, sessionId);
  const read = (expression) => evaluate(send, expression);
  const click = (selector) => read(`document.querySelector('${selector}').click()`);
  await send("Page.enable");
  const open = async (mode, width) => {
    await send("Emulation.setDeviceMetricsOverride", { width, height: 768, deviceScaleFactor: 1, mobile: false });
    await send("Page.navigate", { url: ORIGIN + "/?r=/bi&sb=collapsed&bi=" + mode });
    await waitFor(send, `(() => {
      const svg = document.querySelector(".bi-daily .lc-svg");
      return svg && Math.abs(svg.viewBox.baseVal.width - svg.clientWidth) < 1;
    })()`, "经营总览按容器宽度绘制", 20000);
  };

  // 验证日期文字实际落在 SVG 与卡片内，避免只检查到元素存在。
  const layout = () => read(`(() => {
    const box = s => document.querySelector(s).getBoundingClientRect();
    const chart = box(".bi-daily"), stores = box(".bi-store-summary"), svg = box(".bi-daily .lc-svg");
    const dates = Array.from(document.querySelectorAll(".bi-daily .lc-axis"))
      .filter(t => /^\\d\\d-\\d\\d$/.test(t.textContent)).map(t => t.getBoundingClientRect());
    return {
      columns: getComputedStyle(document.querySelector(".bi-overview-metrics")).gridTemplateColumns.split(" ").length,
      beside: chart.right <= stores.left,
      compact: svg.height >= 220 && svg.height <= 260,
      visible: dates.length >= 2 && dates.every((d, i) => d.bottom <= Math.min(chart.bottom, svg.bottom) + 1 &&
        d.left >= svg.left && d.right <= svg.right + 1 && (i === 0 || dates[i - 1].right < d.left))
    };
  })()`);

  await open("neg", 1366);
  assert.deepEqual(await layout(), { columns: 4, beside: true, compact: true, visible: true });
  assert.match(await read('document.querySelector(".bi-currency").innerText'), /USD/);
  assert.equal(await read('document.querySelectorAll("button.bi-overview-metric").length'), 8);
  assert.ok(await read('document.querySelector(".bi-daily [stroke-dasharray]") && !document.querySelector(".lc-bars")'));
  await click(".bi-overview-metric:nth-child(3)");
  await click(".bi-daily [role=tab]:last-child");
  await waitFor(send, '!!document.querySelector(".bi-daily .lc-bars")', "毛利柱状图");
  assert.match(await read('document.querySelector(".bi-daily h2").innerText'), /订单预估毛利/);
  // 样本共 30 天，最后一天未同步完整，不能画成有数据。
  assert.equal(await read('document.querySelectorAll(".bi-daily .lc-bars path").length'), 29);
  assert.ok(await read('!!document.querySelector(".lc-bars path[style*=viz-neg]")'));
  await click(".bi-expand");
  assert.equal(await read('document.querySelectorAll("#bi-store-details tbody tr").length'), 2);
  await click(".bi-expand");
  assert.ok(await read('!document.querySelector("#bi-store-details")'));

  await open("cny", 320);
  assert.deepEqual(await layout(), { columns: 2, beside: false, compact: true, visible: true });
  assert.match(await read('document.querySelector(".bi-currency").innerText'), /CNY/);
  assert.match(await read('document.querySelector(".bi-overview-metric strong").innerText'), /[¥￥]/);
  // 旧安装切到尚未入仓的币种时，不得把人民币样本加上美元符号。
  await click(".bi-currency .dsx-picker");
  await click(".bi-currency [role=option][aria-selected=false]");
  await waitFor(send, 'document.querySelector(".confirm-foot")?.innerText.includes("切换为 USD")', "确认统一币种");
  await click(".confirm-foot button:last-child");
  await waitFor(send, 'document.querySelector(".bi-page")?.innerText.includes("尚无 USD 数据")', "美元待同步");
  assert.ok(await read('!document.querySelector(".bi-overview")'));

  await open("zero", 390);
  assert.ok(await read('!!document.querySelector(".bi-daily .lc-zero-note") && !document.querySelector(".lc-ghost")'));
  console.log("bi-overview: OK");
} finally {
  chrome?.kill("SIGTERM");
  harness.kill("SIGTERM");
  await rm(profile, { recursive: true, force: true, maxRetries: 5 }).catch(() => {});
}
