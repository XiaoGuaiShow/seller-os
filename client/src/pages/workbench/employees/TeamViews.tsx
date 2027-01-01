import { useState } from "react";
import { Link, useNavigate } from "react-router-dom";
import Icon from "../../../components/Icon";
import { Button, EmptyState } from "../../../components/ds";
import { ago } from "../automation/StepPane";
import {
  AD, adjustment, enabled, money, owned, profile, statusOf, summary, tab,
  type Decision, type Member, type Order,
} from "./team";

export function Face({ member }: { member?: Member }) {
  if (!member || member.seat > 3) return <span className="em-face em-other" aria-hidden="true">
    <Icon name={!member ? "approval" : member.seat === 4 ? "market" : member.seat === 5 ? "store" : "analysis"} size={24} />
  </span>;
  return <span className={"em-face em-face-" + member.seat} aria-hidden="true" />;
}

export function Identity({ m, orders }: { m: Member; orders: Order[] }) {
  const [status, tone] = statusOf(m, orders);
  return <div className="em-person"><Face member={m} /><div><h3>{m.title}</h3>
    <span className={"em-state " + tone}><i />{status}</span></div></div>;
}

function Actions({ m }: { m: Member }) {
  const navigate = useNavigate();
  return <div className="em-actions">
    <Link to={profile(m)}>查看工作 <Icon name="arrow-right" size={15} /></Link>
    <Button icon="todo" onClick={() => navigate(profile(m, "chat"))}>交代任务</Button>
  </div>;
}

export function Feed({ team, compact = false }: { team: Member[]; compact?: boolean }) {
  const active = team.filter(m => m.step.running || m.step.last)
    .sort((a, b) => Number(b.step.running) - Number(a.step.running) || (b.step.last_at || 0) - (a.step.last_at || 0));
  return <div className={"em-feed" + (compact ? " compact" : "")}>
    {!active.length && <p>还没有可展示的运行记录。</p>}
    {active.map(m => {
      const s = m.step;
      return <Link className="em-event" key={m.id} to={profile(m, "runs")}>
        <Face member={m} />
        <div><div className="em-time">{m.short} · {s.running ? "正在执行" : ago(s.last?.at || s.last_at)}</div>
          <span>{s.running ? s.progress || s.name : s.last?.headline || s.name}</span></div>
      </Link>;
    })}
  </div>;
}

export function Summary({ row }: { row: Decision }) {
  const d = row.order && owned(row.order) ? adjustment(row.order) : null;
  return <div className="em-summary">
    <div className="em-subject"><Icon name={row.status === "待核验" ? "alert" : "flag"} size={17} />{row.title}</div>
    <p>{row.order?.intent?.target_name || row.text}</p>
    {d?.after && <div className="em-change"><strong>{d.before}</strong><Icon name="arrow-right" size={18} />
      <strong>{d.after}</strong>{d.change && <small>{d.change}</small>}</div>}
    <Link className="em-primary" to={tab("decisions") + "&item=" + encodeURIComponent(row.id)}>
      {row.status === "待核验" ? "查看待核验工单" : "查看依据"}
    </Link>
  </div>;
}

type Props = { team: Member[]; rows: Decision[]; orders: Order[]; incomplete: boolean };

export function Team({ team, rows, orders, incomplete }: Props) {
  return <div className="em-layout">
    <div className="em-grid">{team.map(m => {
      const s = m.step;
      const notices = rows.filter(r => r.member === m && r.order);
      return <article key={m.id} className={"em-panel em-member" + (notices.length ? " has-decision" : "")}>
        <Link to={profile(m)}><Identity m={m} orders={orders} /></Link>
        <div className="em-overview">
          <strong title={summary(m)}>{summary(m)}</strong>
          <p>{notices.length ? notices.length + " 张工单待处理" : s.running ? s.name :
            s.last?.at ? "最近运行 · " + ago(s.last.at) : enabled(s) ? s.when : "尚未安排定时工作"}</p>
          {s.running && <div className="em-progress" role="progressbar" aria-label="正在执行" />}
        </div>
        <Actions m={m} />
      </article>;
    })}</div>
    <aside className="em-panel em-rail">
      <Link to={tab("decisions")} className="em-heading"><h3>待我决策 {!incomplete && <em>{rows.length}</em>}</h3><Icon name="chev-right" /></Link>
      {rows[0] ? <Summary row={rows[0]} /> : <p>{incomplete ? "广告工单状态未核实" : "当前没有待处理事项。"}</p>}
      <hr /><h3>团队动态</h3><Feed team={team} compact />
    </aside>
  </div>;
}

export function Office({ team, rows, orders }: Props) {
  const [id, setId] = useState(AD);
  const member = team.find(m => m.id === id) || team[0];
  const row = rows.find(r => r.member === member);
  return <div className="em-layout em-office">
    <div className="em-studio">
      <div className="em-floor" role="group" aria-label="选择员工工位">
        {team.filter(m => m.seat < 4).map(m => {
          const [status, tone] = statusOf(m, orders);
          return <button key={m.id} aria-label={m.short + " · " + status} aria-pressed={member.id === m.id}
            className={"em-seat em-seat-" + m.seat + " " + tone} onClick={() => setId(m.id)}>
            <i />{m.short}
          </button>;
        })}
      </div>
    </div>
    <aside className="em-panel em-rail">
      <Identity m={member} orders={orders} /><p>{summary(member)}</p>
      {row && <Summary row={row} />}
      <div className="em-clock"><Icon name="schedule" />{enabled(member.step) ? member.step.when : "定时工作未启用"}</div>
      <Actions m={member} />
      {team.length > 4 && <><hr /><h3>其他岗位</h3>{team.filter(m => m.seat > 3).map(m =>
        <button className="em-extra" key={m.id} aria-pressed={m === member} onClick={() => setId(m.id)}>{m.title}</button>)}</>}
    </aside>
  </div>;
}

function Evidence({ order }: { order: Order }) {
  const basis = order.intent?.specialist;
  if (!basis) return null;
  const { owner, family, metric } = basis;
  const d = adjustment(order);
  return <>
    {d.after && <div className="em-amounts">
      <div>当前值<strong>{d.before}</strong></div><Icon name="arrow-right" size={24} />
      <div>建议值<strong>{d.after}</strong></div>{d.change && <b>{d.change}</b>}
    </div>}
    <div className="em-heading"><h3>判断依据</h3><small>{basis.start} 至 {basis.end}</small></div>
    <dl className="em-facts">
      <div><dt>广告花费</dt><dd>{money(metric?.spend, owner?.currency)}</dd></div>
      <div><dt>归因销售额</dt><dd>{money(metric?.sales, owner?.currency)}</dd></div>
      <div><dt>父体预估毛利</dt><dd className={(family?.profit ?? 0) < 0 ? "bad" : ""}>{money(family?.profit, family?.currency)}</dd></div>
    </dl>
  </>;
}

export function Decisions({ rows, item, incomplete }: { rows: Decision[]; item: string; incomplete: boolean }) {
  const [search, setSearch] = useState("");
  const filtered = rows.filter(r => [r.title, r.by, r.order?.intent?.target_name, r.order?.id, r.text]
    .join(" ").toLowerCase().includes(search.trim().toLowerCase()));
  const current = filtered.find(r => r.id === item) || (item && !search ? undefined : filtered[0]);
  const order = current?.order;
  const verify = current?.status === "待核验";
  return <div className="em-queue">
    <div className="em-panel em-requests">
      <label><Icon name="search" /><input type="search" aria-label="搜索工作事项" placeholder="搜索工作事项" value={search}
        onChange={e => setSearch(e.target.value)} /></label>
      {filtered.map(row => <Link key={row.id} aria-current={current === row ? "page" : undefined}
        to={tab("decisions") + "&item=" + encodeURIComponent(row.id)} replace>
        <Face member={row.member} /><div><strong>{row.title}</strong><small>{row.by}</small></div><em>{row.status}</em>
      </Link>)}
      {!filtered.length && <p>{incomplete ? "广告工单状态未核实" : search ? "没有匹配的事项" : "暂无待办"}</p>}
    </div>
    {current ? <article className="em-panel em-choice" key={current.id}>
      <div className="em-person"><Face member={current.member} /><div><strong>{current.by}</strong>
        {order && <small>工单 {order.id} · {new Date(order.created_at).toLocaleString("zh-CN")}</small>}</div></div>
      <h2>{current.title} <em>{current.status}</em></h2>
      {order && <><p>店铺 SID {order.intent?.sid ?? "待核实"} · {order.intent?.target_name || order.intent?.target_id}</p>
        {owned(order) && <Evidence order={order} />}</>}
      <p className="em-reason">{current.text}</p>
      <footer><span><Icon name="mode-ask" size={16} />{verify ? "先核实领星回执，请勿重复提交" : order ? "在原工单预览、驳回或逐项确认" : "查看原始记录后处理"}</span>
        <Link className="em-primary" to={current.to}>{verify ? "核对回执" : order ? "进入审批" : "查看详情"} <Icon name="arrow-right" size={16} /></Link></footer>
    </article> : <div className="em-panel"><EmptyState icon="todo" title={incomplete ? "待办列表不完整，请刷新后核对" : item && !search ? "该事项已不在待办中" : search ? "未找到相关事项" : "暂无待处理事项"} /></div>}
  </div>;
}
