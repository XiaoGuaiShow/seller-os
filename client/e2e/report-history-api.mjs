// 从 client 运行 node e2e/report-history-api.mjs。只使用内存中的旧数据和接口回执。
import assert from "node:assert/strict";
import { build } from "esbuild";

const { outputFiles } = await build({
  entryPoints: ["src/api/reportHistory.ts"], bundle: true, write: false, format: "esm",
});
const { reportHistory, importMarketHistory } =
  await import("data:text/javascript;base64," + Buffer.from(outputFiles[0].contents).toString("base64"));

const key = "ops-market-history";
const record = { id: "old/1", query: "台灯", mode: "keyword", marketplace: "US", ts: 123, report: "原文" };
const originalFetch = globalThis.fetch;
const originalStorage = Object.getOwnPropertyDescriptor(globalThis, "localStorage");
const store = new Map();
Object.defineProperty(globalThis, "localStorage", { configurable: true, value: {
  getItem: (k) => store.get(k) ?? null,
  setItem: (k, v) => store.set(k, v),
  removeItem: (k) => store.delete(k),
} });

try {
  for (const kind of ["market", "playbook"]) {
    const api = reportHistory(kind);
    const entry = kind === "market" ? record : { ...record, price: "19.00", cost: "3.50" };
    const path = "/api/" + kind + "/history";
    const calls = [];
    globalThis.fetch = async (url, init) => {
      assert.equal(init.credentials, "include");
      calls.push([url, init.method || "GET"]);
      if (init.method === "POST") {
        assert.deepEqual(JSON.parse(init.body), entry);
        return Response.json({ id: entry.id });
      }
      return Response.json(init.method === "DELETE" ? { ok: true } : [entry]);
    };
    assert.deepEqual(await api.list(), [entry]);
    await api.save(entry);
    await api.remove(entry.id);
    await api.remove(null);
    await assert.rejects(api.remove(), /缺少报告编号/);
    assert.deepEqual(calls, [[path, "GET"], [path, "POST"], [path + "/old%2F1", "DELETE"], [path, "DELETE"]]);

    for (const fail of [
      () => new Response("拒绝", { status: 403 }),
      () => new Response("网关故障", { status: 503 }),
      () => { throw new TypeError("断网"); },
      () => new Response("<html>登录</html>"),
      () => Response.json({ id: "other", ok: false }),
    ]) {
      globalThis.fetch = fail;
      await assert.rejects(api.list());
      await assert.rejects(api.save(entry));
      await assert.rejects(api.remove(entry.id));
      await assert.rejects(api.remove(null));
    }
  }

  const local = [{ ...record, elapsedS: 1.5 }, { ...record, id: "pending" }, { ...record, id: "known" }];
  store.set(key, JSON.stringify(local));
  const rows = [local[2]];
  const posts = [];
  globalThis.fetch = async (url, init) => {
    assert.equal(url, "/api/market/history");
    if (init.method !== "POST") return Response.json(rows);
    const body = JSON.parse(init.body);
    posts.push(body);
    if (body.id === "pending" && posts.length === 2) return new Response("", { status: 503 });
    rows.push(body);
    if (body.id === record.id) throw new TypeError("服务端已写入，回执中断");
    return Response.json({ id: body.id });
  };
  const partial = await importMarketHistory([...rows]);
  assert.equal(partial.pending, true);
  assert.deepEqual(JSON.parse(store.get(key)), [local[1]]);
  assert.equal(posts[0].elapsed_s, 1.5);
  assert.equal(posts[0].data_source, "sorftime");
  assert.equal((await importMarketHistory(partial.entries)).pending, false);
  assert.equal(store.has(key), false);
  assert.deepEqual(posts.map((e) => e.id), [record.id, "pending", "pending"]);

  const raw = JSON.stringify([record]);
  const full = Array.from({ length: 60 }, (_, i) => ({ ...record, id: "full" + i, ts: 300 - i }));
  store.set(key, raw);
  let requests = 0;
  globalThis.fetch = async (_, init) => {
    requests++;
    return Response.json(init.method === "POST" ? { id: record.id } : full);
  };
  assert.equal((await importMarketHistory(full)).pending, true);
  assert.equal(requests, 0, "比满库最老一条更早的报告仅保留本地副本");
  assert.equal(store.get(key), raw);
  assert.equal((await importMarketHistory([])).pending, true);
  assert.equal(requests, 2, "写入后被淘汰，回读时仍须保留副本");
  assert.equal(store.get(key), raw);
  globalThis.fetch = async (_, init) => init.method === "POST"
    ? Response.json({ id: record.id }) : new Response("", { status: 503 });
  await assert.rejects(importMarketHistory([]));
  assert.equal(store.get(key), raw);
  globalThis.fetch = async (_, init) => {
    store.set(key, JSON.stringify(local));
    return Response.json(init.method === "POST" ? { id: record.id } : [record]);
  };
  await importMarketHistory([]);
  assert.deepEqual(JSON.parse(store.get(key)), local);
  console.log("两类历史接口、异常回执、旧记录部分导入、满库淘汰和并发修改检查通过");
} finally {
  globalThis.fetch = originalFetch;
  if (originalStorage) Object.defineProperty(globalThis, "localStorage", originalStorage);
  else delete globalThis.localStorage;
}
