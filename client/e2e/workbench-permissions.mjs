// node e2e/workbench-permissions.mjs — 只载入纯前端逻辑，所有网络请求替换为记录器。
import assert from "node:assert/strict";
import { build } from "esbuild";

const { outputFiles } = await build({
  stdin: {
    resolveDir: process.cwd(),
    contents: `
      export * from "./src/lib/navRegistry";
      export * from "./src/lib/accountStorage";
      export * from "./src/api/schedules";
      export * from "./src/api/personalChat";
    `,
  },
  format: "esm", bundle: true, write: false,
  plugins: [{
    name: "no-network",
    setup(builder) {
      builder.onResolve({ filter: /^\.\/client$/ }, () => ({ path: "client", namespace: "mock" }));
      builder.onLoad({ filter: /.*/, namespace: "mock" }, () => ({
        contents: `
          export const api = new Proxy({}, { get: (_, method) => async url => {
            globalThis.calls.push([method, url]);
            return { data: { tasks: [], runs: [], sessions: [] } };
          }});
        `,
      }));
    },
  }],
});
const app = await import("data:text/javascript;base64," + Buffer.from(outputFiles[0].text).toString("base64"));
const grants = {
  chat: ["/console"], bi: ["/bi"], listing: ["/listing"], brain: ["/brain?tab=search"],
  "image-translate": ["/image-translate"], schedules: ["/automation"],
  store: ["/store"], analysis: ["/dashboard", "/keywords", "/market", "/playbook", "/tools"],
};
const modules = Object.keys(grants);
const host = ["/brain?scope=host&tab=governance", "/agents", "/approvals", "/servmon", "/permissions", "/capabilities"];
const paths = v => [...app.primaryItems(v), ...app.toolSections(v).flatMap(section => section.items)].map(b => b.to);
for (const isAdmin of [false, true]) {
  for (const permissions of [[], ...modules.map(key => [key]), modules, ["agents", "servmon", "admin"]]) {
    const v = { isAdmin, permissions };
    const expected = ["/inbox", ...(isAdmin ? host : []), ...permissions.flatMap(key => grants[key] ?? [])];
    if (isAdmin) expected.push("/console", "/automation");
    assert.deepEqual(paths(v).sort(), [...new Set(expected)].sort());
    for (const entry of app.BOARDS) {
      const name = app.boardPath(entry);
      assert.equal(app.canVisit(name, v, entry.to.split("?")[1]), expected.includes(entry.to), entry.to);
    }
    assert.equal(app.canVisit("/asin/B123456789", v), permissions.includes("analysis"));
    assert.equal(app.canVisit("/brain", v, "?scope=host"), isAdmin);
    assert.equal(app.canVisit("/brain", v, "?tab=governance"), permissions.includes("brain"));
    for (const path of ["/agents", "/AGENTS", "/%61gents", "/hub-settings"]) {
      assert.equal(app.canVisit(path, v), isAdmin, path);
    }
  }
}
const memory = new Map([["draft", "unattributed"]]);
globalThis.window = { localStorage: {
  getItem: key => memory.get(key) ?? null,
  setItem: (key, value) => memory.set(key, value),
} };
for (const [id, admin] of [["1", true], ["2", false]]) {
  app.bindAccount({ account_id: id, personal_workspace: true, host_admin: admin });
  assert.equal(app.personalWorkspace(), true);
  assert.equal(app.accountLocal.getItem("draft"), null);
  app.accountLocal.setItem("draft", id);
  assert.equal(memory.get("seller-os.account." + id + ":draft"), id);
}
assert.equal(memory.get("draft"), "unattributed");
globalThis.calls = [];
for (const scope of ["host", "personal"]) {
  const base = scope === "host" ? "/host/schedules" : "/schedules";
  const api = app.scheduleApi(scope);
  await api.listSchedules();
  await api.createSchedule({});
  await api.patchSchedule("A/B", {});
  await api.deleteSchedule("A/B");
  await api.runScheduleNow("A/B");
  await api.scheduleRuns("A/B");
  await api.previewCron("0 9 * * *");
  assert.deepEqual(globalThis.calls.splice(0), [
    ["get", base], ["post", base], ["patch", base + "/A%2FB"], ["delete", base + "/A%2FB"],
    ["post", base + "/A%2FB/run"], ["get", base + "/A%2FB/runs"], ["post", base + "/preview-cron"],
  ]);
}
await app.listThreads();
await app.openThread("abc");
await app.archiveThread("abc", true);
await app.readMemory();
assert.deepEqual(globalThis.calls, [
  ["get", "/brain/chat/sessions"], ["get", "/brain/chat/sessions/abc"],
  ["patch", "/brain/chat/sessions/abc"], ["get", "/brain/memory"],
]);
console.log("菜单、直达路由、主机和个人操作、按账号存储校验通过");
