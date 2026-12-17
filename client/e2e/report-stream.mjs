// 从 client 运行 node e2e/report-stream.mjs。两种报告的请求、分块解码和 HTML 导出。
import assert from "node:assert/strict";
import { createServer } from "vite";

const vite = await createServer({
  configFile: false,
  optimizeDeps: { noDiscovery: true },
  server: { middlewareMode: true, hmr: false, watch: null },
});
const originalFetch = globalThis.fetch;
try {
  const { streamReport } = await vite.ssrLoadModule("/src/api/reportStream.ts");
  const { marketReportHtml, markdownToHtmlPage } = await vite.ssrLoadModule("/src/lib/reportFormat.tsx");
  const params = { mode: "keyword", query: "灯", marketplace: "US", data_source: "sellersprite", cross_sources: [] };
  const events = [
    { type: "progress", step: "采集", done: 1, total: 2 },
    { type: "token", provider: "AI", text: "灯🏮" },
    { type: "done", provider: "AI", elapsed_s: 2 },
  ];
  const frames = events.map((e) => "data: " + JSON.stringify(e) + "\n\n").join(":hb\n\ndata: {bad\n\n");
  const bytes = new TextEncoder().encode(frames);
  for (const [kind, endpoint, body] of [
    ["market", "/api/market/research", params],
    ["playbook", "/api/playbook/generate", { ...params, price: "19.00", cost: "5" }],
  ]) {
    const ctrl = new AbortController();
    globalThis.fetch = async (url, init) => {
      assert.equal(url, endpoint);
      assert.equal(init.method, "POST");
      assert.equal(init.credentials, "include");
      assert.equal(init.signal, ctrl.signal);
      assert.deepEqual(JSON.parse(init.body), body);
      return new Response(new ReadableStream({ start(c) {
        // 逐字节切开中文、表情和事件分隔符。
        for (const byte of bytes) c.enqueue(Uint8Array.of(byte));
        c.close();
      } }));
    };
    const received = [];
    await streamReport(kind, body, (event) => received.push(event), ctrl.signal);
    assert.deepEqual(received, events);
  }
  globalThis.fetch = async () => new Response("服务繁忙", { status: 503 });
  await assert.rejects(streamReport("market", params, () => {}), /HTTP 503: 服务繁忙/);

  const md = "## 市场份额\n|品牌|占比|\n|---|---|\n|甲|45%|\n|乙|55%|\n\n[详情](https://example.org)";
  const market = marketReportHtml(md, "灯 <A>", "US", "", null, "卖家精灵");
  const playbook = markdownToHtmlPage(md, { title: "打法", meta: ["卖家精灵"] });
  for (const html of [market, playbook]) assert.match(html, /type:'doughnut'/);
  assert.match(market, /<title>市场调研：灯 &lt;A&gt; \(US\)<\/title>/);
  assert.match(market, /📅.*卖家精灵/s);
  assert.ok(market.includes("[详情](https://example.org)"));
  assert.match(playbook, /卖家精灵.*📅.*<a href="https:\/\/example.org"/s);
  assert.doesNotMatch(markdownToHtmlPage("纯文本", { title: "打法" }), /chart\.js|<canvas/);
  console.log("两类报告请求、流式解码和 HTML 导出通过");
} finally {
  globalThis.fetch = originalFetch;
  await vite.close();
}
