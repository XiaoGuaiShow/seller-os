import { accountLocal } from "../../../lib/accountStorage";
import { PersonalConnection } from "./PersonalConnection";
import { groupedStoreOptions } from "../../../lib/storeGroups";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { Link, useSearchParams } from "react-router-dom";
import {
  biExportUrl, biOverview, biTable, setPersonalCurrency,
  type BiFilter, type BiOverview, type BiRow, type BiStatus, type BiTable,
} from "../../../api/bi";
import { isRequestInterrupted } from "../../../api/client";
import { patchSettings } from "../../../api/settings";
import { errText } from "../../../lib/errText";
import { saveUrl } from "../../../lib/saveBlob";
import Icon from "../../../components/Icon";
import AppDialog from "../../../components/AppDialog";
import { useConfirm } from "../../../components/ConfirmDialog";
import {
  Button, Card, DateRangePicker, EmptyState, InfoTip, MetaItem, MultiSelect, Notice,
  PageHeader, ProductCell, Segmented, Select, Skeleton,
} from "../../../components/ds";
import { BiMetricBoard, BiTableView, M, fmtHeadline, type Col, type MetricDef, type MetricGroup } from "./biShared";
import { useBiStatus } from "./useBiStatus";
import { CoverageNotice, SyncScope, syncLabel } from "./SyncScope";
import { OverviewBoard, OverviewLoading } from "./OverviewBoard";
import "./header.css";

/**
 * 经营分析（BI）—— 生意整体怎么样、为什么这样。
 *
 * 和「我的店铺」的分工：店铺页回答「今天要做什么」，这里回答「这段时间做得怎么样」。
 * 数据只读本地数据仓（领星「产品表现」按天同步进来），打开页面不调用领星。
 * 口径说明在后端 services/bi/query.py 顶部，前端不重算任何比率。
 */

type Tab = "overview" | "sales" | "ads" | "profit" | "detail";
type RangeKey = "7" | "30" | "90" | "lastm" | "thism" | "custom";
const TABS: { key: Tab; label: string }[] = [
  { key: "overview", label: "总览" }, { key: "sales", label: "销售与流量" },
  { key: "ads", label: "广告" }, { key: "profit", label: "利润" }, { key: "detail", label: "明细" },
];

const iso = (d: Date) => {
  const p = (n: number) => String(n).padStart(2, "0");
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())}`;
};

/** 时间范围 → 起止日。都截至**昨天**：今天的数据还在跑，放进来会把趋势尾巴拉低。 */
function rangeOf(key: RangeKey, custom: { start: string; end: string }, lastDay?: string): { start: string; end: string } {
  const today = lastDay ? new Date(lastDay + "T12:00:00") : new Date();
  if (lastDay) today.setDate(today.getDate() + 1);
  const y = new Date(today); y.setDate(today.getDate() - 1);
  if (key === "custom") return custom;
  if (key === "thism") return { start: iso(new Date(y.getFullYear(), y.getMonth(), 1)), end: iso(y) };
  if (key === "lastm") {
    const s = new Date(today.getFullYear(), today.getMonth() - 1, 1);
    const e = new Date(today.getFullYear(), today.getMonth(), 0);
    return { start: iso(s), end: iso(e) };
  }
  const s = new Date(y); s.setDate(y.getDate() - (Number(key) - 1));
  return { start: iso(s), end: iso(y) };
}

const LS = "seller-os.bi.v1";
function readPrefs(): { range: RangeKey; sids: number[]; compare: boolean; custom?: { start: string; end: string } } {
  try {
    const v = JSON.parse(accountLocal.getItem(LS) || "{}");
    const custom = v.custom?.start && v.custom?.end ? v.custom : undefined;
    const validRange = PRESETS.some((p) => p.key === v.range) && (v.range !== "custom" || custom);
    return { range: validRange ? v.range : "7", custom,
      sids: Array.isArray(v.sids) ? v.sids : [], compare: v.compare !== false };
  } catch { return { range: "7", sids: [], compare: true }; }
}

const PRESETS = [
  { key: "7", label: "近 7 天" }, { key: "30", label: "近 30 天" }, { key: "90", label: "近 90 天" },
  { key: "thism", label: "本月" }, { key: "lastm", label: "上月" }, { key: "custom", label: "自定义" },
];

export default function BiPage() {
  const [params] = useSearchParams();
  if (params.get("source") !== "console") return <BiView key="default" />;
  const start = params.get("start") || "", end = params.get("end") || "";
  const ids = params.get("sids") || "";
  const sids = ids.split(",").map(Number);
  const validDay = (s: string) => /^\d{4}-\d{2}-\d{2}$/.test(s)
    && Number.isFinite(Date.parse(s)) && new Date(s).toISOString().slice(0, 10) === s;
  if (!validDay(start) || !validDay(end) || end < start || Date.parse(end) - Date.parse(start) > 365 * 86400000
      || !/^[1-9]\d*(,[1-9]\d*)*$/.test(ids) || !sids.every(Number.isSafeInteger) || new Set(sids).size !== sids.length) {
    return <Notice tone="bad">会话链接的日期或店铺编号无效，请从原查询重新打开。</Notice>;
  }
  const source = { start, end, sids, currency: params.get("currency") || "" };
  return <BiView key={JSON.stringify(source)} source={source} />;
}

function BiView({ source }: { source?: { start: string; end: string; sids: number[]; currency: string } }) {
  const [params, setParams] = useSearchParams();
  const tab: Tab = (TABS.find((t) => t.key === params.get("tab"))?.key) || "overview";
  const setTab = (t: Tab) => setParams((p) => { const n = new URLSearchParams(p); n.set("tab", t); return n; }, { replace: true });

  const prefs = useMemo(readPrefs, []);
  const [range, setRange] = useState<RangeKey>(source ? "custom" : prefs.range);
  const [custom, setCustom] = useState(() => source ? { start: source.start, end: source.end }
    : prefs.custom ?? rangeOf("7", { start: "", end: "" }));
  const [sids, setSids] = useState<number[]>(source?.sids ?? prefs.sids);
  const [compare, setCompare] = useState(source ? params.get("compare") !== "false" : prefs.compare);
  useEffect(() => {
    if (!source) accountLocal.setItem(LS, JSON.stringify({ range, custom, sids, compare }));
  }, [range, custom, sids, compare, source]);

  const [changingCurrency, setChangingCurrency] = useState(false);
  const { status, error: statusErr, tick, reload } = useBiStatus(changingCurrency);
  const storeList = status?.stores || [];
  // 空筛选代表全部店铺。取各店都已结束的最后一个业务日，不混入仍在营业的站点。
  const selected = sids.length ? sids.map((sid) => storeList.find((s) => s.sid === sid)) : storeList;
  const days = selected.map((s) => s?.last_day);
  const lastDay = days.every(Boolean) ? days.sort()[0] : undefined;
  const needsDates = selected.length > 0 && !lastDay && range !== "custom";
  const r = rangeOf(range, custom, lastDay);
  const filter: BiFilter = useMemo(() => ({ start: r.start, end: r.end, sids, compare }),
    [r.start, r.end, sids, compare]);

  const [currencyErr, setCurrencyErr] = useState("");
  const confirm = useConfirm();
  const [connectionOpen, setConnectionOpen] = useState(false);
  const [syncOpen, setSyncOpen] = useState(false);
  const closeSync = useCallback(() => setSyncOpen(false), []);
  async function changeCurrency(next: BiStatus["currency"]) {
    if (!status || next === status.currency || changingCurrency || status.progress.running) return;
    const accepted = await confirm({
      title: `将经营分析从 ${status.currency} 切换到 ${next}？`,
      message: `当前账号的经营分析、导出和后续同步都将使用 ${next}。切换只保存设置，原币种记录会隐藏。后续同步成功后，会替换同一店铺同一天的记录。` +
        (status.personal ? "原币种的同步和概览计划将暂停取数，请重新核验并保存计划。" :
          status.enabled ? `自动同步已开启，将按最近 ${status.backfill_days} 天的范围分批更新。` : "手动同步前请重新核验店铺目录。"),
      confirmText: `切换为 ${next}`,
    });
    if (!accepted) return;
    setCurrencyErr("");
    setChangingCurrency(true);
    try {
      const saved = status.personal ? await setPersonalCurrency(next)
        : (await patchSettings({ bi_currency: next })).settings.bi_currency;
      if (saved !== next) throw new Error("币种未保存，请刷新后重试");
      // 重新读取服务端的币种和覆盖范围，避免旧报表套用新单位。
      reload();
    } catch (e) {
      setCurrencyErr(errText(e, "切换币种失败，请刷新后核对"));
    } finally { setChangingCurrency(false); }
  }

  const yesterday = lastDay || rangeOf("7", custom).end;
  const storePicker = storeList.length > 0 && (
    <MultiSelect<number> icon="store" allLabel="全部店铺" unit="个店铺" value={sids} onChange={setSids}
                         options={groupedStoreOptions(storeList, (s) => Number(s.sid)).map((o) => ({
                           ...o, label: o.label + " · #" + o.value,
                         }))} />
  );

  return (
    <div className="bi-page dsx-enter" data-single-store={sids.length === 1 || undefined}>
      <PageHeader<Tab>
        title="经营分析"
        meta={status && <SyncMeta status={status} />}
        tabs={status ? TABS : undefined} tab={tab} onTab={setTab}
        actions={status && (
          <>
            {status.personal && <Link className="dsx-btn ghost sm" to="/automation">定时任务</Link>}
            {status.personal && (
              <Button disabled={changingCurrency || status.progress.running} aria-haspopup="dialog"
                      onClick={() => setConnectionOpen(true)}>领星连接</Button>
            )}
            <Button kind="primary" icon="regenerate" title="同步数据" aria-label="同步数据"
                    disabled={changingCurrency || (!!status.personal && !status.lingxing_enabled)}
                    aria-haspopup="dialog" onClick={() => setSyncOpen(true)}>
              同步
            </Button>
          </>
        )}
        toolbar={status && (
          <>
            <DateRangePicker presets={PRESETS} value={range} start={r.start} end={r.end} maxDate={yesterday}
                             onChange={(k) => setRange(k as RangeKey)}
                             onCustom={(start, end) => { setCustom({ start, end }); setRange("custom"); }}
                             compare={compare} onCompare={setCompare} />
            {storePicker}
            <div className="bi-currency">
              {changingCurrency || status.progress.running
                ? <span title="同步或保存期间不能切换币种">{changingCurrency ? "保存中…" : status.currency}</span>
                : <Select<BiStatus["currency"]> value={status.currency} label={status.currency} onChange={changeCurrency}
                    options={[{ value: "USD", label: "美元 USD" }, { value: "CNY", label: "人民币 CNY" }]} />}
              <InfoTip>领星按其汇率折算各店铺金额后汇总。切换币种只影响当前账号的经营分析和后续同步。比率按总和相除计算。</InfoTip>
            </div>
          </>
        )}
      />

      {connectionOpen && status?.personal && createPortal(
        <PersonalConnection connection={status.personal} enabled={status.lingxing_enabled}
          onClose={() => { setConnectionOpen(false); reload(); }} />,
        document.body,
      )}
      {syncOpen && status && createPortal(
        <AppDialog title="同步所选范围" width={780} onClose={closeSync}>
          <SyncScope status={status} filter={filter} storePicker={storePicker}
                     onStart={reload} />
        </AppDialog>,
        document.body,
      )}

      <div className="bi-scroll">
      {source?.currency && status && source.currency !== status.currency && (
        <Notice tone="warn">会话查询使用 {source.currency}，当前数据仓使用 {status.currency}，金额不能直接对比。</Notice>
      )}
      {currencyErr && <Notice tone="bad">{currencyErr}</Notice>}
      {statusErr && <Notice tone="bad">{statusErr}</Notice>}
      {!status && !statusErr && <Card><Skeleton rows={4} /></Card>}
      {status && needsDates && <Notice tone="warn">部分店铺的业务日无法确定，请核对店铺或自选历史日期。</Notice>}
      {status?.personal && !storeList.length && (
        <EmptyState title={status.lingxing_enabled ? "请在领星连接中核验店铺目录" : "请先配置本账号的领星连接"} />
      )}
      {status && !needsDates && (!status.personal || storeList.length > 0) && (
        <div className="dsx-stack dsx-enter" key={tab + status.currency + JSON.stringify(filter)}>
          {tab === "overview" && <OverviewTab filter={filter} tick={tick} status={status} />}
          {tab === "sales" && <FocusTab filter={filter} tick={tick} status={status} focus="sales" />}
          {tab === "ads" && <FocusTab filter={filter} tick={tick} status={status} focus="ads" />}
          {tab === "profit" && <FocusTab filter={filter} tick={tick} status={status} focus="profit" />}
          {tab === "detail" && <DetailTab filter={filter} tick={tick} status={status} />}
        </div>
      )}
      </div>
    </div>
  );
}

/* ── 同步状态 ─────────────────────────────────────────────────────────────── */

function SyncMeta({ status }: { status: BiStatus }) {
  const broken = status.connection.ok === false;
  const lasts = status.coverage.stores.map((s) => s.last).filter(Boolean).sort();
  const last = lasts[lasts.length - 1];
  if (broken && status.personal) return <MetaItem tone="bad">连接失败，请重新核验</MetaItem>;
  if (broken) {
    return (
      <MetaItem tone="bad" title={`${status.connection.error}\n${status.connection.hint}`}>
        领星连不上，同步已暂停 · <Link className="bi-meta-link" to="/store?panel=config">怎么修</Link>
      </MetaItem>
    );
  }
  if (status.progress.running) return <MetaItem>{syncLabel(status)}</MetaItem>;
  if (!last) return <MetaItem tone="idle">{syncLabel(status)}</MetaItem>;
  return (
    <>
      <MetaItem>数据至 {last.slice(5)}</MetaItem>
      <MetaItem>{status.coverage.stores.length} 个店铺</MetaItem>
    </>
  );
}

/* ── 数据加载（仅更新当前查询）───────────────────────────────────────── */

// 筛选和排序变化时丢弃旧结果。仅仓库变化时保留图表和当前选择，慢请求期间的刷新合并为一次。
function useLoad<T>(fn: () => Promise<T>, deps: unknown[], tick: string, status: BiStatus) {
  const [data, setData] = useState<T | null>(null);
  const [err, setErr] = useState("");
  const [loading, setLoading] = useState(true);
  const interrupted = useRef(false);
  const refresh = useRef<() => void>(() => {});
  useEffect(() => {
    let active = true, busy = false, queued = false;
    setData(null);
    setErr("");
    refresh.current = async () => {
      if (busy) { queued = true; return; }
      busy = true;
      interrupted.current = false;
      setLoading(true);
      try {
        const next = await fn();
        if (active) { setData(next); setErr(""); }
      } catch (e) {
        if (active) {
          interrupted.current = isRequestInterrupted(e);
          setErr(errText(e, "读取失败"));
        }
      } finally {
        busy = false;
        if (active) {
          if (queued) { queued = false; refresh.current(); }
          else setLoading(false);
        }
      }
    };
    return () => { active = false; };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, deps);
  // eslint-disable-next-line react-hooks/exhaustive-deps
  useEffect(() => { refresh.current(); }, [...deps, tick]);
  // 末次报表读取可能恰好断网。下一次状态查询成功时补读，即使已经没有新的入库进度。
  useEffect(() => {
    if (interrupted.current) refresh.current();
  }, [status]);
  return { data, err, loading };
}

type ReportProps = { filter: BiFilter; tick: string; status: BiStatus };

function Incomplete({ ov }: { ov: BiOverview }) {
  const missing = ov.days - ov.complete_days;
  const parts: React.ReactNode[] = [];
  if (ov.prev) parts.push(<span key="p">虚线是上一期（{ov.prev.start.slice(5)} ~ {ov.prev.end.slice(5)}），按第几天对齐</span>);
  if (missing > 0) parts.push(<span key="m">有 {missing} 天还没同步全，这些天先不画</span>);
  if (!parts.length) return null;
  return <>{parts.map((x, i) => <span key={i}>{i > 0 && " · "}{x}</span>)}</>;
}

/* ── 总览 ─────────────────────────────────────────────────────────────────── */

function OverviewTab({ filter, tick, status }: ReportProps) {
  const { data: ov, err, loading } = useLoad(() => biOverview(filter), [filter], tick, status);
  if (err && !ov) return <Notice tone="bad">{err}</Notice>;
  if (loading && !ov) return <OverviewLoading />;
  if (!ov) return null;
  const cur = ov.currency;
  const notice = <>
    {err && <Notice tone="bad">刷新失败，仍显示上次结果 · {err}</Notice>}
    <CoverageNotice coverage={ov.coverage} status={status} />
  </>;
  if (ov.coverage?.available === 0) return notice;
  return (
    <>
      {notice}
      <OverviewBoard ov={ov} />
      {ov.movers && (ov.movers.up.length > 0 || ov.movers.down.length > 0) && (
        <div className="dsx-grid c2">
          <Movers title="销售额增长最多的商品" desc="按比上期增加的金额排序" rows={ov.movers.up} currency={cur} />
          <Movers title="销售额下降最多的商品" desc="按比上期减少的金额排序" rows={ov.movers.down} currency={cur} />
        </div>
      )}
    </>
  );
}

function Movers({ title, desc, rows, currency }: { title: string; desc: string; rows: BiRow[]; currency: string }) {
  const max = Math.max(1, ...rows.map((r) => Math.abs(r.amount_delta || 0)));
  return (
    <Card title={title} desc={desc} flush>
      {rows.length === 0 ? <EmptyState compact icon="bi" title="没有" /> : (
        <ul className="bi-movers">
          {rows.map((r) => {
            const d = r.amount_delta || 0;
            return (
              <li key={`${r.sid}:${r.asin}`}>
                <ProductCell image={r.image} title={r.item_name || r.asin} asin={r.asin} sub={r.store} size={36} />
                <div className="bi-mover-v">
                  <span className={"dsx-num " + (d < 0 ? "neg" : "pos")}>{d > 0 ? "+" : ""}{fmtHeadline(M.amount, d, currency)}</span>
                  <span className="bi-mover-bar"><i className={d < 0 ? "neg" : "pos"} style={{ width: `${(Math.abs(d) / max) * 100}%` }} /></span>
                  <small className="dsx-num">{fmtHeadline(M.amount, r.amount_prev ?? null, currency)} → {fmtHeadline(M.amount, r.amount, currency)}</small>
                </div>
              </li>
            );
          })}
        </ul>
      )}
    </Card>
  );
}

/* ── 销售与流量 / 广告 / 利润：同一个骨架，不同的指标 ─────────────────────── */

const FOCUS: Record<"sales" | "ads" | "profit", {
  kpis: MetricGroup[]; cols: MetricDef[]; sort: string; desc: boolean; table: string; tableDesc: string; note?: string;
}> = {
  sales: {
    kpis: [
      { label: "销售", defs: [M.amount, M.order_items, M.volume, M.aov, M.refund_rate] },
      { label: "流量", defs: [M.sessions_total, M.page_views_total, M.cvr, M.buy_box] },
    ],
    cols: [M.amount, M.order_items, M.sessions_total, M.cvr, M.buy_box, M.refund_rate],
    sort: "amount", desc: true, table: "商品销售与流量", tableDesc: "按销售额从高到低",
  },
  ads: {
    kpis: [
      { label: "花费与回报", defs: [M.spend, M.ad_sales_amount, M.acos, M.tacos, M.roas] },
      { label: "点击与依赖度", defs: [M.cpc, M.ctr, M.ad_order_share] },
    ],
    cols: [M.spend, M.ad_sales_amount, M.acos, M.tacos, M.amount],
    sort: "spend", desc: true, table: "商品广告", tableDesc: "按广告花费从高到低",
  },
  profit: {
    kpis: [
      { label: "毛利", defs: [M.predict_gross_profit, M.margin, M.gross_profit, M.settled_margin] },
      { label: "影响毛利的", defs: [M.amount, M.spend, M.return_count] },
    ],
    cols: [M.amount, M.predict_gross_profit, M.margin, M.gross_profit, M.settled_margin, M.spend, M.tacos, M.refund_rate],
    sort: "predict_gross_profit", desc: false, table: "商品毛利", tableDesc: "按订单预估毛利从低到高",
    note: "数据来自领星产品表现。预估毛利按下单时计算，结算毛利随结算进度更新，近期数据可能不完整。",
  },
};

function FocusTab({ filter, tick, focus, status }: ReportProps & { focus: "sales" | "ads" | "profit" }) {
  const cfg = FOCUS[focus];
  const [sort, setSort] = useState(cfg.sort);
  const [desc, setDesc] = useState(cfg.desc);
  const restoreSortFocus = useRef(false);
  const ov = useLoad(() => biOverview(filter), [filter], tick, status);
  const tb = useLoad(() => biTable(filter, { dim: "asin", sort, desc, limit: 50 }), [filter, sort, desc], tick, status);
  const onSort = (k: string) => { if (k === sort) setDesc((d) => !d); else { setSort(k); setDesc(true); } };
  if (ov.err && !ov.data) return <Notice tone="bad">{ov.err}</Notice>;
  if (ov.loading && !ov.data) return <LoadingBoard />;
  if (!ov.data) return null;
  const cur = ov.data.currency;
  const notice = <>
    {ov.err && <Notice tone="bad">刷新失败，仍显示上次结果 · {ov.err}</Notice>}
    <CoverageNotice coverage={ov.data.coverage} status={status} />
  </>;
  const incomplete = focus === "profit" && ov.data.coverage && ov.data.coverage.complete < ov.data.coverage.total;
  if (ov.data.coverage?.available === 0) return notice;
  return (
    <>
      {notice}
      <BiMetricBoard groups={cfg.kpis} cur={ov.data.totals} prev={ov.data.prev?.totals} series={ov.data.series}
                     prevSeries={ov.data.prev?.series} currency={cur}
                     footnote={<>{cfg.note && <span>{cfg.note} </span>}<Incomplete ov={ov.data} /></>} />
      <Card title={cfg.table} desc={incomplete ? "本期数据不完整，暂停商品毛利排名" : cfg.tableDesc} flush
            actions={<Link className="dsx-btn ghost sm" to="/bi?tab=detail">全部明细<Icon name="arrow-right" size={14} /></Link>}>
        {incomplete ? <EmptyState compact icon="bi" title="可在全部明细中查看已同步记录" />
          : tb.err ? <div className="bi-pad"><Notice tone="bad">{tb.err}</Notice></div>
          : tb.loading && !tb.data ? <div className="bi-pad"><Skeleton rows={5} /></div>
          : tb.data && (tb.data.rows.length === 0
            ? <EmptyState compact icon="bi" title="这段时间没有数据" desc="换一个时间范围，或者确认这几天已经同步完。" />
            : <BiTableView rows={tb.data.rows} dim="asin" sort={sort} desc={desc} onSort={onSort} restoreSortFocus={restoreSortFocus} currency={cur}
                           compare={tb.data.coverage?.comparable ?? filter.compare} cols={cfg.cols.map((d) => ({ key: d.key, label: d.label, def: d }))} />)}
      </Card>
    </>
  );
}

/* ── 明细 ─────────────────────────────────────────────────────────────────── */

const DETAIL_COLS: MetricDef[] = [
  M.amount, M.order_items, M.volume, M.aov, M.sessions_total, M.cvr, M.buy_box,
  M.spend, M.acos, M.tacos, M.predict_gross_profit, M.margin, M.gross_profit, M.settled_margin, M.refund_rate,
];

function DetailTab({ filter, tick, status }: ReportProps) {
  const [params] = useSearchParams();
  const source = params.get("source") === "console" ? params : null;
  const initialDim = source?.get("dim");
  const [dim, setDim] = useState<BiTable["dim"]>(initialDim === "parent" || initialDim === "store" ? initialDim : "asin");
  const [sort, setSort] = useState(source?.get("sort") || "amount");
  const [desc, setDesc] = useState(source?.get("order") !== "asc");
  const restoreSortFocus = useRef(false);
  // ASIN 详情页「在经营分析里看」带着 ?q=<ASIN> 进来
  const [q, setQ] = useState(() => new URLSearchParams(window.location.search).get("q") || "");
  const [qDeb, setQDeb] = useState(q);
  useEffect(() => { const t = window.setTimeout(() => setQDeb(q.trim()), 300); return () => window.clearTimeout(t); }, [q]);
  const search = dim === "store" ? "" : qDeb;
  const tb = useLoad(() => biTable(filter, { dim, sort, desc, limit: 500, q: search }), [filter, dim, sort, desc, search], tick, status);
  const onSort = (k: string) => { if (k === sort) setDesc((d) => !d); else { setSort(k); setDesc(true); } };
  const [exporting, setExporting] = useState(false);
  const cols: Col[] = [
    ...DETAIL_COLS.map((d) => ({ key: d.key, label: d.label, def: d })),
    ...(dim !== "store" ? [
      { key: "avg_star", label: "评分", sortable: false, render: (r: BiRow) => (r.avg_star ? r.avg_star.toFixed(1) : "—") },
      { key: "afn_fulfillable_quantity", label: "FBA 可售", sortable: false,
        render: (r: BiRow) => (r.afn_fulfillable_quantity == null ? "—" : String(Math.round(r.afn_fulfillable_quantity))) },
    ] : []),
  ];
  return (
    <Card flush title="明细" desc={tb.data ? `共 ${tb.data.total} 行${tb.data.total > tb.data.rows.length ? `，显示前 ${tb.data.rows.length} 行` : ""}` : undefined}
          actions={
            <>
              <Segmented<BiTable["dim"]> size="sm" value={dim} onChange={setDim} options={[
                { value: "asin", label: "按 ASIN" }, { value: "parent", label: "按父 ASIN" }, { value: "store", label: "按店铺" },
              ]} />
              {dim !== "store" && (
                <span className="dsx-search">
                  <Icon name="search" size={14} />
                  <input className="dsx-input" placeholder="搜 ASIN / 标题" value={q} onChange={(e) => setQ(e.target.value)} />
                </span>
              )}
              <Button icon="download" disabled={exporting || tb.loading || !tb.data || (dim !== "store" && q.trim() !== search)} onClick={async () => {
                setExporting(true);
                try { await saveUrl(biExportUrl(filter, dim, sort, search, desc), `经营分析-${dim}-${filter.start}_${filter.end}.csv`); }
                finally { setExporting(false); }
              }}>{exporting ? "导出中…" : "导出 CSV"}</Button>
            </>
          }>
      {tb.data && (status.progress.running || tb.data.coverage?.reason) && <div className="bi-detail-coverage"><CoverageNotice coverage={tb.data.coverage} status={status} /></div>}
      {tb.err && <div className="bi-pad"><Notice tone="bad">{tb.err}</Notice></div>}
      {tb.loading && !tb.data ? <div className="bi-pad"><Skeleton rows={6} /></div> : tb.data && (
        tb.data.coverage?.available === 0 ? null : tb.data.rows.length === 0 ? <EmptyState icon="search" title={search ? `没有找到「${qDeb}」` : "这段时间没有数据"} desc={search ? "试试 ASIN 的一部分，或者换个时间范围。" : "换一个时间范围，或者确认这几天已经同步完。"} /> : (
          <>
            <BiTableView rows={tb.data.rows} dim={dim} sort={sort} desc={desc} onSort={onSort} restoreSortFocus={restoreSortFocus}
                         currency={tb.data.currency} compare={tb.data.coverage?.comparable ?? filter.compare} cols={cols} />
            {tb.data.total > tb.data.rows.length && (
              <div className="dsx-table-foot"><span>只显示前 {tb.data.rows.length} 行</span><span>导出 CSV 是全部 {tb.data.total} 行</span></div>
            )}
          </>
        )
      )}
    </Card>
  );
}

function LoadingBoard() {
  return (
    <section className="dsx-card dsx-mboard" aria-busy>
      <div className="dsx-mboard-rail"><div className="bi-pad"><Skeleton rows={6} height={28} /></div></div>
      <div className="dsx-mboard-chart"><Skeleton rows={6} height={34} /></div>
    </section>
  );
}
