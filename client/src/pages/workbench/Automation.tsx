/**
 * 自动化：左边一列环节、直接写着各自的结论；右边是选中那个的完整报告。
 *
 * 原来是一墙卡片，卡片上只有「完成 1 · 待人工 0」，结论要点开、再点开、还只有前 300 字。
 * 现在打开就看得到每个环节这次说了什么，默认选中最该看的那个。
 */
import { Suspense, useCallback, useEffect, useMemo, useState } from "react";
import { lazyRetry } from "../../lib/lazyRetry";
import { Link, useSearchParams } from "react-router-dom";
import { getAutomation, type AutoOverview, type AutoStep } from "../../api/automation";
import { Button, Card, EmptyState, MetaItem, Notice, PageHeader, Skeleton } from "../../components/ds";
import Icon from "../../components/Icon";
import { ToastProvider } from "../../components/toast";
import { errText } from "../../lib/errText";
import { useAuth } from "../../App";
import { LingXingProvider } from "./home/lingxingContext";
import StepPane, { ago } from "./automation/StepPane";

const Orders = lazyRetry(() => import("./LingXingOperate"));
const Schedules = lazyRetry(() => import("./Schedules"));

const ON = (s: AutoStep) => s.state !== "off" && s.state !== "stopped";

/** 清单里那一行说什么：在跑说进度；跑过说结论；没启用说它是干什么的。 */
function line(s: AutoStep): string {
  if (s.running) return s.progress || "正在跑";
  if (s.blocked && !ON(s)) return s.blocked;
  if (s.last?.headline) return s.last.headline;
  return s.desc;
}

function Row({ s, on, onClick }: { s: AutoStep; on: boolean; onClick: () => void }) {
  const v = s.last?.verdict;
  const count = s.last?.decision_count ?? (s.last?.new || s.last?.count);
  const mark = s.running ? "run" : v || (ON(s) ? "idle" : "off");
  const said = !s.running && !!s.last?.headline;
  return (
    <button type="button" className={"auto-row" + (on ? " on" : "") + (ON(s) ? "" : " is-off")} aria-current={on} onClick={onClick}>
      <i className={"auto-dot is-" + mark} />
      <span className="auto-row-main">
        <span className="auto-row-hd">
          <b>{s.name}</b>
          <em>{said && !s.last?.live ? ago(s.last!.at) : ON(s) ? s.when : s.state === "stopped" ? "已停用" : ""}</em>
        </span>
        <span className={"auto-row-line" + (said ? " said" : "") + (v === "error" && !s.running ? " bad" : "")}>{line(s)}</span>
      </span>
      {v === "act" && !s.running && !!count && <span className="auto-n">{count}</span>}
    </button>
  );
}

function pick(steps: AutoStep[]): string {
  const rank = (s: AutoStep) => (s.running && s.lane !== "sync" ? 0 : s.last?.verdict === "act" ? 1 : s.state === "error" ? 2 : s.last ? 3 : ON(s) ? 4 : s.blocked ? 9 : 6);
  return [...steps].sort((a, b) => rank(a) - rank(b) || (b.last?.at || 0) - (a.last?.at || 0))[0]?.id || "";
}

function AutomationInner() {
  const { role, permissions } = useAuth();
  const personalSchedules = permissions.includes("schedules");
  const isAdmin = role === "admin";
  const [data, setData] = useState<AutoOverview | null>(null);
  const [err, setErr] = useState("");
  const [params, setParams] = useSearchParams();
  const want = params.get("step") || "";
  const tickets = isAdmin && want === "ad_tickets";
  const focus = params.get("focus") || "";
  const writing = !tickets && isAdmin && params.get("new") === "1";
  const taskId = want.startsWith("task:") ? want.slice(5) : "";
  const account = personalSchedules && (!isAdmin || (!writing && (want === "account" || /^(text|biz)-/.test(taskId))));
  const [auto, setAuto] = useState("");

  const load = useCallback(async (force = false) => {
    if (!isAdmin) return;
    try {
      const d = await getAutomation(force);
      setData(d); setErr("");
      setAuto((x) => x || pick(d.steps));
    } catch (e) { setErr(errText(e, "读不到自动化状态")); }
  }, [isAdmin]);

  const busy = !!data?.header.running_count;
  useEffect(() => { void load(); }, [load]);
  useEffect(() => {
    if (!isAdmin) return;
    const t = window.setInterval(() => { if (document.visibilityState === "visible") void load(busy); }, busy ? 4000 : 30000);
    return () => window.clearInterval(t);
  }, [load, busy, isAdmin]);

  const set = (next: Record<string, string>) => {
    const p = new URLSearchParams();
    for (const [k, v] of Object.entries(next)) if (v) p.set(k, v);
    setParams(p, { replace: true });
  };

  const lanes = useMemo(() => {
    const by: Record<string, AutoStep[]> = {};
    for (const s of data?.steps || []) (by[s.lane] ||= []).push(s);
    return by;
  }, [data]);

  const h = data?.header;
  const cur = account ? undefined : data?.steps.find((s) => s.id === (want || auto));
  const templateNames = data?.steps.filter((s) => s.kind === "schedule").map((s) => s.name);
  const waiting = h?.pending_by?.mail && !h?.pending_by?.approvals && !h?.pending_by?.tickets ? "/inbox" : h?.pending_by?.tickets && !h?.pending_by?.approvals ? "/automation?step=ad_tickets" : "/approvals";

  return (
    <div className={"auto dsx-enter" + (want || writing ? " has-pick" : "") + (isAdmin ? " host-auto" : "")}>
      <PageHeader title="自动化"
        meta={h && <>
          <MetaItem>启用 {h.enabled} 项</MetaItem>
          {h.act > 0 && <MetaItem tone="warn">{h.act} 项有事要处理</MetaItem>}
          {h.running_count > 0 && <MetaItem tone="good">{h.running_count} 项正在跑</MetaItem>}
          {h.pending > 0 && <MetaItem><Link to={waiting}>等你点头 {h.pending}</Link></MetaItem>}
        </>}
        actions={isAdmin && <Button icon="plus" onClick={() => set({ new: "1" })}>主机自定义任务</Button>} />
      {err && <Notice tone="warn" action={<Button size="sm" onClick={() => void load()}>重试</Button>}>{err}</Notice>}

      <div className="auto-split">
        <nav className="auto-list" aria-label="环节">
          {personalSchedules && <section>
            <button type="button" className={"auto-row" + (account ? " on" : "")} aria-current={account}
              onClick={() => set({ step: "account" })}>
              <Icon name="schedule" size={16} />
              <span className="auto-row-main"><span className="auto-row-hd"><b>个人计划</b></span></span>
            </button>
          </section>}
          {isAdmin && (
            <section>
              <button type="button" className={"auto-row" + (tickets ? " on" : "")} aria-current={tickets}
                onClick={() => set({ step: "ad_tickets" })}>
                <Icon name="todo" size={16} />
                <span className="auto-row-main"><span className="auto-row-hd"><b>主机广告审批</b></span></span>
                {!!h?.pending_by?.tickets && <span className="auto-n">{h.pending_by.tickets}</span>}
              </button>
            </section>
          )}
          {isAdmin && !data && !err && <Card><Skeleton rows={4} /></Card>}
          {data?.lanes.map((l) => {
            const rows = lanes[l.id] || [];
            if (!rows.length) return null;
            return (
              <section key={l.id}>
                <h3>主机 · {l.name}</h3>
                {rows.map((s) => <Row key={s.id} s={s} on={!writing && cur?.id === s.id} onClick={() => set({ step: s.id })} />)}
              </section>
            );
          })}
        </nav>
        <div className="auto-detail">
          {tickets ? (
            <div className="auto-pane ad-approval">
              <header className="auto-pane-hd">
                <button type="button" className="auto-back" onClick={() => set({})} aria-label="返回清单"><Icon name="chev-down" size={16} /></button>
                <div className="auto-pane-t"><h2>主机广告审批</h2><p>查看复核依据，逐项确认或驳回，执行后核对领星回执。</p></div>
                <Button size="sm" onClick={() => set({ step: "lx_advisory" })}>回到专员报告</Button>
              </header>
              <Suspense fallback={<Skeleton rows={4} />}>
                <LingXingProvider needsSellers>
                  <Orders approvalOnly onSelect={id => set({ step: "ad_tickets", focus: id })}
                          focusTicket={/^[A-Za-z0-9_-]{1,64}$/.test(focus) ? focus : undefined} />
                </LingXingProvider>
              </Suspense>
            </div>
          ) : account ? (
            <div className="auto-pane">
              {isAdmin && <button type="button" className="auto-back" onClick={() => set({})} aria-label="返回清单"><Icon name="chev-down" size={16} /></button>}
              <Suspense fallback={<Skeleton rows={4} />}>
                <Schedules key={"personal:" + taskId} scope="personal" taskId={taskId} />
              </Suspense>
            </div>
          ) : writing && data ? (
            <div className="auto-pane">
              <header className="auto-pane-hd">
                <button type="button" className="auto-back" onClick={() => set({})} aria-label="返回清单"><Icon name="chev-down" size={16} /></button>
                <div className="auto-pane-t"><h2>主机自定义任务</h2><p>用一句话说要 Agent 定时做什么，到点它自己跑，结论出现在左边。</p></div>
              </header>
              <Suspense fallback={<Skeleton rows={4} />}>
                <Schedules scope="host" exclude={templateNames} onChanged={() => void load(true)} />
              </Suspense>
            </div>
          ) : !data && !err ? <Skeleton rows={4} /> : cur ? (
            <StepPane key={cur.id} base={cur} isAdmin={isAdmin} reload={() => load(true)} onBack={() => set({})} />
          ) : <EmptyState title="选一个环节" />}
        </div>
      </div>
    </div>
  );
}

export default function Automation() {
  return <ToastProvider><AutomationInner /></ToastProvider>;
}
