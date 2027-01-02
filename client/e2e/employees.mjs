// 运行时需要 Playwright 和本机 Chrome。
// HARNESS_PORT=52641 node e2e/employees.mjs · 真实 App，仅替换主机回执，拒绝站外请求
import assert from "node:assert/strict";
import { createRequire } from "node:module";
import { ORIGIN, startHarness } from "./harnessServer.mjs";

const { chromium } = createRequire(import.meta.url)("playwright");
const service = await startHarness();
let browser, p;
try {
  browser = await chromium.launch({ channel: "chrome", headless: true });
  p = await browser.newPage({ viewport: { width: 1480, height: 920 }, reducedMotion: "reduce" });
  p.setDefaultTimeout(9000);
  const errors = [];
  p.on("pageerror", e => errors.push(e.message));
  await p.route("**/*", route => new URL(route.request().url()).origin === ORIGIN ? route.continue() : route.abort());
  await p.addInitScript(() => {
    window.calls = [];
    window.addEventListener("harness:request", e => window.calls.push(e.detail));
  });
  const button = name => p.getByRole("button", { name, exact: true });
  const link = name => p.getByRole("link", { name, exact: true });
  const tab = name => p.locator(".em-tabs a").filter({hasText: name}).click();
  const preview = async name => {
    if (!process.env.SELLER_OS_PREVIEW_DIR) return;
    await p.evaluate(async () => {
      await document.fonts.ready;
      await Promise.all([".em-face", ".em-floor"].map(async selector => {
        const el = document.querySelector(selector);
        if (!el) return;
        const url = getComputedStyle(el).backgroundImage.match(/url\("(.+)"\)/);
        if (url) { const img = new Image(); img.src = url[1]; await img.decode(); }
      }));
    });
    await p.screenshot({path: process.env.SELLER_OS_PREVIEW_DIR + "/" + name + ".png",animations:"disabled"});
  };
  const fit = async selector => {
    const layout = await p.locator(selector).first().evaluate(el => {
      const r = el.getBoundingClientRect();
      return { width: el.clientWidth, scroll: el.scrollWidth, right:r.right, screen:innerWidth, display:getComputedStyle(el).display };
    });
    assert.ok(layout.display !== "none" && layout.width && layout.scroll <= layout.width + 2 &&
      layout.right <= layout.screen + 2, selector + " " + JSON.stringify(layout));
  };
  await p.goto(ORIGIN + "/?r=/automation&as=admin&step=account");
  await p.locator(".auto-list .auto-row").first().waitFor();
  await p.evaluate(async () => {
    const { api } = await import(performance.getEntriesByType("resource").find(e => e.name.includes("/src/api/client.ts")).name);
    const orig = api.defaults.adapter;
    window.writes = [];
    const order = window.order = {
      id:"t42", status:"awaiting_human", source:"run:a1", created_at:new Date().toISOString(),
      review_label:"三重复核通过", guardrail:{ok:true,checks:[]}, reviews:{approved:true,reviews:[]},
      intent:{sid:101, op_type:"target_bid", target_id:"99887766", target_name:"Demo-US · 庭院遮阳伞", op_label:"商品定向竞价",
        before:{bid:2,currency:"USD"}, change:{bid:1.7}, rationale:"定向花费超过归因销售额。仅降低该定向竞价，保持活动预算不变。",
        specialist:{owner:{currency:"USD"},start:"2026-11-01",end:"2026-11-14",target_acos:.24,lag:7,
          family:{parent:"B000000008",profit:-31.72,currency:"USD",amount:122.3,units:4},metric:{spend:67.2,sales:56.95,clicks:25,orders:1}}}
    };
    const now = Date.now()/1000;
    const run = (id, headline, seconds) => ({id, headline, status:"done", at:now-seconds, verdict:"ok", count:0, new:0});
    const tasks = {
      lx_advisory:{last:{...run("lx:a1","已分析 315 个广告活动",100),verdict:"act",count:1},state:"normal",state_word:"在岗",pending:1},
      stock_alert:{last:null,running:true,progress:"正在核对库存周转",state:"normal",state_word:"在岗",error:""},
      listing_watch:{last:run("listing","已检查 12 条商品信息，未发现异常",860),state:"normal",state_word:"在岗"},
      category_weekly:{last:run("market","本周类目和竞品周报已生成",1740),running:false,progress:"",state:"normal",state_word:"在岗"},
    };
    const finding = (id, group, level, sid, parent, why, metrics) => ({
      id, group, level, title:(sid === "101" ? "Demo-US" : "Demo-UK") + " · " + metrics[0] + " · " + parent,
      why, actions:[], facts:[
        ["店铺 SID",sid],["父 ASIN",parent],["ASIN",parent.slice(0,-1)+"6"],["观察期","2026-11-01 至 2026-11-30"],
        ["毛利币种",sid === "101" ? "USD" : "GBP"],...metrics.slice(1)
      ].map(([label,value]) => ({label,value})),
    });
    const first = finding("a","商品盈利","high","101","B000000008",
      "加回广告费仍未盈利。对照退款明细、优惠、成交价、采购成本与履约费用。",
      ["先核退款与成本",["子体毛利","-31.72"],["加回广告费","-9.60"],["父体毛利","-24.30"]]);
    window.result = {
      at:now-60, verdict:"act", headline:"先核对亏损父体和周转风险，再评估增长机会。", items:[
        first,
        finding("b","库存与资金","mid","102","B000000008",
          "期末可售少于本期销量。先核对当前可售与在途，再决定补货或控量。",
          ["核实可售库存",["期末可售","42"],["本期销量","88"],["子体毛利","54.00"]]),
        finding("d","质量与售后","mid","101","B000000035",
          "退货件数增加。对照销量、退货原因及批次，跨期退货不能直接认定为质量问题。",
          ["核查退货增加",["退货件数","2 → 8"],["销量","50 → 67"],["子体毛利","14.10 → 9.70"]]),
        finding("e","数据复核","mid","101","B000000012",
          "同一期间毛利已回填。请重核旧判断，差额不能计作执行收益。",
          ["历史盈亏方向变化",["原观察期","2026-10-01 至 2026-10-30"],["毛利回填","-3.00 → 1.20"]]),
        finding("c","商品增长","low","101","B000000023",
          "销量回升，先检查可售库存与单件利润是否支持放量。",["评估增长机会",["销量变化","+18%"]]),
        first, {...first,id:"ticket",group:"",actions:[{type:"ticket"}]},
      ],
    };
    window.tasks = tasks;
    const enrich = step => {
      const extra = tasks[step.id];
      return extra ? {...step,...extra,last_at:extra.last?.at || now,runs:extra.last ? [extra.last] : []} : step;
    };
    api.defaults.adapter = async config => {
      const path = decodeURIComponent(config.url);
      const response = data => ({ data:structuredClone(data),status:200,headers:{},config });
      if (config.method !== "get" && path !== "/lingxing/read/sellers") window.writes.push(path);
      if (path === "/automation/overview") {
        const r = await orig(config);
        return response({...r.data,steps:r.data.steps.map(enrich),header:{...r.data.header,pending_by:{tickets:1}}});
      }
      if (path === "/automation/steps/lx_advisory/enable") {
        const enabled = JSON.parse(config.data).enabled;
        Object.assign(tasks.lx_advisory, {state:enabled ? "normal" : "stopped",state_word:enabled ? "在岗" : "已暂停"});
        return response({...tasks.lx_advisory,id:"lx_advisory"});
      }
      if (path.startsWith("/automation/steps/")) return response(enrich((await orig(config)).data));
      if (path === "/automation/runs/lx:a1") return response({...tasks.lx_advisory.last,
        id:window.responseId || "lx:a1",report:window.result,text:"广告分析汇报"});
      if (path === "/automation/runs/lx:a1/profit-review") return response({
        start:"2026-11-01",end:"2026-11-30",day:"2026-11-30",correct:1,wrong:0,pending:0,net_minutes:12,minutes_count:1,
        benefits:[{kind:"avoided_loss",currency:"USD",amount:"40.00",sid:"101"}],lessons:[],history_count:0,reviews:[],
        items:[{item_id:"b",title:"Demo-UK 核实可售库存",currency:"GBP",sid:"102",period:"最近 7 天"},
          {item_id:"a",title:first.title,currency:"USD",sid:"101",period:"最近 7 天"}],
      });
      if (path === "/lingxing/operate/tickets") {
        if (window.failTickets === "missing") return response({});
        if (window.failTickets) throw new Error("读取工单失败");
        return response({tickets:[order]});
      }
      if (path === "/lingxing/operate/tickets/t42") return response(order);
      if (path === "/lingxing/status") return response({master_enabled:true,operate_active:false,require_human:true,scope_stores:"101"});
      if (path === "/settings") return response({settings:{lingxing_auto_report_days:14,lingxing_target_acos_override:.24,
        lingxing_opt_exclude_recent_days:7,lingxing_scope_stores:"101",lingxing_fast_lane_enabled:false}});
      return orig(config);
    };
  });
  await link("AI 员工").click();
  const findings = p.locator(".em-finding");
  await findings.first().waitFor();
  await p.evaluate(() => {
    const run = window.tasks.lx_advisory.last;
    window.original = structuredClone({run,result:window.result});
    Object.assign(run,{count:131, new:131, decision_count:1, headline:"有 1 项需要决定"});
    const item = window.result.items[0];
    const entry = {key:"101/a",shop:"Demo-US",sid:101,parent:"B000000008",asin:"B000000006",title:"是否维持当前投放",
      summary:"本期毛利出现变化，需核实折扣。",evidence:["同组广告费 24.80 USD","上期毛利 8.50 USD"],
      next:"先维持投放，核对活动日期。",risk:"停投可能影响变体转化。",review:"复查归因销售",item_ids:["a","b"],repeat:false};
    const tracking = Array.from({length:8},(_,i)=>({...entry,key:"102/"+i,repeat:true,item_ids:["b"],
      title:"货件入仓进度 "+i,shop:"Demo-UK",sid:102,summary:"已发出，等待签收。",next:"跟踪签收。",risk:"",evidence:[]}));
    window.result = {...window.result,headline:run.headline,profit_review:true,stats:[],body:"",tables:[],notes:[],gone:[],
      items:[item,window.result.items[1],...Array.from({length:129},(_,i)=>({...item,id:"i"+i}))],
      brief:{checked:10,total:131,decisions:[entry],tracking,archived:[{...entry,key:"101/c",title:"已核对归属"}],
        gaps:["有一家店铺的父体发生变化","广告花费未分摊"],next_check:"周一 09:00（北京时间）",until:Date.now()/1000+15*86400}};
  });
  await button("刷新团队").click();
  const briefing = p.getByRole("region",{name:"经营简报"});
  await briefing.getByText("本期有 1 件事需要你决定").waitFor();
  assert.equal(await briefing.locator(".pb-lines").count(),0);
  await briefing.getByText(/有一家店铺的父体发生变化/).first().waitFor();
  await p.getByText(/人工核验避免损失 40.00 USD/).waitFor();
  assert.equal(await p.locator(".em-finding:visible").count(),0);
  assert.equal(await p.locator(".pb-case:visible").count(),1);
  assert.equal(await p.locator(".pb-list[open]").count(),0);
  assert.ok((await briefing.innerText()).includes("周一 09:00"));
  await briefing.getByText(/未附大模型研判记录/).waitFor();
  await p.evaluate(() => {
    const b = window.result.brief;
    b.analysis = {status:"complete",model:"demo-reasoner",calls:2,limit:2,reads:1,message:"",at:"2026-11-30T17:20:00Z"};
    b.decisions[0].judgment = {
      finding:"折扣结束后仍亏损，需核查退货。",advice:"核对退款明细。",risk:"归因尚未完整。",review:"下次查看退款批次。",
      sources:["已查退款明细 · 一条记录","经营日报 <b>观察期</b>"],
    };
  });
  await button("刷新团队").click();
  await briefing.getByText("大模型研判完成").click();
  await briefing.getByText(/demo-reasoner · 模型调用 2\/2 次 · 只读查证 1 次.*01:20/).waitFor();
  const modelCard = briefing.locator(".pb-case").first();
  for (const text of ["折扣结束后仍亏损","核对退款明细","归因尚未完整","下次查看退款批次"]) {
    assert.ok((await modelCard.innerText()).includes(text),text);
  }
  assert.ok(!(await modelCard.innerText()).includes("需核实折扣"));
  await modelCard.getByText("查看引用依据与规则判断").click();
  for (const text of ["已查退款明细","经营日报 <b>观察期</b>","需核实折扣","先维持投放","上期毛利"]) {
    assert.ok((await modelCard.innerText()).includes(text),text);
  }
  assert.equal(await modelCard.locator(".pb-basis b").count(),0);
  await preview("G-经营简报");
  for (const width of [1480,900,390]) {
    await p.setViewportSize({width,height:920});
    if (width < 720) await p.locator(".sb.collapsed").waitFor();
    for (const css of [".em-page",".em-desk",".profit-brief",".pb-case",".pb-analysis",".pb-basis",".profit-review"]) await fit(css);
  }
  await preview("H-经营简报窄屏");
  await briefing.getByText("查看关联诊断与只读调查").click();
  assert.equal(await p.locator(".pb-source .em-finding:visible").count(),1);
  assert.ok(!(await briefing.innerText()).includes("Demo-UK"));
  await briefing.getByText(/正在跟进 · 8 项/).click();
  await p.getByLabel("搜索正在跟进").fill("货件入仓进度 7");
  await briefing.getByText("货件入仓进度 7").waitFor();
  await fit(".pb-list");
  await p.getByText(/查看原始诊断与只读调查/).click();
  await p.getByLabel("搜索经营事项").fill("102");
  await p.locator(".em-raw").getByText(/Demo-UK/).waitFor();
  await p.setViewportSize({width:1480,height:920});
  await p.locator(".pb-source").getByRole("button",{name:"只读调查"}).click();
  const followup = await p.locator(".em-chat textarea").first().inputValue();
  assert.ok(followup.includes("已查退款明细") && followup.includes("折扣结束后仍亏损"));
  assert.ok(followup.includes("上期毛利 8.50 USD") && followup.includes("复查归因销售") && !followup.includes("Demo-UK"));
  assert.equal(await p.evaluate(()=>!!window.__lastChatBody),false);
  await p.locator(".em-head a").click();
  // 同一父 ASIN 的跨店事项不能继承模型结论，即使其 ID 出现在摘录中。
  for (const [shop, shared] of [["Demo-UK",false],["Demo-US",true]]) {
    await p.getByText(/查看原始诊断与只读调查/).click();
    await p.getByLabel("搜索经营事项").fill(shop);
    await p.locator(".em-raw").getByRole("button",{name:"只读调查"}).first().click();
    const raw = await p.locator(".em-chat textarea").first().inputValue();
    assert.ok(raw.includes(shop));
    assert.equal(raw.includes("已查退款明细"), shared);
    assert.equal(await p.evaluate(()=>!!window.__lastChatBody),false);
    await p.locator(".em-head a").click();
  }
  await link("报告与试跑").click();
  await p.locator(".rp .profit-brief").getByText("大模型研判完成").waitFor();
  await p.locator(".rp .profit-brief").getByText(/折扣结束后仍亏损/).waitFor();
  assert.equal(await p.locator(".rp-item:visible").count(),0);
  await p.locator(".rp-body summary").filter({hasText:"原始诊断"}).click();
  await p.locator(".rp-item").first().waitFor();
  await p.locator(".em-head a").click();
  await briefing.waitFor();
  await p.evaluate(() => {
    Object.assign(window.tasks.lx_advisory.last,{decision_count:0,verdict:"ok",headline:"仅跟进"});
    const b = window.result.brief;
    Object.assign(b.analysis, {status:"partial",message:"在途明细缺失，按已有证据研判。"});
    b.tracking[7].judgment = {...b.decisions[0].judgment,finding:"仍在运输中，等待签收。",sources:["只读货件记录"]};
    Object.assign(b,{decisions:[],until:Date.now()/1000-3600});
    window.result.verdict="ok";
  });
  await button("刷新团队").click();
  await briefing.getByText("已核实的事项暂时无需你操作").waitFor();
  await briefing.getByText(/试用排程已到期/).waitFor();
  assert.ok(!(await briefing.innerText()).includes("周一 09:00"));
  await briefing.getByText(/大模型研判部分完成.*在途明细缺失/).waitFor();
  const tracked = briefing.getByText(/Demo-UK.*B000000008.*仍在运输中/);
  await tracked.waitFor();
  assert.equal(await briefing.locator(".pb-case:visible").count(),0);
  await p.setViewportSize({width:390,height:920});
  await p.locator(".sb.collapsed").waitFor();
  await fit(".pb-preview");
  await tracked.click();
  await p.getByLabel("搜索正在跟进").fill("只读货件记录");
  await briefing.getByText("货件入仓进度 7").waitFor();
  assert.equal(await briefing.locator(".pb-case:visible").count(),1);
  await p.setViewportSize({width:1480,height:920});
  await p.evaluate(() => {
    const b = window.result.brief;
    delete b.tracking[7].judgment;
    Object.assign(b.analysis, {status:"unavailable",calls:1,reads:0,message:"模型超时"});
    b.gaps=[];
  });
  await button("刷新团队").click();
  await briefing.getByText(/大模型研判不可用.*模型超时/).waitFor();
  await briefing.getByText("本期无需你操作").waitFor();
  await briefing.getByText(/正在跟进 · 8 项/).click();
  await briefing.getByText(/规则判断 · 持续跟进/).first().waitFor();
  assert.ok(!(await briefing.innerText()).includes("大模型判断"));
  await p.evaluate(() => Object.assign(window.result.brief.analysis,{status:"skipped",calls:0,message:"试用已到期"}));
  await button("刷新团队").click();
  await briefing.getByText(/本期未调用大模型.*试用已到期/).waitFor();
  // 跟进中的补货结论独立展示，不升级为待办。规则结果与模型结论、模拟和原始证据分开展示。
  await p.evaluate(() => {
    const b = window.result.brief;
    const focus = b.tracking[7];
    Object.assign(b.analysis,{status:"complete",calls:2,reads:3,message:"已核查重点商品"});
    b.until=Date.now()/1000+3600;
    const line = {sid:102,shop:"Demo-UK",category:"户外用品\\折叠椅",category_id:"17",strategy:"稳定盈利",
      end:"2026-10-30",currency:"USD",source:"rules",rationale:"连续三段均有毛利。",counterpoint:"最近一个月需求略有回落。",
      next:"维持当前投入。",review:"后续核查利润变化。",previous:"上次为观察验证。",members:8,parents:2,
      evidence:["只读证据 <b>待复核</b>"],gaps:["下批报价"],units:31,profit:75.8,stock:0};
    b.product_lines=[line,...["逐步退出","盈利修复","战略增长","观察验证","稳定盈利","观察验证"].map((strategy,i)=>({
      ...line, strategy, sid:201+i, shop:"Demo-"+i, category:"户外用品\\户外商品 "+i, source:"model",
      units:i,profit:i===3?null:-1.3,stock:null,previous:undefined,gaps:[],
    }))];
    b.line_gaps=["另有一件商品未匹配领星分类"];
    focus.line_context="折叠椅产品线建议维持投入。";
    focus.judgment = {finding:"投放下降后仍有需求。",advice:"保留观察。",risk:"运费可能增加。",
      review:"下周核查采购。",sources:["补货查证清单"]};
    focus.restock = {source:"model",product:"TEST-UK-White",verdict:"建议小批量补货",rationale:"长期仍有需求，近期利润较薄。",
      next:"先核对合并发运的增量成本。",review:"报价齐备后再评估。",gaps:["运费报价","采购单价"],
      simulation:["合并发运测算 <strong>未下单</strong>"],previous:"上期未恢复供应。",evidence:["90 天售出 46 件"]};
    const other = b.tracking[3];
    Object.assign(other,{asin:"B000000007",item_ids:[],restock:{...focus.restock,source:"rules",product:"Other",
      verdict:"证据不足，继续调查",simulation:[],previous:undefined,gaps:["在途批次"]}});
  });
  await button("刷新团队").click();
  const stock = briefing.locator(".pb-restock").first();
  await stock.getByText(/TEST-UK-White.*建议小批量补货/).waitFor();
  await stock.getByText("折叠椅产品线建议维持投入。").waitFor();
  await briefing.getByText("本期无需你操作").waitFor();
  assert.equal(await briefing.locator(".pb-case:visible").count(),1);
  const lines = briefing.getByRole("region",{name:"产品线经营策略"});
  assert.equal(await lines.locator(".pb-line:visible").count(),1);
  const mainLine = lines.locator(":scope > .pb-line");
  for (const label of ["稳定盈利","折叠椅","规则判断","近 90 天销量 31 件","75.80 USD","核查时 FBA 可售 0 件"]) {
    assert.ok((await mainLine.innerText()).includes(label),label);
  }
  await mainLine.locator("summary").click();
  for (const label of ["2026-10-30","上次为观察验证","需求略有回落","下批报价","利润变化","<b>待复核</b>"]) {
    assert.ok((await mainLine.innerText()).includes(label),label);
  }
  assert.equal(await mainLine.locator("li b").count(),0);
  await lines.getByText(/产品线数据缺口/).click();
  await lines.getByText(/未匹配领星分类/).waitFor();
  await lines.getByText(/其他产品线 · 6 条/).click();
  await lines.getByRole("button",{name:"再看 1 条"}).click();
  assert.equal(await lines.locator(".pb-line:visible").count(),7);
  const filter = lines.getByLabel("搜索其他产品线");
  await filter.fill("不在报告中的分类");
  await lines.getByText("没有匹配的产品线").waitFor();
  await filter.fill("逐步退出");
  const matched = lines.locator(".pb-list .pb-line");
  assert.equal(await matched.count(),1);
  assert.ok((await matched.innerText()).includes("大模型研判") && (await matched.innerText()).includes("-1.30 USD"));
  await filter.fill("demo-3");
  await matched.getByText("预估毛利 待核").waitFor();
  await matched.getByText("核查时 FBA 可售 待核").waitFor();
  for (const text of ["大模型研判 · 补货跟进","长期仍有需求","合并发运的增量成本","报价齐备","采购单价","上期未恢复供应"]) {
    assert.ok((await stock.innerText()).includes(text),text);
  }
  assert.ok(!(await stock.innerText()).includes("货件入仓进度"));
  await stock.getByText("查看补货模拟（未执行）").click();
  await stock.getByText("合并发运测算 <strong>未下单</strong>").waitFor();
  assert.equal(await stock.locator(".pb-simulation strong").count(),0);
  await stock.getByText("查看引用依据与规则判断").click();
  for (const text of ["90 天售出 46 件","投放下降后仍有需求","补货查证清单","等待签收"]) {
    assert.ok((await stock.innerText()).includes(text),text);
  }
  for (const width of [1480,390]) {
    await p.setViewportSize({width,height:920});
    if (width < 720) await p.locator(".sb.collapsed").waitFor();
    for (const css of [".em-desk",".profit-brief",".pb-restock",".pb-simulation"]) await fit(css);
    for (const css of [".pb-lines",".pb-line > summary",".pb-line .pb-basis",".pb-lines input",".pb-lines .pb-list .pb-line"]) await fit(css);
  }
  await briefing.getByText(/其他跟进 · 7 项/).click();
  await p.getByLabel("搜索其他跟进").fill("在途批次");
  const fallback = briefing.locator(".pb-list .pb-restock");
  await fallback.getByText(/Other.*证据不足/).waitFor();
  await fallback.getByText(/规则判断 · 持续跟进/).waitFor();
  assert.equal(await fallback.locator(".pb-simulation").count(),0);
  await p.setViewportSize({width:1480,height:920});
  await stock.getByText("查看关联诊断与只读调查").click();
  await stock.getByRole("button",{name:"只读调查"}).click();
  const draftStock = await p.locator(".em-chat textarea").first().inputValue();
  assert.ok(draftStock.includes("折叠椅产品线建议维持投入"));
  assert.ok(draftStock.includes("TEST-UK-White") && draftStock.includes("合并发运测算") && !draftStock.includes("Other"));
  assert.equal(await p.evaluate(()=>!!window.__lastChatBody),false);
  await p.locator(".em-head a").click();
  await link("报告与试跑").click();
  await p.locator(".rp .pb-restock").getByText(/TEST-UK-White.*建议小批量补货/).waitFor();
  await p.locator(".rp .pb-lines").getByText(/折叠椅/).first().waitFor();
  await p.locator(".em-head a").click();
  await briefing.waitFor();
  await p.evaluate(() => {
    const b=window.result.brief;
    b.decisions=b.tracking.splice(0,3);
    b.product_lines=[];
    window.tasks.lx_advisory.last.decision_count=3;
  });
  await button("刷新团队").click();
  await briefing.getByText("本期有 3 件事需要你决定").waitFor();
  await briefing.getByText("分类依据不足，暂不判断").waitFor();
  assert.equal(await briefing.locator(".pb-case:visible").count(),3);
  assert.equal(await briefing.locator(".pb-restock:visible").count(),0);
  // 新版按冻结的经营优先级显示，重点跟进和需人工决定的事项分开。
  await p.evaluate(() => {
    const b = window.result.brief;
    const loss = {...b.decisions[0], key:"101/a", shop:"Demo-US", sid:101, title:"核查退款与成本", item_ids:["a","b"],
      impact:"父体预估毛利 -24.30 USD，加回广告费后仍亏损 9.60 USD", change:"本期由盈转亏", next:"逐笔核对退款原因。",
      summary:"退款增多，需核对实际退回情况。", evidence:["同组广告费 14.70 USD"]};
    const second = {...b.decisions[1], key:"102/second", parent:"B000000012", title:"核查退货原因", item_ids:[],
      impact:"父体预估毛利 -8.80 GBP"};
    const restock = b.tracking.find(x => x.restock?.source === "model");
    Object.assign(b, {cadence:"daily",monitor:"新增两项亏损，继续核对。",next_daily:"明天 09:00",next_check:"周一 09:00",
      decisions:[],highlights:[loss,second],tracking:[loss,second,b.decisions[2],restock],archived:[],gaps:["有换父商品待核实"],
      coverage:["Demo-US 唯一归属 12 个活动，另有 1 个跨父体活动。"],
      outcomes:[{shop:loss.shop,parent:loss.parent,asin:loss.asin,advice:"核对折扣叠加",review:"复查经营费用",
        before:"上期毛利 12.00 USD",after:"本期毛利 -24.30 USD",status:"继续观察",feedback:"待核实",run_id:"lx:past"},
        {shop:second.shop,parent:second.parent,asin:second.asin,advice:"核对库存",review:"检查可售量",
          before:"",after:"",status:"无可比期间",feedback:"",run_id:"lx:past"}]});
    window.tasks.lx_advisory.when="每周一 09:00 深度复盘 · 每日 09:00 巡检（周检日合并） · 只读至 2027-01-31 23:22";
    Object.assign(window.tasks.lx_advisory.last,{decision_count:0,verdict:"ok"});
  });
  await button("刷新团队").click();
  await briefing.getByText("本期暂无待决策事项").waitFor();
  for (const label of ["每日巡检","下次巡检 · 明天 09:00","下次周复盘 · 周一 09:00","新增两项亏损"]) {
    assert.ok((await briefing.innerText()).includes(label),label);
  }
  const highlights = briefing.getByRole("region",{name:"AI 优先跟进"});
  assert.deepEqual(await highlights.locator("summary .pb-line-title b").allInnerTexts(),["核查退款与成本","核查退货原因"]);
  assert.ok((await highlights.innerText()).includes("加回广告费后仍亏损 9.60 USD"));
  assert.ok((await highlights.innerText()).includes("本期由盈转亏"));
  assert.equal(await briefing.locator(".pb-restock:visible").count(),0);
  await briefing.getByText("数据归属与覆盖范围").click();
  await briefing.getByText(/另有 1 个跨父体活动/).waitFor();
  await highlights.getByText("核查退款与成本",{exact:true}).click();
  await highlights.getByText("同组广告费 14.70 USD").waitFor();
  await highlights.getByText("查看关联诊断与只读调查").click();
  assert.equal(await highlights.locator(".em-finding:visible").count(),1);
  await briefing.getByText(/以往建议复查 · 2 项/).click();
  for (const text of ["原报告 lx:past","无可比期间","核对折扣叠加","上期毛利 12.00 USD","本期毛利 -24.30 USD","待核实"]) {
    assert.ok((await briefing.locator(".pb-outcomes").innerText()).includes(text),text);
  }
  await briefing.getByText(/其他跟进 · 2 项/).click();
  await briefing.locator(".pb-list .pb-case").first().waitFor();
  assert.deepEqual(await briefing.locator(".pb-list .pb-case > header strong").allInnerTexts(),
    ["货件入仓进度 2","TEST-UK-White · 建议小批量补货"]);
  await button("登记反馈").click();
  const choices = p.locator(".profit-review > label select");
  assert.equal(await choices.inputValue(),"a");
  assert.ok((await choices.locator("option[value=a]").textContent()).includes("重点 · "));
  assert.ok(!(await choices.locator("option[value=b]").textContent()).includes("重点 · "));
  for (const width of [1480,390]) {
    await p.setViewportSize({width,height:920});
    if (width < 720) await p.locator(".sb.collapsed").waitFor();
    for (const css of [".profit-brief",".pb-highlights",".pb-impact",".pb-coverage",".pb-outcomes",".profit-review"]) await fit(css);
  }
  await p.setViewportSize({width:1480,height:920});
  await link("报告与试跑").click();
  await p.locator(".rp .pb-highlights").waitFor();
  await button("时间和参数").click();
  await p.getByText(/周复盘当天合并为一次深度分析/).waitFor();
  assert.equal(await p.locator(".auto-set input[type=time]").inputValue(),"09:00");
  await p.setViewportSize({width:390,height:920});
  await p.locator(".sb.collapsed").waitFor();
  for (const css of [".auto-pane",".auto-toggle",".rp .pb-highlights",".rp .profit-brief"]) await fit(css);
  await p.setViewportSize({width:1480,height:920});
  await p.locator(".em-head a").click();
  await briefing.waitFor();
  await p.evaluate(() => {
    const b=window.result.brief;
    b.cadence="weekly";
    b.decisions=[b.highlights[0]];
    b.until=Date.now()/1000-60;
    window.tasks.lx_advisory.last.decision_count=1;
  });
  await button("刷新团队").click();
  await briefing.getByText(/每周复盘 · 只读试用/).waitFor();
  await briefing.getByText("本期有 1 件事需要你决定").waitFor();
  assert.equal(await highlights.locator(".pb-highlight").count(),1);
  assert.ok(!(await briefing.innerText()).includes("下次巡检"));
  assert.ok(!(await briefing.innerText()).includes("下次周复盘"));
  await p.evaluate(() => {
    delete window.tasks.lx_advisory.when;
    window.tasks.lx_advisory.last=window.original.run;
    window.result=window.original.result;
  });
  await button("刷新团队").click();
  await findings.nth(4).waitFor();
  assert.equal(await findings.count(),5);
  assert.equal(await p.locator(".em-desk .em-summary").count(),1);
  assert.ok(await p.locator(".em-desk").getByText("$1.70").count());
  assert.ok((await link("报告与试跑").getAttribute("href")).includes("member=lx_advisory&panel=runs"));
  await preview("E-经营助理");
  for (const width of [980,480,390]) {
    await p.setViewportSize({width,height:920});
    await fit(".em-desk"); await fit(".em-finding"); await fit(".em-page");
  }
  await preview("F-经营助理窄屏");
  await p.setViewportSize({width:1480,height:920});
  await button("库存与资金 1").click();
  assert.equal(await findings.count(),1);
  await p.getByLabel("搜索经营事项").fill("101");
  await p.getByText("没有匹配的经营事项").waitFor();
  await p.getByLabel("搜索经营事项").fill("B000000008");
  await button("只读调查").click();
  const draft = await p.locator(".em-chat textarea").first().inputValue();
  for (const term of ["店铺 SID", "102", "B000000008", "B000000006", "2026-11-30", "在途", "GBP", "lx:a1"]) assert.ok(draft.includes(term),term);
  assert.ok(!draft.includes("Demo-US") && !p.url().includes("B000000008"));
  assert.equal(await p.evaluate(()=>!!window.__lastChatBody),false);
  await p.locator(".em-head a").click();
  await findings.first().waitFor();
  await p.evaluate(() => {
    window.result.at -= 10*86400;
    window.result.items[0].facts[0].value = "";
    window.result.items[1].facts[3].value = "2026-11-04 至 2026-11-31";
    window.result.items[2].facts[2].value = "父体汇总";
  });
  await button("刷新团队").click();
  await p.getByText(/往期报告/).waitFor();
  assert.equal(await findings.getByText(/商品标识、时间或依据不完整/).count(),2);
  assert.equal(await button("只读调查").count(),3);
  await p.evaluate(() => { window.responseId = "lx:wrong"; });
  await button("刷新团队").click();
  await p.getByText(/报告与最近运行记录不一致/).waitFor();
  assert.equal(await findings.count(),0);
  await p.evaluate(() => { window.responseId = ""; window.result.verdict = "nodata"; window.result.headline = "缺少经营日数据"; });
  await button("刷新团队").click();
  await p.getByText(/经营数据不足/).waitFor();
  assert.equal(await findings.count(),0);
  await p.evaluate(() => { window.tasks.lx_advisory.running = true; });
  await button("刷新团队").click();
  await p.getByText(/正在分析商品经营情况/).waitFor();
  await p.evaluate(() => { window.tasks.lx_advisory.running = false; window.result = null; });
  await button("刷新团队").click();
  await p.getByText(/没有可读取的经营明细/).waitFor();
  assert.deepEqual(await p.evaluate(()=> window.writes.filter(v=>/^\/(automation|lingxing|settings)/.test(v))),[]);
  await tab("我的团队");
  const cards = p.locator(".em-member");
  await cards.first().waitFor();
  assert.equal(await cards.count(),4);
  const faces = await cards.locator(".em-face").evaluateAll(nodes => nodes.map(el => getComputedStyle(el).backgroundPosition));
  assert.equal(new Set(faces).size,4);
  assert.ok(await p.locator(".em-rail").getByText("$1.70").count());
  await preview("A-我的团队");
  await p.locator(".em-rail").getByText("查看依据").click();
  await p.locator(".em-choice").waitFor();
  assert.match(await p.locator(".em-choice").innerText(), /−\$31.72/);
  await preview("B-待我决策");
  const requests = p.locator(".em-requests a");
  assert.equal(await requests.count(),1);
  await p.evaluate(() => { window.order.source = "run:older"; });
  await button("刷新团队").click();
  await requests.nth(1).waitFor();
  assert.equal(await requests.count(),2);
  await p.evaluate(() => { window.order.source = "run:a1"; });
  await button("刷新团队").click();
  await requests.nth(1).waitFor({state:"detached"});
  await p.getByLabel("搜索工作事项").fill("无匹配");
  await p.getByText("未找到相关事项").waitFor();
  await p.getByLabel("搜索工作事项").fill("");
  await p.evaluate(() => { window.order.intent.specialist.family.currency = "CNY"; });
  await button("刷新团队").click();
  await p.getByText("-31.72 CNY").waitFor();
  await p.getByText("$67.20").waitFor();
  await link("进入审批").click();
  await p.locator(".lxt-detail").getByText("待确认").first().waitFor();
  assert.ok(p.url().includes("step=ad_tickets&focus=t42"));
  assert.ok(await button("确认执行").isDisabled());
  await link("AI 员工").click();
  await tab("虚拟办公室");
  const seats = p.locator(".em-seat");
  await seats.first().waitFor();
  for (const i of [1,2,3,0]) {
    await seats.nth(i).click();
    assert.equal(await seats.nth(i).getAttribute("aria-pressed"),"true");
    assert.equal(await p.locator(".em-office .em-person h3").innerText(),["商品盈利管理专员","库存专员","Listing 专员","竞品分析专员"][i]);
  }
  const floor = await p.locator(".em-floor").boundingBox();
  await p.mouse.click(floor.x + floor.width * .41, floor.y + floor.width * .29);
  assert.equal(await seats.nth(1).getAttribute("aria-pressed"),"true");
  await seats.first().click();
  await preview("C-虚拟办公室");
  await link("查看工作").click();
  await p.locator(".em-brief").waitFor();
  await preview("D-员工详情");
  await tab("工作计划");
  await p.locator(".em-page .auto-set").waitFor();
  await tab("权限范围");
  await p.getByText("以下是主机广告共享设置", {exact:false}).waitFor();
  await tab("执行记录");
  await p.locator(".ad-advisor").waitFor();
  await tab("工作汇报");
  await p.getByLabel("给专员交代任务").fill("请复盘上周竞价，请勿调价");
  await button("打开会话").click();
  const chat = p.locator(".em-chat textarea").first();
  await chat.waitFor();
  assert.match(await chat.inputValue(),/请复盘/);
  assert.equal(await p.evaluate(() => !!window.__lastChatBody),false);
  await p.locator(".em-chat .cc-send").click();
  await p.waitForFunction(()=>!!window.__lastChatBody);
  const body=await p.evaluate(()=>window.__lastChatBody);
  assert.equal(body.approval,"none"); assert.equal(body.plan_mode,true);
  assert.ok(JSON.stringify(body).includes("商品盈利管理专员"));
  await p.waitForFunction(()=>Object.keys(localStorage).some(k=>k.endsWith("employees.session.lx_advisory")));
  await p.locator(".em-head a").click();
  await cards.nth(1).getByText("交代任务").click();
  await chat.waitFor();
  assert.ok(!/商品盈利|请复盘/.test(await chat.inputValue()));
  await p.locator(".em-head a").click();
  await button("添加员工").click();
  await p.locator(".em-dialog input").first().check();
  await button("保存团队").click();
  assert.equal(await cards.count(),5);
  assert.deepEqual(await p.evaluate(()=> window.writes.filter(v=>/^\/(automation|lingxing|settings)/.test(v))),[]);
  await cards.first().getByText("查看工作").click();
  await button("暂停计划").click();
  await p.locator("dialog[open]").getByText("暂停计划",{exact:true}).last().click();
  await button("启用计划").waitFor();
  await p.locator(".em-head a").click();
  await p.evaluate(() => { window.order.status="pending_verification"; });
  await button("刷新团队").click();
  await p.getByText("查看待核验工单").click();
  await link("核对回执").waitFor();
  await p.evaluate(()=>{window.order.status="executed";});
  await button("刷新团队").click();
  await p.getByText("该事项已不在待办中").waitFor();
  await p.evaluate(()=>{window.failTickets=true;});
  await button("刷新团队").click();
  await p.getByText(/广告工单暂不可用/).waitFor();
  await p.getByText("待办列表不完整，请刷新后核对").waitFor();
  assert.equal(await p.getByText("该事项已不在待办中").count(),0);
  await p.evaluate(()=>{window.failTickets="missing";});
  await button("刷新团队").click();
  await p.getByText(/工单列表不完整/).waitFor();
  await p.evaluate(()=>{window.failTickets=false;window.order.status="awaiting_human";});
  await button("刷新团队").click();
  await link("进入审批").waitFor();
  for (const width of [1180,980,720,480,390]) {
    await p.setViewportSize({width,height:930});
    for (const [name, sel] of [["我的团队",".em-member"],["虚拟办公室",".em-floor"],["待我决策",".em-choice"]]) {
      await tab(name); await fit(sel); await fit(".em-page");
    }
  }
  for (const role of ["workspace","user"]) {
    await p.goto(ORIGIN + "/?r=/employees&member=lx_advisory&as=" + role);
    await p.waitForFunction(()=>location.pathname!=="/employees" && location.pathname!=="/");
    assert.equal(await p.locator(".em-page").count(),0);
    assert.equal(await p.locator('a[href="/employees"]').count(),0);
    assert.deepEqual(await p.evaluate(()=>window.calls.filter(x=>/^\/(automation|lingxing)(\/|$)/.test(x))),[]);
  }
  assert.deepEqual(errors,[]);
  console.log("Employee center checks passed");
} catch (e) {
  if (p) console.log(await p.evaluate(()=> [location.href,document.body.innerText.slice(-630)]));
  throw e;
} finally {
  await browser?.close();service.kill();
}
