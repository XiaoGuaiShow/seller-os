// 在任何组件、语言包或主题读取偏好前运行。按存储区只复制一次，保留旧版以便回退。
// 不复制待执行指令或一次性交接消息，避免两个版本先后打开时重复消费。
function migrate(storage: Storage) {
  const marker = "seller-os.migrated.v1";
  if (storage.getItem(marker)) return;
  const copies: [string, string][] = [];
  for (let i = 0; i < storage.length; i++) {
    const key = storage.key(i);
    if (!key || /^(ivyea-ops\.console\.queue|ivyea-ops-agent-(handoff|initial-input))/.test(key)) continue;
    const next = key.replace(/^ivyea-ops(?=[.:-])/, "seller-os")
      .replace(/^ivyea-tour:/, "seller-os-tour:")
      .replace(/^ivyea_ops_lang$/, "seller_os_lang")
      .replace(/^ivyea\.console\.feedCollapsed$/, "seller-os.console.feedCollapsed");
    if (key !== next && storage.getItem(next) === null) copies.push([key, next]);
  }
  for (const [key, next] of copies) {
    const value = storage.getItem(key);
    if (value !== null) storage.setItem(next, value);
  }
  storage.setItem(marker, "1");
}

for (const type of ["localStorage", "sessionStorage"] as const) {
  try { migrate(window[type]); } catch { /* 浏览器禁用存储或空间不足，仍允许登录。 */ }
}
