import { useEffect, useState } from "react";
import {
  brainCompany, brainCompanyApply, brainCompanyPreview,
  type CompanyItem, type CompanyPreview, type CompanyStatus,
} from "../../api/client";
import { Button, EmptyState, Notice, Pill } from "../../components/ds";
import { errText } from "../../lib/errText";
import "./companyKnowledge.css";

const actions = { add: "新增", update: "更新", retire: "停用" };

function NumberLabel({ value }: { value: string }) {
  return <span title={value}>{value.length > 22 ? value.slice(0, 14) + "…" + value.slice(-5) : value}</span>;
}

function Source({ url, children }: { url: string; children: string }) {
  if (!url.startsWith("https://github.com/")) return null;
  return <a href={url} target="_blank" rel="noopener noreferrer">{children} ↗</a>;
}

export function CompanySource({ item }: { item: CompanyItem }) {
  return <div className="brx-company-source">
    <div className="brx-company-bar">
      <Pill tone="brand">企业知识 · 只读</Pill>
      <strong>{item.number}</strong><span>{item.category} · 修订 {item.revision}</span>
      <Source url={item.url}>{"原文 " + item.commit.slice(0, 8)}</Source>
    </div>
    <div>适用范围　{item.scope}</div>
  </div>;
}

function Counts({ counts: c }: { counts: CompanyPreview["counts"] }) {
  return <span className="dsx-num">新增 {c.add}　更新 {c.update}　停用 {c.retire}　未变 {c.same}</span>;
}

export function categoryCounts(items: Pick<CompanyItem, "category">[]) {
  const counts = new Map<string, number>();
  for (const item of items) counts.set(item.category, (counts.get(item.category) || 0) + 1);
  return Array.from(counts, ([name, n]) => name + " " + n).join(" · ");
}

export default function CompanyKnowledge({ open, synced }: {
  open: (path: string) => void; synced: () => void;
}) {
  const [data, setData] = useState<CompanyStatus>();
  const [plan, setPlan] = useState<CompanyPreview>();
  const [busy, setBusy] = useState("");
  const [error, setError] = useState("");
  const [history, setHistory] = useState(false);
  const [category, setCategory] = useState("");
  const [filter, setFilter] = useState("");

  useEffect(() => {
    let active = true;
    brainCompany(true).then(d => { if (active) setData(d); })
      .catch(e => { if (active) setError(errText(e, "无法读取企业知识")); });
    return () => { active = false; };
  }, []);

  const sync = async (confirm?: CompanyPreview) => {
    setError("");
    setBusy(confirm ? "同步中…" : "正在核对版本…");
    try {
      if (confirm) {
        const result = await brainCompanyApply(confirm.preview_id);
        setData(result);
        setHistory(false);
        setCategory("");
        setFilter("");
        setPlan(undefined);
        synced();
      } else {
        setPlan(await brainCompanyPreview());
      }
    } catch (e) {
      setPlan(undefined);
      setError(errText(e, "操作未完成，请刷新后重新预览。"));
    } finally {
      setBusy("");
    }
  };

  const items = (history ? data?.history : data?.items) || [];
  const categories = Array.from(new Set(items.map(i => i.category))).sort();
  const shown = items.filter(i => (!category || i.category === category)
    && [i.number, i.title, i.scope].join(" ").toLowerCase().includes(filter.trim().toLowerCase()));
  return <div className="brx-company brx-hits">
    {error && <Notice tone="bad">{error}</Notice>}
    <section className="dsx-card brx-company-box">
      <div className="brx-company-bar">
        <strong>企业知识 · {data?.items.length ?? "…"} 条</strong>
        {data?.repo && <span className="brx-dim">{data.repo} / main</span>}
        {!plan && <Button kind="primary" icon="regenerate" disabled={!!busy || !data?.configured}
          onClick={() => sync()}>{busy || "预览同步"}</Button>}
      </div>
      {data && !data.configured && <Notice tone="warn">{data.reason || "服务器尚未配置知识仓库和只读凭据。"}</Notice>}
      <div className="brx-dim">运营和库存同步正式规则与 SOP。报关、系统、商品图片和产品视频仅同步指定条目，含 A+ 图片、图文审核和产品版本。预览并确认后才会写入。</div>
      {data?.time && data.counts &&
        <div className="brx-dim">上次同步　{new Date(data.time).toLocaleString()}　{data.commit?.slice(0, 8)}　<Counts counts={data.counts} /></div>}
    </section>

    {plan ? <section className="dsx-card brx-company-box">
      <div className="brx-company-bar">
        <strong>变更预览 · {plan.commit.slice(0, 8)}</strong>
        <Counts counts={plan.counts} />
      </div>
      {!!plan.changes.length && <div className="brx-dim">涉及分类　{categoryCounts(plan.changes)}</div>}
      {plan.counts.retire > 0 && <Notice tone="warn">停用后将从搜索中移除，旧版原文仍可追溯。</Notice>}
      {!plan.changes.length
        ? <Notice tone="good">已是最新版本，无需写入。</Notice>
        : <div className="brx-company-list">
          {plan.changes.map(c => <div key={c.number} className="brx-company-row">
            <Pill tone={c.action === "retire" ? "warn" : "brand"}>{actions[c.action]}</Pill>
            <div><strong>{c.title}</strong>
              <div className="brx-dim"><NumberLabel value={c.number} /> · {c.category} · 修订 {c.action === "update" && c.previous && c.previous.revision + " → "}{c.revision}</div>
              {c.previous && c.action === "update" && <div>
                <Source url={c.previous.url}>旧版</Source>
                {c.previous.path !== c.path && <span>　路径变更　{c.previous.path} → {c.path}</span>}
              </div>}
            </div>
            <Source url={c.url}>原文</Source>
          </div>)}
        </div>}
      <div className="brx-company-bar">
        <Button disabled={!!busy} onClick={() => setPlan(undefined)}>{plan.changes.length ? "取消" : "返回"}</Button>
        {!!plan.changes.length && <Button kind="primary" disabled={!!busy} onClick={() => sync(plan)}>
          {busy || "确认同步"}
        </Button>}
      </div>
    </section> : data && (data.items.length > 0 || data.history.length > 0) &&
      <section className="dsx-card brx-company-box">
        <div className="brx-company-bar">
          <input aria-label="筛选企业知识" className="dsx-input" placeholder="编号、标题或适用范围" value={filter} onChange={e => setFilter(e.target.value)} />
          <select aria-label="知识分类" className="dsx-input" value={category} onChange={e => setCategory(e.target.value)}>
            <option value="">全部分类</option>
            {categories.map(cat => <option key={cat}>{cat}</option>)}
          </select>
          <span className="brx-dim">{shown.length} 条</span>
          <Button kind="ghost" onClick={() => { setHistory(!history); setCategory(""); }}>
            {history ? "返回当前版本" : "查看历史版本"}
          </Button>
        </div>
        {history && data.history_warning && <Notice tone="warn">{data.history_warning}</Notice>}
        {history && <Notice tone="neutral">仅供追溯，历史版本和已停用的知识不参与搜索。</Notice>}
        {!shown.length && <EmptyState compact title={history ? "没有匹配的历史版本" : "没有匹配的知识卡"} />}
        <div className="brx-company-list">
          {shown.map(i => <div key={i.url} className="brx-company-row">
            <Pill>{i.category}</Pill>
            <div>
              {history ? <strong>{i.title}</strong> :
                <button className="brx-company-title" onClick={() => open("company." + i.number)}>{i.title}</button>}
              <div className="brx-dim"><NumberLabel value={i.number} /> · 修订 {i.revision} · {i.commit.slice(0, 8)}</div>
            </div>
            <Source url={i.url}>原文</Source>
          </div>)}
        </div>
      </section>}
  </div>;
}
