import { createPortal } from "react-dom";
import AppDialog from "../../components/AppDialog";
import { useDialogs } from "../../components/ConfirmDialog";
import { Button, Card, EmptyState, MetaItem, Notice, PageHeader, Pill } from "../../components/ds";
import { useEffect, useState } from "react";
import SheetSelect from "../../components/SheetSelect";
import {
  adminListUsers, adminSetUserStatus, adminResetUserPassword, adminDeleteUser,
  adminPermissionsCatalog, adminSetUserPermissions,
  type ManagedUser, type PermissionsCatalog,
} from "../../api/client";
import { useAuth } from "../../App";
import { errText } from "../../lib/errText";

const STATUS_LABEL: Record<string, string> = {
  pending: "待审批", active: "已启用", suspended: "已停用",
};
/**
 * 用户与授权。`embedded` = 嵌在系统配置对话框里（那边有自己的分区标题）。
 * 独立的 /users 路由保留给老链接。
 */
export default function Users({ embedded = false }: { embedded?: boolean } = {}) {
  const { confirm, prompt, notify } = useDialogs();
  const { role } = useAuth();
  const [users, setUsers] = useState<ManagedUser[]>([]);
  const [expandedUser, setExpandedUser] = useState<ManagedUser["id"] | null>(null);
  const [loading, setLoading] = useState(true);
  const [err, setErr] = useState("");
  const [catalog, setCatalog] = useState<PermissionsCatalog | null>(null);

  // Permission editor state
  const [editing, setEditing] = useState<ManagedUser | null>(null);
  const [editPos, setEditPos] = useState("");
  const [editPerms, setEditPerms] = useState<string[]>([]);
  const [saving, setSaving] = useState(false);

  const load = async () => {
    setLoading(true);
    try { setUsers(await adminListUsers()); setErr(""); }
    catch (e: any) { setErr(errText(e, "加载失败")); }
    finally { setLoading(false); }
  };

  useEffect(() => {
    if (role !== "admin") { setLoading(false); return; }
    load();
    adminPermissionsCatalog().then(setCatalog).catch(() => {});
  }, [role]);

  if (role !== "admin") {
    return <div className="market-page"><div className="market-error">需要管理员权限</div></div>;
  }

  const setStatus = async (u: ManagedUser, status: "active" | "suspended") => {
    await adminSetUserStatus(u.id, status).catch(() => {});
    load();
  };
  const resetPw = async (u: ManagedUser) => {
    const pw = await prompt({ title: "重置密码", message: `为 ${u.email} 设置新密码（至少 8 位）`, password: true });
    if (!pw) return;
    try { await adminResetUserPassword(u.id, pw); notify("已重置"); }
    catch (e: any) { notify(errText(e, "重置失败")); }
  };
  const del = async (u: ManagedUser) => {
    if (!await confirm({ title: "删除用户", message: `删除用户 ${u.email}？其数据也将无法访问。`, confirmText: "删除", danger: true })) return;
    await adminDeleteUser(u.id).catch(() => {});
    load();
  };

  const openEdit = (u: ManagedUser) => {
    setEditing(u);
    setEditPos(u.position || "");
    setEditPerms(u.permissions || []);
  };
  const applyPreset = (pos: string) => {
    setEditPos(pos);
    if (catalog && catalog.positions[pos]) setEditPerms([...catalog.positions[pos]]);
  };
  const togglePerm = (key: string) => {
    setEditPerms((prev) => prev.includes(key) ? prev.filter((k) => k !== key) : [...prev, key]);
  };
  const savePerms = async () => {
    if (!editing) return;
    setSaving(true);
    try {
      await adminSetUserPermissions(editing.id, editPos, editPerms);
      setEditing(null);
      load();
    } catch (e: any) {
      notify(errText(e, "保存失败"));
    } finally {
      setSaving(false);
    }
  };

  const labelOf = (key: string) => catalog?.modules.find((m) => m.key === key)?.label || key;
  const fmt = (ts: number | null) => ts ? new Date(ts).toLocaleString("zh-CN", { month: "numeric", day: "numeric", hour: "2-digit", minute: "2-digit" }) : "—";

  return (
    <div className={"usx" + (embedded ? "" : " dsx-enter")}>
      {!embedded && (
        <PageHeader title="用户管理"
          meta={!loading && <>
            <MetaItem><b className="dsx-num">{users.length}</b> 个账号</MetaItem>
            {users.some((u) => u.status === "pending") && <MetaItem tone="warn">{users.filter((u) => u.status === "pending").length} 个待审批</MetaItem>}
          </>}
          actions={<Button icon="regenerate" onClick={load}>刷新</Button>} />
      )}

      {err && <Notice tone="bad">{err}</Notice>}
      {loading ? (
        <div aria-busy="true" aria-live="polite" style={{ display: "grid", gap: 8, paddingTop: 6 }}>
          {Array.from({ length: 5 }).map((_, i) => (
            <div key={i} className="card" style={{ padding: "10px 12px", display: "flex", alignItems: "center", gap: 10 }}>
              <div className="skeleton" style={{ width: 28, height: 28, borderRadius: "50%", flexShrink: 0 }} />
              <div style={{ flex: 1 }}><div className="skeleton line sm" /><div className="skeleton line md" /></div>
            </div>
          ))}
        </div>
      ) : users.length === 0 ? (
        <Card><EmptyState icon="users" title="还没有注册用户" desc="别人在登录页注册后会出现在这里，等你审批和授权。" /></Card>
      ) : (
        <section className="dsx-card usx-card">
          <div className="dsx-table-wrap">
          <table className="dsx-table">
            <thead><tr><th>邮箱</th><th>角色</th><th>状态</th><th>职位 / 已授权板块</th><th>注册时间</th><th>操作</th></tr></thead>
            <tbody>
              {users.map(u => (
                <tr key={u.id}>
                  <td>
                    <span className="usx-user">
                      <span className="usx-avatar">{u.email.slice(0, 1).toUpperCase()}</span>
                      <span className="usx-email">{u.email}</span>
                    </span>
                  </td>
                  <td>{u.role === "admin" ? <Pill tone="brand">管理员</Pill> : <Pill>成员</Pill>}</td>
                  <td><Pill dot tone={u.status === "active" ? "good" : u.status === "pending" ? "warn" : u.status === "suspended" ? "bad" : "neutral"}>{STATUS_LABEL[u.status] || u.status}</Pill></td>
                  <td className="usx-perm">
                    {u.position && <b>{u.position}</b>}
                    <span>
                      {(u.permissions && u.permissions.length)
                        ? u.permissions.map(labelOf).join("、")
                        : "（仅基础板块）"}
                    </span>
                  </td>
                  <td className="muted dsx-num">{fmt(u.created_at)}</td>
                  <td className="usx-act">
                    <div className="usx-actions">
                      {u.status !== "active" && <Button size="sm" kind="primary" onClick={() => setStatus(u, "active")}>{u.status === "pending" ? "通过" : "启用"}</Button>}
                      <Button size="sm" onClick={() => openEdit(u)}>授权</Button>
                      <button type="button" className="dsx-btn ghost sm usx-more" aria-label={u.email + " 的更多操作"}
                              aria-expanded={expandedUser === u.id}
                              onClick={() => setExpandedUser(expandedUser === u.id ? null : u.id)}>
                        {expandedUser === u.id ? "收起" : "更多"}
                      </button>
                    </div>
                    {expandedUser === u.id && (
                      <div className="usx-more-actions" role="group" aria-label={u.email + " 的账号操作"}>
                        {u.status === "active" && <Button size="sm" kind="ghost" onClick={() => setStatus(u, "suspended")}>停用</Button>}
                        <Button size="sm" kind="ghost" onClick={() => resetPw(u)}>重置密码</Button>
                        <Button size="sm" kind="ghost" className="usx-del" onClick={() => del(u)}>删除</Button>
                      </div>
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
          </div>
        </section>
      )}

      {editing && catalog && createPortal(
        <AppDialog title="授权板块" width={500} dismissible={!saving} onClose={() => setEditing(null)}>
          <div className="permission-body">
            <div style={{ fontSize: "var(--type-body)", color: "var(--t3)", marginBottom: 16 }}>{editing.email}</div>

            <div style={{ marginBottom: 14 }}>
              <label style={{ fontSize: "var(--type-body)", color: "var(--t2)", display: "block", marginBottom: 6 }}>按职位套用预设</label>
              <SheetSelect value={editPos} onChange={applyPreset} title="按职位套用预设"
                className="dsx-input" style={{ width: "100%" }}
                options={[
                  { value: "", label: "自定义（不套用职位）" },
                  ...Object.keys(catalog.positions).map((p) => ({ value: p, label: p })),
                ]} />
            </div>

            <div style={{ fontSize: "var(--type-body)", color: "var(--t2)", marginBottom: 8 }}>可访问板块（基础板块默认全员可用，这里只授权更高权限板块）</div>
            <div className="permission-grid">
              {catalog.modules.map((m) => (
                <label key={m.key} style={{ display: "flex", alignItems: "center", gap: 8, fontSize: "var(--type-body)", cursor: "pointer", padding: "6px 8px", border: "1px solid var(--x-line)", borderRadius: "var(--x-r-ctl)" }}>
                  <input type="checkbox" checked={editPerms.includes(m.key)} onChange={() => togglePerm(m.key)} />
                  <span>{m.label}</span>
                  {m.sensitive && <span title="敏感板块" style={{ fontSize: "var(--type-label)", color: "var(--red, #c0392b)", border: "1px solid currentColor", borderRadius: 3, padding: "0 4px" }}>敏感</span>}
                </label>
              ))}
            </div>

            <div className="dialog-actions">
              <button className="tbtn" disabled={saving} onClick={() => setEditing(null)}>取消</button>
              <button className="tbtn tbtn-acc" disabled={saving} onClick={savePerms}>{saving ? "保存中…" : "保存授权"}</button>
            </div>
          </div>
        </AppDialog>, document.body,
      )}
    </div>
  );
}
