import { useEffect, useRef, useState } from "react";
import { askLocal, getGlobalAgent, type AgentRow } from "../api/globalAgent";
import { onAgentChanged } from "../lib/agentEvents";
import { errText } from "../lib/errText";
import { openSettings } from "../lib/settingsNav";

/** 三个页面都用系统配置的本机目录，不把它拼进容器命令行或主脑的列表。 */
export function useLocalAgents(enabled: boolean) {
  const [rows, setRows] = useState<AgentRow[]>([]);
  useEffect(() => {
    if (!enabled) return;
    let generation = 0;
    const load = () => {
      const id = ++generation;
      getGlobalAgent().then(d => {
        if (generation === id) setRows(d.items.filter(x => x.capabilities.local_text));
      }).catch(() => { if (generation === id) setRows([]); });
    };
    load();
    const off = onAgentChanged(load);
    return () => { generation++; off(); };
  }, [enabled]);
  return enabled ? rows : [];
}

export function LocalCatalog({ rows }: { rows: AgentRow[] }) {
  if (!rows.length) return null;
  return <div className="local-catalog">
    <div className="lx-heading"><b>本机智能体</b>
      <button className="dsx-btn sm" onClick={() => openSettings("agents")}>管理模型</button>
    </div>
    {rows.map(r => <details key={r.id}>
      <summary>{r.label}　{r.account} · {r.models?.length || 0} 个模型 · {r.ready ? "仅文本" : r.problem}</summary>
      <div className="lx-chips">{r.models?.map(m => <code key={m}>{m}</code>)}</div>
    </details>)}
  </div>;
}

type Turn = { question: string; answer: string; label: string };

export function LocalChat({ rows, initial = "" }: { rows: AgentRow[]; initial?: string }) {
  const [id, choose] = useState(() => (rows.find(r => r.ready) || rows[0])?.id);
  const row = rows.find(r => r.id === id);
  const [prompt, setPrompt] = useState(initial);
  const [choice, setChoice] = useState("");
  const [history, setHistory] = useState<Turn[]>([]);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const controller = useRef<AbortController | null>(null);
  useEffect(() => () => controller.current?.abort(), []);
  if (!row) return <span role="alert">本机已断开，请重新打开对话。</span>;
  const models = row.models || [];
  const stale = choice && !models.includes(choice);
  const change = (fn: () => void) => {
    fn(); setHistory([]); setError("");
  };
  async function send() {
    if (!row?.ready || !prompt.trim() || busy || controller.current || stale) return;
    const text = [...history.map(t => "用户\n" + t.question + "\n回答\n" + t.answer), "用户\n" + prompt].join("\n\n");
    if (text.length > 50000) { setError("内容超过 5 万字，请清空对话或缩短内容。"); return; }
    const request = new AbortController();
    controller.current = request;
    setBusy(true); setError("");
    try {
      const answer = await askLocal(row.id, choice, text, request.signal);
      const label = [row.label, row.account, choice || row.model_override || "默认模型"].filter(Boolean).join(" · ");
      setHistory(prev => [...prev, { question: prompt, answer, label }]);
      setPrompt("");
    } catch (e) { setError(request.signal.aborted ? "已停止等待，未自动重发。" : errText(e, "本机未返回结果")); }
    finally { controller.current = null; setBusy(false); }
  }
  return <div className="local-catalog">
    <div className="lx-heading">
      <select disabled={busy || rows.length === 1} aria-label="本机智能体" value={row.id}
        onChange={e => change(() => { choose(e.target.value); setChoice(""); })}>
        {rows.map(x => <option key={x.id} value={x.id} disabled={!x.ready}>{x.label} · {x.account || x.problem}</option>)}
      </select>
      <select disabled={busy} aria-label="本次使用模型" value={choice} onChange={e => change(() => setChoice(e.target.value))}>
        <option value="">跟随设置 · {row.model_override || "默认模型"}</option>
        {stale && <option disabled value={choice}>已失效 · 请重新选择</option>}
        {models.map(m => <option key={m}>{m}</option>)}
      </select>
      <button className="dsx-btn sm" disabled={busy} onClick={() => change(() => setPrompt(""))}>清空对话</button>
    </div>
    <small>仅发送文本和本页对话记录，使用本机当前账号，可能消耗额度或产生费用。更换模型或离开页面会清空对话。</small>
    {history.map((turn, i) => <div key={i} className="lx-turn"><p>{turn.question}</p>
      <b>{turn.label}</b><p>{turn.answer}</p></div>)}
    <textarea aria-label="本机对话内容" placeholder="输入要分析的文字" rows={5} value={prompt} disabled={busy}
      onChange={e => setPrompt(e.target.value)} />
    <div className="lx-heading">
      {busy ? <button className="dsx-btn sm" onClick={() => controller.current?.abort()}>停止等待</button> :
        <button className="dsx-btn sm primary" disabled={!row.ready || !prompt.trim() || !!stale}
          onClick={() => void send()}>发送到本机</button>}
      {(!row.ready || error) && <span role="alert">{error || row.problem}</span>}
    </div>
  </div>;
}
