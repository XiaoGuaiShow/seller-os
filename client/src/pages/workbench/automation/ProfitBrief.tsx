import { useState, type ReactNode } from "react";
import type { ProfitBriefData, ProfitCase } from "../../../api/automation";
import { Button, Notice } from "../../../components/ds";
import Icon from "../../../components/Icon";
import "./ProfitBrief.css";

type Source = (entry: ProfitCase) => ReactNode;

const beijingTime = (ms: number) => new Date(ms).toLocaleString("zh-CN", {
  timeZone: "Asia/Shanghai", dateStyle: "short", timeStyle: "short", hour12: false,
});
const statusLabels = {
  complete: "大模型研判完成",
  partial: "大模型研判部分完成",
  unavailable: "大模型研判不可用，保留规则判断",
  skipped: "本期未调用大模型",
};

function Analysis({ analysis }: Pick<ProfitBriefData, "analysis">) {
  if (!analysis) return <small>本报告仅有规则判断，未附大模型研判记录。</small>;
  const { status, message, model, calls, limit, reads, at } = analysis;
  const time = Date.parse(at);
  return <details className="pb-analysis">
    <summary>{statusLabels[status]}{message && " · " + message}</summary>
    <span>{model && model + " · "}模型调用 {calls}/{limit} 次 · 只读查证 {reads} 次
      {Number.isFinite(time) && " · " + beijingTime(time) + "（北京时间）"}</span>
  </details>;
}

function Rules({ entry }: { entry: ProfitCase }) {
  return <>
    <p>{entry.summary}</p>
    <dl>
      {entry.next && <div><dt>建议</dt><dd>{entry.next}</dd></div>}
      {entry.risk && <div><dt>影响和风险</dt><dd>{entry.risk}</dd></div>}
      {entry.review && <div><dt>复查</dt><dd>{entry.review}</dd></div>}
    </dl>
    {!!entry.evidence.length && <ul>{entry.evidence.map((e, i) => <li key={i}>{e}</li>)}</ul>}
  </>;
}

function Case({ entry, source }: { entry: ProfitCase; source?: Source }) {
  const { judgment } = entry;
  return <article className="pb-case">
    <header>
      <strong>{entry.title}</strong>
      <small>{!judgment && "规则判断 · "}{entry.repeat && "持续跟进 · "}{entry.shop} · SID {entry.sid} · 父体 {entry.parent}
        {entry.asin && entry.asin !== entry.parent && " · " + entry.asin}</small>
    </header>
    {judgment ? <>
      <dl>
        <div><dt>大模型判断</dt><dd>{judgment.finding}</dd></div>
        <div><dt>建议</dt><dd>{judgment.advice}</dd></div>
        <div><dt>风险</dt><dd>{judgment.risk}</dd></div>
        <div><dt>复查</dt><dd>{judgment.review}</dd></div>
      </dl>
      <details className="pb-basis">
        <summary>查看引用依据与规则判断</summary>
        <strong>大模型引用依据</strong>
        <ul>{judgment.sources.map((s, i) => <li key={i}>{s}</li>)}</ul>
        <strong>规则判断与原始证据</strong>
        <Rules entry={entry} />
      </details>
    </> : <Rules entry={entry} />}
    {source?.(entry)}
  </article>;
}

function Cases({ label, entries, source, preview }: {
  label: string; entries: ProfitCase[]; source?: Source; preview?: boolean;
}) {
  const [limit, setLimit] = useState(4);
  const [expanded, setExpanded] = useState(false);
  const [query, setQuery] = useState("");
  if (!entries.length) return null;
  const term = query.trim().toLowerCase();
  const first = entries[0];
  const shown = term ? entries.filter(e => [e.title, e.shop, e.sid, e.asin, e.parent, e.summary, e.next, ...e.evidence,
    e.judgment?.finding, e.judgment?.advice, e.judgment?.risk, e.judgment?.review, ...(e.judgment?.sources ?? [])]
    .join(" ").toLowerCase().includes(term)) : entries;
  return <details className="pb-list" onToggle={e => setExpanded(e.currentTarget.open)}>
    <summary><Icon name="chev-right" size={16} /><span>{label} · {entries.length} 项
      {preview && !expanded && first.judgment && <small className="pb-preview">
        大模型判断 · {first.shop} · SID {first.sid} · {first.parent} · {first.judgment.finding}
      </small>}
    </span></summary>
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
  // 仅在跟进组内优先展示已研判的商品，保留原有决策和复查归属。
  const following = [...tracking].sort((a, b) => Number(!!b.judgment) - Number(!!a.judgment));
  const end = until > 0 ? beijingTime(until * 1000) : "";
  const expired = !!end && generatedAt !== undefined && until <= generatedAt;
  const next = scheduled && !expired ? next_check : "";
  return <section className="profit-brief" aria-label="经营简报">
    <div className="pb-intro">
      <strong>{decisions.length ? `本期有 ${decisions.length} 件事需要你决定` :
        gaps.length ? checked ? "已核实的事项暂时无需你操作" : "本期数据不足，暂时无法判断" : "本期无需你操作"}</strong>
      <small>只读试用 · {total} 条原始诊断 · 核查 {checked} 个父体</small>
    </div>
    <Analysis analysis={brief.analysis} />
    {!!gaps.length && <Notice tone="warn">{gaps[0]}
      {gaps.length > 1 && <details><summary>其他数据缺口 · {gaps.length - 1} 项</summary>
        {gaps.slice(1).map((gap, i) => <p key={i}>{gap}</p>)}</details>}
    </Notice>}
    {decisions.map(entry => <Case key={entry.key} {...{ entry, source }} />)}
    <Cases label="正在跟进" entries={following} source={source} preview={decisions.length < 3} />
    <Cases label="已排查" entries={archived} source={source} />
    {(next || end) && <small className="pb-plan">
      {next && <span>复查安排 · {next}</span>}
      {end && <span>{expired ? "试用排程已到期" : "本期试用截止"} {end}（北京时间）</span>}
    </small>}
  </section>;
}
