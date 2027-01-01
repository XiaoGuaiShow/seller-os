import { useCallback, useEffect, useRef, useState } from "react";
import { Link, useNavigate, useSearchParams } from "react-router-dom";
import { getAutomation, type AutoOverview } from "../../../api/automation";
import { listTickets } from "../../../api/lingxing";
import { useAuth } from "../../../App";
import { Button, EmptyState, Notice, Skeleton } from "../../../components/ds";
import Icon from "../../../components/Icon";
import { ToastProvider, useToast } from "../../../components/toast";
import { accountLocal } from "../../../lib/accountStorage";
import { errText } from "../../../lib/errText";
import { AD, members, profile, queue, readRoster, storageKey, tab, type Member, type Order } from "./team";
import { Decisions, Face, Feed, Identity, Office, Team } from "./TeamViews";
import { Profile } from "./Profile";
import { ProfitDesk } from "./ProfitDesk";
import "./employees.css";

const views = [["desk", "经营助理"], ["team", "我的团队"], ["decisions", "待我决策"], ["office", "虚拟办公室"], ["history", "工作记录"], ["scope", "岗位权限"]];

function Roster({ available, extra, onSave }: {
  available: Member[]; extra: string[]; onSave: (next: string[]) => void;
}) {
  const dialog = useRef<HTMLDialogElement>(null);
  const [selection, setSelection] = useState(extra);
  const notify = useToast();
  const save = () => {
    try {
      accountLocal.setItem(storageKey, JSON.stringify(selection));
      if (accountLocal.getItem(storageKey) !== JSON.stringify(selection)) throw new Error();
      onSave(selection); dialog.current?.close();
    } catch { notify("error", "浏览器无法保存团队偏好，请检查本地存储权限。"); }
  };
  return <>
    <Button kind="primary" icon="plus" onClick={() => { setSelection(extra); dialog.current?.showModal(); }}>添加员工</Button>
    <dialog ref={dialog} className="em-dialog em-panel" aria-label="添加员工">
      <div className="em-heading"><h3>管理扩展岗位</h3><Button icon="close" kind="ghost" aria-label="关闭" onClick={() => dialog.current?.close()} /></div>
      <p>从已有任务添加岗位。只调整本机当前账号的团队展示，不会启停工作计划。</p>
      {available.map(m =>
        <label key={m.id}><Face member={m} /><span><strong>{m.title}</strong><small>{m.step.name} · {m.step.state_word}</small></span>
          <input type="checkbox" checked={selection.includes(m.id)} onChange={e => setSelection(e.target.checked
            ? [...selection, m.id] : selection.filter(id => id !== m.id))} /></label>)}
      {!available.length && <p>暂无可添加的岗位。</p>}
      <div className="em-tools"><Button onClick={() => dialog.current?.close()}>取消</Button>
        <Button kind="primary" onClick={save}>保存团队</Button></div>
    </dialog>
  </>;
}

function Center() {
  const [params] = useSearchParams();
  const navigate = useNavigate();
  // 调查草稿只传给本次进入的会话，不把经营证据放入 URL 或历史记录。
  const [brief, setBrief] = useState("");
  const [refresh, setRefresh] = useState(0);
  const [data, setData] = useState<AutoOverview>();
  const [orders, setOrders] = useState<Order[]>([]);
  const [error, setError] = useState("");
  const [ticketError, setTicketError] = useState("");
  const [extra, setExtra] = useState(readRoster);
  const nonce = useRef(0);
  const [loading, setLoading] = useState(false);
  const load = useCallback(async (force = true) => {
    const request = ++nonce.current;
    setLoading(true);
    const [a, b] = await Promise.allSettled([getAutomation(force), listTickets<Order>()]);
    if (request !== nonce.current) return;
    setLoading(false);
    if (a.status === "fulfilled" && Array.isArray(a.value.steps) && a.value.header) {
      setData(a.value); setError("");
    } else setError(a.status === "rejected" ? errText(a.reason, "读取团队失败") : "岗位列表不完整");
    if (b.status === "fulfilled" && Array.isArray(b.value)) {
      setOrders(b.value); setTicketError("");
    } else {
      setOrders([]); setTicketError(b.status === "rejected" ? errText(b.reason, "读取广告工单失败") : "工单列表不完整");
    }
  }, []);
  useEffect(() => {
    void load(false);
    const visible = () => { if (!document.hidden) void load(); };
    document.addEventListener("visibilitychange", visible);
    return () => { ++nonce.current; document.removeEventListener("visibilitychange", visible); };
  }, [load]);
  const running = !!data?.header.running_count;
  useEffect(() => {
    if (loading) return;
    const t = window.setInterval(() => { if (!document.hidden) void load(running); }, running ? 6000 : 30000);
    return () => window.clearInterval(t);
  }, [load, running, loading]);
  const all = data ? members(data) : [];
  const team = all.filter(m => m.seat < 4 || extra.includes(m.id));
  const selected = params.get("member");
  const member = team.find(m => m.id === selected);
  const specialist = team.find(m => m.id === AD);
  const fromDesk = params.get("from") === "desk";
  useEffect(() => { if (selected) setBrief(""); }, [selected]);
  const rows = data ? queue(team, orders, data.header) : [];
  const current = views.find(v => v[0] === params.get("tab"))?.[0] || "desk";
  const props = { team, rows, orders, incomplete: !!ticketError };

  return <main className="em-page dsx-enter">
    <header className="em-heading em-head">
      {selected ? <Link className="em-link" to={fromDesk ? "/employees" : tab("team")}><Icon name="chev-left" size={16} /> AI 员工 / {fromDesk ? "经营助理" : "我的团队"}</Link> : <h1>AI 员工</h1>}
      <div className="em-tools">
        <Button icon="regenerate" disabled={loading} aria-label="刷新团队" title="刷新团队" onClick={() => { setRefresh(n => n + 1); void load(); }} />
        {!selected && current === "team" && !!data && <Roster available={all.filter(m => m.seat >= 4)} extra={extra} onSave={setExtra} />}
      </div>
    </header>
    {error && <Notice tone="bad" action={<Button onClick={() => void load()}>重试</Button>}>{error}</Notice>}
    {ticketError && <Notice tone="warn">广告工单暂不可用，待办可能不全。{ticketError}</Notice>}
    {!data && !error && <Skeleton rows={5} />}
    {data && !error && (selected ? member
      ? <Profile key={member.id} m={member} initialPrompt={fromDesk && member.id === AD ? brief : ""} panel={params.get("panel") || ""} rows={rows} orders={orders} reload={load} />
      : <Notice tone="warn">该岗位不在当前团队中，请返回我的团队核对。</Notice> : <>
      <nav aria-label="员工管理" className="em-tabs">{views.map(([id, label]) => (
        <Link className="em-tab" key={id} aria-current={id === current ? "page" : undefined} to={id === "desk" ? "/employees" : tab(id)}>
          {label}{id === "decisions" && !ticketError && !!rows.length && <em>{rows.length}</em>}
        </Link>))}</nav>
      {current === "decisions" ? <Decisions rows={rows} incomplete={!!ticketError} item={params.get("item") || ""} /> :
        !team.length ? <EmptyState title="暂无可用岗位" desc="请检查主机自动化任务。" /> :
        current === "desk" ? <ProfitDesk {...props} specialist={specialist} generatedAt={data.generated_at} refresh={refresh}
          investigate={text => {
            if (!specialist) return;
            setBrief(text); navigate(profile(specialist, "chat") + "&from=desk");
          }} /> :
        current === "office" ? <Office {...props} /> :
        current === "history" ? <div className="em-panel"><h3>各岗位最近工作</h3><Feed team={team} /></div> :
        current === "scope" ? <div className="em-panel em-permissions">{team.map(m =>
          <Link key={m.id} to={profile(m, "scope")}><Identity m={m} orders={orders} />
            <p>{m.job}</p><span>查看权限 <Icon name="chev-right" size={14} /></span></Link>)}</div> :
        <Team {...props} />}
    </>)}
  </main>;
}

export default function Employees() {
  const { role } = useAuth();
  return role === "admin" ? <ToastProvider><Center /></ToastProvider> : null;
}
