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
  assert.equal(await read('document.querySelector(".bi-currency .dsx-picker").innerText.trim()'), "USD");
  assert.ok(await read(`(() => {
    const box = s => document.querySelector(".bi-page .dsx-head " + s).getBoundingClientRect();
    const tabs = box(".dsx-tabs");
    return box(".dsx-head-main").right <= tabs.left && tabs.right <= box(".dsx-range").left &&
      tabs.bottom >= box(".dsx-head-actions").bottom;
  })()`), "宽屏标题、导航和筛选并排");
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
  assert.equal(await read('document.querySelector(".bi-currency .dsx-picker").innerText.trim()'), "CNY");
  assert.ok(await read(`(() => {
    const head = document.querySelector(".bi-page .dsx-head");
    const fields = [...head.querySelectorAll(".dsx-picker")].map(el => el.getBoundingClientRect());
    return fields.length === 3 && fields.every((r, i) => r.top === fields[0].top && r.right <= innerWidth &&
      (!i || fields[i - 1].right <= r.left)) && head.querySelector(".dsx-head-actions").getBoundingClientRect().bottom <= fields[0].top;
  })()`), "手机上同步按钮独立于筛选行，日期、店铺和币种均可见");
  assert.match(await read('document.querySelector(".bi-overview-metric strong").innerText'), /[¥￥]/);
  // 旧安装切到尚未入仓的币种时，不得把人民币样本加上美元符号。
  await click(".bi-currency .dsx-picker");
  await click(".bi-currency [role=option][aria-selected=false]");
  await waitFor(send, 'document.querySelector(".confirm-foot")?.innerText.includes("切换为 USD")', "确认币种切换");
  await click(".confirm-foot button:last-child");
  await waitFor(send, 'document.querySelector(".bi-page")?.innerText.includes("尚无 USD 数据")', "美元待同步");
  assert.ok(await read('!document.querySelector(".bi-overview")'));
  assert.match(await read('document.querySelector(".bi-page").innerText'), /等待自动同步/);

  // 同一浏览器切换到统一账号，验证个人只读连接、手机宽度与本地偏好。
  const originalPrefs = await read('localStorage.getItem("seller-os.bi.v1")');
  await send("Page.navigate", { url: ORIGIN + "/?r=/bi&as=workspace&sb=collapsed" });
  await waitFor(send, 'document.querySelector(".bi-page")?.innerText.includes("请先配置本账号")', "新账号使用空仓");
  const press = label => read(`[...document.querySelectorAll("button")].find(b => b.innerText.trim() === ${JSON.stringify(label)}).click()`);
  await press("领星连接");
  await waitFor(send, '!!document.querySelector(".bi-connection input")', "个人领星表单");
  assert.ok(await read(`(() => {
    const panel = document.querySelector(".bi-connection");
    const fields = panel.querySelectorAll("input");
    const set = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value").set;
    for (const [i, value] of ["demo-only", "sample-only"].entries()) {
      set.call(fields[i], value);
      fields[i].dispatchEvent(new Event("input", { bubbles: true }));
    }
    return fields[1].type === "password" && panel.scrollWidth <= panel.clientWidth + 1;
  })()`), "窄屏凭据表单没有横向溢出");
  await press("保存并核验");
  await waitFor(send, 'document.querySelector(".bi-connection")?.innerText.includes("已核验 2 家店铺")', "核验店铺");
  assert.equal(await read('document.querySelector(".bi-connection input[type=password]").value'), "");
  await press("完成");
  await waitFor(send, 'document.querySelector(".bi-page button[aria-label=同步数据]")?.disabled === false', "可预览手动同步");
  await press("领星连接");
  await waitFor(send, 'document.querySelector(".bi-connection")?.innerText.includes("暂停连接")', "已启用");
  await press("暂停连接");
  await waitFor(send, 'document.querySelector(".bi-page button[aria-label=同步数据]")?.disabled', "已暂停");
  assert.ok(await read('localStorage.getItem("seller-os.account.7:seller-os.bi.v1")'));
  assert.equal(await read('localStorage.getItem("seller-os.bi.v1")'), originalPrefs);

  // 加快验证台的状态轮询。进度只改样本，不导航、不点击同步或刷新。
  await send("Page.addScriptToEvaluateOnNewDocument", { source: `
    const timer = window.setTimeout;
    window.setTimeout = (fn, ms, ...args) => timer(fn, ms === 20000 || ms === 5000 ? 450 : ms, ...args);
  ` });
  await open("zero", 390);
  assert.ok(await read('!!document.querySelector(".bi-daily .lc-zero-note") && !document.querySelector(".lc-ghost")'));
  const advance = (stage) => read(`history.replaceState(history.state, "", "?r=/bi&bi=progress&done=${stage}")`);
  const progress = 'document.querySelector(".bi-sync-progress")';
  await advance("0");
  await waitFor(send, `${progress}?.innerText.includes("0/30 天") && !document.querySelector(".bi-overview")`, "自动发现新批次");
  assert.match(await read(`${progress}.innerText`), /正在估算/);
  await advance("4&failed=1");
  await waitFor(send, `${progress}?.innerText.includes("1/30 天") && !!document.querySelector(".bi-daily .lc-svg")`, "有一个完整日期就出图");
  const summary = await read(`${progress}.innerText`);
  assert.match(summary, /成功 3 · 失败 1/);
  assert.match(summary, /预计本轮.*分钟/);
  assert.match(summary, /最新完整日 \d{4}-\d{2}-\d{2}/);
  assert.ok(await read(`(() => {
    const el = ${progress}, bar = el.querySelector("progress");
    return el.scrollWidth <= el.clientWidth && bar.clientWidth > 200 && bar.value === 4 && bar.max === 60;
  })()`));
  await click(".bi-overview-metric:nth-child(3)");
  await click(".bi-daily [role=tab]:last-child");
  await read('void (window.beforeSync = document.querySelector(".bi-daily"))');
  await advance("10&failed=1");
  await waitFor(send, 'document.querySelectorAll(".bi-daily .lc-bars path").length === 4', "运行中更新趋势，失败日期留空");
  await advance("60&failed=1");
  await waitFor(send, `!${progress} && document.querySelectorAll(".bi-daily .lc-bars path").length === 29`, "本轮结束刷新图表");
  assert.match(await read('document.querySelector(".bi-page").innerText'), /上轮同步异常/);
  assert.ok(await read('window.beforeSync === document.querySelector(".bi-daily")'));
  assert.match(await read('document.querySelector(".bi-daily h2").innerText'), /订单预估毛利/);
  await advance("60&interrupted=1");
  await waitFor(send, 'document.querySelector(".bi-page").innerText.includes("刷新失败")', "错过运行态也能识别下一轮入库");
  assert.equal(await read('document.querySelectorAll(".bi-daily .lc-bars path").length'), 29);
  await advance("60");
  await waitFor(send, 'document.querySelectorAll(".bi-daily .lc-bars path").length === 30', "进度不再变化时，网络恢复后也能自动补上最后一次刷新");
  console.log("bi-overview: OK");
} finally {
  chrome?.kill("SIGTERM");
  harness.kill("SIGTERM");
  await rm(profile, { recursive: true, force: true, maxRetries: 5 }).catch(() => {});
}
