import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { Link, useNavigate, useParams, useSearchParams } from "react-router-dom";
import { fetchAsinDetail, type AsinDetail as Detail, type AsinHistoryPoint } from "../../api/insights";
import { addWatch, pulseAsin } from "../../api/home";
import { dataSourceMeta, getDataSource, useDataSources, type DataSourceId } from "../../lib/dataSource";
import { errText } from "../../lib/errText";
import { amazonDp } from "../../lib/marketplaces";
import { useAuth } from "../../App";
import TrendChart, { seriesColor, type TrendSeries } from "../../components/TrendChart";
import { fmtMoney, fmtNum, fmtPct, fmtWhen } from "../../components/insights/ui";
import Icon from "../../components/Icon";
import {
  Button, Card, CopyCode, EmptyState, MetricBoard, Notice, Pill, Skeleton, StatGroup, Thumb, type MetricItem,
} from "../../components/ds";
import Flag from "../../components/Flag";
import DataSourcePicker from "../../components/DataSourcePicker";

/**
 * ASIN 详情：同一个 ASIN 散在各板块的东西收到一页。
 *
 * 打开时**只读已有的存储**（后端 /api/asin/:asin 不发起任何外部调用），不替用户烧
 * Sorftime / 领星的配额。要最新行情点「刷新行情」，走的是市场看板里同一条按需拉取。
 */

type Metric = "est_sales" | "bsr" | "price" | "review_count";
/** 四个指标各一个颜色（固定顺序取系列色，颜色跟着指标走）。 */
const METRIC_COLOR: Record<Metric, string> = {
  est_sales: seriesColor(0), bsr: seriesColor(1), price: seriesColor(2), review_count: seriesColor(3),
};
const METRIC_LABEL: Record<string, string> = {
  price: "价格", bsr: "大类排名", est_sales: "预估月销", rating: "评分", review_count: "评论数", inventory: "库存",
};
/** 哪个方向算变好：排名数字越小越好，销量 / 评论 / 评分越多越好；价格、库存只标方向不判好坏。 */
const BETTER_WHEN_UP: Record<string, boolean | undefined> = { bsr: false, est_sales: true, review_count: true, rating: true };
function changeTone(metric: string, from: unknown, to: unknown): "good" | "bad" | "" {
  const a = Number(from), b = Number(to), up = BETTER_WHEN_UP[metric];
  if (up === undefined || !Number.isFinite(a) || !Number.isFinite(b) || a === b) return "";
  return (b > a) === up ? "good" : "bad";
}
const TOOL_LABEL: Record<string, string> = { keyword: "关键词竞争", competitor: "竞品反查", traffic: "流量异动诊断" };
const LISTING_STATUS: Record<string, string> = {
  created: "已创建", scraped: "已采集", analyzed: "已分析", copywritten: "文案已出", imaged: "套图已出", delivered: "已交付",
};

function day(ts: number): string {
  const d = new Date(ts > 1e12 ? ts : ts * 1000);
  const p = (n: number) => String(n).padStart(2, "0");
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())}`;
}

/** 同一天多次快照只取最后一次，图上一天一个点。 */
function dailySeries(history: AsinHistoryPoint[], key: Metric) {
  const byDay = new Map<string, number>();
  // 月销量只比较最近一条记录相同来源、相同口径的快照。无依据的旧快照只显示末值。
  const sales = key === "est_sales" ? history.filter(h => h.est_sales != null).at(-1) : undefined;
  for (const h of history) {
    if (sales && (h.data_source !== sales.data_source || h.sales_scope !== sales.sales_scope)) continue;
    if (sales?.data_source === "sellersprite" && !sales.sales_scope && h !== sales) continue;
    const v = h[key];
    if (v == null) continue;
    byDay.set(day(h.ts), v);
  }
  return [...byDay.entries()].map(([d, value]) => ({ day: d, value }));
}

function fmtMetric(metric: string, v: number): string {
  if (metric === "price") return `$${v.toFixed(2)}`;
  if (metric === "rating") return v.toFixed(1);
  return fmtNum(v);
}

export default function AsinDetail() {
  const { asin = "" } = useParams();
  const [params] = useSearchParams();
  const marketplace = (params.get("marketplace") || "").toUpperCase();
  // 打开另一件商品或站点时，不能沿用上次选择或让旧请求的结果覆盖新页面。
  return <AsinView key={asin + ":" + marketplace} asin={asin} marketplace={marketplace} />;
}

function AsinView({ asin, marketplace }: { asin: string; marketplace: string }) {
  const [, setParams] = useSearchParams();
  const navigate = useNavigate();
  const { permissions } = useAuth();
  useDataSources();
  const [pickedSource, setPickedSource] = useState<DataSourceId>();
  const [data, setData] = useState<Detail | null>(null);
  const [loading, setLoading] = useState(true);
  const [err, setErr] = useState("");
  const [busy, setBusy] = useState("");
  const [note, setNote] = useState<{ tone: "bad" | "good"; text: string } | null>(null);
  const [metric, setMetric] = useState<Metric>("est_sales");
  const [jump, setJump] = useState("");
  const seq = useRef(0);

  const load = useCallback(async (afterPulse = false) => {
    const my = ++seq.current;
    setLoading(true);
    setErr("");
    try {
      const d = await fetchAsinDetail(asin, marketplace);
      if (my !== seq.current) return false;
      setData(d);
      return !d.errors?.monitor;
    } catch (e) {
      if (my === seq.current) {
        setErr(afterPulse ? "行情已获取，重新读取详情失败。请重新打开页面，无需再次刷新行情。" : errText(e, "读取失败"));
        setData(null);
      }
      return false;
    } finally {
      if (my === seq.current) setLoading(false);
    }
  }, [asin, marketplace]);

  useEffect(() => { void load(); }, [load]);

  const latest = data?.monitor.latest?.metrics || {};
  const mkt = marketplace || data?.monitor.latest?.marketplace || data?.monitor.watch[0]?.marketplace || "US";
  const watch = data?.monitor.watch.find((w) => w.marketplace === mkt);
  const otherMarkets = [...new Set(data?.monitor.watch.map(w => w.marketplace))].filter(m => m !== mkt);
  const lastSource = data?.monitor.latest?.data_source as DataSourceId | undefined;
  // 旧监控沿用最近的行情来源，尚未取到行情时保留原监控来源。新监控使用看板偏好。
  const source = pickedSource ?? (watch ? lastSource || (watch.data_source as DataSourceId) : getDataSource());
  const meta = dataSourceMeta(source, "home");
  const ready = meta.id === source && meta.ready;
  const canRefresh = ready && !busy && data && !data.errors?.monitor;
  const newSource = watch && !data?.monitor.watch.some(w => w.marketplace === mkt && w.data_source === source);
  const hist = data ? data.monitor.history.filter((h) => h.marketplace === mkt) : [];
  const salesBasis = hist.filter(h => h.est_sales != null).at(-1)?.sales_basis;
  const salesLabel = salesBasis ? "预估月销 · " + salesBasis : METRIC_LABEL.est_sales;
  const series: TrendSeries[] = useMemo(() => {
    if (!data) return [];
    const pts = dailySeries(data.monitor.history.filter((h) => h.marketplace === mkt), metric);
    return pts.length ? [{
      name: metric === "est_sales" ? salesLabel : METRIC_LABEL[metric], points: pts, area: true, color: METRIC_COLOR[metric],
      fmt: (n: number) => fmtMetric(metric, n),
    }] : [];
  }, [data, metric, mkt, salesLabel]);

  const refresh = async (kind?: "own" | "competitor") => {
    if (!canRefresh) return;
    setBusy(kind ? "watch" : "refresh");
    setNote(null);
    const added = kind === "own" ? "已加入自有 ASIN 监控" : "已加入竞品监控";
    let watching = false;
    try {
      if (kind) {
        await addWatch({ asin, marketplace: mkt, data_source: source, kind });
        watching = true;
      }
      await pulseAsin(asin, mkt, source);
      if (await load(true)) {
        setNote({ tone: "good", text: kind ? added + "，行情已更新。" : "行情已更新。" });
      }
    } catch (e) {
      // 加入监控和首次取数是两个独立请求。只重读监控状态，不重复取数。
      if (watching) await load();
      const action = watching ? added + "，首次获取行情失败" : kind ? "加入监控失败" : "刷新行情失败";
      setNote({ tone: "bad", text: action + "。" + errText(e, "请检查数据源配置。") });
    } finally {
      setBusy("");
    }
  };

  const go = () => {
    const v = jump.trim().toUpperCase();
    if (/^[A-Z0-9]{10}$/.test(v)) navigate(`/asin/${v}${mkt ? `?marketplace=${mkt}` : ""}`);
  };

  const inv = data?.store?.inventory || [];
  const prof = data?.store?.profit || [];

  const title = String(latest.title || watch?.label || asin);
  // 区间涨跌：第一天对最后一天。排名数字变大是坏事，其余变大是好事（价格只说方向）。
  const metricItems: MetricItem[] = (["est_sales", "bsr", "price", "review_count"] as Metric[]).map((k) => {
    const pts = dailySeries(hist, k);
    const cur = latest[k] != null ? Number(latest[k]) : pts[pts.length - 1]?.value;
    let delta: MetricItem["delta"] = null;
    if (pts.length > 1 && pts[0].value) {
      const ch = (pts[pts.length - 1].value - pts[0].value) / Math.abs(pts[0].value);
      const up = ch > 0;
      const zero = Math.abs(ch) < 0.0005;
      delta = {
        text: zero ? "持平" : `${Math.abs(ch * 100).toFixed(1)}%`, up,
        tone: zero || k === "price" ? "flat" : (k === "bsr" ? (up ? "bad" : "good") : (up ? "good" : "bad")),
      };
    }
    return {
      key: k, label: k === "est_sales" ? salesLabel : METRIC_LABEL[k], delta, plottable: pts.length > 0,
      color: METRIC_COLOR[k], spark: pts.length >= 3 ? pts.map((p) => p.value) : undefined,
      value: cur == null ? "—" : k === "bsr" ? `#${fmtNum(cur)}` : fmtMetric(k, cur),
      hint: k === "bsr" ? String(latest.bsr_category || "") : undefined,
    };
  });
  const firstDay = hist.length ? day(Math.min(...hist.map((h) => h.ts))) : "";

  return (
    <div className="ad-page dsx-enter">
      <section className="dsx-card adx-hero">
        <Thumb image={latest.image ? String(latest.image) : null} size={96} label={title} />
        <div className="adx-hero-main">
          <div className="adx-crumb"><Link to={watch?.kind === "own" ? "/dashboard?tab=own" : "/dashboard?tab=competitor"}>市场看板</Link><span>/</span>ASIN</div>
          <h1 className="adx-title" title={title}>{title}</h1>
          <div className="adx-meta">
            {watch && <Pill tone={watch.kind === "own" ? "brand" : "info"}>{watch.kind === "own" ? "自有" : "竞品"}</Pill>}
            <CopyCode text={asin} />
            <Flag code={mkt} />
            {latest.brand && <span>{String(latest.brand)}</span>}
            {latest.sub_category && <span>{String(latest.sub_category)}</span>}
            {data?.monitor.latest?.ts && <span>{lastSource && dataSourceMeta(lastSource).name} 行情 {fmtWhen(data.monitor.latest.ts)}</span>}
          </div>
        </div>
        <div className="adx-actions">
          <span className="dsx-search">
            <Icon name="search" size={14} />
            <input className="dsx-input" placeholder="打开另一个 ASIN" value={jump}
                   onChange={(e) => setJump(e.target.value)} onKeyDown={(e) => e.key === "Enter" && go()} />
          </span>
          <div className="adx-actions-row" style={{ flexWrap: "wrap" }}>
            <a className="dsx-btn ghost" href={amazonDp(asin, mkt)} target="_blank" rel="noreferrer">亚马逊页面</a>
            <DataSourcePicker value={source} surface="home" disabled={!!busy || !data}
              onChange={id => { setPickedSource(id); setNote(null); }} />
            {data && !watch ? (
              <>
                <Button disabled={!canRefresh} onClick={() => void refresh("competitor")}>加为竞品</Button>
                <Button kind="primary" disabled={!canRefresh} onClick={() => void refresh("own")}>加为自有</Button>
              </>
            ) : (
              <Button kind="primary" icon="regenerate" disabled={!canRefresh} onClick={() => void refresh()}>
                {busy === "refresh" ? "刷新中…" : "刷新行情"}
              </Button>
            )}
          </div>
        </div>
      </section>

      {data && !ready && <Notice tone="warn">
        {meta.name} 暂不可用{meta.note && `（${meta.note}）`}。请选择已接入的数据源。
      </Notice>}
      {ready && newSource && <Notice tone="neutral">刷新成功后，系统也会用「{meta.name}」每日记录此 ASIN 的行情，可能消耗该数据源的额度。</Notice>}
      {note && <Notice tone={note.tone}>{note.text}</Notice>}
      {err && <Notice tone="bad">{err}</Notice>}

      {loading && !data ? <Card><Skeleton rows={5} height={22} /></Card> : data && (
        <>
          {Object.keys(latest).length === 0 ? (
            <Card>
              <EmptyState icon="report" title="还没有这个 ASIN 的行情记录"
                desc={watch ? "选择数据源后点击「刷新行情」，可能消耗所选数据源的额度。" : "加入监控后，将立即获取行情并开始每日记录，可能消耗所选数据源的额度。"} />
            </Card>
          ) : hist.length > 1 ? (
            <MetricBoard items={metricItems} selected={metric} onSelect={(k) => setMetric(k as Metric)}
              chartTitle={<>{METRIC_LABEL[metric]}<small>每日 · 自 {firstDay.slice(5)} 起</small></>}
              footnote={<>涨跌是区间第一天对最后一天；评分 <b className="dsx-num">{latest.rating != null ? Number(latest.rating).toFixed(1) : "—"}</b>{latest.bsr_category ? ` · 大类 ${String(latest.bsr_category)}` : ""}</>}>
              {series.length ? <TrendChart series={series} height={260} legend={false} fill />
                : <EmptyState compact icon="report" title="这个指标还没有数据" />}
            </MetricBoard>
          ) : (
            <StatGroup cols={5} items={[
              ...metricItems,
              { key: "rating", label: "评分", value: latest.rating != null ? Number(latest.rating).toFixed(1) : "—" },
            ]} />
          )}

          <div className="dsx-grid c2">
            <Card title="最近的变化" desc="监控快照之间的明显变化" flush>
              {data.monitor.changes.length === 0 ? <EmptyState compact icon="step-ok" title="还没有明显变化" /> : (
                <ul className="adx-list">
                  {data.monitor.changes.slice(0, 8).map((c, i) => (
                    <li key={i}>
                      <span className="adx-when dsx-num">{fmtWhen(c.ts)}</span>
                      <Pill>{METRIC_LABEL[c.metric] || c.metric}</Pill>
                      <span className={"adx-v dsx-num adx-chg " + changeTone(c.metric, c.from, c.to)}>
                        {fmtMetric(c.metric, c.from)} <span className="lxo-arrow">→</span> <b>{fmtMetric(c.metric, c.to)}</b>
                      </span>
                    </li>
                  ))}
                </ul>
              )}
            </Card>

            {permissions.includes("store") && (
              <Card title="我的库存与利润" desc={(data.store?.inventory_synced_at || data.store?.profit_synced_at) ? `领星数据 ${fmtWhen(data.store?.inventory_synced_at || data.store?.profit_synced_at || "")}` : "只读已缓存的领星数据"} flush
                    actions={<Link className="dsx-btn ghost sm" to={`/bi?tab=detail&q=${encodeURIComponent(asin)}`}>经营分析<Icon name="arrow-right" size={14} /></Link>}>
                {inv.length === 0 && prof.length === 0 ? (
                  <EmptyState compact icon="package" title="领星里没有它的库存或利润记录" desc="打开这一页不会去拉领星，只看已缓存的数据。" />
                ) : (
                  // 金额与辅助信息分行，报表期间放在可换行的右侧。
                  <ul className="adx-list adx-two">
                    {inv.map((r) => (
                      <li key={`i:${r.msku}`}>
                        <span className="adx-when">{r.store || r.msku}</span>
                        <span>可售 <b className="dsx-num">{fmtNum(r.fulfillable)}</b>{r.inbound ? <> · 在途 <b className="dsx-num">{fmtNum(r.inbound)}</b></> : ""}</span>
                        <span className="adx-v">
                          {r.cover_days != null && (
                            <span className={r.cover_days <= 7 ? "adx-neg" : r.cover_days <= 21 ? "adx-warn" : ""}>可撑 <b className="dsx-num">{fmtNum(r.cover_days)}</b> 天</span>
                          )}
                          {r.restock ? <> · FBA 60 天估算缺口 <b className="dsx-num adx-brand">{fmtNum(r.restock)}</b></> : null}
                        </span>
                      </li>
                    ))}
                    {prof.map((r, i) => (
                      <li key={`p:${i}`}>
                        <span className="adx-when" style={{ gridRow: "span 2", whiteSpace: "normal", overflowWrap: "anywhere" }}>{r.store || "利润"}</span>
                        <span style={{ whiteSpace: "normal" }}>报表毛利 <b className={"dsx-num" + ((r.profit ?? 0) < 0 ? " adx-neg" : "")}>{fmtMoney(r.profit, r.currency)}</b></span>
                        <span className="adx-v">
                          毛利率 <b className={"dsx-num" + ((r.margin ?? 0) < 0 ? " adx-neg" : "")}>{r.margin_conflict ? "待核" : fmtPct(r.margin, r.currency === "USD" ? 2 : 1)}</b>
                          {r.synced_at && <small> · {fmtWhen(r.synced_at)} 缓存</small>}
                          <br /><small>{r.start && r.end ? (r.start === r.end ? r.start : r.start + " 至 " + r.end) : "报表期间待核"}</small>
                        </span>
                      </li>
                    ))}
                  </ul>
                )}
              </Card>
            )}

            <Card title="Listing" flush actions={<Link className="dsx-btn ghost sm" to="/listing">Listing 工作台<Icon name="arrow-right" size={14} /></Link>}>
              {data.listing.length === 0 ? <EmptyState compact icon="listing" title="还没为它建过 Listing 项目" /> : (
                <ul className="adx-list">
                  {data.listing.map((p) => (
                    <li key={p.id}>
                      <span className="adx-when dsx-num">{fmtWhen(p.updated_at)}</span>
                      <Link className="adx-link" to={`/listing?project=${encodeURIComponent(p.id)}`}>{p.title || `${p.asin} · ${p.marketplace}`}</Link>
                      <Pill tone={p.status === "delivered" ? "good" : "neutral"}>{LISTING_STATUS[p.status] || p.status}</Pill>
                    </li>
                  ))}
                </ul>
              )}
            </Card>

            <Card title="分析与审计" flush actions={<Link className="dsx-btn ghost sm" to="/tools">分析工具<Icon name="arrow-right" size={14} /></Link>}>
              {data.analyses.length === 0 && data.audits.length === 0 ? (
                <EmptyState compact icon="report" title="还没有针对它的分析报告" desc={`可以在任务台说「审计 ${asin}」。`} />
              ) : (
                <ul className="adx-list">
                  {data.audits.map((a) => (
                    <li key={a.job_id}>
                      <span className="adx-when dsx-num">{fmtWhen(a.created_at)}</span>
                      <span>ASIN 深度审计{a.mode === "rewrite_only" ? "（精简）" : ""}</span>
                      <Pill tone={a.status === "done" ? "good" : a.status === "failed" ? "bad" : "warn"}>{a.status === "done" ? "已完成" : a.status === "failed" ? "失败" : a.status}</Pill>
                    </li>
                  ))}
                  {data.analyses.map((a) => (
                    <li key={a.id}>
                      <span className="adx-when dsx-num">{fmtWhen(a.ts)}</span>
                      <span>{TOOL_LABEL[a.tool] || a.title || a.tool}</span>
                      <Flag code={a.country} />
                    </li>
                  ))}
                </ul>
              )}
            </Card>
          </div>

          {otherMarkets.length > 0 && (
            <div className="adx-other">
              <span>其他站点</span>
              {otherMarkets.map(market => (
                <Button key={market} size="sm" onClick={() => setParams({ marketplace: market })}>{market}</Button>
              ))}
            </div>
          )}
          {Object.keys(data.errors).length > 0 && (
            <Notice tone="neutral">部分信息没读到：{Object.entries(data.errors).map(([k, v]) => `${k}（${v}）`).join("；")}</Notice>
          )}
        </>
      )}
    </div>
  );
}
