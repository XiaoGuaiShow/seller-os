// 运行时需要 Playwright 与本机 Chrome。加载真实 App 的验证台，只替换验证台的 HTTP 回执。
// HARNESS_PORT=52635 node e2e/ad-profit-specialist.mjs
import assert from "node:assert/strict";
import { createRequire } from "node:module";
import { ORIGIN, startHarness } from "./harnessServer.mjs";
const { chromium } = createRequire(import.meta.url)("playwright");
const service = await startHarness();
let browser, page;
try {
  browser = await chromium.launch({ channel: "chrome", headless: true });
  page = await browser.newPage({ viewport: { width: 1700, height: 1160 } });
  page.setDefaultTimeout(10000);
  const errors = [];
  page.on("pageerror", err => errors.push(err.message));
  await page.route("**/*", r => new URL(r.request().url()).origin === ORIGIN ? r.continue() : r.abort());
  await page.addInitScript(() => {
    window.requests = [];
    window.addEventListener("harness:request", event => window.requests.push(event.detail));
  });
  const preview = async name => {
    if (!process.env.SELLER_OS_PREVIEW_DIR) return;
    await page.locator(".wb-toast").first().waitFor({state:"detached"});
    await page.evaluate(async () => {
      await document.fonts.ready;
      document.querySelector(".auto").scrollIntoView({block:"start"});
    });
    await page.screenshot({path: process.env.SELLER_OS_PREVIEW_DIR + "/" + name + ".png", animations: "disabled"});
  };
  const button = (name, root = page) => root.getByRole("button", { name, exact: true });
  const dialog = page.locator("dialog[open]");
  const checkWidth = async selector => {
    const metrics = await page.locator(selector).first().evaluate(el => ({
      width: el.clientWidth, total: el.scrollWidth, display: getComputedStyle(el).display,
      right: el.getBoundingClientRect().right, screen: innerWidth,
    }));
    if (metrics.total > metrics.width + 2) {
      console.error(await page.locator(selector).first().evaluate(el => [...el.querySelectorAll("*")]
        .filter(x=>x.scrollWidth>x.clientWidth+2 && !x.closest(".rp-tw"))
        .slice(0,16).map(x=>[x.className,x.scrollWidth,x.clientWidth])));
    }
    assert.ok(metrics.width > 0 && metrics.total <= metrics.width + 2 && metrics.right <= metrics.screen + 2 &&
      metrics.display !== "none", selector + JSON.stringify(metrics));
  };
  await page.goto(ORIGIN + "/?r=/automation&as=admin&step=account");
  await page.locator(".auto-list .auto-row").first().waitFor();
  await page.evaluate(async () => {
    const url = performance.getEntriesByType("resource").find(x => x.name.includes("/src/api/client.ts")).name;
    const { api } = await import(url);
    const base = api.defaults.adapter;
    window.mutations = [];
    const settings = { lingxing_target_acos_override: .24, lingxing_fast_lane_enabled: false,
      lingxing_auto_report_days: 14, lingxing_opt_exclude_recent_days: 2, lingxing_scope_stores: "" };
    window.mockSettings = settings;
    let active = false;
    const order = {
      id: "t42", status: "awaiting_human", review_label: "三重复核通过", created_at: new Date().toISOString(),
      guardrail: { ok: true, checks: [{ name: "store_scope", ok: true, detail: "店铺在白名单" }] },
      reviews: { approved:true, reviews: ["指标", "风险", "目标"].map(reviewer => ({ reviewer, approve: true, risk_score: .2, reasons: "已核对操作范围。" })) },
      intent: { sid: 101, target_id: "99887766", target_name: "庭院遮阳伞 · 定向 99887766", op_label: "商品定向竞价",
        specialist: { owner:{currency:"USD"}, start:"2026-11-01", end:"2026-11-14", target_acos:.24, lag:7,
          metric:{spend:67.2,sales:56.95,clicks:25,orders:1},family:{parent:"B000000008",currency:"USD",profit:-31.72,units:4,amount:122.3} },
        before: { profile_id: "3654321", campaign_id: "5544", ad_group_id: "2211", bid: 2, currency: "USD" },
        change: { bid: 1.7 }, rationale: "归因期已结束，同店父体订单预估毛利为负，建议降低定向竞价。" },
    };
    const other = { ...order, id: "t43", intent: { ...order.intent, target_name: "英国站 · 白名单外", sid: 102,
      before: { ...order.intent.before, currency:"GBP" },
      specialist: { ...order.intent.specialist, owner:{currency:"GBP"} } } };
    const pending = { ...order, id: "t44", intent: { ...order.intent, target_name: "待核实测试" } };
    const head = { id: "lx:jan", status: "done", at: Date.now()/1000, verdict: "act", headline: "1 项可建单复核，2 个亏损父体，部分依据待核实", count: 1 };
    const report = {
      ...head, notes: ["每店按当地日期分析 14 天，剔除最近 7 天，归因和费用可能回补。",
        "父体销售额、订单预估毛利及广告费使用经营分析折算币种。SP 活动和定向按站点本币展示，不将父体亏损直接归因于广告。",
        "先扫描所有 SP 活动，按店轮流选取候选。目标 ACOS 仅供筛选，未匹配或多父体活动不建单。",
        "复盘比较建议基线与执行回执次日起的等长完整窗口，需同时考虑促销、改价与断货。"],
      gone: [], body: "", fix: "",
      stats: ["扫描活动", "有花费", "匹配父体", "AI 研判", "目标 ACOS", "可建单"].map((label, n) =>
        ({label, value: [315, 107, 89, "40 / 89", "24%", 1][n]})),
      items: [{ id: "i42", group: "", level: "high", title: "Demo-US · 降低定向竞价 · 庭院遮阳伞",
        why: "降低定向竞价 2.00 → 1.70 USD · " + order.intent.rationale,
        facts: ["活动 ID", "广告组 / 定向", "父 ASIN", "父体预估毛利", "广告费", "归因销售", "点击 / 订单", "ACOS"].map((label, n) =>
          ({label, value: ["5544", "2211 / 99887766", "B000000008", "-31.72 USD", "67.20 USD", "56.95 USD", "25 / 1", "118%"][n]})),
        actions: [{ type: "ticket", label: "建单复核", intent: {} }] }],
      tables: [
        {title: "店铺覆盖", columns:["店铺","当地业务日","SP 活动","有花费","匹配父体","SP 花费","核对结果"],
          rows:[["Demo-US","2026-11-01 至 2026-11-14","216","79","61","352.69 USD","部分活动无法唯一匹配"],
                ["Demo-UK","2026-11-01 至 2026-11-14","99","28","28","167.82 GBP","已核对"]]},
        {title:"亏损父体", columns:["店铺","父 ASIN","币种","销售额","销量","广告费","预估毛利"],
          rows:[["Demo-US","B000000008","USD","122.30","4","67.20","-31.72"],
                ["Demo-UK","B000000123","USD","98.60","3","35.90","-6.70"]]},
        {title:"父体趋势与复核顺序",columns:["分级","店铺","父 ASIN","币种","7 天毛利","14 天毛利","30 天毛利","亏损周 / 可比周","周均亏损额","目标 ACOS"],
          rows:[["优先复核","Demo-US","B000000008","USD","-18.09","-31.72","-68.11","3/4","17.03","父体 17.50%"]]},
        {title:"反复跟踪 · 仅观察",columns:["分级","店铺","父 ASIN","币种","7 天毛利","14 天毛利","30 天毛利","亏损周 / 可比周","周均亏损额","目标 ACOS"],
          rows:[["反复跟踪","Demo-US","B000000018","USD","2.40","-10.43","-41.32","2/4","11.50","待设置"]]},
        {title:"执行后复盘", columns:["店铺","工单","父 ASIN","观察期","销量","预估毛利","状态"],
          rows:[["Demo-US","t38","B000000076","2026-10-15 至 2026-10-28","5 → 6","-8.92 → 1.40 USD","同周期对比，不能单独归因"],
                ["Demo-UK","t40","B000000095","2026-11-08 至 2026-11-21","待复查","待复查 USD","等待归因和经营数据"]]},
      ],
    };
    api.defaults.adapter = async config => {
      const path = decodeURIComponent(config.url);
      const response = data => ({ data: structuredClone(data), status: 200, headers: {}, config });
      const body = JSON.parse(config.data || "{}");
      if (config.method !== "get" && path !== "/lingxing/read/sellers") window.mutations.push({path,body});
      if (path === "/automation/steps/lx_advisory") {
        const res = await base(config);
        return response({...res.data, name: "商品盈利管理专员", runs: [head], last: head});
      }
      if (path === "/automation/runs/lx:jan") return response({...head,report});
      if (path === "/automation/runs/lx:jan/act") return response({ok: true, message: "工单已建", link: "/automation?step=ad_tickets&focus=t42", done_at: Date.now()/1000});
      if (path === "/settings") {
        if (config.method === "patch") Object.assign(settings,body.settings);
        return response({settings});
      }
      if (path === "/lingxing/operate/enable" || path === "/lingxing/operate/disable") {
        active = path.endsWith("/enable");
        return response({status:{ operate_active:active }});
      }
      if (path === "/lingxing/status") return response({master_enabled:true, operate_active:active, operate_remaining_seconds:1792,
        require_human:true, scope_stores:settings.lingxing_scope_stores});
      if (path === "/lingxing/operate/tickets") return response({tickets:[order,other,pending]});
      if (path.endsWith("tickets/t44")) return response(pending);
      if (path.endsWith("tickets/t44/confirm")) {
        Object.assign(pending,{status:"pending_verification",error:"回执未确认，请核对原单"});
        throw new Error("响应超时");
      }
      if (path.endsWith("tickets/t42")) return response(order);
      if (path.endsWith("tickets/t43")) return response(other);
      if (path.endsWith("tickets/t43/reject")) return response(Object.assign(other,{status:"rejected"}));
      if (path.endsWith("tickets/t42/confirm")) {
        if (body.dry_run === true) return response({...order,result:{dry_run:true,body:{bid:1.7}}});
        return response(Object.assign(order,{status:"executed",result:{response:{request_id:"result-001"}}}));
      }
      return base(config);
    };
  });
  await page.locator(".auto-list .auto-row").filter({hasText:"商品盈利管理专员"}).click();
  await page.locator(".ad-advisor .rp-table").first().waitFor();
  await page.getByRole("region", {name:"父体趋势与复核顺序"}).getByText("父体 17.50%").waitFor();
  await page.getByRole("region", {name:"反复跟踪 · 仅观察"}).getByText("B000000018").waitFor();
  await preview("ad-profit-report");
  assert.equal(await page.locator(".rp-stats dt").count(), 6);
  assert.equal(await page.locator(".rp-facts dt").count(), 8);
  for (const width of [1480, 980, 480, 390]) {
    await page.setViewportSize({width,height:920});
    await checkWidth(".ad-advisor");
    await checkWidth(".rp-table");
    if (width <= 480) assert.ok(await page.locator(".rp-tw").first().evaluate(el => el.scrollWidth > el.clientWidth && getComputedStyle(el).overflowX === "auto"));
  }
  await page.setViewportSize({width:1480,height:960});
  await button("时间和参数").click();
  assert.equal(await page.locator(".auto-time").inputValue(), "09:00");
  await button("取消", page.locator(".ad-advisor")).click();
  await button("先试跑一次").click();
  await page.waitForFunction(()=>window.mutations.some(x=>x.path.endsWith("/lx_advisory/run")));
  assert.equal(await page.evaluate(()=>window.mutations.length),1);
  await button("目标与审批设置").click();
  await page.getByLabel("分析天数").fill("31");
  assert.ok(await button("保存广告设置").isDisabled());
  await page.getByLabel("分析天数").fill("14");
  await page.getByLabel("归因等待").fill("7");
  await page.getByLabel("目标 ACOS").fill("26");
  const trial = page.getByLabel("仅试用，不生成广告工单");
  const floor = page.getByLabel(/父体毛利率下限/);
  assert.equal(await trial.isChecked(),false);
  assert.equal(await floor.inputValue(),"");
  await trial.check();
  await page.getByText(/大模型研判由主机单独启用/).waitFor();
  await floor.fill("101");
  assert.ok(await button("保存广告设置").isDisabled());
  await floor.fill("10");
  const custom = page.getByLabel("父体专属目标（%）");
  await custom.fill("101 B000000008 17.5\n101 B000000008 22");
  assert.ok(await button("保存广告设置").isDisabled());
  await custom.fill("999999 B000000008 17.5");
  assert.ok(await button("保存广告设置").isDisabled());
  await custom.fill("101 B000000008 17.5");
  await page.getByLabel(/Demo-US/).check();
  await button("保存广告设置").click();
  await dialog.getByText(/可能消耗模型额度/).waitFor();
  await button("确认保存",dialog).click();
  await page.locator(".ad-policy").waitFor({state:"detached"});
  const writes = () => page.evaluate(() => window.mutations);
  assert.deepEqual((await writes()).find(r=>r.path==="/settings").body.settings,
    { lingxing_scope_stores:"101", lingxing_opt_exclude_recent_days:7, lingxing_target_acos_override:.26,
      lingxing_parent_acos:"101 B000000008 17.5", lingxing_profit_floor:.1, lingxing_profit_trial:true });
  await button("建单复核").click();
  await page.getByText(/不能从历史报告建单/).waitFor();
  assert.equal((await writes()).filter(r=>r.path.endsWith("/act")).length,0);
  await button("目标与审批设置").click();
  assert.equal(await trial.isChecked(),true);
  assert.equal(await floor.inputValue(),"10");
  await trial.uncheck();
  await button("保存广告设置").click();
  await button("确认保存",dialog).click();
  await page.locator(".ad-policy").waitFor({state:"detached"});
  assert.deepEqual((await writes()).filter(r=>r.path==="/settings")[1].body.settings,{lingxing_profit_trial:false});
  await button("建单复核").click();
  await page.locator(".lxt-detail .lxt-change").waitFor();
  assert.ok(page.url().includes("step=ad_tickets&focus=t42"));
  assert.ok((await page.locator(".lxt-detail").innerText()).includes("-31.72 USD"));
  assert.ok(await button("确认执行").isDisabled());
  assert.equal(await button("新建工单").count(),0);
  await button("预览请求").click();
  await page.getByText("预览：将发送的请求").waitFor();
  await page.evaluate(() => { window.mockSettings.lingxing_fast_lane_enabled = true; });
  await button("开启写操作").click();
  await button("开启 30 分钟",dialog).click();
  await page.getByText(/请先到专员的目标与审批设置关闭免复核/).waitFor();
  assert.equal((await writes()).filter(r=>r.path.endsWith("/operate/enable")).length,0);
  await page.evaluate(() => { window.mockSettings.lingxing_fast_lane_enabled = false; });
  await button("开启写操作").click();
  await button("开启 30 分钟",dialog).click();
  await button("关闭",page.locator(".lxt-switch")).waitFor();
  for (const width of [1480, 980, 480, 390]) {
    await page.setViewportSize({width,height:920});
    for (const sel of [".ad-approval",".lxt-switch",".lxt-detail",".lxt-d-foot"]) await checkWidth(sel);
  }
  await page.setViewportSize({width:1700,height:1200});
  const approve = button("确认执行",page.locator(".lxt-detail"));
  await page.evaluate(() => { window.mockSettings.lingxing_profit_trial = true; });
  await approve.click();
  await page.getByText(/旧专员工单暂停执行/).waitFor();
  assert.equal(await dialog.count(),0);
  assert.equal((await writes()).filter(r=>r.path.endsWith("/confirm") && r.body.dry_run === false).length,0);
  await page.evaluate(() => { window.mockSettings.lingxing_profit_trial = false; });
  await approve.click();
  await preview("ad-profit-confirm");
  assert.match(await dialog.innerText(), /99887766/);
  await button("取消",dialog).click();
  const real = async () => (await writes()).filter(r=>r.path.endsWith("/confirm") && r.body.dry_run === false);
  assert.equal((await real()).length,0);
  await approve.click();
  await button("确认执行",dialog).click();
  await page.getByText("回执编号 result-001").waitFor();
  assert.equal((await real()).length,1);
  await page.locator(".lxt-list-main").filter({hasText:"白名单外"}).click();
  await page.locator(".lxt-detail").getByText(/SID 102/).waitFor();
  const facts = await page.locator(".lxt-detail .rp-facts").innerText();
  for (const text of ["-31.72 USD","122.3 USD","67.2 GBP","56.95 GBP"]) assert.ok(facts.includes(text), facts);
  assert.ok(await approve.isDisabled());
  await button("驳回").click();
  await page.locator(".lxt-detail").getByText("已驳回").waitFor();
  assert.equal((await writes()).find(r=>r.path.endsWith("/operate/enable")).body.ttl_minutes,30);
  await page.locator(".lxt-list-main").filter({hasText:"待核实测试"}).click();
  await page.locator(".lxt-detail").getByText("待核实测试").waitFor();
  await approve.click();
  await button("确认执行",dialog).click();
  await page.locator(".lxt-detail").getByText("回执未确认，请核对原单").waitFor();
  assert.equal(await approve.count(),0);
  assert.equal((await real()).length,2);
  await button("关闭",page.locator(".lxt-switch")).click();
  await button("开启写操作").waitFor();
  for (const step of ["ad_tickets&focus=t42","lx_advisory"]) {
    await page.goto(ORIGIN + "/?r=/automation&as=workspace&step=" + step);
    await page.locator(".schx").waitFor();
    assert.equal(await page.locator(".ad-approval,.ad-advisor").count(),0);
    assert.deepEqual(await page.evaluate(()=>window.requests.filter(p=>/^\/(automation|lingxing|settings)(\/|$)/.test(p))),[]);
  }
  assert.deepEqual(errors,[]);
  console.log("OK 广告报告、设置、预览、审批、回执、驳回、宽窄布局及个人权限边界");
} catch(error) {
  if (page) console.error(await page.evaluate(()=>[location.href,document.body.innerText.slice(-550),window.requests.slice(-6)]));
  throw error;
} finally {
  await browser?.close();
  service.kill("SIGTERM");
}
