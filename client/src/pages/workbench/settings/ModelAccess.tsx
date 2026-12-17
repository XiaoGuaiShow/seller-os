import { useState } from "react";
import { providerKeyReady, type ManagedProvider, type ModelSwitch } from "../../../api/ivyeaAgentAdmin";
import { patchSettings } from "../../../api/settings";
import { errText } from "../../../lib/errText";
import "./modelAccess.css";

function connection(row: ManagedProvider) {
  const status = row.key_status || "";
  if (status === "none" || status === "aws_sdk") return "连接未验证";
  if (row.local) return providerKeyReady(status) ? "本机已登录" : "本机待连接";
  if (row.catalog_warning) return "待核对";
  return providerKeyReady(status) ? "已配置" : "待配置";
}

export default function ModelAccess({ rows, loading, error, reload }: {
  rows: ManagedProvider[]; loading: boolean; error: string; reload: () => void;
}) {
  const [edits, setEdits] = useState<Record<string, ModelSwitch>>({});
  const [query, setQuery] = useState("");
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState("");
  const [failure, setFailure] = useState("");
  const count = Object.keys(edits).length;
  const search = query.trim().toLowerCase();
  const matches = rows.filter(p => !search || [p.label, p.id, ...(p.models || []), ...p.disabled_models]
    .some(x => x?.toLowerCase().includes(search)));
  const sorted = matches.sort((a, b) => Number(b.protected) - Number(a.protected)
    || Number(b.enabled) - Number(a.enabled) || Number(!!b.local) - Number(!!a.local));

  function reset() { setEdits({}); setFailure(""); setMessage(""); }
  function edit(p: ManagedProvider, next: ModelSwitch) {
    setFailure(""); setMessage("");
    setEdits(prev => {
      const updated = { ...prev };
      if (p.enabled === next.enabled && p.disabled_models.length === next.disabled_models.length
        && p.disabled_models.every(m => next.disabled_models.includes(m))) delete updated[p.id];
      else updated[p.id] = next;
      return updated;
    });
  }
  async function save() {
    if (!count || busy) return;
    setBusy(true); setFailure("");
    try {
      await patchSettings({ model_access: edits });
      reset(); setMessage("开关已保存，之后的请求按新设置执行。");
    } catch (e) { setFailure(errText(e, "未能保存开关，请刷新后重试。")); }
    finally { setBusy(false); }
  }

  return <section className="model-access" aria-label="服务商与模型开关">
    <p>对所有用户生效。关闭后保留登录和密钥，已在运行的任务继续执行。更换主脑或全局智能体后，才能关闭当前项。</p>
    <div className="ma-tools">
      <input type="search" className="hs-input" aria-label="搜索服务商或模型" placeholder="搜索服务商或模型"
        value={query} onChange={e => setQuery(e.target.value)} />
      <button type="button" className="dsx-btn sm" disabled={!count || busy} onClick={reset}>撤销修改</button>
      <button type="button" className="dsx-btn sm primary" disabled={!count || busy || loading || !!error} onClick={save}>
        {busy ? "保存中…" : count ? "保存开关（" + count + "）" : "保存开关"}
      </button>
    </div>
    {message && <div role="status">{message}</div>}
    {failure && <div role="alert">{failure}</div>}
    {error ? <div role="alert">{error} <button className="dsx-btn sm" type="button" onClick={reload}>重试</button></div>
      : loading ? <p>正在读取服务商…</p> : !sorted.length ? <p>{search ? "未找到对应的服务商或模型" : "没有可管理的服务商"}</p>
      : <div className="ma-list">{sorted.map(p => {
        const { enabled, disabled_models: off } = edits[p.id] || p;
        const models = [...new Set([...(p.models || []), ...p.disabled_models])];
        const name = p.label || p.id;
        return <div className="ma-row" key={p.id} data-service={p.id}>
          <div className="ma-head">
            <div><strong>{name}</strong>{p.protected && <span className="ma-current">{p.local ? "全局" : "主脑"}</span>}
              <small>{connection(p)} · {p.local ? "本机文本" : "SellerAgent"}</small></div>
            <label><input type="checkbox" role="switch" aria-label={"启用 " + name} checked={enabled}
              disabled={busy || p.protected} onChange={e => edit(p, { enabled: e.target.checked, disabled_models: off })} />
              {enabled ? "已启用" : "已关闭"}</label>
          </div>
          {models.length > 0 && <details>
            <summary>管理模型 · {enabled ? models.filter(m => !off.includes(m)).length + " / " + models.length + " 已选" : "服务已关闭"}</summary>
            {p.local && <p>限制部分型号后，请在「全局智能体」中明确指定可用型号，避免命令行默认值绕过限制。</p>}
            <div className="ma-models">{models.map(m => {
              const locked = p.protected && (!p.protected_models.length || p.protected_models.includes(m));
              return <label key={m}><input type="checkbox" checked={!off.includes(m)}
                aria-label={name + " · " + m} disabled={busy || locked || !enabled}
                onChange={e => edit(p, { enabled, disabled_models: e.target.checked ? off.filter(x => x !== m) : [...off, m] })} />
                <span>{m}{locked && "（受保护）"}</span></label>;
            })}</div>
          </details>}
        </div>;
      })}</div>}
  </section>;
}
