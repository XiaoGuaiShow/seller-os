import { useEffect, useState } from "react";
import { ChevronDown, ClipboardCheck, Copy, History, X } from "lucide-react";
import * as api from "../../../api/listing";
import type { ReviewInput, ReviewJob } from "../../../types/listing";
import JobProgress from "./JobProgress";
import type { ListingState } from "./useListingProject";

const stamp = (ts?: number) => ts ? new Date(ts * 1000).toLocaleString("zh-CN", { hour12: false }) : "时间未知";
const sourceName = (value: string) => ({ native: "Amazon", browser: "Amazon 浏览器", sorftime: "Sorftime" }[value] ?? value);
const groups = ["确认错误", "待核对", "优化建议"] as const;

function Original({ field, input }: { field: string; input: ReviewInput }) {
  const text = field === "标题" ? input.title : input.bullets[Number(field.slice(2)) - 1];
  return <div><b>{field}</b>　{text}</div>;
}

function ReviewResult({ job }: { job: ReviewJob }) {
  const { params: input, result, status } = job;
  const [copied, setCopied] = useState("");
  const [copyError, setCopyError] = useState(false);
  const pdfName = result?.pdf && decodeURIComponent(result.pdf.split("/").at(-1) ?? "");
  return <div className="lr-result">
    <div className="lr-meta">{input.store || "店铺待确认"} · {input.marketplace} · {input.asin} · {input.msku || "SKU 待确认"} · {input.model || "型号待确认"} · {input.pack || "包装待确认"}</div>
    <details className="lr-original">
      <summary>查看本次原稿 · {sourceName(input.source)}{input.source !== "手动原稿" && " · " + stamp(input.captured_at)}</summary>
      {input.title && <Original field="标题" input={input} />}
      {input.bullets.map((b, i) => b && <Original field={`五点${i + 1}`} input={input} key={i} />)}
      <div>运营确认　{input.confirmed ? "已勾选" : "未确认"}　{input.variant}　{input.observed_asin}　{input.observed_model}</div>
      {input.original && <div>要求核对　{input.original}</div>}
    </details>
    <JobProgress job={job} />
    {status === "done" && result && <>
      <div className="lr-meta">{result.card ? "已查" : "仅检查表达"}　{result.checked.join("、") || "无可核实内容"}</div>
      {result.image.url && <div className="lr-proof">
        <a target="_blank" rel="noreferrer" href={result.image.url}><img src={result.image.url} alt="本次审核的主图原件" /></a>
        <div><b>{result.image.source} · {result.image.size?.join(" × ")}</b>　{stamp(result.image.at)}
          <div>{result.observation || "未完成视觉核对，请人工查图。"}</div>
        </div>
      </div>}
      {result.gaps.length > 0 && <div className="lst-callout warn"><b>待补证或未检查</b>{result.gaps.map(g => <div key={g}>{g}</div>)}</div>}
      {groups.map((name) => {
        const issues = result.issues.filter(i => i.status === name);
        if (!issues.length) return null;
        return <div key={name} className="lr-group" data-status={name}>
          <b>{name} · {issues.length}</b>
          {issues.map((issue, index) => {
            const key = name + index;
            return <article key={key}>
              {issue.locations.map(loc => loc === "主图" ? <div key={loc}><b>主图</b>　{issue.region || "位置待核对"}</div>
                : <Original key={loc} field={loc} input={input} />)}
              <strong>{issue.problem}</strong>
              {issue.quote && <div className="lr-quote">据{issue.page ? `${pdfName} 第 ${issue.page} 页` : "资料卡"}　{issue.quote}</div>}
              <div className="lr-change"><span>{issue.change}</span>
                <button className="lst-btn" onClick={async () => {
                  try { await navigator.clipboard.writeText(issue.change); setCopied(key); setCopyError(false); }
                  catch { setCopyError(true); }
                }}><Copy size={12} />{copied === key ? "已复制" : "复制建议"}</button>
              </div>
            </article>;
          })}
        </div>;
      })}
      {!result.issues.length && !result.gaps.length && result.checked.length > 0 && <div>本次已查范围内未列出具体修改项。</div>}
      <div className="lr-sources">
        {result.card && <a target="_blank" rel="noreferrer" href={result.card}>查看 {result.model} 资料卡</a>}
        {result.pdf && <a target="_blank" rel="noreferrer" href={result.pdf}>已读 {pdfName} 第 {result.pages.join("、")} 页</a>}
      </div>
      {copyError && <div role="alert">复制失败，请直接选择上方建议文字。</div>}
    </>}
  </div>;
}

function ReviewForm({ state, onStarted }: { state: ListingState; onStarted: (job: ReviewJob) => void }) {
  const { project, scrape: { data, summary }, refImages } = state;
  const [form, setForm] = useState<ReviewInput>(() => ({
    store: "", msku: "", model: "", pack: "", variant: "", observed_asin: String(data?.selected_asin || ""),
    observed_model: "", confirmed: false, title: summary.title, bullets: summary.bullets.slice(0, 5), image: "", original: "",
  }));
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const choices = [...summary.images.map((url, i) => ({ url, label: `采集图 ${i + 1}` })),
    ...refImages.uploaded.map((img, i) => ({ url: img.url, label: `上传图 ${i + 1}` }))];
  const edit = (change: Partial<ReviewInput>) => setForm(prev => ({ ...prev, confirmed: false, ...change }));
  const field = (key: Exclude<keyof ReviewInput, "bullets" | "confirmed">, label: string, hint = "") =>
    <label><span>{label}</span><input value={form[key]} maxLength={160} placeholder={hint}
      onChange={e => edit({ [key]: e.target.value })} /></label>;
  const confirmed = !!(form.store.trim() && form.msku.trim() && form.model.trim());
  const conflict = [form.observed_asin, data?.selected_asin, data?.canonical_asin].some(
    v => v && String(v).trim().toUpperCase() !== project?.asin.toUpperCase())
    || (form.observed_model && form.observed_model.trim().toUpperCase() !== form.model.trim().toUpperCase());
  async function submit() {
    if (!project || busy) return;
    setBusy(true); setError("");
    try { onStarted(await api.startReview(project.id, form)); }
    catch (e) { setError(api.messageOf(e)); setBusy(false); }
  }
  return <div className="lr-form">
    <div className="lr-meta"><b>{project?.marketplace} · {project?.asin}</b>
      {data?.parent_asin ? "　父体 " + String(data.parent_asin) : ""}
      {data?.canonical_asin ? "　规范链接 " + String(data.canonical_asin) : ""}
      {summary.source && <>　采集来源 {sourceName(summary.source)} · {stamp(Number(data?.captured_at))}</>}
    </div>
    <div className="lr-fields">
      {field("store", "店铺")}{field("msku", "销售 SKU（MSKU）")}{field("model", "完整型号")}{field("pack", "销售包装", "例如 2 件装")}
    </div>
    <details open={Boolean(conflict) || undefined}><summary>核对子体、颜色与版本</summary>
      <div className="lr-fields">
        {field("observed_asin", "页面选中 ASIN")}{field("observed_model", "页面选中型号")}{field("variant", "颜色、版本或父体")}
      </div>
    </details>
    <div className="lst-form-grid">
      <label><span>待审标题</span><textarea aria-label="待审标题" rows={3} maxLength={1500} value={form.title} onChange={e => edit({ title: e.target.value })} /></label>
      <label><span>五点 · 每行一条，保留原顺序</span><textarea rows={5} value={form.bullets.join("\n")}
        onChange={e => edit({ bullets: e.target.value.split("\n") })} /></label>
    </div>
    {choices.length ? <div><b>选择本次主图</b>　仅选当前子体的 MAIN，重复点击可取消
      <div className="lr-images">{choices.map(({ url, label }) => <button type="button" key={label}
        aria-pressed={form.image === url} onClick={() => edit({ image: form.image === url ? "" : url })}>
        <img src={url} alt="" />{label}</button>)}</div></div> : <div>暂无图片。可在下方「产品真值」中上传主图后再选。</div>}
    {field("original", "核验原件（选填）", "如 规格书 第 1 页，或指定 PDF 文件名和页码。留空则只查资料卡")}
    <label className="lr-confirm"><input type="checkbox" checked={form.confirmed} disabled={!confirmed || !!conflict}
      onChange={e => edit({ confirmed: e.target.checked })} />已核实店铺、站点、子体、销售 SKU 和型号，所选图片对应本款</label>
    {(!form.confirmed || conflict) && <div className="lst-callout warn">{conflict ? "子体信息有冲突，需补证。" : "尚未确认销售子体。"} 仅检查文字表达，不据此判断规格和主图。</div>}
    {form.bullets.length > 5 && <div className="lst-callout warn">请将五点整理为最多五行。</div>}
    {error && <div role="alert">{error}</div>}
    <div className="lr-change"><span>只保存本次审核，不改原稿或发布。使用当前主脑额度。</span>
      <button className="lst-btn primary" disabled={busy || state.jobs.scrape?.status === "running" || form.bullets.length > 5 ||
        !(form.title.trim() || form.bullets.some(b => b.trim()) || form.image)} onClick={() => void submit()}>{busy ? "正在提交…" : "开始审核"}</button></div>
  </div>;
}

export default function ListingReview({ state }: { state: ListingState }) {
  const id = state.project!.id;
  const [view, setView] = useState<"closed" | "edit" | "history">("closed");
  const [records, setRecords] = useState<ReviewJob[]>([]);
  const [offset, setOffset] = useState(0);
  const [more, setMore] = useState(false);
  const [selected, select] = useState("");
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(true);
  const active = records.find(r => r.status === "running");
  const current = records.find(r => r.id === selected) ?? records[0];

  useEffect(() => {
    let cancelled = false;
    setLoading(true); setError("");
    void api.reviewHistory(id, offset).then(({ items, more }) => {
      if (!cancelled) { setRecords(items); setMore(more); select(""); }
    }).catch(e => { if (!cancelled) setError(api.messageOf(e)); })
      .finally(() => { if (!cancelled) setLoading(false); });
    return () => { cancelled = true; };
  }, [id, offset]);
  const activeId = active?.id;
  useEffect(() => {
    if (activeId) return api.watchJob(activeId, next => {
      if (next.project_id === id) setRecords(rows => rows.map(row => row.id === next.id ? next as ReviewJob : row));
    });
  }, [activeId, id]);

  return <section className="card lst-section lr-review">
    <div className="lst-section-head">
      <div><h3>Listing 事实审核</h3><p>按具体子体核对标题、五点与一张主图，保留原稿和出处。</p></div>
      <div className="lst-section-actions">
        <button className="lst-btn" onClick={() => setView(view === "history" ? "closed" : "history")}><History size={13} />审核记录</button>
        {view === "edit" ? <button className="lst-btn" onClick={() => setView("closed")}><X size={13} />收起</button>
          : <button className="lst-btn primary" disabled={loading} onClick={() => { setOffset(0); setView(active ? "history" : "edit"); }}>
            <ClipboardCheck size={13} />{active ? "查看审核进度" : "审核当前 Listing"}</button>}
      </div>
    </div>
    {view === "closed" && <JobProgress job={active} />}
    {view === "edit" && <ReviewForm state={state} key={String(state.scrape.data?.captured_at ?? "")} onStarted={job => {
      setRecords(prev => [job, ...prev].slice(0, 10)); setMore(more || records.length >= 10); select(job.id); setView("history");
    }} />}
    {view === "history" && <>
      {error && <div role="alert">{error}</div>}
      {loading ? <div>正在读取审核记录…</div> : current ? <>
        <div className="lr-history">
          <select value={current.id} aria-label="选择审核记录" onChange={e => select(e.target.value)}>
            {records.map(r => <option value={r.id} key={r.id}>{stamp(r.created_at)} · {r.params.model || "仅文字"} · {{
              running: "审核中", done: "查看结果", failed: "未完成",
            }[r.status]}</option>)}
          </select>
          {offset > 0 && <button className="lst-btn" onClick={() => setOffset(offset - 10)}>较新</button>}
          {more && <button className="lst-btn" onClick={() => setOffset(offset + 10)}>更早 <ChevronDown size={12} /></button>}
        </div>
        <ReviewResult key={current.id} job={current} />
      </> : !error && <div className="lst-empty-hint">本项目暂无审核记录。</div>}
    </>}
  </section>;
}
