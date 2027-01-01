import { useState, type ReactNode } from "react";
import type { ProfitBriefData, ProfitCase } from "../../../api/automation";
import { Button, Notice } from "../../../components/ds";
import Icon from "../../../components/Icon";
import "./ProfitBrief.css";

type Source = (entry: ProfitCase) => ReactNode;

function Case({ entry, source }: { entry: ProfitCase; source?: Source }) {
  return <article className="pb-case">
    <header>
      <strong>{entry.title}</strong>
      <small>{entry.repeat && "持续跟进 · "}{entry.shop} · SID {entry.sid} · 父体 {entry.parent}
        {entry.asin && entry.asin !== entry.parent && " · " + entry.asin}</small>
    </header>
    <p>{entry.summary}</p>
    <dl>
      {entry.next && <div><dt>建议</dt><dd>{entry.next}</dd></div>}
      {entry.risk && <div><dt>影响和风险</dt><dd>{entry.risk}</dd></div>}
      {entry.review && <div><dt>复查</dt><dd>{entry.review}</dd></div>}
    </dl>
    {!!entry.evidence.length && <ul>{entry.evidence.map((e, i) => <li key={i}>{e}</li>)}</ul>}
    {source?.(entry)}
  </article>;
}

function Cases({ label, entries, source }: { label: string; entries: ProfitCase[]; source?: Source }) {
  const [limit, setLimit] = useState(4);
  const [expanded, setExpanded] = useState(false);
  const [query, setQuery] = useState("");
  if (!entries.length) return null;
  const term = query.trim().toLowerCase();
  const shown = term ? entries.filter(e => [e.title, e.shop, e.sid, e.asin, e.parent, e.summary, e.next, ...e.evidence]
    .join(" ").toLowerCase().includes(term)) : entries;
  return <details className="pb-list" onToggle={e => setExpanded(e.currentTarget.open)}>
    <summary><Icon name="chev-right" size={16} />{label} · {entries.length} 项</summary>
    {expanded && <>
      {entries.length > 4 && <input type="search" aria-label={"搜索" + label} placeholder="店铺、ASIN 或关键词" value={query}
        onChange={e => { setQuery(e.target.value); setLimit(4); }} />}
      {shown.slice(0, limit).map(entry => <Case key={entry.key} {...{ entry, source }} />)}
      {!shown.length && <p>没有匹配的事项</p>}
      {shown.length > limit && <Button size="sm" onClick={() => setLimit(n => n + 4)}>再看 {Math.min(4, shown.length - limit)} 项</Button>}
    </>}
  </details>;
}

// 只使用原报告保存的结论。旧报告的复查时间是当时记录的计划，不代表当前排程。
export default function ProfitBrief({ brief, source, generatedAt, scheduled }: {
  brief: ProfitBriefData; source?: Source; generatedAt?: number; scheduled?: boolean;
}) {
  const { decisions, tracking, archived, gaps, total, checked, until, next_check } = brief;
  const end = until > 0 ? new Date(until * 1000).toLocaleString("zh-CN", {
    timeZone: "Asia/Shanghai", dateStyle: "short", timeStyle: "short", hour12: false,
  }) : "";
  const expired = !!end && generatedAt !== undefined && until <= generatedAt;
  const next = scheduled && !expired ? next_check : "";
  return <section className="profit-brief" aria-label="经营简报">
    <div className="pb-intro">
      <strong>{decisions.length ? `本期有 ${decisions.length} 件事需要你决定` :
        gaps.length ? checked ? "已核实的事项暂时无需你操作" : "本期数据不足，暂时无法判断" : "本期无需你操作"}</strong>
      <small>只读试用 · {total} 条原始诊断 · 核查 {checked} 个父体</small>
    </div>
    {!!gaps.length && <Notice tone="warn">{gaps[0]}
      {gaps.length > 1 && <details><summary>其他数据缺口 · {gaps.length - 1} 项</summary>
        {gaps.slice(1).map((gap, i) => <p key={i}>{gap}</p>)}</details>}
    </Notice>}
    {decisions.map(entry => <Case key={entry.key} {...{ entry, source }} />)}
    <Cases label="正在跟进" entries={tracking} source={source} />
    <Cases label="已排查" entries={archived} source={source} />
    {(next || end) && <small className="pb-plan">
      {next && <span>复查安排 · {next}</span>}
      {end && <span>{expired ? "试用排程已到期" : "本期试用截止"} {end}（北京时间）</span>}
    </small>}
  </section>;
}
