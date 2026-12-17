import { Fragment, useCallback, useEffect, useMemo, useRef, useState } from "react";
import { fetchInventory, type InventoryResult, type InventoryRow, type InventoryStatus } from "../../../api/insights";
import { useFabAvoid } from "../../../lib/fabPosition";
import { errText } from "../../../lib/errText";
import { FailedStores, fmtMoney, fmtNum, fmtWhen } from "../../../components/insights/ui";
import { Button, Card, EmptyState, FilterTiles, Notice, Pill, ProductCell, Select, Skeleton, TableScroll } from "../../../components/ds";
import { fetchDemand, fetchSupply, fetchTransfers, type Demand, type Supply, type Transfers } from "../../../api/inventorySupply";
import { FOCUS, focusRows, inventoryRows, type BoardRow, type Focus } from "./inventoryRows";
import "./inventoryBoard.css";

const CHECKS = {
  inbound: ["有在途", (g: BoardRow) => !!g.awdInbound || g.fba.some(x => !!x.inbound) || g.awd.some(x => !!x.to_fba)],
  peer: ["同款另有库存", (g: BoardRow) => g.focus === "peer"],
  zero: ["FBA 可售为零", (g: BoardRow, ok: InStore) => g.fba.some(f => ok(f) && f.fulfillable === 0)],
  excess: ["冗余 / 长库龄", (g: BoardRow, ok: InStore) => g.fba.some(f => ok(f) && f.status === "excess")],
  restock: ["FBA 覆盖不足", (g: BoardRow, ok: InStore) => g.fba.some(f => ok(f) && !!f.restock)],
  awd: ["AWD 有货", (g: BoardRow) => !!g.awdQty],
  factory: ["工厂有货", (g: BoardRow) => !!g.factoryQty],
  ordered: ["采购未交", (g: BoardRow) => !!g.ordered || !!g.open],
  buy: ["建议采购", (g: BoardRow) => !!g.buy],
  ship: ["建议发货", (g: BoardRow) => !!g.ships.length],
  pending: ["数据待核", (g: BoardRow) => g.pending],
} as const;
type InStore = (f: InventoryRow) => boolean;
type Check = keyof typeof CHECKS;
const keys = Object.keys(CHECKS) as Check[];
const PAGE = 50;
const SOURCE: Record<string, string> = { restock: "补货", awd: "AWD", local: "本地仓", overseas: "其他海外仓", locks: "AWD 锁定", orders: "采购明细" };
type Filter = "all" | "low" | "need" | "arriving" | "older";

const STATUS_ZH: Record<InventoryStatus, string> = { out: "FBA 可售为零", low: "快断货", excess: "冗余", ok: "正常", unknown: "待核" };
const TARGET_KEY = "seller-os.inventory.target-days";
const WARN_KEY = "seller-os.inventory.warn-days";

function readInt(key: string, dflt: number): number {
  const v = Number(localStorage.getItem(key));
  return Number.isFinite(v) && v > 0 ? v : dflt;
}

export default function InventoryBoard() {
  const avoidActions = useFabAvoid();
  const [data, setData] = useState<InventoryResult | null>(null);
  const [loading, setLoading] = useState(true);
  const [err, setErr] = useState("");
  const [filter, setFilter] = useState<Filter>("all");
  const [store, setStore] = useState<string>("");
  const [q, setQ] = useState(() => new URLSearchParams(window.location.search).get("q") || "");
  const [showDormant, setShowDormant] = useState(false);
  const [targetDays, setTargetDays] = useState(() => readInt(TARGET_KEY, 60));
  const [warnDays, setWarnDays] = useState(() => readInt(WARN_KEY, 21));
  const seq = useRef(0);

  // 事件驱动 + 序号防串：参数连改几次时，只认最后一次请求的结果。
  const load = useCallback(async (force = false) => {
    const my = ++seq.current;
    setLoading(true);
    setData(null);
    setErr("");
    try {
      const d = await fetchInventory({ targetDays, warnDays, force });
      if (my === seq.current) setData(d);
    } catch (e) {
      if (my === seq.current) setErr(errText(e, "读取库存失败"));
    } finally {
      if (my === seq.current) setLoading(false);
    }
  }, [targetDays, warnDays]);

  // 验证台与开发环境会重挂组件，清理时撤销尚未发出的整批请求。
  useEffect(() => {
    const timer = window.setTimeout(() => void load(false), 0);
    return () => window.clearTimeout(timer);
  }, [load]);

  const commitDays = (kind: "target" | "warn", raw: string) => {
    const n = Math.round(Number(raw));
    if (!Number.isFinite(n) || n <= 0) return;
    if (kind === "target") { setTargetDays(n); localStorage.setItem(TARGET_KEY, String(n)); }
    else { setWarnDays(n); localStorage.setItem(WARN_KEY, String(n)); }
  };

  const [checks, setChecks] = useState<Check[]>([]);
  const [page, setPage] = useState(0);
  const [supply, setSupply] = useState<Supply>();
  const [demand, setDemand] = useState<Demand>();
  const [checking, setChecking] = useState(true);
  const [salesError, setSalesError] = useState("");
  const [waiting, setWaiting] = useState(true);
  const [problem, setProblem] = useState("");
  const [expanded, setExpanded] = useState<string[]>([]);
  const [transfers, setTransfers] = useState<Transfers>();
  const [transferError, setTransferError] = useState("");
  const transferRequest = useRef(false);
  const supplySeq = useRef(0);
  const forced = useRef(false);

  const loadSupply = useCallback(async (force = false) => {
    const id = ++supplySeq.current;
    forced.current = force;
    transferRequest.current = false;
    setWaiting(true); setProblem(""); setSupply(undefined); setTransfers(undefined);
    setTransferError(""); setExpanded([]);
    setChecking(true); setDemand(undefined); setSalesError("");
    void fetchDemand(force).then(batch => {
      if (id === supplySeq.current) setDemand(batch);
    }).catch(() => {
      if (id === supplySeq.current) setSalesError("销量核对失败，缺货分类待核");
    }).finally(() => { if (id === supplySeq.current) setChecking(false); });
    try {
      const response = await fetchSupply(force);
      if (id === supplySeq.current) setSupply(response);
    } catch (e) {
      if (id === supplySeq.current) setProblem(errText(e, "分仓和采购读取失败"));
    } finally {
      if (id === supplySeq.current) setWaiting(false);
    }
  }, []);
  useEffect(() => {
    const timer = window.setTimeout(() => void loadSupply(), 0);
    return () => window.clearTimeout(timer);
  }, [loadSupply]);
  function toggle(g: BoardRow) {
    setExpanded(old => old.includes(g.id) ? old.filter(k => k !== g.id) : [...old, g.id]);
    if (!g.awd.length || transferRequest.current || expanded.includes(g.id)) return;
    transferRequest.current = true;
    const id = supplySeq.current;
    void fetchTransfers(forced.current).then(batch => {
      if (id !== supplySeq.current) return;
      if (batch.scope !== supply?.scope) setTransferError("连接或授权范围已变化，请刷新库存页");
      else setTransfers(batch);
    }).catch(() => {
      if (id === supplySeq.current) setTransferError("AWD 备货单读取失败，单号待核");
    });
  }

  useEffect(() => { setPage(0); }, [filter, checks, store, q, showDormant, supply, demand, data]);
  const groups = useMemo(() => inventoryRows(data?.rows ?? [], supply), [data, supply]);
  const incomplete = !data || !!data.stale || data.stores.some(x => x.error);
  const all = useMemo(() => focusRows(groups, supply, demand, store, incomplete), [groups, supply, demand, store, incomplete]);
  const sameScope = !!supply?.scope && !!demand && demand.scope === supply.scope;
  const ready = !incomplete && sameScope && !supply.warnings.length &&
    !Object.values(supply.sources).some(x => x.stale) && !demand.sources.listings.stale;
  const historyReady = ready && !demand?.sources.history.stale;
  const needle = q.trim().toLowerCase();
  const scoped = all.filter(g => (!store || g.listings.some(l => String(l.sid) === store)) && g.search.includes(needle));
  const hidden = !needle ? scoped.filter(g => g.dormant).length : 0;
  const visible = (g: BoardRow) => !g.dormant || showDormant || !!needle;
  const inStore = (f: InventoryRow) => !store || String(f.sid) === store;
  const check = (g: BoardRow, k: Check) => CHECKS[k][1](g, inStore);
  const live = scoped.filter(g => visible(g) && checks.every(k => check(g, k)));
  const matches = (g: BoardRow, k: Filter) => k === "all" || (k === "low"
    ? g.fba.some(f => inStore(f) && f.status === "low") : g.focus === k);
  const chipCount = (k: Check) => {
    if (waiting || !supply || (k === "peer" && !ready)) return "—";
    const src = supply.sources;
    if ((incomplete && ["zero", "inbound", "excess", "restock"].includes(k))
        || (k === "ordered" && src.orders.stale) || (k === "inbound" && src.awd.stale)
        || (k === "awd" && src.awd.stale) || (k === "factory" && src.local.stale)
        || ((k === "buy" || k === "ship" || k === "ordered") && src.restock.stale)) return "—";
    return scoped.filter(g => visible(g) && matches(g, filter) && check(g, k) &&
      checks.every(other => other === k || check(g, other))).length;
  };
  const count = (k: Filter) => live.filter(g => matches(g, k)).length;
  const rows = live.filter(g => matches(g, filter));
  const names = new Map(Object.entries(supply?.stores || {}));
  for (const x of data?.stores ?? []) names.set(String(x.sid), x.store);
  if (all.some(g => g.listings.some(l => l.sid === 0))) names.set("0", "未归属店铺");
  const stores = (data?.stores || []).filter((x) => !x.error);
  const failedStores = (data?.stores || []).filter((x) => x.error);

  const unverified = scoped.filter(g => g.focus === "verify").length;
  const tile = (k: Filter) => (k === "older" ? historyReady : ready) ? fmtNum(count(k)) : checking || loading || waiting ? "…" : "—";
  const storage = stores.filter((x) => x.storage_next_month != null);
  return (
    <div className="dsx-stack">
      <div className="ads-toolbar">
        <div className="dsx-toolbar-start inv-params">
          <label title="从今天起的估算缺口，未加头程天数">
            从今天起覆盖
            <input className="dsx-input" type="number" min={7} max={365} defaultValue={targetDays}
                   onBlur={(e) => commitDays("target", e.target.value)}
                   onKeyDown={(e) => e.key === "Enter" && commitDays("target", (e.target as HTMLInputElement).value)} />
            天
          </label>
          <span className="dsx-vsep" />
          <label title="可撑天数低于这个值标为「快断货」">
            低于
            <input className="dsx-input" type="number" min={1} max={180} defaultValue={warnDays}
                   onBlur={(e) => commitDays("warn", e.target.value)}
                   onKeyDown={(e) => e.key === "Enter" && commitDays("warn", (e.target as HTMLInputElement).value)} />
            天预警
          </label>
        </div>
        <div className="dsx-toolbar-end">
          {data?.synced_at && !data.stale && <span className="ads-asof">FBA 更新于 {fmtWhen(data.synced_at)}</span>}
          <Button icon="regenerate" onClick={() => { void load(true); void loadSupply(true); }} disabled={loading || waiting || checking}>{loading || waiting || checking ? "读取中…" : "刷新"}</Button>
        </div>
      </div>

      {data?.stale && (
        <Notice tone="warn">
          库存不完整或使用了缓存，相关店铺暂停估算。{data.synced_at && <>数据时间 {fmtWhen(data.synced_at)}。</>}
          {data.stale}
        </Notice>
      )}
      {err && <Notice tone="bad">{err}</Notice>}

      {(waiting || checking) && <Notice>正在核对{waiting ? "分仓、采购" : ""}{waiting && checking ? "和" : ""}{checking ? "销量" : ""}，已加载的数据可先查看。</Notice>}
      {!checking && (salesError || !!demand?.warnings.length || (supply && demand && !sameScope)) &&
        <Notice tone="warn">{salesError || (!sameScope && supply ? "连接或店铺范围变化，请刷新" : demand?.warnings.join("。"))}</Notice>}
      {ready && unverified > 0 && <Notice tone="warn">另有 {unverified} 组缺货依据不全，未计入提醒，可在“数据待核”查看。</Notice>}
      {problem && <Notice tone="warn">{problem}。尚未核实的数量显示为“—”。</Notice>}
      {!!supply?.warnings.length && <Notice tone="warn">{supply.warnings.join("。")}。</Notice>}
      {loading && !supply ? <Card><Skeleton rows={4} height={20} /></Card> : data || supply ? (
        <>
          <FilterTiles<Filter> value={filter} onChange={v => setFilter(v === filter ? "all" : v)} items={[
            { key: "all", label: "全部库存", value: fmtNum(live.length) },
            { key: "need", label: FOCUS.need, value: tile("need"), tone: ready && count("need") ? "bad" : undefined,
              hint: "近 30 天有销量，当前无 FBA 可售，未见本站来货或可调库存" },
            { key: "arriving", label: FOCUS.arriving, value: tile("arriving"), tone: ready && count("arriving") ? "warn" : undefined,
              hint: "近 30 天有销量，无 FBA 可售，有分仓可用量、在途或待交付" },
            { key: "older", label: FOCUS.older, value: tile("older"), hint: "近 30 天无销量，近 90 天有销量，当前无 FBA 可售" },
            { key: "low", label: "快断货", value: !incomplete ? fmtNum(count("low")) : "—", hint: "仅看 FBA 当前可售天数" },
          ]} />
          <Card flush title="库存与采购" desc="按近 30 天销量跟进缺货，近 31–90 天有销量的单列复核。共享库存只计一次。"
            actions={<>
              {names.size > 1 && <Select<string> icon="store" value={store} onChange={setStore}
                options={[{ value: "", label: "全部店铺" }, ...Array.from(names, ([value, label]) => ({value, label}))]} />}
              <input className="dsx-input inv-find" placeholder="ASIN / SKU / 品名 / 采购单" value={q} onChange={e => setQ(e.target.value)} />
            </>}>
            <div className="inv-chips">
              {keys.map(k => <button key={k} type="button" aria-pressed={checks.includes(k)}
                onClick={() => setChecks(old => old.includes(k) ? old.filter(v => v !== k) : [...old, k])}>
                {CHECKS[k][0]} <b>{chipCount(k)}</b>
              </button>)}
              {hidden > 0 && <button type="button" aria-pressed={showDormant} onClick={() => setShowDormant(!showDormant)}>
                {showDormant ? "隐藏" : "显示"}未动销 <b>{hidden}</b></button>}
              {(!!checks.length || filter !== "all") && <button type="button" onClick={() => { setChecks([]); setFilter("all"); }}>清除组合</button>}
            </div>
            {!rows.length ? <EmptyState icon="package" title={waiting || checking ? "正在核对库存与销量" : "没有符合条件的记录"}
                desc={problem || (!ready ? "缺失的供应数据不能按零处理。" : "可调整上面的筛选条件。")} /> :
              <TableScroll className="inv-wrap">
                <table className="dsx-table inv-board">
                  <thead><tr>
                    <th>商品 / 店铺</th>
                    <th className="num">FBA 可售<small>在途</small></th>
                    <th className="num">AWD 可用<small>记录在途</small></th>
                    <th className="num">工厂可用<small>锁定</small></th>
                    <th className="num">采购待交付<small>明细未交</small></th>
                    <th className="num">30 天销量<small>90 天销量</small></th>
                    <th className="num">建议采购<small>建议发货</small></th>
                    <th>库存状态<small>跟进事项</small></th>
                  </tr></thead>
                  <tbody>{rows.slice(page * PAGE, (page + 1) * PAGE).map(g =>
                    <InvRow key={g.id} g={g} store={store} open={expanded.includes(g.id)} toggle={() => toggle(g)}
                      transfers={transfers} transferError={transferError} loading={loading || waiting} supply={supply} />
                  )}</tbody>
                </table>
              </TableScroll>}
            <div className="dsx-table-foot inv-foot" data-fab-avoid="footer" ref={rows.length > PAGE ? avoidActions : undefined}>
              <span>共 {rows.length} 组 · “—” 表示未核实，0 表示明确为零</span>
              {rows.length > PAGE && <>
                <Button size="sm" disabled={!page} onClick={() => setPage(page - 1)}>上一页</Button>
                <span>{page + 1} / {Math.ceil(rows.length / PAGE)}</span>
                <Button size="sm" disabled={(page + 1) * PAGE >= rows.length} onClick={() => setPage(page + 1)}>下一页</Button>
              </>}
            </div>
            <div className="inv-sources">
              {sameScope && demand && <span>Listing 近 30 天销量 · 更新于 {fmtWhen(demand.sources.listings.synced_at) || "—"}　90 天销量截至 {demand.through} · 已排除自发货</span>}
              {supply && <span>{Object.entries(supply.sources).map(([key, src]) => (
                <span key={key}>{SOURCE[key]} {src.stale ? "待核 " : ""}{fmtWhen(src.synced_at) || "—"}　</span>
              ))}</span>}
              {storage.length > 0 && <span>下月预估仓储费 {storage.map(x => x.store + " " + fmtMoney(x.storage_next_month, x.currency)).join("，")}</span>}
            </div>
          </Card>
          <FailedStores stores={failedStores} />
        </>
      ) : null}
    </div>
  );
}
const STATUS_TONE: Record<InventoryStatus, "bad" | "warn" | "good" | "neutral"> = { out: "bad", low: "warn", excess: "warn", ok: "good", unknown: "warn" };

/** 亚马逊库存健康报告里的「建议操作」原样是英文；认得的翻成中文，不认得的原样给。 */
const ACTION_ZH: [RegExp, string][] = [
  [/no action/i, "无需处理"],
  [/removal/i, "建议移除"],
  [/liquidat/i, "建议清算"],
  [/(reduce|lower).*price|price.*(reduce|lower)/i, "建议降价"],
  [/promotion|deal|coupon|outlet/i, "建议做促销"],
  [/restock|replenish|send inventory/i, "建议补货"],
  [/fix.*listing|listing.*(issue|fix)/i, "修复 Listing"],
];
function actionZh(a: string): string {
  for (const [re, zh] of ACTION_ZH) if (re.test(a)) return zh;
  return a;
}

function pendingReason(r: InventoryRow): string {
  if (r.dormant) return "—";
  if (r.fulfillable == null) return "可售待核";
  if (r.inbound) return "到货时间待核";
  if (r.reserved && !r.fulfillable) return "预留释放待核";
  if (r.inbound == null || r.reserved == null || r.unsellable == null) return "库存待核";
  return r.daily_sales == null ? "日均待核" : "数据待核";
}

type RowProps = {
  g: BoardRow; store: string; open: boolean; toggle: () => void; loading: boolean;
  transfers?: Transfers; transferError: string; supply?: Supply;
};

function InvRow({ g, store, open, toggle, transfers, transferError, loading, supply }: RowProps) {
  const r = g.report;
  const f = store ? g.fba.find(x => String(x.sid) === store) : g.fba[0];
  const shared = g.listings.length > 1;
  const differentStock = !store && g.fba.some(x => x.fulfillable !== f?.fulfillable);
  const differentTransit = !store && g.fba.some(x => x.inbound !== f?.inbound);
  const varying = differentStock || differentTransit;
  const title = f?.name || g.msku || g.sku;
  const status = varying ? "unknown" : f?.status;
  const tone = g.focus ? focusTone(g.focus) : status ? STATUS_TONE[status] : "warn";
  const label = g.focus ? FOCUS[g.focus] : status ? STATUS_ZH[status] : "FBA 待核";
  const send = g.ships.map(d => d.label.replace("本地仓发 ", "本地→").replace("本地仓发海外仓", "本地→海外").replace("海外仓发 ", "海外→") + " " + fmtNum(d.quantity));
  const ows = transfers?.sources.transfers.rows.filter(o => g.awd.some(a => a.wid === o.wid &&
    a.sid === o.sid && a.sku === o.sku && a.product === o.product && !!a.fnsku && a.fnsku === o.fnsku));
  const sourceQty = (value: number | undefined | null) => !supply && loading && value == null ? "…" : fmtNum(value);
  const awd = g.awd.length > 0;
  const local = g.warehouses.filter(w => w.kind === 1);
  const overseas = g.warehouses.filter(w => w.kind !== 1 && !g.awd.some(a => a.wid === w.wid &&
    a.sid === w.sid && a.available === w.available && a.inbound === w.transfer && w.locked === 0));
  const issues = [...new Set([...g.problems, ...(r?.issues ?? []), ...(supply?.warnings ?? [])])];
  return <Fragment>
    <tr className={"inv-summary" + (open ? " is-open" : "")} onClick={e => {
      if (!(e.target as Element).closest("button,a,input")) toggle();
    }}>
      <td><div className="inv-product">
        <button className="inv-toggle" type="button" aria-label={(open ? "收起 " : "展开 ") + (g.msku || g.sku)}
          aria-expanded={open} onClick={toggle}>{open ? "⌄" : "›"}</button>
        <div>
          <ProductCell image={f?.image} title={title} asin={f?.asin || g.listings[0].asin}
            sub={g.msku === title ? "" : g.msku || g.sku} size={34} />
          <small title={g.scope}>{shared ? "共享 · " + g.listings.length + " 站 · " : ""}{f?.store || g.scope}</small>
        </div>
      </div></td>
      <td className="num" data-label="FBA 可售"><b className={g.focus === "need" ? "inv-zero" : ""}>
        {differentStock ? "分站查看" : fmtNum(f?.fulfillable)}</b><small>在途 {differentTransit ? "分站查看" : fmtNum(f?.inbound)}</small></td>
      <td className="num" data-label="AWD 可用"><b>{sourceQty(g.awdQty)}</b>
        <small>在途 {sourceQty(g.awdInbound)}</small>
        {g.warehouseAvailable != null && <small className="inv-action">仓库可用 {fmtNum(g.warehouseAvailable)} · 待核</small>}
        {!awd && r?.overseas != null && <small>海外合计 {fmtNum(r.overseas)}</small>}</td>
      <td className="num" data-label="工厂可用"><b>{sourceQty(g.factoryQty)}</b>
        <small>锁定 {sourceQty(g.locked)}</small>
        {g.factoryQty == null && r?.local != null && <small>本地合计 {fmtNum(r.local)}</small>}</td>
      <td className="num" data-label="采购待交付"><b>{sourceQty(g.ordered)}</b>
        <small>{g.open != null ? "明细未交 " + fmtNum(g.open) : g.ordered ? "明细待核" : g.ordered === 0 ? "领星汇总" : "待核"}</small></td>
      <td className="num" data-label="30 天销量"><b>{fmtNum(g.sales30)}</b><small>90 天 {fmtNum(g.sales90)}</small></td>
      <td className="num" data-label="建议采购"><b className={g.buy ? "inv-restock" : ""}>
        {g.allowed && r?.excluded ? "无需补货" : sourceQty(g.buy)}</b>
        {send.length ? send.map(x => <small key={x}>{x}</small>) : <small>{g.allowed && !r?.excluded ? "发货 0" : "发货 —"}</small>}
      </td>
      <td className="inv-state"><Pill tone={tone} dot>{label}</Pill>
        {g.focus && g.focus !== "quiet" ? <small>{g.reason}</small> :
          r?.risk === 1 ? <small className="inv-action">预计断货 {r.risk_date || "日期待核"}</small> :
          f && f.restock == null && !varying && !f.dormant && <small>{pendingReason(f)}</small>}
        {!loading && g.pending && !g.focus && status !== "unknown" && <small className="inv-action">数据待核</small>}
      </td>
    </tr>
    {open && <tr className="inv-expanded"><td colSpan={8}>
      <div className="inv-detail">
        <div className="inv-lead">
          <div>
            <strong>{g.msku || g.sku}</strong>
            {shared && <span>共享 {g.listings.length} 站 · 数量不累加</span>}
            <small>{g.sku && <>本地 SKU {g.sku}　</>}{g.product && <>商品编号 {g.product}　</>}{g.scope}</small>
          </div>
          <div className="inv-decide"><Pill tone={tone} dot>{label}</Pill>{g.reason && <span>{g.reason}</span>}</div>
        </div>
        <section className="inv-stations">
          <h4>FBA 分站明细 <small>订单占用、调仓和在途不计入可售。预留与下方明细不累加。</small></h4>
          {g.evidence.map(({f: x, link, sales30, sales90, alternatives}) =>
            <div className="inv-station" key={x.sid}>
              <div className="inv-station-line">
                <div>
                  <strong>{x.store}</strong> {link && <span>{link.status === 1 ? "在售" : link.status === 0 ? "停售" : "状态待核"}</span>}
                  <small>{x.asin} · {x.fnsku || "FNSKU 待核"}</small>
                </div>
                <Numbers values={[["可售", x.fulfillable], ["在途", x.inbound], ["预留", x.reserved],
                  ["不可售", x.unsellable], ["30 天销量", sales30], ["90 天销量", sales90]]} />
              </div>
              <div className="inv-facts">
                {!!(x.customer_orders || x.transferring || x.processing || x.researching) &&
                  <small>买家订单 {fmtNum(x.customer_orders)} · 调仓 {fmtNum(x.transferring)} · 处理中 {fmtNum(x.processing)} · 调查中 {fmtNum(x.researching)}</small>}
                {x.inbound !== 0 && <small>准备中 {fmtNum(x.inbound_parts?.working)} · 已发出 {fmtNum(x.inbound_parts?.shipped)} · 接收中 {fmtNum(x.inbound_parts?.receiving)}</small>}
                <small>估算日均 {fmtNum(x.daily_sales, 2)} · 可售天数 {fmtNum(x.cover_days, 2)} · 覆盖缺口 {x.restock == null ? pendingReason(x) : fmtNum(x.restock)}
                  {x.restock != null && x.recommended_action && <> · {actionZh(x.recommended_action)}</>}</small>
              </div>
              {alternatives.map(a => <small className="inv-action" key={a.msku}>同店另有 {a.msku} 可售 {fmtNum(a.available)} 件 · {a.condition == null || link?.condition == null ? "成色待核" : "成色相同"}，未合并库存</small>)}
            </div>)}
          {!g.fba.length && <small>尚未匹配 FBA 分站库存</small>}
          {g.listings.filter(l => !g.fba.some(x => x.sid === l.sid)).map(l =>
            <small key={l.sid}>{l.sid ? "#" + l.sid : "未归属店铺"}　{l.asin}　{l.fnsku || "FNSKU 待核"}</small>)}
        </section>
        <div className="inv-panels">
          <section>
            <h4>AWD 与海外仓</h4>
            {g.awd.map((a,i) => <div className="inv-entry" key={i}>
              <strong>{a.name}</strong><small>仓库 #{a.wid} · 店铺 #{a.sid}</small>
              <Numbers values={[["可用", a.available], ["待发", a.reserved], ["转 FBA", a.to_fba]]} />
              {!!a.to_fba && <small>转 FBA 可能已计入 FBA 在途，请勿重复相加</small>}
              <small>记录在途 {fmtNum(a.inbound)} · 标发 {fmtNum(a.marked)} {!!(a.inbound || a.marked) && "· 请核实发运状态"}</small>
            </div>)}
            {overseas.map((w,i) => <small key={i}>{w.name} #{w.wid} · 仓库可用 {fmtNum(w.available)} · 锁定 {fmtNum(w.locked)} · 调拨在途 {fmtNum(w.transfer)}</small>)}
            {!awd && !overseas.length && <small>未匹配海外仓明细</small>}
            {ows?.map((o,i) => <div className="inv-entry" key={i}>
              <strong>{o.order}</strong><small>备货 {fmtNum(o.sent)} · 已收 {fmtNum(o.received)} · 预计到货 {o.due || "待核"}</small>
            </div>)}
            {awd && <small>{transferError || transfers?.warnings.join("。") || (transfers
              ? (ows?.length ? "备货单更新 " + fmtWhen(transfers.sources.transfers.synced_at) : "未匹配到待收货的 AWD 备货单") : "正在读取备货单…")}</small>}
            <footer>海外汇总可用 {fmtNum(r?.overseas)} · 在途 {fmtNum(r?.transit)}，与分仓不累加</footer>
          </section>
          <section>
            <h4>工厂与本地仓</h4>
            {local.map((w,i) => <div key={i} className="inv-entry">
              <strong>{w.name}</strong><small>{w.factory ? "工厂仓" : "本地仓"} #{w.wid} · 店铺 #{w.sid}</small>
              <Numbers values={[["在库", w.total], ["可用", w.available], ["锁定", w.locked]]} />
              <small>待到货 {fmtNum(w.pending)} · 调拨在途 {fmtNum(w.transfer)}</small>
            </div>)}
            {!local.length && <small>未匹配本地仓明细</small>}
            <footer>本地汇总可用 {fmtNum(r?.local)} · 仅明确标识的工厂仓计入工厂可用</footer>
          </section>
          <section>
            <h4>采购与交付</h4>
            {g.orders.map(o => <div className="inv-entry" key={o.order + "/" + o.line}>
              <strong>{o.order}</strong><small>{o.name} #{o.wid}</small>
              <Numbers values={[["订购", o.ordered], ["已入库", o.received], ["未交", o.pending]]} />
              <small>退货 {fmtNum(o.returned)} · 换货 {fmtNum(o.exchanged)} · 预计到货 {o.due || "待核"}</small>
            </div>)}
            {!g.orders.length && <small>近 365 天更新的采购单中未匹配待到货明细</small>}
            <footer>汇总待交付 {fmtNum(g.ordered)} · 不重复计入仓库待到货</footer>
          </section>
        </div>
        <section className="inv-advice">
          <h4>领星补货建议 <small>{r?.sync || "未匹配补货汇总"}</small></h4>
          {r && <>
            <div className="inv-directions">{r.directions.map(d => <div key={d.label}>
              <span>{d.label}</span><strong>{!g.allowed ? "待核" : r.excluded ? "无需补货" : fmtNum(d.quantity) + " 件"}</strong>
              {g.allowed && !r.excluded && d.date && <small>{d.date}</small>}
            </div>)}</div>
            <small>补货汇总可售 {fmtNum(r.available)} · 有效 {fmtNum(r.effective)} · 在途 {fmtNum(r.inbound)} · 汇总近 30 天销量 {fmtNum(r.sales)} · 预测日均 {fmtNum(r.avg, 2)}</small>
            <small>缺货提醒使用分站销量。补货汇总的统计时间可能不同，建议日期不代表到货日期。</small>
          </>}
          {!!issues.length && <div className="inv-notes">{issues.map(x => <small key={x}>{x}</small>)}</div>}
        </section>
      </div>
    </td></tr>}
  </Fragment>;
}

function focusTone(focus: Focus) {
  return focus === "need" ? "bad" : focus === "quiet" || focus === "peer" ? "neutral" : "warn";
}

function Numbers({values}: {values: [string, number | null | undefined][]}) {
  return <dl className="inv-numbers">{values.map(([label, value]) =>
    <div key={label}><dt>{label}</dt><dd>{fmtNum(value)}</dd></div>)}</dl>;
}
