import { useMemo, useState, type CSSProperties } from "react";
import type { BiOverview, BiRow } from "../../../api/bi";
import Icon from "../../../components/Icon";
import TrendChart, { prevColor, seriesColor } from "../../../components/TrendChart";
import { Card, Delta, Legend, Segmented, ShareBar, Skeleton } from "../../../components/ds";
import { fmtPct } from "../../../components/insights/ui";
import { BiTableView, M, fmtHeadline, fmtMetric, metricItems, metricSeries, rowLabel, type MetricDef } from "./biShared";
import "./overview.css";

// 总览只展示按订单预估的利润，卡片、趋势和店铺表统一注明口径。
const PROFIT = { ...M.predict_gross_profit, label: "订单预估毛利" };
const MARGIN = { ...M.margin, label: "预估毛利率", hint: "订单预估毛利 ÷ 销售额" };
const KPIS = [M.amount, M.order_items, PROFIT, MARGIN, M.spend, M.tacos, M.cvr, M.aov];
const STORE_COLS = [M.amount, M.order_items, M.cvr, M.spend, M.tacos, PROFIT, MARGIN, M.refund_rate]
  .map((d) => ({ key: d.key, label: d.label, def: d }));

export function OverviewLoading() {
  return (
    <div className="bi-overview" aria-busy="true" aria-label="正在读取经营总览">
      <div className="bi-overview-metrics">
        {KPIS.map((d) => <div className="bi-overview-metric" key={d.key}><Skeleton rows={2} height={20} /></div>)}
      </div>
      <div className="bi-panels">
        <Card><Skeleton rows={6} height={34} /></Card>
        <Card><Skeleton rows={6} height={34} /></Card>
      </div>
    </div>
  );
}

export function OverviewBoard({ ov }: { ov: BiOverview }) {
  const [metric, setMetric] = useState(M.amount);
  const [expanded, setExpanded] = useState(false);
  const items = useMemo(() => metricItems([{ defs: KPIS }], ov.totals, ov.prev?.totals, ov.currency), [ov]);
  return (
    <div className="bi-overview">
      <div className="bi-overview-metrics" role="group" aria-label="选择每日趋势指标">
        {items.map((item, i) => {
          const d = item.delta;
          const change = d && (d.tone === "flat" ? "持平" : (d.up ? "上升 " : "下降 ") + d.text);
          return (
            <button key={item.key} type="button" className="bi-overview-metric" aria-pressed={item.key === metric.key}
                    aria-controls="bi-daily" aria-label={item.label + " " + item.value + (change ? "，比上期" + change : "")}
                    title={item.hint} style={{ "--bi-accent": item.color } as CSSProperties}
                    onClick={() => setMetric(KPIS[i])}>
              <span className="bi-overview-metric-top">
                <span>{item.label}</span>
                {d && <Delta {...d} title={`比上期${change}`} />}
              </span>
              <strong className="dsx-num">{item.value}</strong>
            </button>
          );
        })}
      </div>
      <div className="bi-panels">
        <DailyTrend ov={ov} metric={metric} />
        <StoreSummary ov={ov} expanded={expanded} onToggle={() => setExpanded(!expanded)} />
      </div>
      {expanded && (
        <Card title="店铺指标明细" id="bi-store-details" flush>
          {ov.stores.length > 3 && <StoreShare ov={ov} />}
          <BiTableView rows={ov.stores} dim="store" sort="amount" desc currency={ov.currency}
                       compare={!!ov.prev} cols={STORE_COLS} />
        </Card>
      )}
    </div>
  );
}

function period({ start, end }: { start: string; end: string }) {
  if (start === end) return start;
  return start.slice(0, 4) === end.slice(0, 4) ? `${start.slice(5)} – ${end.slice(5)}` : `${start} – ${end}`;
}

function DailyTrend({ ov, metric }: { ov: BiOverview; metric: MetricDef }) {
  const [kind, setKind] = useState<"line" | "bar">("line");
  const chart = useMemo(() => metricSeries(metric, ov.series, ov.prev?.series, ov.currency), [metric, ov]);
  const days = useMemo(() => ov.series.map((d) => d.day), [ov.series]);
  const missing = ov.days - ov.complete_days;
  const hasValues = chart.some((s) => s.points.length > 0);
  return (
    <section className="dsx-card bi-daily" id="bi-daily" aria-label="每日趋势">
      <div className="bi-panel-head">
        <h2 className="dsx-card-title" aria-live="polite">
          {metric.label}趋势{metric.kind === "money" && <small>{ov.currency}</small>}
        </h2>
        <Segmented size="sm" value={kind} onChange={setKind} options={[
          { value: "line", label: <><Icon name="home" size={14} />折线</> },
          { value: "bar", label: <><Icon name="analysis" size={14} />柱状</> },
        ]} />
      </div>
      <Legend items={[
        { label: `本期 ${period(ov)}`, color: chart[0].color, square: kind === "bar" },
        ...(ov.prev && chart.length > 1 ? [{ label: `上期 ${period(ov.prev)}`, color: prevColor(), dashed: true }] : []),
      ]} />
      {hasValues
        ? <TrendChart key={metric.key} series={chart} dayAxis={days} kind={kind} height={224} legend={false} />
        : <div className="bi-no-trend">{missing === ov.days ? "暂无完整业务日" : "这段时间暂无可用的每日数据"}</div>}
      {missing > 0 && <div className="dsx-foot">{missing} 天未同步完整，图中已留空</div>}
    </section>
  );
}

function StoreSummary({ ov, expanded, onToggle }: { ov: BiOverview; expanded: boolean; onToggle: () => void }) {
  const { stores, currency } = ov;
  const max = Math.max(0, ...stores.map((r) => r.amount));
  return (
    <section className="dsx-card bi-store-summary" aria-label="店铺表现">
      <div className="bi-panel-head">
        <h2 className="dsx-card-title">店铺表现<small>{stores.length} 家</small></h2>
        {stores.length > 0 && (
          <button type="button" className="bi-expand" aria-expanded={expanded}
                  aria-controls={expanded ? "bi-store-details" : undefined} onClick={onToggle}>
            {expanded ? "收起明细" : "全部指标"}<Icon name={expanded ? "chev-up" : "chev-down"} size={14} />
          </button>
        )}
      </div>
      {stores.length === 0 ? <div className="bi-no-trend">本期没有店铺记录</div> : (
        <div className="bi-store-scroll">
          <table aria-label="各店销售额对比">
            <thead><tr><th>店铺</th><th>销售额</th><th>{ov.prev ? "销售额环比" : "订单"}</th></tr></thead>
            <tbody>
              {stores.map((r) => (
                <tr key={r.sid}>
                  <td title={`${r.store} · #${r.sid}`}>{rowLabel(r, "store")}</td>
                  <td className="dsx-num" title={fmtMetric(M.amount, r.amount, currency)}>
                    {fmtHeadline(M.amount, r.amount, currency)}
                    {stores.length > 1 && max > 0 && <span className="bi-store-bar" aria-hidden>
                      <i style={{ width: `${Math.max(0, r.amount) / max * 100}%` }} />
                    </span>}
                  </td>
                  <td className="dsx-num">
                    {!ov.prev ? fmtMetric(M.order_items, r.order_items, currency)
                      : r.amount_change == null ? "—"
                      : <span className={r.amount_change > 0 ? "pos" : r.amount_change < 0 ? "neg" : ""}>
                          {r.amount_change > 0 ? "+" : ""}{fmtPct(r.amount_change)}
                        </span>}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      {stores.length === 1 && (
        <dl className="bi-store-extra">
          {[M.volume, M.sessions_total, M.ad_sales_amount, M.refund_rate].map((d) => (
            <div key={d.key}>
              <dt>{d.label}</dt>
              <dd className="dsx-num">{fmtMetric(d, stores[0][d.key], currency)}</dd>
            </div>
          ))}
        </dl>
      )}
      {stores.length <= 3 && stores.filter((r) => r.amount > 0).length > 1 && (
        <div className="bi-store-split">
          <h3>销售额占比</h3>
          <StoreShare ov={ov} />
        </div>
      )}
    </section>
  );
}

/**
 * 店铺占比条的块：颜色按店铺 ID 的固定顺序取（不按销售额排名 —— 排名变了颜色不能跟着换）。
 * 分类色只有四个能保证彼此分得清：超过四家店时，销售额最小的几家并成「其他」（灰）。
 */
function StoreShare({ ov: { stores, currency } }: { ov: BiOverview }) {
  const bySid = [...stores].sort((a, b) => a.sid - b.sid);
  const keep = new Set((stores.length > 4 ? [...stores].sort((a, b) => (b.amount || 0) - (a.amount || 0)).slice(0, 3) : stores).map((r) => r.sid));
  const parts = bySid.filter((r) => keep.has(r.sid)).map((r, i) => ({
    key: String(r.sid), label: r.store || String(r.sid), value: Math.max(0, r.amount || 0),
    color: seriesColor(i), ink: (i === 3 ? "light" : "dark") as "light" | "dark",
  }));
  const rest = stores.filter((r) => !keep.has(r.sid)).reduce((a, r) => a + Math.max(0, r.amount || 0), 0);
  if (rest > 0) parts.push({ key: "rest", label: "其他", value: rest, color: "var(--ds-series-prev)", ink: "dark" });
  return <ShareBar label="各店销售额占比" fmt={(v) => fmtHeadline(M.amount, v, currency)} parts={parts} />;
}
