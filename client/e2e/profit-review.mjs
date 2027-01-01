// HARNESS_PORT=52732 node e2e/profit-review.mjs
// 真实 App 与报告组件。回执由验证台模拟，不启动业务服务。
import assert from "node:assert/strict";
import { createRequire } from "node:module";
import { ORIGIN, startHarness } from "./harnessServer.mjs";
const { chromium } = createRequire(import.meta.url)("playwright");
const service = await startHarness();
let browser;
try {
  browser = await chromium.launch({ channel: "chrome", headless: true });
  const page = await browser.newPage({ viewport: { width: 1420, height: 960 } });
  page.setDefaultTimeout(10000);
  const errors = [];
  page.on("pageerror", e => errors.push(e.message));
  await page.route("**/*", r => new URL(r.request().url()).origin === ORIGIN ? r.continue() : r.abort());
  await page.goto(ORIGIN + "/?r=/automation&as=admin&step=account");
  await page.locator(".auto-list .auto-row").first().waitFor();
  await page.evaluate(async () => {
    const url = performance.getEntriesByType("resource").find(x => x.name.includes("/src/api/client.ts")).name;
    const { api } = await import(url);
    const base = api.defaults.adapter;
    const head = { id: "lx:abc", status: "done", at: Date.now()/1000, verdict: "act", headline: "复核 2 件商品", count: 2 };
    const summary = {
      start: "2026-11-08", end: "2026-12-07", day: "2026-12-07", correct: 0, wrong: 0, pending: 0,
      net_minutes: 0, minutes_count: 0, benefits: [], reviews: [], lessons: [],
      items: ["美国站 · 商品亏损 · EXAMPLE000", "英国站 · 待核查商品成本和退款明细 · EXAMPLE001"].map((title,i) => ({
        item_id: "i" + i, title, sid: String(101+i), currency: i ? "" : "USD", period: "最近 7 天",
      })),
    };
    const report = {
      ...head, notes: [], gone: [], body: "", fix: "", stats: [], profit_review: true,
      tables: [{title: "商品经营明细", columns: ["SID", "父 ASIN", "ASIN"], rows:
        Array.from({length: 1561}, (_,i) => [i % 2 ? "102" : "101", "FAMILY0001", "B" + String(i).padStart(9, "0")])}],
      items: summary.items.map(x => ({
        id: x.item_id, title: x.title, level: "high", group: "商品盈利", actions: [],
        facts: [{label: "店铺 SID", value: x.sid}, {label: "毛利币种", value: x.currency}],
      })),
    };
    window.feedback = [];
    api.defaults.adapter = async config => {
      const path = decodeURIComponent(config.url);
      const response = data => ({data: structuredClone(data), status: 200, headers: {}, config});
      if (path === "/automation/steps/lx_advisory") {
        const res = await base(config);
        return response({...res.data, runs: [head], last: head});
      }
      if (path === "/automation/runs/lx:abc") return response({...head, report});
      if (path !== "/automation/runs/lx:abc/profit-review") return base(config);
      if (config.params?.history_page) return response({history: summary.reviews, page: 1, has_more: false});
      if (config.method === "post") {
        const body = JSON.parse(config.data);
        window.feedback.push(body);
        const row = {...body, revision: body.revision+1, updated_at: new Date().toISOString()};
        summary.reviews = [{...summary.items[0], ...row, day: summary.day, run_id: head.id}];
        summary.history_count = 1;
        summary.wrong = Number(body.verdict === "wrong");
        summary.correct = Number(body.verdict === "correct");
        summary.minutes_count = 1;
        summary.net_minutes = body.net_minutes;
        summary.lessons = summary.wrong ? [{...summary.items[0], ...row, day: summary.day}] : [];
        summary.benefits = body.benefit ? [{sid: "101", currency: "USD", ...body.benefit}] : [];
      }
      return response(summary);
    };
  });
  await page.locator(".auto-list .auto-row").filter({hasText:"商品盈利管理专员"}).click();
  const panel = page.getByRole("region", { name: "试用反馈" });
  const button = name => panel.getByRole("button", {name, exact: true});
  const search = page.getByRole("searchbox", {name: "商品经营明细筛选"});
  await search.fill("102 family0001");
  await page.getByText("780 / 1561 行").waitFor();
  await search.fill("102 b000001560");
  await page.getByText("0 / 1561 行").waitFor();
  await search.fill("101 b000001560");
  await page.getByRole("cell", {name: "B000001560"}).waitFor();
  await search.clear();
  await page.getByText("1561 / 1561 行").waitFor();
  await button("登记反馈").click();
  await panel.getByLabel("判断结果").selectOption("wrong");
  await panel.getByLabel("净省分钟").fill("-5");
  await button("保存反馈").click();
  assert.equal(await page.evaluate(() => window.feedback.length), 0);
  await panel.getByLabel("核验说明").fill("已核对退货回补");
  await button("保存反馈").click();
  await panel.getByText(/误判 1 .*多用 5 分钟/).waitFor();
  await panel.getByText(/待复核经验/).click();
  await panel.getByText(/误判 · 已核对退货回补/).waitFor();
  await panel.getByLabel("判断结果").selectOption("correct");
  await panel.getByLabel("核验说明").fill("核对原始凭证，已纠正重复扣费");
  await panel.getByLabel("净省分钟").fill("8");
  await panel.getByLabel("人工核验金额").selectOption("profit");
  await panel.getByLabel("金额（USD）").fill("12.50");
  await panel.getByLabel("凭证编号").fill("T-202612");
  await button("保存反馈").click();
  assert.equal(await page.evaluate(() => window.feedback.length), 1);
  await panel.getByRole("checkbox").check();
  await button("保存反馈").click();
  await panel.getByText(/人工核验增利 12.50 USD/).waitFor();
  await panel.getByText("全部历史反馈 · 1 条").click();
  await panel.getByText(/原报告 lx:abc/).waitFor();
  await panel.getByText(/凭证 T-202612/).waitFor();
  await panel.getByText(/已登记 1 条 · 正确 1 · 误判 0 .*净省 8 分钟/).waitFor();
  assert.deepEqual(await page.evaluate(() => window.feedback[1]), {
    item_id: "i0", verdict: "correct", net_minutes: 8, revision: 1, note: "核对原始凭证，已纠正重复扣费",
    benefit: {kind:"profit", amount:"12.50", evidence:"T-202612", verified:true},
  });
  for (const width of [1420, 860, 390]) {
    await page.setViewportSize({ width, height: 960 });
    const fits = await panel.evaluate(el => [el, ...el.querySelectorAll("fieldset, .pr-fields, form")].every(
      n => n.clientWidth > 0 && n.scrollWidth <= n.clientWidth + 1 && n.getBoundingClientRect().right <= innerWidth + 1));
    assert.ok(fits, "试用反馈布局超宽 " + width);
  }
  await panel.getByLabel("本次报告事项").selectOption("i1");
  await panel.getByLabel("判断结果").selectOption("correct");
  await panel.getByText("原报告缺少毛利币种，只登记判断与用时。").waitFor();
  assert.equal(await panel.getByLabel("核验说明").inputValue(), "");
  assert.equal(await panel.getByLabel("人工核验金额").count(), 0);
  await panel.getByLabel("本次报告事项").selectOption("i0");
  assert.equal(await panel.getByLabel("净省分钟").inputValue(), "8");
  assert.equal(await panel.getByRole("checkbox").isChecked(), false);
  assert.deepEqual(errors, []);
  console.log("OK 试用反馈登记、纠错、复核凭证、事项隔离、宽窄布局");
} finally {
  await browser?.close();
  service.kill("SIGTERM");
}
