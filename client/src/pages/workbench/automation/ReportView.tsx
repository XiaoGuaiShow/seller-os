/**
 * 一份自动化报告：一句话结论 → 怎么补救 → 关键数字 → 逐条（依据 + 能点的动作）→ 明细和说明。
 *
 * 结论是这一页最大的字。「没数据」「没问题」「没取到」「有事要处理」四种各有各的样子，
 * 不会都长成一句「暂无建议」。
 */
import { useMemo, useState } from "react";
import { Link, useNavigate } from "react-router-dom";
import { actOnRun, muteItem, type Report, type ReportAction, type ReportItem, type Verdict } from "../../../api/automation";
import { getSettings } from "../../../api/settings";
import { Button } from "../../../components/ds";
import Icon from "../../../components/Icon";
import { openSettings } from "../../../lib/settingsNav";
import { useToast } from "../../../components/toast";
import { errText } from "../../../lib/errText";
import { MarkdownReport } from "../../../lib/reportFormat";
import ProfitBrief from "./ProfitBrief";
import ProfitReview from "./ProfitReview";

export const VERDICT: Record<Verdict, { word: string; icon: string }> = {
  act: { word: "要处理", icon: "flag" },
  ok: { word: "没问题", icon: "step-ok" },
  nodata: { word: "没有数据", icon: "search" },
  error: { word: "没跑成", icon: "step-err" },
};

export function VerdictMark({ v, live, brief }: { v: Verdict; live?: boolean; brief?: boolean }) {
  const word = brief && v === "ok" ? "无需决策" : brief && v === "act" ? "待决策" : live && v === "ok" ? "正常" : VERDICT[v].word;
  return <span className={"rp-mark is-" + v}><Icon name={VERDICT[v].icon} size={13} />{word}</span>;
}

export function go(to: string, navigate: (p: string) => void) {
  if (to.startsWith("settings:")) openSettings(to.slice(9));
  else navigate(to);
}

const LEVEL = { high: "优先", mid: "", low: "" } as const;

function ActionButton({ a, onRun, canRun }: { a: ReportAction; onRun: () => Promise<void>; canRun: boolean }) {
  const [busy, setBusy] = useState(false);
  if (a.type === "link") return <Link className="rp-link" to={a.to}>{a.label}</Link>;
  if (a.done_at) return <span className="rp-done"><Icon name="step-ok" size={13} />{a.label}</span>;
  if (!canRun) return null;
  return (
    <Button size="sm" disabled={busy} title={a.type === "call" ? a.detail : undefined}
            onClick={async () => { setBusy(true); try { await onRun(); } finally { setBusy(false); } }}>
      {busy ? "处理中…" : a.label}
    </Button>
  );
}

function Row({ it, runId, stepId, isAdmin, onChanged }: {
  it: ReportItem; runId: string; stepId: string; isAdmin: boolean; onChanged: (patch: (r: Report) => Report) => void;
}) {
  const notify = useToast();
  const navigate = useNavigate();
  const run = async (n: number) => {
    try {
      if (stepId === "lx_advisory" && it.actions[n]?.type === "ticket"
          && (await getSettings()).settings.lingxing_profit_trial) {
        notify("warn", "商品盈利管理专员仅试用，不能从历史报告建单。");
        return;
      }
      const r = await actOnRun(runId, it.id, n);
      onChanged((rep) => ({ ...rep, items: rep.items.map((x) => x.id !== it.id ? x
        : { ...x, actions: x.actions.map((a, k) => (k === n ? { ...a, done_at: r.done_at } : a)) }) }));
      notify("success", r.message || "做好了");
      if (isAdmin && it.actions[n]?.type === "ticket" && r.ok && r.link &&
          /^\/automation\?step=ad_tickets&focus=[A-Za-z0-9_-]+$/.test(r.link)) navigate(r.link);
    } catch (e) { notify("error", errText(e, "没有成功")); }
  };
  const mute = async () => {
    try {
      await muteItem(stepId, it.id, it.title);
      onChanged((rep) => ({ ...rep, items: rep.items.filter((x) => x.id !== it.id), muted: (rep.muted || 0) + 1 }));
      notify("success", "这一条以后不再提醒");
    } catch (e) { notify("error", errText(e, "没有成功")); }
  };
  return (
    <li className={"rp-item is-" + it.level}>
      {it.image && <img className="rp-img" src={it.image} alt="" loading="lazy" referrerPolicy="no-referrer"
                        onError={(e) => { e.currentTarget.style.display = "none"; }} />}
      <div className="rp-item-main">
        <div className="rp-item-hd">
          {LEVEL[it.level] && <span className="rp-tag hot">{LEVEL[it.level]}</span>}
          {it.is_new && <span className="rp-tag new">新</span>}
          {!it.is_new && (it.streak || 1) >= 2 && <span className="rp-tag">连续 {it.streak} 次</span>}
          <b>{it.title}</b>
        </div>
        {it.why && <p className="rp-why">{it.why}</p>}
        {!!it.facts.length && (
          <dl className="rp-facts">
            {it.facts.map((f) => <div key={f.label}><dt>{f.label}</dt><dd>{f.value}</dd></div>)}
          </dl>
        )}
        <div className="rp-acts">
          {it.actions.map((a, n) => (
            <ActionButton key={n} a={a} canRun={!!runId && (a.type !== "ticket" || isAdmin)} onRun={() => run(n)} />
          ))}
          {isAdmin && !!runId && (
            <button type="button" className="rp-mute" onClick={() => void mute()} title="以后跑出这一条也不再列出来，可以在「时间和参数」里恢复">不再提醒</button>
          )}
        </div>
      </div>
    </li>
  );
}

function DataTable({ t }: { t: Report["tables"][number] }) {
  const [all, setAll] = useState(false);
  const [query, setQuery] = useState("");
  const numeric = useMemo(() => t.columns.map((_, i) =>
    t.rows.every(r => /^[-+$—\d]/.test(r[i] ?? "") || !r[i])), [t]);
  const sid = t.columns.indexOf("SID");
  const asins = t.columns.flatMap((c, i) => c.endsWith("ASIN") ? [i] : []);
  const searchable = t.rows.length > 30 && (sid >= 0 || asins.length > 0);
  const terms = query.trim().toUpperCase().split(/\s+/);
  const matches = searchable && query.trim() ? t.rows.filter(row => terms.every(term =>
    (sid >= 0 && row[sid] === term) || asins.some(i => {
      const asin = (row[i] || "").toUpperCase();
      return sid >= 0 && /^\d+$/.test(term) ? asin === term : asin.includes(term);
    }))) : t.rows;
  const rows = all ? matches : matches.slice(0, 8);
  if (!t.rows.length) return null;
  return (
    <div className="rp-table">
      <div className="rp-sub">{t.title}</div>
      {searchable && <div className="rp-search">
        <input type="search" aria-label={t.title + "筛选"} value={query}
          placeholder={sid < 0 ? "输入 ASIN" : !asins.length ? "输入店铺 SID" : "SID 或 ASIN，可用空格组合"}
          onChange={e => { setQuery(e.target.value); setAll(false); }} />
        <span role="status">{matches.length} / {t.rows.length} 行</span>
      </div>}
      <div className="rp-tw" role="region" aria-label={t.title} tabIndex={0}>
        <table>
          <thead><tr>{t.columns.map((c, i) => <th key={c} className={numeric[i] ? "num" : ""}>{c}</th>)}</tr></thead>
          <tbody>{rows.map((r, i) => <tr key={i}>{r.map((c, k) => <td key={k} title={c} className={numeric[k] ? "num" : ""}>{c ?? "—"}</td>)}</tr>)}</tbody>
        </table>
      </div>
      {matches.length > 8 && <button type="button" className="rp-more" onClick={() => setAll(!all)}>{all ? "收起" : `展开全部 ${matches.length} 行`}</button>}
    </div>
  );
}

export default function ReportView({ rep, text = "", runId, stepId, stepName, sessionId = "", live, isAdmin, onChanged }: {
  rep: Report; text?: string; runId: string; stepId: string; stepName: string; sessionId?: string; live?: boolean; isAdmin: boolean;
  onChanged: (patch: (r: Report) => Report) => void;
}) {
  const navigate = useNavigate();
  const groups = useMemo(() => {
    const m = new Map<string, ReportItem[]>();
    for (const i of rep.items) m.set(i.group, [...(m.get(i.group) || []), i]);
    return [...m.entries()];
  }, [rep.items]);
  const body = rep.body || text;
  const brief = isAdmin && stepId === "lx_advisory" && runId.startsWith("lx:") ? rep.brief : undefined;
  const diagnostics = groups.map(([g, items]) => (
    <section key={g} className="rp-group">
      {g && groups.length > 1 && <div className="rp-sub">{g}<em>{items.length}</em></div>}
      <ul className="rp-items">
        {items.map((it) => <Row key={it.id} it={it} runId={runId} stepId={stepId} isAdmin={isAdmin} onChanged={onChanged} />)}
      </ul>
    </section>
  ));

  const ask = () => {
    const lines = rep.items.slice(0, 8).map((i) => `- ${i.title}${i.why ? `：${i.why}` : ""}`);
    navigate("/console?q=" + encodeURIComponent(
      `「${stepName}」这次的结论：${rep.headline}\n${lines.join("\n")}\n\n帮我想清楚先做哪一件、怎么做。`));
  };

  return (
    <div className="rp">
      {brief ? <ProfitBrief brief={brief} /> : <div className={"rp-hero is-" + rep.verdict}>
        <VerdictMark v={rep.verdict} live={live} />
        <h3>{rep.headline}</h3>
        {rep.fix && (
          <p className="rp-fix">{rep.fix}
            {rep.fix_link && <Button size="sm" onClick={() => go(rep.fix_link, navigate)}>现在去</Button>}
          </p>
        )}
      </div>}

      {!!rep.stats.length && (
        <dl className="rp-stats">
          {rep.stats.map((s) => <div key={s.label}><dt>{s.label}</dt><dd>{s.value}</dd>{s.sub && <small>{s.sub}</small>}</div>)}
        </dl>
      )}

      {isAdmin && stepId === "lx_advisory" && runId.startsWith("lx:") &&
        rep.profit_review &&
        <ProfitReview key={runId} runId={runId} visibleItems={rep.items} brief={brief} />}

      {brief && diagnostics.length ? <details className="rp-body">
        <summary>查看原始诊断 · {rep.items.length} 条</summary>
        {diagnostics}
      </details> : diagnostics}

      {!!rep.gone.length && (
        <div className="rp-gone"><Icon name="step-ok" size={14} />上次有、这次没了：{rep.gone.join("、")}</div>
      )}
      {rep.tables.map((t) => <DataTable key={t.title} t={t} />)}
      {!!body && body !== rep.headline && (
        <details className="rp-body" open={!rep.items.length && !rep.tables.length}>
          <summary>全文</summary>
          <MarkdownReport text={body} />
        </details>
      )}
      {(!!rep.notes.length || !!rep.muted) && (
        <ul className="rp-notes">
          {rep.notes.map((n) => <li key={n}>{n}</li>)}
          {!!rep.muted && <li>{rep.muted} 条设了不再提醒，没有列出来</li>}
        </ul>
      )}
      {rep.verdict === "act" && !live && !brief && (
        <div className="rp-foot">
          <Button kind="ghost" icon="console" onClick={ask}>拿去任务台追问</Button>
          {sessionId && <Button kind="ghost" icon="history" onClick={() => navigate(`/console?session=${encodeURIComponent(sessionId)}`)}>看执行过程</Button>}
        </div>
      )}
    </div>
  );
}
