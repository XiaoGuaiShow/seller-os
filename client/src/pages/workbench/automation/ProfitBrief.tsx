import { useState, type ReactNode } from "react";
import type { ProductLine, ProfitBriefData, ProfitCase, ProfitOutcome } from "../../../api/automation";
import { Button, Notice } from "../../../components/ds";
import Icon from "../../../components/Icon";
import "./ProfitBrief.css";

type Source = (entry: ProfitCase) => ReactNode;

const cadenceLabels = { daily: "每日巡检", weekly: "每周复盘", manual: "手动分析" };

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

function Line({ line }: { line: ProductLine }) {
  const { strategy, units, profit, stock } = line;
  return <details className="pb-line" data-strategy={strategy}>
    <summary>
      <Icon name="chev-right" size={16} />
      <span>
        <span className="pb-line-title">
          <strong>{strategy}</strong><b>{line.category}</b>
          <small>{line.shop} · {line.source === "model" ? "大模型研判" : "规则判断"}</small>
        </span>
        <small className="pb-line-stats">
          <span>近 90 天销量 {units == null ? "待核" : units + " 件"}</span>
          <span>预估毛利 {profit == null ? "待核" : profit.toFixed(2) + " " + line.currency}</span>
          <span>核查时 FBA 可售 {stock == null ? "待核" : stock + " 件"}</span>
          {!!line.gaps.length && <span>有待核项</span>}
        </small>
      </span>
    </summary>
    <div className="pb-basis">
      <small>经营数据截至 {line.end} · SID {line.sid} · 领星分类 {line.category_id} · {line.parents} 个父体 · {line.members} 个子体</small>
      <dl>
        <div><dt>判断理由</dt><dd>{line.rationale}</dd></div>
        {line.counterpoint && <div><dt>反面证据</dt><dd>{line.counterpoint}</dd></div>}
        {!!line.gaps.length && <div><dt>尚待核实</dt><dd>{line.gaps.join("、")}</dd></div>}
        <div><dt>建议</dt><dd>{line.next}</dd></div>
        <div><dt>复查条件</dt><dd>{line.review}</dd></div>
        {line.previous && <div><dt>上期复盘</dt><dd>{line.previous}</dd></div>}
      </dl>
      {!!line.evidence.length && <ul>{line.evidence.map((text, i) => <li key={i}>{text}</li>)}</ul>}
    </div>
  </details>;
}

function ProductLines({ brief }: { brief: ProfitBriefData }) {
  const [query, setQuery] = useState("");
  const [limit, setLimit] = useState(5);
  const [first, ...others] = brief.product_lines ?? [];
  const gaps = brief.line_gaps ?? [];
  if (!first && !gaps.length) return null;
  const term = query.trim().toLowerCase();
  const matches = term ? others.filter(l => [l.shop, l.sid, l.category, l.category_id, l.strategy, l.rationale, l.next,
    l.review, l.counterpoint, l.previous, ...l.evidence, ...l.gaps].join(" ").toLowerCase().includes(term)) : others;
  return <section className="pb-lines" aria-label="产品线经营策略">
    <header>
      <strong>产品线经营策略</strong>
      <small>{first ? "按店铺和领星分类核对 · 只读建议" : "分类依据不足，暂不判断"}</small>
    </header>
    {first && <Line key={first.sid + "/" + first.category_id} line={first} />}
    {!!others.length && <details className="pb-list">
      <summary><Icon name="chev-right" size={16} />其他产品线 · {others.length} 条</summary>
      <input type="search" aria-label="搜索其他产品线" placeholder="店铺、分类、策略或关键词" value={query}
        onChange={e => { setQuery(e.target.value); setLimit(5); }} />
      {matches.slice(0, limit).map(line => <Line key={line.sid + "/" + line.category_id} line={line} />)}
      {!matches.length && <p>没有匹配的产品线</p>}
      {matches.length > limit && <Button size="sm" onClick={() => setLimit(n => n + 5)}>再看 {Math.min(5, matches.length - limit)} 条</Button>}
    </details>}
    {!!gaps.length && <details className="pb-basis">
      <summary>产品线数据缺口 · {gaps.length} 项</summary>
      <ul>{gaps.map((text, i) => <li key={i}>{text}</li>)}</ul>
    </details>}
  </section>;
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

function ModelJudgment({ value }: { value: NonNullable<ProfitCase["judgment"]> }) {
  return <dl>
    <div><dt>大模型判断</dt><dd>{value.finding}</dd></div>
    <div><dt>建议</dt><dd>{value.advice}</dd></div>
    <div><dt>风险</dt><dd>{value.risk}</dd></div>
    <div><dt>复查</dt><dd>{value.review}</dd></div>
  </dl>;
}

function Impact({ entry }: { entry: ProfitCase }) {
  if (!entry.impact && !entry.change) return null;
  return <span className="pb-impact">
    {entry.impact && <span>{entry.impact}</span>}
    {entry.change && <small>{entry.change}</small>}
  </span>;
}

function Case({ entry, source, featured, compact }: { entry: ProfitCase; source?: Source; featured?: boolean; compact?: boolean }) {
  const { judgment, restock } = entry;
  const origin = restock ? restock.source === "model" ? "大模型研判" : "规则判断" : !judgment ? "规则判断" : "";
  return <article className={restock ? "pb-case pb-restock" : "pb-case"}>
    <header>
      {(!compact || restock) && <strong>{restock ? [restock.product, restock.verdict].filter(Boolean).join(" · ") : entry.title}</strong>}
      <small>{origin && origin + " · "}{featured ? "补货跟进 · " : entry.repeat && "持续跟进 · "}{entry.shop} · SID {entry.sid} · 父体 {entry.parent}
        {entry.asin && entry.asin !== entry.parent && " · " + entry.asin}</small>
    </header>
    {!compact && <Impact entry={entry} />}
    {entry.line_context && <p>{entry.line_context}</p>}
    {restock && <>
      <dl>
        <div><dt>判断理由</dt><dd>{restock.rationale}</dd></div>
        {!!restock.gaps.length && <div><dt>尚待核实</dt><dd>{restock.gaps.join("、")}</dd></div>}
        <div><dt>下一步</dt><dd>{restock.next}</dd></div>
        <div><dt>复查条件</dt><dd>{restock.review}</dd></div>
        {restock.previous && <div><dt>上期复盘</dt><dd>{restock.previous}</dd></div>}
      </dl>
      {!!restock.simulation?.length && <details className="pb-basis pb-simulation">
        <summary>查看补货模拟（未执行）</summary>
        <ul>{restock.simulation.map((text, i) => <li key={i}>{text}</li>)}</ul>
      </details>}
    </>}
    {!restock && judgment && <ModelJudgment value={judgment} />}
    {judgment || restock ?
      <details className="pb-basis">
        <summary>查看引用依据与规则判断</summary>
        {!!restock?.evidence.length && <>
          <strong>补货依据</strong>
          <ul>{restock.evidence.map((text, i) => <li key={i}>{text}</li>)}</ul>
        </>}
        {judgment && <>
          {restock && <ModelJudgment value={judgment} />}
          <strong>大模型引用依据</strong>
          <ul>{judgment.sources.map((s, i) => <li key={i}>{s}</li>)}</ul>
        </>}
        <strong>规则判断与原始证据</strong>
        <Rules entry={entry} />
      </details> : <Rules entry={entry} />}
    {source?.(entry)}
  </article>;
}

function Highlights({ entries, source }: { entries: ProfitCase[]; source?: Source }) {
  if (!entries.length) return null;
  return <section className="pb-highlights" aria-label="AI 优先跟进">
    <strong>AI 优先跟进</strong>
    {entries.map(entry => <details className="pb-highlight" key={entry.key}>
      <summary>
        <Icon name="chev-right" size={16} />
        <span>
          <span className="pb-line-title">
            <b>{entry.title}</b>
            <small>{entry.shop} · 父体 {entry.parent}</small>
          </span>
          <Impact entry={entry} />
        </span>
      </summary>
      <Case entry={entry} source={source} compact />
    </details>)}
  </section>;
}

function Outcomes({ entries }: { entries: ProfitOutcome[] }) {
  if (!entries.length) return null;
  return <details className="pb-list pb-outcomes">
    <summary><Icon name="chev-right" size={16} />以往建议复查 · {entries.length} 项</summary>
    <small>前后变化仅供核对。建议是否采纳、实际收益以执行记录和凭证为准。</small>
    {entries.map((row, index) => <article className="pb-basis" key={index}>
      <strong>{row.shop} · 父体 {row.parent}{row.asin && row.asin !== row.parent && " · " + row.asin}</strong>
      <dl>
        <div><dt>当时建议</dt><dd>{row.advice}</dd></div>
        {row.review && <div><dt>复查条件</dt><dd>{row.review}</dd></div>}
        {row.before && <div><dt>当时</dt><dd>{row.before}</dd></div>}
        {row.after && <div><dt>本期</dt><dd>{row.after}</dd></div>}
        <div><dt>复查结果</dt><dd>{row.status}</dd></div>
        {row.feedback && <div><dt>人工反馈</dt><dd>{row.feedback}</dd></div>}
      </dl>
      <small>原报告 {row.run_id}</small>
    </article>)}
  </details>;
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
  const shown = term ? entries.filter(e => [e.title, e.shop, e.sid, e.asin, e.parent, e.summary, e.next, e.impact, e.change, e.line_context, ...e.evidence,
    e.restock?.product, e.restock?.verdict, e.restock?.rationale, e.restock?.next, e.restock?.review, e.restock?.previous,
    ...(e.restock?.gaps ?? []), ...(e.restock?.evidence ?? []), ...(e.restock?.simulation ?? []),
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
  const { cadence, coverage, monitor, outcomes, next_daily } = brief;
  // 新版遵循报告中的经营优先级。补货置顶只用于回放旧报告。
  const visible = new Set(decisions.map(row => row.key));
  const highlights = cadence ? (brief.highlights ?? []).filter(row => !visible.has(row.key)) : [];
  highlights.forEach(row => visible.add(row.key));
  const priority = (e: ProfitCase) => e.restock ? e.restock.source === "model" ? 3 : 2 : e.judgment ? 1 : 0;
  const following = cadence ? tracking.filter(row => !visible.has(row.key)) :
    [...tracking].sort((a, b) => priority(b) - priority(a));
  const featured = !cadence && decisions.length < 3 && following[0]?.restock ? following.shift() : undefined;
  const end = until > 0 ? beijingTime(until * 1000) : "";
  const expired = !!end && generatedAt !== undefined && until <= generatedAt;
  const next = scheduled && !expired ? next_check : "";
  const daily = scheduled && !expired && cadence ? next_daily : "";
  return <section className="profit-brief" aria-label="经营简报">
    <div className="pb-intro">
      <strong>{decisions.length ? `本期有 ${decisions.length} 件事需要你决定` :
        cadence ? !checked && gaps.length ? "本期数据不足，暂时无法判断" : "本期暂无待决策事项" :
        gaps.length ? checked ? "已核实的事项暂时无需你操作" : "本期数据不足，暂时无法判断" : "本期无需你操作"}</strong>
      <small>{cadence && cadenceLabels[cadence] + " · "}只读试用 · {total} 条原始诊断 · 核查 {checked} 个父体</small>
    </div>
    {monitor && <div className="pb-monitor">{monitor}</div>}
    <Analysis analysis={brief.analysis} />
    {!!gaps.length && <Notice tone="warn">{gaps[0]}
      {gaps.length > 1 && <details><summary>其他数据缺口 · {gaps.length - 1} 项</summary>
        {gaps.slice(1).map((gap, i) => <p key={i}>{gap}</p>)}</details>}
    </Notice>}
    {!!coverage?.length && <details className="pb-basis pb-coverage">
      <summary>数据归属与覆盖范围</summary>
      <ul>{coverage.map((text, i) => <li key={i}>{text}</li>)}</ul>
    </details>}
    {decisions.map(entry => <Case key={entry.key} {...{ entry, source }} />)}
    <Highlights entries={highlights} source={source} />
    <Outcomes entries={outcomes ?? []} />
    <ProductLines brief={brief} />
    {featured && <Case entry={featured} key={featured.key} source={source} featured />}
    <Cases label={featured || highlights.length ? "其他跟进" : "正在跟进"} entries={following} source={source}
      preview={!cadence && !featured && decisions.length < 3} />
    <Cases label="已排查" entries={archived} source={source} />
    {(daily || next || end) && <small className="pb-plan">
      {daily && <span>下次巡检 · {daily}</span>}
      {next && <span>{cadence ? "下次周复盘" : "复查安排"} · {next}</span>}
      {end && <span>{expired ? "试用排程已到期" : "本期试用截止"} {end}（北京时间）</span>}
    </small>}
  </section>;
}
