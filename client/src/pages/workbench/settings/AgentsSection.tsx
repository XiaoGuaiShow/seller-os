import { useConfirm } from "../../../components/ConfirmDialog";
import { BRAND } from "../../../lib/brand";
import { useCallback, useEffect, useRef, useState } from "react";
import {
  agentLogos, connectShared, disconnectShared, getGlobalAgent, getSharedState, probeAgent, selectGlobalAgent, setAgentModel,
  type AgentId, type AgentRow, type GlobalAgentOverview, type ProbeResult, type SharedState,
} from "../../../api/globalAgent";
import { errText } from "../../../lib/errText";
import { onAgentChanged } from "../../../lib/agentEvents";
import { HS_FOLD_OPEN_EVENT } from "../../../lib/settingsNav";
import Fold from "./Fold";

/**
 * 系统配置 → 智能体。
 *
 * 本机装了哪几家（自动探测，不用填）、谁是全局（各板块的 AI 都跟它走）、接没接 ops 共享层
 * （知识库 / 共享记忆 / 技能 / 数据源，换智能体不丢记忆）、真能不能用（「实测」真让它答一句、看一张图）。
 */
export default function AgentsSection({ onOverview }: {
  /** 概览每次变了（读到 / 切换全局 / 改模型）都报给外面：卡片标题行的摘要要写「现在用的是谁」 */
  onOverview?: (d: GlobalAgentOverview) => void;
} = {}) {
  const confirm = useConfirm();
  const [data, setDataState] = useState<GlobalAgentOverview | null>(null);
  // 回调放 ref：外面传个内联函数也不会让 load 变身、反复重新拉取
  const report = useRef(onOverview);
  report.current = onOverview;
  const setData = useCallback((d: GlobalAgentOverview) => { setDataState(d); report.current?.(d); }, []);
  const [err, setErr] = useState("");
  const [busy, setBusy] = useState<Record<string, string>>({});
  const [shared, setShared] = useState<Record<string, SharedState | "checking">>({});
  const [probes, setProbes] = useState<Record<string, ProbeResult | string>>({});
  const [notice, setNotice] = useState("");

  const loadShared = useCallback((rows: AgentRow[]) => {
    for (const r of rows) {
      if (!r.installed || r.capabilities.builtin_shared || r.shared_layer !== null) continue;
      setShared((s) => ({ ...s, [r.id]: "checking" }));
      getSharedState(r.id)
        .then((st) => setShared((s) => ({ ...s, [r.id]: st })))
        .catch((e) => setShared((s) => ({ ...s, [r.id]: { connected: false, error: errText(e, "查不到") } })));
    }
  }, []);

  const load = useCallback(async (fresh = false) => {
    try {
      const d = await getGlobalAgent(fresh);
      setData(d);
      setErr("");
      loadShared(d.items);
    } catch (e) {
      setErr(errText(e, "读取智能体失败"));
    }
  }, [loadShared, setData]);
  useEffect(() => {
    void load();
    return onAgentChanged(() => void load());
  }, [load]);

  const run = async (id: string, what: string, fn: () => Promise<void>) => {
    setBusy((b) => ({ ...b, [id]: what }));
    try { await fn(); } catch (e) { setNotice(errText(e, "操作失败")); }
    finally { setBusy((b) => ({ ...b, [id]: "" })); }
  };

  const select = (r: AgentRow) => run(r.id, "select", async () => {
    if (r.capabilities.local_text && !await confirm({
      title: "将文本智能体设为全局默认？", confirmText: "设为全局",
      message: `${r.label} 仅供管理员处理文本。新任务会使用当前账号，可能消耗订阅额度或 API 费用。已有会话保留原智能体。${r.notice || "工具权限以所选智能体为准。"}`,
    })) return;
    const res = await selectGlobalAgent(r.id);
    setData(res.overview);
    if (res.shared_layer) setShared((s) => ({ ...s, [r.id]: res.shared_layer as SharedState }));
    setNotice(res.shared_layer && !res.shared_layer.connected
      ? `已切到 ${r.label}，但共享层没接上：${res.shared_layer.error || "原因未知"}`
      : `已切到 ${r.label}，跟随全局的新任务使用此设置`);
  });

  const toggleShared = (r: AgentRow, connect: boolean) => run(r.id, "shared", async () => {
    const st = connect ? await connectShared(r.id) : await disconnectShared(r.id);
    setShared((s) => ({ ...s, [r.id]: st }));
  });

  const probe = (r: AgentRow) => run(r.id, "probe", async () => {
    setProbes((p) => ({ ...p, [r.id]: "running" }));
    try {
      const res = await probeAgent(r.id, r.capabilities.vision);
      setProbes((p) => ({ ...p, [r.id]: res }));
    } catch (e) {
      setProbes((p) => ({ ...p, [r.id]: errText(e, "实测失败") }));
    }
  });

  const [refreshing, setRefreshing] = useState(false);
  const reload = async () => {
    setRefreshing(true);
    setProbes({});
    try { await load(true); } finally { setRefreshing(false); }
  };

  if (err) return <div className="agx-err">{err} <button className="dsx-btn sm" onClick={() => void load()}>重试</button></div>;
  if (!data) return <div className="agx-loading" aria-busy="true">正在读取智能体状态…</div>;

  const local = data.items.filter((r) => r.capabilities.local_text);
  const server = data.items.filter((r) => !r.capabilities.local_text);
  const current = data.items.find((r) => r.selected);
  return (
    <div className="agx">
      <div className="agx-head">
        <div className="agx-now">
          <span className="agx-kv"><span className="agx-now-k">全局</span><b>{current?.label || BRAND.agentName}</b></span>
          <span className="agx-kv">
            <span className="agx-now-k">看图</span>
            <span className={data.vision.kind === "none" ? "agx-bad" : ""}>{data.vision.label}</span>
            {data.vision.kind === "none" && (
              <button type="button" className="agx-link"
                onClick={() => window.dispatchEvent(new CustomEvent(HS_FOLD_OPEN_EVENT, { detail: "vision" }))}>
                去配看图模型
              </button>
            )}
          </span>
        </div>
        <button type="button" className="agx-link" disabled={refreshing} onClick={() => void reload()}>{refreshing ? "探测中…" : "重新探测"}</button>
      </div>
      {notice && <div className="agx-notice" role="status">{notice}</div>}

      {local.length > 0 && <>
        <div className="agx-source"><b>文本智能体</b>实测和调用会消耗额度。切换账号请到「AI 用量与账号」。</div>
        <ul className="agx-list">
          {local.map((r) => <AgentItem key={JSON.stringify([r.id, r.model_override, r.models])} r={r} busy={busy[r.id] || ""} probe={probes[r.id]}
            shared={undefined} onSelect={() => void select(r)} onProbe={() => void probe(r)}
            onSaved={() => { setProbes({}); void load(); }} onShared={() => undefined} />)}
        </ul>
        <div className="agx-source"><b>服务端智能体</b>独立登录。切换文本智能体的账号不会影响 SellerAgent 的订阅。</div>
      </>}
      <ul className="agx-list">
        {server.map((r) => (
          <AgentItem key={r.id} r={r} busy={busy[r.id] || ""} probe={probes[r.id]}
            shared={r.capabilities.builtin_shared ? { connected: true, builtin: true } : (shared[r.id] ?? (r.shared_layer === null ? undefined : { connected: !!r.shared_layer }))}
            onSelect={() => void select(r)} onProbe={() => void probe(r)}
            onShared={(on) => void toggleShared(r, on)} />
        ))}
      </ul>

      <Fold id="agent-models" title={local.length ? "服务端模型设置" : "各家用哪个模型"} nav={false} sub
        summary={server.filter((r) => r.model_override).map((r) => `${r.label} ${r.model_override}`).join(" · ") || "都用它们自己的默认"}>
        <ModelOverrides rows={server.filter((r) => r.installed && r.capabilities.model_override)} onSaved={() => void load(true)} />
      </Fold>
    </div>
  );
}

function AgentItem({ r, busy, shared, probe, onSelect, onProbe, onShared, onSaved }: {
  r: AgentRow; busy: string; shared: SharedState | "checking" | undefined; probe: ProbeResult | string | undefined;
  onSaved?: () => void; onSelect: () => void; onProbe: () => void; onShared: (on: boolean) => void;
}) {
  const local = r.capabilities.local_text;
  const [draft, setDraft] = useState(r.model_override);
  const pending = local && draft !== r.model_override;
  const meta = local ? r.account : r.model || r.account;
  const logo = agentLogos.get(r.id);
  return (
    <li className={"agx-row" + (r.selected ? " is-on" : "") + (r.installed ? "" : " is-missing")} data-agent={r.id}>
      <div className="agx-main">
        <div className="agx-name">
          <b>{logo && <img src={logo} alt="" width={16} height={16}
            style={{ display: "inline-block", verticalAlign: "text-bottom", marginRight: 6 }} />}{r.label}</b>
          {r.selected && <span className="agx-badge">全局</span>}
          {meta && <span className="agx-meta">{meta}</span>}
        </div>
        <div className="agx-state">
          {!r.installed && !local ? <span className="agx-muted">没装{r.fix ? ` · ${r.fix}` : ""}</span>
            : r.ready ? <span className="agx-ok">{local ? "已连接 · 仅文本" : "就绪"}{local ? "" : r.capabilities.vision ? " · 能看图" : " · 不能看图"}</span>
              : <span className="agx-bad">{r.problem}{r.fix ? ` · ${r.fix}` : ""}</span>}
          {!local && r.installed && <SharedChip state={shared} builtin={r.capabilities.builtin_shared} busy={busy === "shared"} onToggle={onShared} />}
        </div>
        {local && onSaved && <LocalModel value={draft} setValue={setDraft} busy={!!busy} row={r} onSaved={onSaved} />}
        {probe && !pending && <ProbeLine p={probe} />}
      </div>
      {r.installed && (
        <div className="agx-acts">
          <button type="button" className="dsx-btn sm" data-act="probe" aria-label={`实测 ${r.label}`} onClick={onProbe} disabled={!!busy || !!pending || !r.ready}>
            {busy === "probe" ? "实测中…" : "实测"}
          </button>
          {!r.selected && (
            <button type="button" className="dsx-btn sm primary" data-act="select" onClick={onSelect} disabled={!!busy || !!pending || !r.ready}>
              {busy === "select" ? "切换中…" : "设为全局"}
            </button>
          )}
        </div>
      )}
    </li>
  );
}

function LocalModel({ row, value, setValue, busy, onSaved }: {
  row: AgentRow; value: string; setValue: (value: string) => void; busy: boolean; onSaved: () => void;
}) {
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");
  const models = row.models || [];
  async function save() {
    setSaving(true);
    try { await setAgentModel(row.id, value); onSaved(); }
    catch (e) { setError(errText(e, "保存失败")); } finally { setSaving(false); }
  }
  return <div className="agx-local">
    <select aria-label={row.label + " 模型"} className="hs-input" value={value} disabled={saving || busy}
      onChange={(e) => { setValue(e.target.value); setError(""); }}>
      <option value="">默认模型 · {models.length} 个可选</option>
      {row.model_override && !models.includes(row.model_override) && <option disabled value={row.model_override}>已失效 · {row.model_override}</option>}
      {models.map((m) => <option key={m}>{m}</option>)}
    </select>
    {value !== row.model_override && <button type="button" className="dsx-btn sm" onClick={() => void save()} disabled={saving}>保存模型</button>}
    {error && <span role="alert" className="agx-bad">{error}</span>}
  </div>;
}

function SharedChip({ state, builtin, busy, onToggle }: {
  state: SharedState | "checking" | undefined; builtin: boolean; busy: boolean; onToggle: (on: boolean) => void;
}) {
  if (builtin) return <span className="agx-chip is-on" title="数据源、知识库、技能和记忆是它自带的，不用接">共享层 · 内置</span>;
  if (state === undefined || state === "checking" || busy) return <span className="agx-chip">共享层 · 查询中</span>;
  return state.connected ? (
    <span className="agx-chip is-on">共享层 · 已接入
      <button type="button" className="agx-link" data-act="disconnect" onClick={() => onToggle(false)}>断开</button>
    </span>
  ) : (
    <span className="agx-chip" title={state.error || ""}>共享层 · 未接入
      <button type="button" className="agx-link" data-act="connect" onClick={() => onToggle(true)}>接入</button>
    </span>
  );
}

function ProbeLine({ p }: { p: ProbeResult | string }) {
  if (p === "running") return <div className="agx-probe agx-muted">正在让它答一句…</div>;
  if (typeof p === "string") return <div className="agx-probe agx-bad">{p}</div>;
  const part = (name: string, x?: { ok: boolean; reply?: string; error?: string; seconds?: number; skipped?: boolean }) => {
    if (!x) return null;
    if (x.skipped) return <span className="agx-muted">{name}：{x.error}</span>;
    return x.ok
      ? <span className="agx-ok">{name}：通过（{x.seconds}s，回答「{x.reply}」）</span>
      : <span className="agx-bad">{name}：{x.error || `回答不对「${x.reply}」`}</span>;
  };
  return <div className="agx-probe">{part("文本", p.text)}{part("看图", p.vision)}</div>;
}

function ModelOverrides({ rows, onSaved }: { rows: AgentRow[]; onSaved: () => void }) {
  const [vals, setVals] = useState<Record<string, string>>(() =>
    Object.fromEntries(rows.map((r) => [r.id, r.model_override])));
  const [saving, setSaving] = useState("");
  const [error, setError] = useState("");
  const save = async (id: AgentId) => {
    setSaving(id); setError("");
    try { await setAgentModel(id, vals[id] || ""); onSaved(); } catch (e) { setError(errText(e, "保存失败")); } finally { setSaving(""); }
  };
  if (!rows.length) return <div className="agx-muted">服务端没有可单独设置模型的智能体。</div>;
  return (
    <div className="agx-models">
      {error && <span className="agx-bad" role="alert">{error}</span>}
      {rows.map((r) => (
        <label key={r.id} className="agx-model">
          <span>{r.label}</span>
          <input list={`agx-model-${r.id}`} className="hs-input" value={vals[r.id] || ""} spellCheck={false}
            // 指定过的话 r.model 就是指定的那个，不是它自己的默认 —— 那时别把它写成「默认」
            placeholder={r.model && !r.model_override ? `默认：${r.model}` : "留空 = 用它自己的默认"}
            onChange={(e) => setVals((v) => ({ ...v, [r.id]: e.target.value }))} />
          <datalist id={`agx-model-${r.id}`}>{r.models?.map((m) => <option key={m} value={m} />)}</datalist>
          <button type="button" className="dsx-btn sm" disabled={saving === r.id || (vals[r.id] || "") === r.model_override}
            onClick={() => void save(r.id)}>{saving === r.id ? "保存中…" : "保存"}</button>
        </label>
      ))}
    </div>
  );
}
