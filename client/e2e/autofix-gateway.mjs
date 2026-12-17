// 在 client/ 下运行 node e2e/autofix-gateway.mjs，走实际 axios 拦截器和自动排查入口。
import assert from "node:assert/strict";
import { build } from "esbuild";

const { outputFiles } = await build({
  stdin: {
    contents: 'export { api } from "./src/api/client"; export * from "./src/api/autofix";',
    resolveDir: process.cwd(),
  },
  bundle: true, write: false, format: "esm", platform: "browser",
});
const { api, registerAutofixSink, setAutofixEnabled } =
  await import("data:text/javascript;base64," + Buffer.from(outputFiles[0].contents).toString("base64"));

const prompts = [];
registerAutofixSink(ctx => prompts.push(ctx));
setAutofixEnabled(true);
const proxy = { server: "cloudflare", "cf-ray": "example" };
const cf = status => ({ cloudflare_error: true, status, error_code: status, detail: "Gateway error" });

async function check(status, data, shouldPrompt, headers = proxy) {
  prompts.length = 0;
  let requests = 0;
  const error = new Error("request failed");
  await assert.rejects(api.get("/settings/ai-log", {
    adapter: async config => {
      requests++;
      throw Object.assign(error, { config, response: { status, data, headers } });
    },
  }), err => err === error);
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(requests, 1);
  assert.deepEqual(prompts, shouldPrompt ? [{
    endpoint: "/settings/ai-log", method: "GET", status,
    detail: data?.detail || data || error.message,
  }] : []);
}

for (const status of [502, 504, 520, 521, 522, 523, 524, 525, 526]) {
  await check(status, cf(status), false);
  await check(status, { detail: "服务端业务错误", error: { request_id: "app-id" } }, true);
}
await check(502, '<div id="cf-error-details">Cloudflare Ray ID: example</div>', false,
  { ...proxy, "content-type": "text/html; charset=utf-8" });
await check(504, "Gateway timeout", false, { "cf-error-origin": "edge", "cf-error-type": "504" });
await check(502, "Bad gateway", true);
await check(502, { detail: "Cloudflare 上游连接失败" }, true);
await check(502, { ...cf(502), error: { request_id: "app-id" } }, true);
await check(502, { ...cf(502), cloudflare_error: "true" }, true);
await check(502, cf(504), true);
await check(502, { ...cf(502), error_code: 500 }, true);
await check(502, "<div>Cloudflare Ray ID: example</div>", true, { ...proxy, "content-type": "text/html" });
await check(500, { detail: "业务异常" }, true);
await check(503, { detail: "服务繁忙" }, true);
await check(400, { detail: "输入错误" }, false);
setAutofixEnabled(false);
await check(502, { detail: "关闭自动排查" }, false);
console.log("Cloudflare gateway filtering, application prompts and rejected requests OK");
