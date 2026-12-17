// 在 client 下运行 node e2e/inventory-rows.mjs。仅用虚构库存校验主行匹配，不连接业务接口。
import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import ts from "typescript";

const source = await readFile(new URL("../src/pages/workbench/home/inventoryRows.ts", import.meta.url), "utf8");
const { outputText } = ts.transpileModule(source, {
  compilerOptions: { target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.ESNext },
});
const { inventoryRows } = await import("data:text/javascript;base64," + Buffer.from(outputText).toString("base64"));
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
