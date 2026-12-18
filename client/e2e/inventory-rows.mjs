// 在 client 下运行 node e2e/inventory-rows.mjs。仅用虚构库存校验主行匹配，不连接业务接口。
import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import ts from "typescript";

const source = await readFile(new URL("../src/pages/workbench/home/inventoryRows.ts", import.meta.url), "utf8");
const { outputText } = ts.transpileModule(source, {
  compilerOptions: { target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.ESNext },
});
const { inventoryRows, focusRows } = await import("data:text/javascript;base64," + Buffer.from(outputText).toString("base64"));
const listing = { sid: 7, fnsku: "FX", asin: "AS" };
const stock = { ...listing, msku: "MX", sku: "P", fulfillable: 0, inbound: 0, dormant: true, status: "out" };
const product = { sid: 7, sku: "P", fnsku: "FX", product: 9, wid: 1 };
const main = { id: "group1", msku: "MX", scope: "US + CA", listings: [listing, { ...listing, sid: 8 }],
  trusted: true, risk: 0, available: 0, inbound: 0, effective: 0, local: 0, overseas: 0, transit: 0,
  ordered: 0, directions: [{ quantity: 0 }, { quantity: 0 }] };
function batch(report = main, { awd = [], local = [], orders = [], stale = false } = {}) {
  return { warnings: stale ? ["旧缓存"] : [], stores: { 7: "US", 8: "CA" }, sources: {
    restock: { rows: report ? [report] : [], stale }, awd: { rows: awd }, local: { rows: local },
    orders: { rows: orders }, overseas: { rows: [] }, locks: { rows: [] },
  } };
}
const po = { ...product, order: "po1", pending: 60, ordered: 80, received: 20 };
const wh = { ...product, factory: true, kind: 1, available: 10, pending: 60, locked: 2 };
const awd = { ...product, asin: "AS", msku: "MX", available: 120, inbound: 30 };
const shared = { ...main, ordered: 60, directions: [{ quantity: 45 }, { quantity: 90 }] };
const supply = batch(shared, { orders: [po], local: [wh], awd: [awd] });
const both = [stock, { ...stock, sid: 8 }];

const rows = inventoryRows(both, supply);
assert.equal(rows.length, 1);
const [g] = rows;
assert.deepEqual([g.ordered, g.open, g.factoryQty, g.locked, g.awdQty, g.awdInbound, g.buy], [60,60,10,2,120,30,45]);
assert.equal(g.ships[0].quantity, 90);
assert.equal(g.dormant, false);
assert.equal(inventoryRows(both, batch())[0].dormant, true);
assert.equal(inventoryRows([], supply)[0].ordered, 60);
assert.equal(inventoryRows([stock], batch(shared, {stale:true}))[0].buy, undefined);
assert.equal(inventoryRows([stock], batch({...main, local:10}))[0].factoryQty, null);
assert.equal(inventoryRows([stock], batch({...main, overseas:120}))[0].awdQty, null);
assert.equal(inventoryRows([stock], batch({...main, ordered:null}))[0].dormant, false);
assert.equal(inventoryRows([stock], batch(null, {orders:[po]}))[0].open, 60);
const dup = inventoryRows(both, batch(shared, {awd:[awd,{...awd,sid:8}]}))[0];
assert.equal(dup.awdQty, null);
assert.ok(dup.pending);
const wrong = inventoryRows([{...stock,fnsku:"OTHER"}], supply);
assert.equal(wrong.length, 2);
assert.equal(wrong[0].awdQty, null);
assert.ok(wrong.every(r => !r.buy));
assert.equal(inventoryRows([stock], batch(main, {local:[{...wh,sid:0}]})).length, 2);
const mismatch = inventoryRows(both, batch(shared, {local:[wh],orders:[{...po,product:88}]}));
assert.ok(mismatch.every(r => !r.buy));
assert.equal(mismatch.length, 2);
assert.equal(inventoryRows([stock], batch(main, {orders:[{...po,fnsku:""}]})).length, 2);
assert.equal(inventoryRows([stock], batch(main, {local:[wh],orders:[{...po,fnsku:""}]})).length, 1);
const onlyWarehouse = batch(null);
onlyWarehouse.sources.locks.rows = [{...wh, kind:6, factory:false, available:120}];
const [solo] = inventoryRows([], onlyWarehouse);
assert.deepEqual([solo.warehouseAvailable, solo.awdQty, solo.pending, solo.buy], [120, null, true, undefined]);
onlyWarehouse.sources.awd.rows = [awd];
const [matched] = inventoryRows([], onlyWarehouse);
assert.deepEqual([matched.warehouseAvailable, matched.awdQty], [null, 120]);
console.log("库存共享、缺数、跨站冲突、单据与分仓匹配通过");

// 销量、分站库存和在途必须分别核实，不能靠零可售推断缺货。
const single = { ...main, listings: [listing] };
const fba = { ...stock, channel: "FBA", researching: 0 };
const link = { ...listing, msku: "MX", channel: "FBA", available: 0, status: 0, sales30: 5, condition: 11 };
function focus({ report = single, extra, items = [fba], links = [link], sales90 = 7, store = "",
  stale = false, scope = "s", incomplete = false, staleHistory = false } = {}) {
  const supply = { ...batch(report, extra), scope: "s" };
  const demand = { scope, sources: {
    listings: { rows: links, stale },
    history: { rows: links.map(x => ({ ...x, sales90 })), stale: staleHistory },
  } };
  return focusRows(inventoryRows(items, supply), supply, demand, store, incomplete).find(g => g.msku === "MX" && g.fba.length);
}
assert.equal(focus().focus, "need");
assert.equal(focus({ items: [{ ...fba, transferring: 3 }] }).focus, "need");
assert.equal(focus({ items: [{ ...fba, inbound: 3 }] }).focus, "arriving");
for (const extra of [{ orders: [po] }, { awd: [awd] }, { local: [wh] }]) {
  assert.equal(focus({ extra }).focus, "arriving");
}
const old = { ...link, sales30: 0 };
assert.equal(focus({ links: [old] }).focus, "older");
assert.equal(focus({ links: [old], staleHistory: true }).focus, "verify");
assert.equal(focus({ staleHistory: true }).focus, "need");
assert.equal(focus({ links: [old], sales90: 0 }).focus, "quiet");
assert.equal(focus({ links: [old], sales90: 0, report: null }).dormant, true);
assert.equal(focus({ links: [old], sales90: 0, report: null, extra: { orders: [po] } }).dormant, false);
assert.equal(focus({ items: [{ ...fba, channel: "FBM" }], report: null }), undefined);
for (const fault of [{ scope: "other" }, { incomplete: true }, { stale: true }, { extra: { stale: true } },
  { report: null }, { links: [] }, { links: [{ ...link, sales30: null }] }, { links: [{ ...link, fnsku: "XX" }] },
  { links: [{ ...link, available: 1 }] }, { report: { ...single, ordered: null } }]) {
  assert.equal(focus(fault).focus, "verify");
}

const other = { ...link, sid: 8, sales30: 0 };
const sharedFocus = { items: both, links: [link, other], report: main };
assert.equal(focus(sharedFocus).sales30, 5);
assert.equal(focus({ ...sharedFocus, store: "8" }).focus, "older");
assert.equal(focus({ ...sharedFocus, extra: { awd: [{ ...awd, sid: 8 }] } }).focus, "verify");

function withPeer(overrides = {}, own = link) {
  const peer = { ...link, msku: "NEW", fnsku: "FY", status: 1, available: 6, ...overrides };
  return focus({ links: [own, peer], items: [fba, { ...fba, ...peer, fulfillable: 6 }] });
}
assert.equal(withPeer().focus, "peer");
assert.equal(withPeer().fba[0].fulfillable, 0);
assert.equal(withPeer({ condition: null }).pending, true);
for (const other of [{ condition: 4 }, { condition: null, msku: "amzn.gr.used" },
  { sid: 8 }, { status: 0 }, { channel: "FBM" }, { available: 0 }]) {
  assert.equal(withPeer(other).focus, "need");
}
console.log("缺货分类、同店同款、跨站来货、缺数与授权变化通过");

// 展示与试算只能消费已归组的数据，不改变库存，也不能用组内的其他站点补齐。
const viewSource = await readFile(new URL("../src/pages/workbench/home/inventoryView.ts", import.meta.url), "utf8");
const compiled = ts.transpileModule(viewSource, {
  compilerOptions: { target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.ESNext },
});
const { stationView, planFor, salesGap, sortedRows, trialDays, purchaseSummary, followKey } =
  await import("data:text/javascript;base64," + Buffer.from(compiled.outputText).toString("base64"));
const active = { ...link, status: 1, sales30: 88 };
const moved = focus({ items: [{...fba, transferring: 12}], links: [active],
  report: {...single, sales: 85, effective: 20, directions: [{quantity:165}]} });
const view = stationView(moved, "");
const plan = planFor(moved, view, true, false);
assert.equal(plan.trial, 12);
assert.match(plan.body, /4\.1 天/);
assert.match(plan.tasks[1][1], /165 件/);
assert.equal(trialDays(6, 88), "2.0");
assert.equal(trialDays(0, 88), "0.0");
assert.equal(view.available, 0);
assert.equal(salesGap(moved, ""), 3);
assert.equal(planFor(moved, view, false, false).trial, undefined);
const stopped = focus({items:[{...fba,transferring:12}]});
assert.match(planFor(stopped, stationView(stopped, ""), true, false).title, /停售/);
const mixed = focus({ ...sharedFocus, items: [{...stock,inbound:240}, stock].map((r,i)=>({...r,sid:7+i})),
  links:[active,other], report:{...main,sales:10} });
assert.equal(stationView(mixed, "").inbound, "分站");
assert.equal(stationView(mixed, "7").inbound, 240);
assert.equal(stationView(mixed, "8").inbound, 0);
assert.equal(salesGap(mixed, "7"), null);
const isolated = focus({report:null, extra:{orders:[po]}});
assert.equal(stationView(isolated, "").po, 60);
assert.deepEqual(purchaseSummary([isolated], "po1"), {count:1,total:60});
assert.equal(purchaseSummary([isolated], "po"), undefined);
assert.equal(purchaseSummary([{...isolated, orders:[{...po,pending:null}]}], "po1").total, null);
for (const descending of [true,false]) {
  assert.equal(sortedRows([mixed,moved], "", {column:2,descending})[1], mixed);
}
assert.notEqual(followKey(moved, "other"), followKey(moved, "s"));
assert.notEqual(followKey(moved, "s"), followKey({...moved,msku:"other"}, "s"));
console.log("库存试算、停售提醒、分站排序、单据合计和清单隔离通过");

const short = { ...fba, fulfillable: 7, inbound: 0, reserved: 0, unsellable: 0, dormant: false,
  status: "low", days_of_supply: 53, daily_sales: 1.4, cover_days: 5, restock: 77 };
const sales = { ...link, available: 7, status: 1, sales30: 42 };
const coverage = focus({ items: [short], links: [sales] });
const warning = stationView(coverage, "");
assert.equal(warning.low.cover_days, 5);
assert.match(planFor(coverage, warning, true, false).title, /预计可售 5 天/);
for (const variant of [{ stale: true }, { scope: "switched" }, { incomplete: true },
  { links: [{ ...sales, sales30: 45 }] }, { links: [{ ...sales, fnsku: "different" }] }]) {
  const uncertain = focus({ items: [short], links: [sales], ...variant });
  assert.equal(uncertain.fba[0].restock, null);
  assert.equal(stationView(uncertain, "").low, undefined);
  assert.equal(uncertain.pending, true);
}
const quiet = focus({ report: { ...single, available: 7 }, items: [{ ...short, daily_sales: 0, cover_days: null, restock: null, status: "unknown" }],
  links: [{ ...sales, sales30: 0 }] });
assert.match(planFor(quiet, stationView(quiet, ""), true, false).title, /无销量/);
assert.equal(quiet.pending, false);
console.log("按分站近 30 天销量预警，来源变化、销量不同步与零销量降级通过");
