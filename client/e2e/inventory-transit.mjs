// 在 client 下运行 node e2e/inventory-transit.mjs，不访问外部接口。
import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import ts from "typescript";

const source = await readFile(new URL("../src/pages/workbench/home/inventoryTransit.ts", import.meta.url), "utf8");
const { outputText } = ts.transpileModule(source, {
  compilerOptions: { target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.ESNext },
});
const { transitChecks, stageLabel, sameAvailable, remaining } = await import("data:text/javascript;base64," + Buffer.from(outputText).toString("base64"));
const item = { sid: 1, msku: "LAMP", asin: "AA", fnsku: "FN", sku: "SKU" };
const us = { ...item, store: "US", fulfillable: 0, inbound: 20 };
const ca = { ...us, sid: 2, store: "CA" };
const awd = { ...item, wid: 3, product: 4, name: "US-AWD", inbound: 20, to_fba: 20 };
const leg = { ...item, shipment: "FBA1", status: "IN_TRANSIT", sent: 30, received: 10, from_awd: true };
const transfer = { ...awd, order: "OWS1", shipment: "STAR1", status: "CLOSED", sent: 40, received: 20 };
const supply = { scope: "x", sources: { awd: {stale:false}, restock: {stale:false} } };
function audit({ships=[leg], stores=[us], orders=[transfer], warehouse=[awd], scope="x", stale=false,
  statusStale=false, report, store="", incomplete=false}={}) {
  const batch = { scope, sources: {shipments:{ rows:ships, stale },
    transfers:{rows:orders,stale,status_stale:statusStale}} };
  return transitChecks([{id:"g",fba:stores,awd:warehouse,report}],store,supply,batch,incomplete).get("g");
}
const flags = result => result.issues.map(x=>x.kind);
const initial = audit();
assert.deepEqual(flags(initial), ["closed"]);
assert.deepEqual(initial.evidence.map(e=>e.supported), [20,0]);
assert.match(initial.issues[0].detail, /STAR1.*20 件/);
for (const token of ["ows1","star1","fba1"]) assert.ok(initial.search.includes(token));
assert.equal(remaining({...leg,received:null}),null);
assert.equal(remaining({...leg,received:32}),0);
assert.equal(stageLabel("UNRECOGNIZED"),"状态待核");
for (const status of ["IN_TRANSIT","CHECKED_IN","RECEIVING","SHIPPED","DELIVERED"]) {
  assert.equal(audit({orders:[{...transfer,status}]}).evidence[1].supported,20);
}
const created = audit({orders:[{...transfer,status:"CREATED"}]});
assert.deepEqual(flags(created), ["dispatch"]);
assert.equal(created.evidence[1].supported,0);
const packed = audit({orders:[transfer, {...transfer, order:"OWS2", shipment:"STAR2", received:40}],
  ships:[leg, {...leg, shipment:"FBA2", received:30}]});
assert.doesNotMatch(packed.search,/ows2|star2|fba2/);
const alike = (peer={}) => sameAvailable({ fba:[{...us,fulfillable:5}, {...ca,fulfillable:5,...peer}] }, f=>f.sid===1);
assert.ok(alike());
for (const peer of [{sku:"other"},{sid:1},{fnsku:""},{fulfillable:4}]) assert.equal(alike(peer),false);
assert.equal(sameAvailable({fba:[us, ca]},()=>true),false);
const mixed = audit({ships:[leg,{...leg,shipment:"old",status:"CLOSED",sent:90}], warehouse:[]});
assert.equal(mixed.evidence[0].supported,20);
assert.deepEqual(flags(mixed),["closed"]);
assert.deepEqual(flags(audit({orders:[{...transfer,received:40}],warehouse:[{...awd,inbound:0}]})),[]);
for (const x of [{scope:"other"},{stale:true}]) {
  assert.deepEqual(flags(audit(x)),[]);
  assert.ok(audit(x).evidence.every(e=>e.supported===null));
}
assert.equal(audit({statusStale:true}).evidence[1].supported,null);
assert.equal(audit({orders:[{...transfer,status:""}]}).evidence[1].supported,null);
assert.equal(audit({incomplete:true}).evidence[0].supported,null);
for (const field of ["sid","msku","asin","fnsku","sku"]) {
  const mismatch = audit({ships:[{...leg,[field]:"wrong"}]});
  assert.equal(mismatch.evidence[0].supported,null);
  assert.ok(flags(mismatch).includes("transfer"));
}
for (const field of ["product","wid","sid","sku","fnsku"]) {
  assert.equal(audit({orders:[{...transfer,[field]:"wrong"}]}).evidence[1].supported,null);
}
const cross = {stores:[us,ca],store:"2",report:{available:1,inbound:20,sync:"time"}};
assert.deepEqual(flags(audit(cross)),["shared","summary"]);
assert.equal(audit(cross).evidence[0].supported,null);
assert.equal(audit(cross).search,"");
assert.deepEqual(flags(audit({...cross,ships:[leg,{...leg,sid:2,shipment:"CA1"}]})),["summary"]);
assert.deepEqual(flags(audit({stores:[us,{...ca,fnsku:"FN2"}],store:"2"})),["mismatch"]);
assert.ok(flags(audit({ships:[{...leg,from_awd:null}]})).includes("transfer"));
assert.ok(flags(audit({ships:[{...leg,from_awd:false}]})).includes("transfer"));
assert.deepEqual(flags(audit({stores:[{...us,inbound:19}],warehouse:[]})),["mismatch"]);
assert.deepEqual(flags(audit({warehouse:[],report:{available:null,inbound:null}})),[]);
console.log("货件状态、未收差额、跨站同量、身份冲突、授权变化与缓存降级通过");
