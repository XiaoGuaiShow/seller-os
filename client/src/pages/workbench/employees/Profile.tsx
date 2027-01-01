import { Suspense, useCallback, useEffect, useState } from "react";
import { Link, useNavigate } from "react-router-dom";
import { enableStep, getStep, type AutoStep } from "../../../api/automation";
import { useConfirm } from "../../../components/ConfirmDialog";
import { Button, Notice, Skeleton } from "../../../components/ds";
import Icon from "../../../components/Icon";
import { useToast } from "../../../components/toast";
import { accountLocal } from "../../../lib/accountStorage";
import { errText } from "../../../lib/errText";
import { lazyRetry } from "../../../lib/lazyRetry";
import AdPolicy from "../automation/AdPolicy";
import StepPane, { ago, Settings } from "../automation/StepPane";
import { AD, enabled, profile, summary, type Decision, type Member, type Order } from "./team";
import { Face, Identity, Summary } from "./TeamViews";

const Console = lazyRetry(() => import("../Console"));
const panels = [
  ["report", "工作汇报"], ["chat", "交代任务"], ["runs", "执行记录"], ["plan", "工作计划"], ["scope", "权限范围"],
];

function Chat({ m, prompt }: { m: Member; prompt: string }) {
  const key = "employees.session." + m.id;
  const [session, setSession] = useState(() => {
    try { return prompt ? "" : accountLocal.getItem(key) || ""; } catch { return ""; }
  });
  const [reset, setReset] = useState(0);
  const remember = useCallback((id: string) => {
    setSession(id);
    try {
      if (id) accountLocal.setItem(key, id);
      else accountLocal.removeItem(key);
    } catch { /* 浏览器禁用本地存储时不影响当前对话 */ }
  }, [key]);
  const brief = {
    role: "你是" + m.title + "。" + m.job + " 本次只分析并给出依据，不执行写入。关联任务为「" + m.step.name + "」。",
    draft: reset ? "" : prompt,
  };
  return <section className="em-panel em-chat">
    <div className="em-heading"><span>{m.short} · 主机只读会话</span>
      {session && <Button size="sm" icon="plus" onClick={() => { remember(""); setReset(n => n + 1); }}>新会话</Button>}</div>
    <Suspense fallback={<Skeleton rows={4} />}>
      <Console embedded sessionId={session} employeeBrief={brief} resetSignal={reset} onSessionChange={remember} />
    </Suspense>
  </section>;
}

function Schedule({ m, reload }: { m: Member; reload: () => Promise<void> }) {
  const [step, setStep] = useState<AutoStep>();
  const [error, setError] = useState("");
  const navigate = useNavigate();
  useEffect(() => {
    let live = true;
    getStep(m.id).then(s => {
      if (!live) return;
      if (s?.id === m.id) setStep(s);
      else setError("读取的工作计划与当前岗位不一致，请重新进入。");
    })
      .catch(e => { if (live) setError(errText(e, "工作计划未能加载")); });
    return () => { live = false; };
  }, [m.id]);
  if (error) return <Notice tone="bad">{error}</Notice>;
  if (!step) return <Skeleton rows={3} />;
  return <div className="em-panel"><h3>{step.name}</h3><p>{step.state_word} · {step.when}</p>
    {step.blocked && <Notice tone="warn">{step.blocked}</Notice>}
    <Settings s={step} onSaved={d => { setStep(d); void reload(); }} onClose={() => navigate(profile(m))} />
  </div>;
}

export function Profile({ m, panel, rows, orders, reload, initialPrompt = "" }: {
  m: Member; panel: string; initialPrompt?: string; rows: Decision[]; orders: Order[]; reload: () => Promise<void>;
}) {
  const s = m.step;
  const navigate = useNavigate();
  const confirm = useConfirm();
  const notify = useToast();
  const [busy, setBusy] = useState(false);
  const [prompt, setPrompt] = useState(initialPrompt);
  const [draft, setDraft] = useState("");
  const tab = panels.some(p => p[0] === panel) ? panel : "report";
  useEffect(() => { if (tab !== "chat") setPrompt(""); }, [tab]);
  const todo = rows.find(r => r.member?.id === m.id && r.order);
  const on = enabled(s);
  const change = async () => {
    if (busy) return;
    const action = on ? "暂停计划" : "启用计划";
    if (!await confirm({ title: action, confirmText: action, message: on
      ? "将暂停主机计划「" + s.name + "」。已运行的工作和已有工单不受影响。"
      : "将启用主机计划「" + s.name + "」，" + s.when + " 运行。可能使用模型及数据额度。" })) return;
    setBusy(true);
    try {
      const latest = await getStep(m.id);
      if (latest.id !== m.id || latest.when !== s.when || latest.state !== s.state || !latest.toggle)
        throw new Error("计划已变化，请刷新后重新核对。");
      const updated = await enableStep(m.id, !on);
      if (updated.id !== m.id || enabled(updated) === on) throw new Error("计划状态未确认，请刷新核实。");
      notify("success", on ? "计划已暂停" : "计划已启用");
    } catch (e) { notify("error", errText(e, "请核对当前计划状态")); }
    finally { await reload(); setBusy(false); }
  };
  const chat = () => {
    if (!draft.trim()) return;
    setPrompt(draft.trim()); setDraft(""); navigate(profile(m, "chat"));
  };
  return <>
    <div className="em-heading em-profile em-panel">
      <Identity m={m} orders={orders} />
      <div className="em-tools">
        <Button icon="settings" onClick={() => navigate(profile(m, m.id === AD ? "scope" : "plan"))}>岗位设置</Button>
        {s.toggle && <Button disabled={busy || (!on && !!s.blocked)} onClick={() => void change()}>{on ? "暂停计划" : "启用计划"}</Button>}
      </div>
    </div>
    <nav className="em-tabs" aria-label="员工工作区">{panels.map(([id, title]) =>
      <Link className="em-tab" key={id} to={profile(m, id)} aria-current={id === tab ? "page" : undefined}>{title}</Link>)}</nav>
    {tab === "runs" ? <div className="auto"><StepPane base={s} isAdmin reload={reload} onBack={() => navigate(profile(m))} /></div> :
      <div className="em-layout em-detail">
        {tab === "chat" ? <Chat m={m} prompt={prompt} /> :
          tab === "plan" ? <Schedule m={m} reload={reload} /> :
          tab === "scope" ? <div className="em-panel">
            <h3>权限范围</h3><p>岗位沟通使用主机只读会话，工作计划沿用「{s.name}」的连接与授权。</p>
            {m.id === AD ? <><Notice tone="warn">以下是主机广告共享设置，保存会影响其他领星广告任务。</Notice>
              <AdPolicy onSaved={() => { void reload(); navigate(profile(m)); }} /></> :
              <><p>{s.desc}</p><p>此岗位没有独立的店铺写入开关。计划状态和报告可在执行记录中核对。</p>
                <Link to={profile(m, "runs")}>查看任务详情 →</Link></>}
          </div> :
          <div className="em-panel em-brief">
            <div className="em-heading"><h3>最近工作</h3><small>{s.last?.at ? ago(s.last.at) : s.running ? "正在执行" : "暂无运行记录"}</small></div>
            <div className="em-message"><Face member={m} /><div>{summary(m)}</div></div>
            {todo && <Summary row={todo} />}
            <Link to={profile(m, "runs")} className="em-link">查看报告与执行记录 <Icon name="arrow-right" size={16} /></Link>
            <div className="em-compose">
              <textarea value={draft} maxLength={3200} rows={3} onChange={e => setDraft(e.target.value)}
                aria-label="给专员交代任务" placeholder="给专员交代任务…" />
              <div><small>在只读会话中确认发送</small><Button kind="primary" icon="arrow-right" disabled={!draft.trim()} onClick={chat}>打开会话</Button></div>
            </div>
          </div>}
        <aside className="em-panel em-rail">
          <h3><Icon name="goal" /> 岗位职责</h3><p>{m.job}</p><hr />
          <h3><Icon name="schedule" /> 工作计划</h3>
          <p>{s.name}</p><div className="em-heading"><span>{s.when}</span><small>{s.state_word}</small></div>
          <hr /><h3><Icon name="mode-ask" /> 权限范围</h3>
          <div className="em-heading"><span>岗位会话</span><span>只读</span></div>
          {m.id === AD && <div className="em-heading"><span>广告调整</span><em>逐项确认</em></div>}
          <Link to={profile(m, "scope")} className="em-link">查看权限 <Icon name="arrow-right" size={15} /></Link>
        </aside>
      </div>}
  </>;
}
