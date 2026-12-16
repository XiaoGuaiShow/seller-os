import Icon from "../../components/Icon";
import "../../styles/skill-studio.css";
import { useCallback, useEffect, useState } from "react";
import { getSettings, updateSettings, StudioSettings, BundlePreview, listBundled, upgradeBundled } from "../../api/skill";
import SheetSelect from "../../components/SheetSelect";
import { errText } from "../../lib/errText";

/**
 * Settings are stored on the server (used by the snapshot prune job and trash
 * TTL on the backend). A few fields are informational only for now:
 *   - autosave_debounce_ms: saved but not yet consumed by the editor (hardcoded 600).
 *   - theme: saved but light mode is not styled yet.
 */
export default function SettingsPage() {
  const [saved, setSaved] = useState<StudioSettings | null>(null);
  const [draft, setDraft] = useState<StudioSettings | null>(null);
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const [toast, setToast] = useState<string | null>(null);

  const load = useCallback(async () => {
    setLoading(true);
    setErr(null);
    try {
      const s = await getSettings();
      setSaved(s);
      setDraft(s);
    } catch (e: any) {
      setErr(errText(e, "加载失败"));
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => { void load(); }, [load]);

  const dirty =
    draft != null &&
    saved != null &&
    (
      draft.snapshot_retention !== saved.snapshot_retention ||
      draft.trash_ttl_days !== saved.trash_ttl_days ||
      draft.autosave_debounce_ms !== saved.autosave_debounce_ms ||
      draft.theme !== saved.theme
    );

  const update = <K extends keyof StudioSettings>(key: K, v: StudioSettings[K]) => {
    setDraft((d) => (d ? { ...d, [key]: v } : d));
  };

  const doSave = async () => {
    if (!draft) return;
    setSaving(true);
    setErr(null);
    try {
      const s = await updateSettings(draft);
      setSaved(s);
      setDraft(s);
      setToast("设置已保存");
      window.setTimeout(() => setToast(null), 3000);
    } catch (e: any) {
      setErr(errText(e, "保存失败"));
    } finally {
      setSaving(false);
    }
  };

  const doReset = () => { if (saved) setDraft(saved); };

  if (loading || !draft) {
    return <div className="sks-loading">加载中…</div>;
  }

  return (
    <div className="sks-settings">
      {err && <div className="sks-error rf-warn-line"><Icon name="alert" size={14} />{err}</div>}

      <BundledSkills />
      <section className="sks-set-section">
        <div className="ct">保留策略</div>

        <div className="sks-form-row">
          <label>快照保留数量（每个 skill）</label>
          <input
            type="number"
            className="sks-input"
            value={draft.snapshot_retention}
            min={1}
            max={200}
            onChange={(e) => update("snapshot_retention", Number(e.target.value))}
          />
          <div className="hint">超出数量的旧快照会在后台被清理。默认 20。</div>
        </div>

        <div className="sks-form-row">
          <label>回收站保留天数</label>
          <input
            type="number"
            className="sks-input"
            value={draft.trash_ttl_days}
            min={1}
            max={90}
            onChange={(e) => update("trash_ttl_days", Number(e.target.value))}
          />
          <div className="hint">超过天数的回收站条目会在下次启动时清理。默认 7。</div>
        </div>
      </section>

      <section className="sks-set-section">
        <div className="ct">编辑器</div>

        <div className="sks-form-row">
          <label>自动保存防抖（毫秒）</label>
          <input
            type="number"
            className="sks-input"
            value={draft.autosave_debounce_ms}
            min={100}
            max={5000}
            step={50}
            onChange={(e) => update("autosave_debounce_ms", Number(e.target.value))}
          />
          <div className="hint">
            该值已保存至后端，<b>当前客户端硬编码为 600ms</b>，动态消费将在后续版本启用。
          </div>
        </div>

        <div className="sks-form-row">
          <label>主题</label>
          <SheetSelect
            className="sks-input"
            value={draft.theme}
            onChange={(v) => update("theme", v as "dark" | "light")}
            title="主题"
            options={[
              { value: "dark", label: "暗色（当前唯一已实装）" },
              { value: "light", label: "明色（保留字段，尚未样式化）" },
            ]}
          />
        </div>
      </section>

      <div className="sks-set-foot">
        <button className="tbtn" onClick={doReset} disabled={!dirty || saving}>重置</button>
        <button className="tbtn primary" onClick={doSave} disabled={!dirty || saving}>
          {saving ? "保存中…" : "保存"}
        </button>
      </div>

      {toast && <div className="sks-toast">{toast}</div>}
    </div>
  );
}


function BundledSkills() {
  const [rows, setRows] = useState<BundlePreview[]>([]);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [receipt, setReceipt] = useState("");
  async function refresh(update?: BundlePreview) {
    setBusy(true);
    setError("");
    try {
      if (update?.digest) {
        const result = await upgradeBundled(update.name, update.digest);
        setReceipt(`已更新 ${update.name}。原版快照 ${result.snapshot_id}`);
        setRows([]);
      }
      setRows(await listBundled());
    } catch (e) {
      setError(errText(e));
    } finally {
      setBusy(false);
    }
  }
  return (
    <section className="sks-set-section sks-bundles">
      <div className="ct">内置技能更新</div>
      <p>查看当前副本与随服务器发布的版本差异。更新前会保存快照，有本地编辑的技能需手动合并。</p>
      <button className="tbtn" disabled={busy} onClick={() => refresh()}>
        {busy ? "处理中…" : "检查版本与差异"}
      </button>
      {error && <div role="alert" className="sks-error">{error}</div>}
      {receipt && <p role="status">{receipt}</p>}
      {rows.map((row) => (
        <div key={row.name} className="sks-bundle">
          <strong>{row.name}</strong>
          {row.blocked ? <p>{row.blocked}</p> : <>
            <p>当前 {row.current} · 内置 {row.bundled} · {row.changes.length ? `${row.changes.length} 个文件有差异` : "已是当前版本"}</p>
            {row.conflicts.length > 0 && <p>已保留本地改动，需手动合并 {row.conflicts.join("、")}</p>}
            {row.changes.length > 0 && <details>
              <summary>查看文件差异</summary>
              {row.changes.map((file) => <div key={file.path}>
                <b>{file.path}</b>
                <pre tabIndex={0}>{file.diff}</pre>
              </div>)}
              {!row.conflicts.length && <button className="tbtn primary" disabled={busy}
                onClick={() => refresh(row)}>保存快照并更新此技能</button>}
            </details>}
          </>}
        </div>
      ))}
    </section>
  );
}
