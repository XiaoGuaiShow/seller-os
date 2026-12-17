import { groupedStoreOptions } from "../../../lib/storeGroups";
import { useFabAvoid } from "../../../lib/fabPosition";
import { useEffect, useMemo, useRef, useState } from "react";
import {
  fetchAdsBoard, fetchCockpitStatus, fetchHourly, type CockpitStatus,
  type AdsBoard as AdsBoardData, type AdsCurrency, type AdScope, type AdjustIntent, type Campaign,
  type HourlyResult,
} from "../../../api/cockpit";
import AdjustDrawer from "./AdjustDrawer";
import { errText } from "../../../lib/errText";
import { fmtMoney } from "../lingxingCurrency";
import LingXingGate from "./LingXingGate";
import TrendChart from "../../../components/TrendChart";
import {
  Button, Card, Delta as DsDelta, EmptyState, InfoTip, InsightCard, Meter, Notice, Pill, Segmented, Select, Skeleton, StatGroup, TableScroll,
  type InsightTone, type MetricItem,
} from "../../../components/ds";
import Flag from "../../../components/Flag";

/**
 * 广告看板。
 *
 * 和亚马逊后台的差别全在"把数字翻译成该不该动手"：每个活动都拿它自己的
 * 目标 ACOS（毛利率推的）当尺子，超了就标红并给出**能直接点的**调整建议；
 * 今日预算进度条让"下午就烧完"这件事在列表里一眼可见；小时曲线是后台最难看的
 * 那块，这里点开就有。
 */

const HEALTH_TEXT: Record<string, string> = {
  good: "达标", watch: "偏高", bad: "亏损", unknown: "无基准",
};

function pct(v: number | null | undefined, digits = 1): string {
  if (v == null) return "—";
  return `${(v * 100).toFixed(digits)}%`;
}

function readWindow(from: string, to: string): string {
  const format = (iso: string) => new Date(iso).toLocaleString("zh-CN", {
    month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit", hour12: false,
  });
  const a = format(from), b = format(to);
  if (a === b) return a;
  return a + "–" + (a.slice(0, 5) === b.slice(0, 5) ? b.slice(-5) : b);
}

function num(v: number | null | undefined, digits = 0): string {
  if (v == null) return "—";
  return v.toLocaleString(undefined, { maximumFractionDigits: digits });
}

/** 环比（百分比数值，如 16.6 表示 +16.6%）→ 精装环比胶囊。invert：变大是坏事（花费、ACOS）。 */
function deltaItem(value: number | null | undefined, invert?: boolean, unit = "%"): MetricItem["delta"] {
  if (value == null || !Number.isFinite(value)) return null;
  const zero = Math.abs(value) < 0.05;
  const good = invert ? value < 0 : value > 0;
  return { text: zero ? "持平" : `${Math.abs(value).toFixed(1)}${unit}`, up: value > 0, tone: zero ? "flat" : good ? "good" : "bad" };
}

function InlineDelta({ value }: { value: number | null }) {
  const d = deltaItem(value, true);
  return d ? <DsDelta {...d} /> : null;
}

/** 24 小时累计花费：用全站统一的趋势图（横轴是「几时」）。 */
function HourChart({ result, names }: { result: HourlyResult; names?: Record<string, string> }) {
  const series = result.series.filter(s => s.points.length > 0);
  if (series.length === 0) return <EmptyState compact icon="schedule" title="这天没有小时数据" />;
  return (
    <TrendChart height={220} series={series.map((s) => ({
      name: names?.[`${result.sid}:${s.campaign_id}`] || `活动 ${s.campaign_id}`,
      fmt: (n: number) => num(n, 2),
      points: s.points.map((p) => ({ day: `${String(p.hour).padStart(2, "0")}时`, value: p.spend_cumulative })),
    }))} />
  );
}

const SEV_TONE: Record<string, InsightTone> = { crit: "bad", warn: "warn", info: "info" };
const SEV_IMPACT: Record<string, string> = { crit: "影响大", warn: "留意", info: "提醒" };

function CampaignRow({ c, showTools, cached, onAdjust, onHourly }: {
  c: Campaign;
  showTools: boolean;
  cached: boolean;
  onAdjust: (intent: AdjustIntent, label: string, unit: string) => void;
  onHourly: (c: Campaign) => void;
}) {
  const [open, setOpen] = useState(false);
  const isSp = c.ad_type === "sp";
  const used = isSp ? c.budget_used_pct : null;
  const over = c.health === "bad" || c.health === "watch";
  return (
    <>
      <tr className={"ads-row" + (open ? " open" : "")}>
        <td>
          <div className="ads-camp">
            <button className={"ads-toggle" + (open ? " open" : "")} onClick={() => setOpen(o => !o)}
                    aria-label={open ? "收起" : "展开"} aria-expanded={open}>
              <svg width="10" height="10" viewBox="0 0 10 10" aria-hidden="true"><path d="M3.5 2l3 3-3 3" fill="none" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" strokeLinejoin="round"/></svg>
            </button>
            <div className="ads-camp-text">
              <span className="ads-camp-name" title={c.name}>{c.name}</span>
              <span className="ads-camp-sub">
                <Flag code={[c.marketplace, c.store]} />
                <span>{c.store}</span>
                <Pill>{c.ad_type.toUpperCase()}</Pill>
                {c.state && c.state !== "enabled" && <Pill>{c.state}</Pill>}
                {c.serving_status?.includes("OUT_OF_BUDGET") && <Pill tone="warn">出预算</Pill>}
                {c.anomalies.length > 0 && <Pill tone="bad" title={c.anomalies.map(a => a.label).join("、")}>{c.anomalies.length} 个问题</Pill>}
              </span>
            </div>
          </div>
        </td>
        <td className="num"><span className="ads-cell-v">{fmtMoney(c.spend, c.currency)}<InlineDelta value={c.spend_change_pct} /></span></td>
        <td className="num">{fmtMoney(c.sales, c.currency)}</td>
        <td className="num">{c.orders}</td>
        <td className="num">
          <span className={"ads-acos " + c.health}>{pct(c.acos)}</span>
          <span className="ads-target"> / {c.target_acos != null ? pct(c.target_acos, 0) : "—"}</span>
        </td>
        <td className="num">{fmtMoney(c.cpc, c.currency)}</td>
        {showTools && <>
          <td className="ads-pace-cell" title={used != null ? `今日已花 ${fmtMoney(c.today_spend, c.currency)} / 预算 ${fmtMoney(c.daily_budget, c.currency)}` : undefined}>
            {used != null ? <Meter value={used / 100} tone={used >= 90 ? "warn" : "brand"} label={`${used}%`} /> : <span className="muted">—</span>}
          </td>
          <td className="ads-actions" data-fab-avoid="column">
            {isSp ? <>
              <Button size="sm" kind="ghost" icon="report" onClick={() => onHourly(c)}>小时</Button>
              <Button size="sm" disabled={cached || !c.daily_budget} onClick={() => onAdjust({
                op_type: "campaign_budget", sid: c.sid, target_id: c.campaign_id,
                target_name: c.name, cur_value: c.daily_budget,
                new_value: c.daily_budget,
                rationale: "驾驶舱手动调整",
              }, "调整日预算", "")}>调预算</Button>
            </> : <span className="muted">仅查看</span>}
          </td>
        </>}
      </tr>
      {open && (
        <tr className="ads-detail-row">
          <td colSpan={showTools ? 8 : 6}>
            <div className="ads-detail">
              <dl className="ads-detail-metrics">
                <div><dt>曝光</dt><dd className="dsx-num">{num(c.impressions)}</dd></div>
                <div><dt>点击</dt><dd className="dsx-num">{num(c.clicks)}</dd></div>
                <div><dt>CTR</dt><dd className="dsx-num">{pct(c.ctr, 2)}</dd></div>
                <div><dt>CVR</dt><dd className="dsx-num">{pct(c.cvr, 1)}</dd></div>
                <div><dt>ROAS</dt><dd className="dsx-num">{num(c.roas, 2)}</dd></div>
                <div><dt>健康度</dt><dd><Pill tone={c.health === "good" ? "good" : over ? (c.health === "bad" ? "bad" : "warn") : "neutral"}>{HEALTH_TEXT[c.health]}</Pill></dd></div>
                {c.breakeven_acos != null && <div><dt>手动毛利率参考线</dt><dd className="dsx-num">{pct(c.breakeven_acos, 0)}</dd></div>}
              </dl>
              {c.anomalies.length > 0 && (
                <div className="ads-detail-issues">
                  {c.anomalies.map(a => (
                    <InsightCard key={a.code} tone={SEV_TONE[a.severity] || "info"} impact={SEV_IMPACT[a.severity]}
                      title={a.label} detail={a.detail}
                      actions={!cached && isSp && a.intent && (
                        <Button size="sm" kind="primary" onClick={() => onAdjust(a.intent!, a.label, "")}>
                          按建议调整 → {a.intent.new_value}
                        </Button>
                      )} />
                  ))}
                </div>
              )}
            </div>
          </td>
        </tr>
      )}
    </>
  );
}

type StoreOpt = { sid: number; store: string; marketplace: string };

function ReportGaps({ board }: { board: AdsBoardData }) {
  const affected = board.coverage?.filter(s => s.gaps.length);
  if (!affected?.length) return null;
  const names = (period: "current" | "previous" | "today") =>
    affected.filter(s => s.gaps.some(g => g.period === period)).map(s => {
      const types = new Set(s.gaps.filter(g => g.period === period).map(g => g.ad_type.toUpperCase()));
      return `${s.store || `店铺 ${s.sid}`}（${[...types].join("、")}）`;
    }).join("、");
  const current = names("current"), previous = names("previous"), today = names("today");
  const messages: string[] = [];
  if (current) {
    messages.push(`${current} 的本期活动报表未取全，暂停合计和整体排名。`
      + (board.by_store.length ? "仅显示报表完整的店铺及建议。" : "暂不提供调整建议。"));
  } else if (previous) {
    messages.push(`${previous} 的上期活动报表未取全，暂停相关环比。`);
  }
  if (today && today !== current) messages.push(`${today} 今日数据不全，暂不显示预算进度和建议。`);
  return (
    <Notice tone="warn">
      {messages.join("")}
      {affected.map(s => {
        const history = s.gaps.flatMap(g => g.prior ? [{ date: g.date, kind: g.ad_type.toUpperCase(), ...g.prior }] : []);
        const days = s.verified ?? [];
        if (!history.length && !days.length) return null;
        return (
          <details key={s.sid}>
            <summary>{s.store} · 查看可核实的金额</summary>
            {days.map(d => <div key={d.date}>{d.date}　花费 {fmtMoney(d.spend, s.currency)}　销售额 {fmtMoney(d.sales, s.currency)}</div>)}
            {history.map(d => <div key={d.date}>{d.date} {d.kind}（该类型上次完整记录，{new Date(d.synced_at).toLocaleString("zh-CN")} 取得）　花费 {fmtMoney(d.spend, s.currency)}　销售额 {fmtMoney(d.sales, s.currency)}</div>)}
          </details>
        );
      })}
    </Notice>
  );
}

export default function AdsBoard({ lead }: { lead?: React.ReactNode } = {}) {
  const avoidActions = useFabAvoid();
  const [board, setBoard] = useState<AdsBoardData | null>(null);
  const [source, setSource] = useState<"local" | "manual" | "stale">("local");
  const [sync, setSync] = useState<CockpitStatus["sync"] | null>(null);
  const seenSync = useRef<string | null | undefined>(undefined);
  const [refreshing, setRefreshing] = useState(false);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [days, setDays] = useState(7);
  const [adType, setAdType] = useState<AdScope>();
  const [continuing, setContinuing] = useState(false);
  const pending = useRef<AbortController | null>(null);
  const [currency, setCurrency] = useState<AdsCurrency>();
  const [store, setStore] = useState<number | "all">("all");
  // 店铺下拉的选项单独存：选中某店后后端只回这一家，不能再从 board.by_store 取选项。
  const [stores, setStores] = useState<StoreOpt[]>([]);
  const [hourly, setHourly] = useState<HourlyResult | null>(null);
  const [hourlyBusy, setHourlyBusy] = useState(false);
  const [drawer, setDrawer] = useState<
    { intent: AdjustIntent; label: string; unit: string } | null>(null);
  const [showNotes, setShowNotes] = useState(false);
  const [allIssues, setAllIssues] = useState(false);
  const hourRef = useRef<HTMLDivElement>(null);
  const request = useRef(0);

  /**
   * 选店要让**后端**按这家店重算，而不是前端过滤：
   *  · 合计 / 环比 / 目标 ACOS 都是按所选范围算的，前端过滤只能改活动表，
   *    顶部 KPI 还是全部店铺的数（以前就是这样，选了店 KPI 不变）；
   *  · 活动表是全局 top 25，前端过滤会把这家店排在 25 名以外的活动全丢掉。
   */
  const load = (manual = false, background = false) => {
    const id = ++request.current;
    pending.current?.abort();
    pending.current = new AbortController();
    setContinuing(false); setRefreshing(manual);
    if (!background) {
      setAllIssues(false); setHourly(null); setDrawer(null); setHourlyBusy(false);
      if (!manual) { setBoard(null); setSource("local"); }
    }
    setLoading(true); setError("");
    const accept = (b: AdsBoardData | null) => {
      if (id !== request.current) return;
      if (!b) {
        if (background && board) throw new Error("本地数据尚未取全");
        return;
      }
      if (!b.scope.ad_type || (adType && b.scope.ad_type !== adType) || b.scope.days !== days ||
          (store !== "all" && (b.scope.sids.length !== 1 || b.scope.sids[0] !== store))) {
        throw new Error("未收到所选范围的广告报表，请确认看板服务已更新。");
      }
      if (b.scope.store_count > 1 && (!b.exchange || !b.currency || (currency && b.currency !== currency))) {
        throw new Error("未收到指定币种的广告汇总，请确认看板服务已更新。");
      }
      setBoard(b);
      setSource(b.cache_stale ? "stale" : manual ? "manual" : "local");
      if (store === "all") {
        setStores((b.coverage ?? b.by_store).map(s => ({ sid: s.sid, store: s.store, marketplace: s.marketplace })));
      }
    };
    fetchAdsBoard({ days, currency, adType, sids: store === "all" ? "" : String(store),
      force: manual,
      signal: pending.current.signal, onContinue: () => { if (id === request.current) setContinuing(true); } })
      .then(accept)
      .catch(e => {
        if (id !== request.current) return;
        setError(errText(e, "加载失败"));
        setSource("stale");
      })
      .finally(() => {
        if (id === request.current) { setLoading(false); setRefreshing(false); }
      });
  };

  useEffect(() => {
    load();
    return () => { request.current++; pending.current?.abort(); };
  }, [days, store, currency, adType]);

  // 只看本机预热状态。每个完成时间最多读取一次，后台标签页不轮询。
  useEffect(() => {
    let closed = false, checking = false;
    const check = async () => {
      if (checking || document.hidden) return;
      checking = true;
      try {
        const { sync: current } = await fetchCockpitStatus();
        if (!closed) setSync(current);
      } catch { /* 状态接口不可用时仍可查看本地日报。 */ }
      finally { checking = false; }
    };
    void check();
    const timer = window.setInterval(check, 30000);
    document.addEventListener("visibilitychange", check);
    return () => {
      closed = true; window.clearInterval(timer);
      document.removeEventListener("visibilitychange", check);
    };
  }, []);

  useEffect(() => {
    if (!sync || loading || drawer || hourlyBusy) return;
    const previous = seenSync.current;
    seenSync.current = sync.ads_ready_at ?? null;
    if (previous !== undefined && sync.ads_ready_at && previous !== sync.ads_ready_at &&
        (sync.ads_ready_days ?? 0) >= days) load(false, true);
  }, [sync, loading, drawer, hourlyBusy, days]);

  const syncFailed = source !== "manual" && sync?.enabled && !sync.running &&
    (sync.last_result?.ads_ok ?? sync.last_result?.ok) === false;
  const cached = source === "stale" || refreshing || !!syncFailed;
  const campaigns = board?.by_campaign ?? [];
  const showTools = campaigns.some(c => c.ad_type === "sp");
  const campaignNames = useMemo(() => Object.fromEntries(
    campaigns.filter(c => c.ad_type === "sp").map(c => [`${c.sid}:${c.campaign_id}`, c.name]),
  ), [campaigns]);

  const showHourly = async (c: Campaign) => {
    if (c.ad_type !== "sp") return;
    const id = request.current;
    setHourlyBusy(true);
    try {
      const result = await fetchHourly(c.sid, [c.campaign_id]);
      if (id !== request.current) return;
      setHourly(result);
      requestAnimationFrame(() => hourRef.current?.scrollIntoView({ behavior: "smooth", block: "nearest" }));
    } catch (e: any) {
      if (id === request.current) setError(errText(e, "小时数据取不到"));
    } finally { if (id === request.current) setHourlyBusy(false); }
  };

  const t = board?.totals;
  const partial = board?.coverage?.some(s => s.gaps.some(g => g.period === "current"));
  const target = store === "all"
    ? (board?.by_store?.length === 1 ? board.by_store[0].target : undefined)
    : board?.by_store?.find(s => s.sid === store)?.target;

  const multiStore = store === "all" && stores.length > 1;
  const summaryCurrency = currency ?? board?.currency;
  const missing = board?.exchange?.missing;
  const unranked = !!missing?.current.length;
  const skipped = board?.scope.skipped ?? [];
  const notes = [...new Set((board?.by_store ?? []).map(s => s.target?.note).filter(Boolean))];
  const showDetails = notes.length > 0 || skipped.length > 0;
  const money = (value: number | null | undefined) => fmtMoney(value, board?.currency);

  const kpis: MetricItem[] = [
    { key: "spend", color: "var(--viz-ads)", label: "广告花费", icon: "wallet", value: money(t?.spend), delta: deltaItem(board?.delta.spend_pct, true) },
    { key: "sales", color: "var(--viz-sales)", label: "广告销售额", icon: "trend-up", value: money(t?.sales), delta: deltaItem(board?.delta.sales_pct) },
    { key: "orders", color: "var(--viz-sales)", label: "订单", icon: "orders", value: num(t?.orders), delta: deltaItem(board?.delta.orders_pct) },
    { key: "acos", color: "var(--viz-ads)", label: "ACOS", icon: "percent", value: pct(t?.acos), hint: target?.note || "",
      delta: deltaItem(board?.delta.acos_delta != null ? board.delta.acos_delta * 100 : null, true, " 个点") },
    { key: "cpc", color: "var(--viz-ads)", label: "CPC", icon: "coins", value: money(t?.cpc) },
    { key: "clicks", color: "var(--viz-traffic)", label: "点击", icon: "click", value: num(t?.clicks) },
  ];
  const issues = board?.anomalies ?? [];
  const shownIssues = allIssues ? issues : issues.slice(0, 3);

  return (
    <div className="dsx-stack ads-board">
      <div className="ads-toolbar">
        <div className="dsx-toolbar-start">
          {lead}
          {lead && <span className="dsx-vsep" />}
          <Segmented<string> value={String(days)} onChange={(v) => setDays(Number(v))} options={[
            { value: "1", label: "昨天" }, { value: "7", label: "近 7 天" }, { value: "14", label: "近 14 天" }, { value: "30", label: "近 30 天" },
          ]} />
          <div className="ads-types" role="group" aria-label="广告类型">
            <Segmented<AdScope> value={adType ?? board?.scope.ad_type ?? "all"} onChange={setAdType} options={[
              { value: "all", label: "全部广告" },
              { value: "sp", label: <span title="商品推广">SP</span> },
              { value: "sb", label: <span title="品牌推广，含品牌视频">SB</span> },
              { value: "sd", label: <span title="展示推广">SD</span> },
            ]} />
          </div>
          {stores.length > 1 && (
            <Select<string> icon="store" value={String(store)} onChange={(v) => setStore(v === "all" ? "all" : Number(v))}
              options={[{ value: "all", label: "全部店铺" }, ...groupedStoreOptions(stores, (x) => String(x.sid))]} />
          )}
          {multiStore && (summaryCurrency === "USD" || summaryCurrency === "CNY") && (
            <div className="ads-currency">
              <Select<AdsCurrency> value={summaryCurrency} onChange={setCurrency}
                options={[{ value: "USD", label: "美元 USD" }, { value: "CNY", label: "人民币 CNY" }]} />
              <InfoTip>
                按各店报表所属月份的领星「我的汇率」折算花费和销售额，再计算 ACOS、CPC 和环比。活动和分店明细保留本币。
                {!!board?.exchange?.months.length && <>
                  <br />每单位原币折合人民币
                  {board.exchange.months.map(({ account, month, rates }) => (
                    <span className="ads-fx-month" key={account + month}>
                      {month} · {account}<br />
                      {Object.entries(rates).filter(([code]) => code !== "CNY")
                        .map(([code, rate]) => code + " " + Number(rate)).join(" · ")}
                    </span>
                  ))}
                </>}
              </InfoTip>
            </div>
          )}
        </div>
        <div className="dsx-toolbar-end">
          {showDetails && <Button size="sm" kind="ghost" onClick={() => setShowNotes(v => !v)}>
            {showNotes ? "收起说明" : "投放说明"}{skipped.length ? ` · 已跳过 ${skipped.length} 店` : ""}
          </Button>}
          {board?.data_from && board.data_to && (
            <span className="ads-asof" role="status" title="本期、环比期日报和汇率的实际取数时间">
              {cached ? "缓存" : source === "manual" ? "领星取数" : "本地同步"} · {readWindow(board.data_from, board.data_to)}
            </span>
          )}
          <Button icon="regenerate" onClick={() => load(true)} disabled={loading}>{refreshing ? "核对中…" : "刷新"}</Button>
        </div>
      </div>

      <LingXingGate error={error} />
      {!loading && syncFailed && <Notice tone="warn">
        上次预热未完成。{sync?.last_result?.error} {board ? "仍显示上次缓存。" : ""}
      </Notice>}
      {cached && board && !loading && !syncFailed && <Notice tone="warn">
        {error ? "本轮核对未完成" : "部分数据已过期"}，仍显示上次缓存。请稍后刷新。
      </Notice>}
      {!loading && !board && !error && <Notice tone="neutral">
        {sync?.running ? "后台正在同步，备齐后自动显示。" : "所选范围还没有完整缓存。点「刷新」向领星读取本期和环比期。"}
      </Notice>}
      {sync?.enabled === false && source !== "manual" && !sync.running &&
        <Notice tone="neutral">后台预热未开启。可在<a href="/automation?step=cockpit_sync">自动化</a>中开启广告看板预热。</Notice>}
      {loading && !board && <Card>
        <p role="status">{!refreshing ? "正在读取本地日报…" : continuing ? "正在分批核对领星日报，已完成的日期会保留。" : "正在向领星核对本期和环比期数据…"}</p>
        <Skeleton rows={4} height={22} />
      </Card>}

      {board && <ReportGaps board={board} />}
      {t && <StatGroup items={kpis} cols={6} />}
      {missing && (unranked || !!missing.previous.length) && (
        <Notice tone="warn">
          {unranked && <div>本期缺少领星汇率（{missing.current.join("、")}），暂停金额、ACOS、CPC 和跨店排名。分店仍显示本币。</div>}
          {!!missing.previous.length && <div>上期缺少领星汇率（{missing.previous.join("、")}），暂停金额和 ACOS 环比。</div>}
        </Notice>
      )}
      {showNotes && showDetails && (
        <Notice tone="neutral">
          <div>全部广告包含商品推广（SP）、品牌推广（SB，含品牌视频）和展示推广（SD）。小时明细和预算调整仅支持 SP。</div>
          {notes.length === 1 ? notes[0] : board?.by_store.map(s => s.target?.note && (
            <div className="ads-note-line" key={s.sid}>{s.store} · {s.target.note}</div>
          ))}
          {!!skipped.length && <div>已跳过 {skipped.map(s => `${s.name}（${s.reason}）`).join("、")}</div>}
        </Notice>
      )}

      {issues.length > 0 && (
        <section className="ads-issues">
          <div className="dsx-section-label">
            SP 需要处理 <span className="ads-count dsx-num">{issues.length}</span>
            {issues.length > 3 && (
              <button className="ads-more" onClick={() => setAllIssues(v => !v)}>{allIssues ? "收起" : `全部 ${issues.length} 条`}</button>
            )}
          </div>
          <div className="dsx-insights">
            {shownIssues.map((a, i) => (
              <InsightCard key={i} tone={SEV_TONE[a.severity] || "info"} impact={SEV_IMPACT[a.severity]}
                title={a.label} detail={a.detail}
                meta={[a.name, a.store].filter(Boolean).join(" · ")}
                actions={!cached && a.intent && (
                  <Button size="sm" kind="primary" onClick={() => setDrawer({ intent: a.intent!, label: a.label, unit: "" })}>
                    按建议调整
                  </Button>
                )} />
            ))}
          </div>
        </section>
      )}

      {board && !loading && !partial && campaigns.length === 0 && !error && (
        <Card>
          <EmptyState icon="ad-waste" title="这段时间没有广告数据"
            desc="活动都在归档或暂停，或者这段时间没有投放。未开通广告的店铺已自动跳过。" />
        </Card>
      )}

      {campaigns.length > 0 && (
        <Card title="活动" desc={partial ? "仅含本期报表完整的店铺"
          : unranked ? `按店铺列出 ${campaigns.length} 个活动 · 金额为各店本币`
          : `按${multiStore ? " " + board?.currency + " " : ""}花费排序 · 前 ${campaigns.length} 个 · 金额为各店本币`} flush>
          <TableScroll>
            <table className="dsx-table ads-tbl">
              <thead>
                <tr>
                  <th>活动</th><th className="num">花费</th><th className="num">销售额</th><th className="num">订单</th>
                  <th className="num">ACOS / 目标</th><th className="num">CPC</th>{showTools && <><th>今日预算</th><th></th></>}
                </tr>
              </thead>
              <tbody ref={avoidActions}>
                {campaigns.map(c => (
                  <CampaignRow key={`${c.sid}:${c.ad_type}:${c.campaign_id}`} c={c} showTools={showTools} cached={cached}
                               onAdjust={(intent, label, unit) => setDrawer({ intent, label, unit })}
                               onHourly={showHourly} />
                ))}
              </tbody>
            </table>
          </TableScroll>
        </Card>
      )}

      {hourlyBusy && <Card><Skeleton rows={3} /></Card>}
      {hourly && (
        <div ref={hourRef}>
          <Card title="累计花费（按小时）" desc={hourly.date}
                actions={<Button size="sm" kind="ghost" icon="close" onClick={() => setHourly(null)}>关闭</Button>}>
            <HourChart result={hourly} names={campaignNames} />
          </Card>
        </div>
      )}

      {(board?.by_store?.length ?? 0) > (partial ? 0 : 1) && (
        <Card title={partial ? "报表完整的店铺" : "分店对比"} desc="按店铺本币展示 · 点击店名查看单店数据" flush>
          <TableScroll>
            <table className="dsx-table ads-tbl">
              <thead>
                <tr><th>店铺</th><th className="num">花费</th><th className="num">销售额</th><th className="num">订单</th><th className="num">ACOS</th><th className="num">目标</th><th className="num">CPC</th></tr>
              </thead>
              <tbody>
                {board!.by_store.map(st => {
                  const overT = st.target?.target_acos != null && st.acos != null && st.acos > st.target.target_acos;
                  return (
                    <tr key={st.sid}>
                      <td>
                        <button className="ads-store-link" onClick={() => setStore(st.sid)} title={`只看 ${st.store}`}>
                          <Flag code={[st.marketplace, st.store]} /><span className="rf-ellipsis">{st.store}</span>
                        </button>
                      </td>
                      <td className="num">{fmtMoney(st.spend, st.currency)}</td>
                      <td className="num">{fmtMoney(st.sales, st.currency)}</td>
                      <td className="num">{st.orders}</td>
                      <td className="num"><span className={"ads-acos " + (overT ? "watch" : st.target?.target_acos != null && st.acos != null ? "good" : "")}>{pct(st.acos)}</span></td>
                      <td className="num muted">{st.target?.target_acos != null ? pct(st.target.target_acos, 0) : "—"}</td>
                      <td className="num">{fmtMoney(st.cpc, st.currency)}</td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </TableScroll>
        </Card>
      )}

      {drawer && (
        <AdjustDrawer
          payload={{ ...drawer.intent, label: drawer.label, unit: drawer.unit }}
          onClose={() => setDrawer(null)}
          onDone={() => { setDrawer(null); load(true); }}
        />
      )}
    </div>
  );
}
