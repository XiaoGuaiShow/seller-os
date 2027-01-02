import { useEffect, useState, type FormEvent } from "react";
import { getProfitHistory, getProfitReview, saveProfitReview, type ProfitFeedback, type ProfitHistory,
  type ProfitBriefData, type ProfitReviewData, type ReportItem } from "../../../api/automation";
import { Button } from "../../../components/ds";
import { errText } from "../../../lib/errText";
import "./ProfitReview.css";

const verdicts = { pending: "待核", correct: "正确", wrong: "误判" };
const kinds = { profit: "增利", avoided_loss: "避免损失" };

function History({ runId, count }: { runId: string; count: number }) {
  const [history, setHistory] = useState<ProfitHistory>();
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  async function read(page: number) {
    setBusy(true);
    setError("");
    try { setHistory(await getProfitHistory(runId, page)); }
    catch (e) { setError(errText(e, "历史反馈读取失败")); }
    finally { setBusy(false); }
  }
  return (
    <details onToggle={e => { if (e.currentTarget.open && !history && !busy) void read(1); }}>
      <summary>全部历史反馈 · {count} 条</summary>
      {history?.history.map(r => <p key={r.run_id + "/" + r.item_id}>
        <b>{r.day} · SID {r.sid} · {r.title}</b>{r.period && `（${r.period}）`} · {verdicts[r.verdict]}
        {r.net_minutes !== null && ` · ${r.net_minutes < 0 ? "多用" : "净省"} ${Math.abs(r.net_minutes)} 分钟`}
        {r.benefit && ` · 人工核验${kinds[r.benefit.kind]} ${r.benefit.amount} ${r.currency} · 凭证 ${r.benefit.evidence}`}
        {r.note && ` · ${r.note}`}<br /><small>原报告 {r.run_id} · 核验于 {new Date(r.updated_at).toLocaleString("zh-CN")}</small>
      </p>)}
      {history && count > 20 && <div className="pr-line">
        <Button size="sm" disabled={busy || history.page === 1} onClick={() => void read(history.page - 1)}>上一页</Button>
        <Button size="sm" disabled={busy || !history.has_more} onClick={() => void read(history.page + 1)}>下一页</Button>
      </div>}
      {busy && <p>正在读取历史反馈…</p>}
      {error && <p role="alert">{error}</p>}
    </details>
  );
}

function FeedbackForm({ item, previous, send, busy }: {
  item: ProfitReviewData["items"][number]; previous?: ProfitReviewData["reviews"][number];
  send: (form: ProfitFeedback) => Promise<void>; busy: boolean;
}) {
  const [verdict, setVerdict] = useState<ProfitFeedback["verdict"]>(previous?.verdict ?? "pending");
  const [kind, setKind] = useState<keyof typeof kinds | "">(previous?.benefit?.kind ?? "");
  const hasMoney = verdict === "correct" && !!item.currency && !!kind;
  function submit(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    const data = new FormData(e.currentTarget);
    const value = (key: string) => String(data.get(key) ?? "").trim();
    void send({
      item_id: item.item_id, revision: previous?.revision ?? 0, verdict, note: value("note"),
      net_minutes: value("minutes") ? Number(value("minutes")) : null,
      benefit: hasMoney && kind ? {
        kind, amount: value("amount"), evidence: value("evidence"), verified: data.has("verified"),
      } : null,
    });
  }
  return (
    <form onSubmit={submit}>
      <p>SID {item.sid} · {item.title}{item.period && ` · ${item.period}`}</p>
      <fieldset disabled={busy}>
        <div className="pr-fields">
          <label>判断结果
            <select value={verdict} onChange={e => setVerdict(e.target.value as ProfitFeedback["verdict"])}>
              {Object.entries(verdicts).map(([v, label]) => <option key={v} value={v}>{label}</option>)}
            </select>
          </label>
          <label>净省分钟
            <input type="number" name="minutes" min={-1440} max={1440} step={1}
              placeholder="多用填负数，未计时留空" defaultValue={previous?.net_minutes ?? ""} />
          </label>
        </div>
        <label>核验说明
          <textarea name="note" maxLength={500} rows={2} required={verdict === "wrong" || hasMoney}
            placeholder={hasMoney ? "写明采取的操作、对照依据和金额算法" : verdict === "wrong" ? "写明误判原因，供后续复核" : "写下结论依据或待核问题"}
            defaultValue={previous?.note} />
        </label>
        {verdict === "correct" && (item.currency ?
          <div className="pr-fields">
            <label>人工核验金额
              <select value={kind} onChange={e => setKind(e.target.value as typeof kind)}>
                <option value="">不登记</option>
                {Object.entries(kinds).map(([v, label]) => <option key={v} value={v}>{label}</option>)}
              </select>
            </label>
            {hasMoney && <label>金额（{item.currency}）
              <input name="amount" required inputMode="decimal" pattern="[0-9]{1,10}([.][0-9]{1,2})?"
                defaultValue={previous?.benefit?.amount} placeholder="正数，最多两位小数" />
            </label>}
          </div> : <p>原报告缺少毛利币种，只登记判断与用时。</p>)}
        {hasMoney && <>
          <label>凭证编号
            <input required name="evidence" minLength={3} maxLength={100} placeholder="可追溯的单号或核对记录编号" defaultValue={previous?.benefit?.evidence} />
          </label>
          <label className="pr-check"><input required type="checkbox" name="verified" />已核对凭证和归因，排除自然涨跌与重复计算</label>
        </>}
        {previous?.benefit && !hasMoney && <p>保存后将移除这条记录原先登记的金额。</p>}
        <div className="pr-line">
          <Button type="submit" size="sm" kind="primary">{busy ? "保存中…" : "保存反馈"}</Button>
          {previous && <small>上次核验 {new Date(previous.updated_at).toLocaleString("zh-CN")}</small>}
        </div>
      </fieldset>
    </form>
  );
}

export default function ProfitReview({ runId, visibleItems, brief }: {
  runId: string; visibleItems: ReportItem[]; brief?: ProfitBriefData;
}) {
  const [data, setData] = useState<ProfitReviewData>();
  const [open, setOpen] = useState(false);
  const [selected, setSelected] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [saved, setSaved] = useState(false);
  useEffect(() => {
    let live = true;
    getProfitReview(runId).then(d => { if (live) setData(d); })
      .catch(e => { if (live) setError(errText(e, "试用反馈读取失败，请重新打开报告")); });
    return () => { live = false; };
  }, [runId]);

  async function send(form: ProfitFeedback) {
    setBusy(true);
    setSaved(false);
    setError("");
    try {
      setData(await saveProfitReview(runId, form));
      setSaved(true);
    } catch (e) { setError(errText(e, "反馈保存失败")); }
    finally { setBusy(false); }
  }

  if (!data) return error ? <p role="alert">{error}</p> : null;
  const visible = new Map(visibleItems.map(it => [it.id, it]));
  // 回访依然按原始诊断登记。只在同店、同父体且仍可见时调整选项顺序。
  const priority = brief?.cadence ? [...brief.decisions, ...(brief.highlights ?? [])] : [];
  const items = data.items.filter(it => visible.has(it.item_id));
  const ranks = new Map<string, number>();
  for (const it of items) {
    const facts = visible.get(it.item_id)?.facts;
    const rank = priority.findIndex(row => row.item_ids.includes(it.item_id) && String(row.sid) === it.sid &&
      facts?.some(f => f.label === "店铺 SID" && f.value === it.sid) &&
      facts.some(f => f.label === "父 ASIN" && f.value === row.parent));
    if (rank >= 0) ranks.set(it.item_id, rank);
  }
  const rankOf = (id: string) => ranks.get(id) ?? priority.length;
  items.sort((a, b) => rankOf(a.item_id) - rankOf(b.item_id));
  const item = items.find(it => it.item_id === selected) ?? items[0];
  const reviews = new Map(data.reviews.map(row => [row.item_id, row]));
  const previous = item && reviews.get(item.item_id);
  const minutes = data.net_minutes;
  return (
    <section className="profit-review" aria-label="试用反馈">
      <div className="pr-line">
        <strong>近 30 天试用反馈</strong>
        <small>{data.start} 至 {data.end} · 按报告完成日（北京时间）</small>
        {item && <Button size="sm" aria-expanded={open} onClick={() => setOpen(!open)}>
          {open ? "收起反馈" : data.reviews.length ? "查看与修改反馈" : "登记反馈"}
        </Button>}
      </div>
      <p role="status">
        已登记 {data.correct + data.wrong + data.pending} 条 · 正确 {data.correct} · 误判 {data.wrong} · 待核 {data.pending}
        {data.minutes_count > 0 ? ` · ${data.minutes_count} 条计时，${minutes < 0 ? "多用" : "净省"} ${Math.abs(minutes)} 分钟` : " · 暂无计时"}
      </p>
      {data.benefits.map(b => <p key={b.sid + b.currency + b.kind}>
        SID {b.sid} · 人工核验{kinds[b.kind]} {b.amount} {b.currency}
      </p>)}
      {!!data.lessons.length && <details>
        <summary>待复核经验 · 最近 {data.lessons.length} 条，不自动修改规则</summary>
        {data.lessons.map((l, i) => <p key={i}>{l.day} · SID {l.sid} · {l.title} · {verdicts[l.verdict]} · {l.note}</p>)}
      </details>}
      {data.history_count > 0 && <History key={data.reviews.map(r => r.revision).join("-")} runId={runId} count={data.history_count} />}
      {ranks.size > 0 && <p>本期重点诊断已排在反馈列表前面。可逐条登记判断结果、净省时间和核验凭证。</p>}
      {open && item && <>
        {data.day < data.start && <p>本报告已超过 30 天，反馈仅保存在原报告。</p>}
        <label>本次报告事项
          <select disabled={busy} value={item.item_id} onChange={e => { setSelected(e.target.value); setError(""); setSaved(false); }}>
            {items.map(it => {
              const row = reviews.get(it.item_id);
              return <option key={it.item_id} value={it.item_id}>
                {ranks.has(it.item_id) && "重点 · "}{row ? verdicts[row.verdict] : "未登记"} · SID {it.sid} · {it.title}
              </option>;
            })}
          </select>
        </label>
        <FeedbackForm key={item.item_id + "/" + previous?.revision} item={item} previous={previous} busy={busy} send={send} />
        {saved && <p role="status">反馈已保存</p>}
        {error && <p role="alert">{error}</p>}
      </>}
    </section>
  );
}
