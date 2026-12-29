import { useEffect, useState } from "react";
import { createPortal } from "react-dom";
import { loadPermissions, savePermissions, type Account, type Permissions } from "../../api/accountPermissions";
import AppDialog from "../../components/AppDialog";
import { Button, Notice, PageHeader, Pill } from "../../components/ds";
import { errText } from "../../lib/errText";

export default function AccountPermissions() {
  const [data, setData] = useState<Permissions>({ modules: {}, accounts: [] });
  const [editing, setEditing] = useState<Account | null>(null);
  const [selected, setSelected] = useState<string[]>([]);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(true);

  async function load() {
    setBusy(true);
    setError("");
    try {
      setData(await loadPermissions());
    } catch (e) {
      setError(errText(e, "无法读取账号权限，请刷新重试"));
    } finally {
      setBusy(false);
    }
  }

  useEffect(() => { void load(); }, []);

  function toggle(key: string, enabled: boolean) {
    const next = new Set(selected);
    if (enabled) {
      next.add(key);
      if (key === "store") next.add("bi");
    } else {
      next.delete(key);
      if (key === "bi") next.delete("store");
    }
    setSelected(Object.keys(data.modules).filter(k => next.has(k)));
  }

  async function save() {
    if (!editing || busy) return;
    setBusy(true);
    setError("");
    try {
      await savePermissions(editing, selected);
      setEditing(null);
      await load();
    } catch (e) {
      setError(errText(e, "保存失败，请核对权限后重试"));
      setBusy(false);
    }
  }

  function close() {
    if (busy) return;
    setEditing(null);
    setError("");
  }

  return (
    <div className="usx dsx-enter">
      <PageHeader title="账号权限" actions={<Button icon="regenerate" disabled={busy} onClick={load}>刷新</Button>} />
      {error && !editing && <Notice tone="bad">{error}</Notice>}
      <section className="dsx-card usx-card" aria-busy={busy}>
        <div className="dsx-table-wrap">
          <table className="dsx-table">
            <thead><tr><th>统一账号</th><th>状态</th><th>个人功能</th><th>操作</th></tr></thead>
            <tbody>
              {data.accounts.map(user => (
                <tr key={user.id}>
                  <td>{user.username}</td>
                  <td><Pill dot tone={user.status === "active" ? "good" : "neutral"}>
                    {user.status === "active" ? "已启用" : "已停用"}
                  </Pill></td>
                  <td className="usx-perm">{user.permissions.map(k => data.modules[k]).join("、") || "未开放"}</td>
                  <td>{user.host_admin ? <Pill tone="brand">主机管理员</Pill> :
                    <Button size="sm" disabled={busy || user.status !== "active"} onClick={() => {
                      setEditing(user);
                      setSelected(user.permissions);
                      setError("");
                    }}>编辑权限</Button>}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </section>
      {editing && createPortal(
        <AppDialog title={"个人功能 · " + editing.username} width={540} onClose={close} dismissible={!busy}>
          <div style={{ padding: 20 }}>
            {error && <Notice tone="bad">{error}</Notice>}
            <div className="permission-grid">
              {Object.entries(data.modules).map(([key, label]) => (
                <label key={key} style={{ display: "flex", alignItems: "center", gap: 8, padding: 8 }}>
                  <input type="checkbox" checked={selected.includes(key)} disabled={busy}
                    onChange={event => toggle(key, event.target.checked)} />
                  {label}
                </label>
              ))}
            </div>
            <p className="muted">店铺看板依赖经营分析。调整个人功能不会授予主机权限。</p>
            <div className="dialog-actions">
              <Button disabled={busy} onClick={close}>取消</Button>
              <Button kind="primary" disabled={busy || selected.join() === editing.permissions.join()} onClick={save}>
                {busy ? "保存中…" : "保存权限"}
              </Button>
            </div>
          </div>
        </AppDialog>, document.body,
      )}
    </div>
  );
}
