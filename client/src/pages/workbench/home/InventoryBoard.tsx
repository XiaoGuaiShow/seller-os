import { Fragment, useCallback, useEffect, useMemo, useRef, useState } from "react";
import { accountLocal } from "../../../lib/accountStorage";
import { fetchInventory, type InventoryResult, type InventoryRow, type InventoryStatus } from "../../../api/insights";
import { useFabAvoid } from "../../../lib/fabPosition";
import { errText } from "../../../lib/errText";
import { FailedStores, fmtMoney, fmtNum, fmtWhen } from "../../../components/insights/ui";
import { Button, Card, RowToggle, EmptyState, Notice, Pill, ProductCell, Select, Skeleton, TableScroll } from "../../../components/ds";
import { fetchDemand, fetchSupply, fetchTransfers, type Demand, type Supply, type Transfers } from "../../../api/inventorySupply";
import { FOCUS, focusRows, inventoryRows, noRecentSales, type BoardRow, type Focus } from "./inventoryRows";
import { ArrowDown, ArrowUp, ArrowUpDown, Bookmark, BookmarkCheck, Boxes, ChevronDown,
  ChevronUp, ClipboardList, History, ListChecks, Search, SlidersHorizontal, TimerReset, Trash2, TriangleAlert, Truck, X } from "lucide-react";
import InventoryDetail from "./InventoryDetail";
import { columns, coverLabel, followKey, planFor, purchaseSummary, salesGap, sortedRows, stationView, type Sort } from "./inventoryView";
import { alerts, alertKeys, sameAvailable, transitChecks, type Alert, type Transit } from "./inventoryTransit";
import "./inventoryBoard.css";

const CHECKS = {
  inbound: ["有在途", (g: BoardRow) => !!g.awdInbound || g.fba.some(x => !!x.inbound) || g.awd.some(x => !!x.to_fba)],
  mirrored: ["跨站可售同量", sameAvailable],
  peer: ["同款另有库存", (g: BoardRow) => g.focus === "peer"],
  zero: ["FBA 可售为零", (g: BoardRow, ok: InStore) => g.fba.some(f => ok(f) && f.fulfillable === 0)],
  excess: ["冗余 / 长库龄", (g: BoardRow, ok: InStore) => g.fba.some(f => ok(f) && f.status === "excess")],
  restock: ["FBA 覆盖不足", (g: BoardRow, ok: InStore) => g.fba.some(f => ok(f) && !!f.restock)],
  awd: ["AWD 有货", (g: BoardRow) => !!g.awdQty],
  factory: ["工厂有货", (g: BoardRow) => !!g.factoryQty],
  ordered: ["采购未交", (g: BoardRow) => !!g.ordered || !!g.open],
  buy: ["建议采购", (g: BoardRow) => !!g.buy],
  ship: ["建议发货", (g: BoardRow) => !!g.ships.length],
  quiet: ["近期无销量", (g: BoardRow) => g.focus === "quiet"],
  pending: ["数据待核", (g: BoardRow) => g.pending],
} as const;
type InStore = (f: InventoryRow) => boolean;
type Check = keyof typeof CHECKS;
const keys = Object.keys(CHECKS) as Check[];
const PAGE = 50;
const SOURCE: Record<string, string> = { restock: "补货", awd: "AWD", local: "本地仓", overseas: "其他海外仓", locks: "AWD 锁定", orders: "采购明细" };
type Filter = "all" | "low" | "need" | "arriving" | "older" | "ordered";
type Follow = { label: string; scope: string; store: string; note: string; done: boolean };
const tiles = [
  ["all", "全部库存", Boxes, "含单独的仓库和采购记录"],
  ["need", FOCUS.need, TriangleAlert, "近 30 天有销量，无可售，未见本站来货或可调库存"],
  ["arriving", FOCUS.arriving, Truck, "近 30 天有销量，无可售，有分仓可用量、在途或待交付"],
  ["older", FOCUS.older, History, "近 30 天无销量，近 90 天有销量，当前无可售"],
  ["low", "快断货", TimerReset, "各站 FBA 可售量按本站近 30 天日均销量估算，预留和在途不计入"],
  ["ordered", "采购未交", ClipboardList, "采购明细或补货汇总存在待交付，可能与其他分类重合"],
] as const;

const STATUS_ZH: Record<InventoryStatus, string> = { out: "FBA 可售为零", low: "快断货", excess: "冗余", ok: "正常", unknown: "待核" };
const TARGET_KEY = "seller-os.inventory.target-days";
const WARN_KEY = "seller-os.inventory.warn-days";

function clampDays(key: string, days: number) {
  return key === TARGET_KEY ? Math.max(7, Math.min(365, Math.round(days))) : Math.max(1, Math.min(180, Math.round(days)));
}

function readInt(key: string, dflt: number): number {
  const v = Number(accountLocal.getItem(key));
  return Number.isFinite(v) && v > 0 ? clampDays(key, v) : dflt;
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

  const commitDays = (key: string, input: HTMLInputElement) => {
    const prev = key === TARGET_KEY ? targetDays : warnDays;
    const n = Number.isFinite(input.valueAsNumber) ? clampDays(key, input.valueAsNumber) : prev;
    input.value = String(n);
    if (n === prev) return;
    if (key === TARGET_KEY) setTargetDays(n);
    else setWarnDays(n);
    accountLocal.setItem(key, String(n));
  };

  const [checks, setChecks] = useState<Check[]>([]);
  const [page, setPage] = useState(0);
  const [supply, setSupply] = useState<Supply>();
  const [demand, setDemand] = useState<Demand>();
  const [checking, setChecking] = useState(true);
  const [salesError, setSalesError] = useState("");
  const [waiting, setWaiting] = useState(true);
  const [problem, setProblem] = useState("");
  // null 随筛选默认展开首行，空串表示用户已主动收起。
  const [expanded, setExpanded] = useState<string | null>(null);
  const [sort, setSort] = useState<Sort | null>(null);
  const [more, setMore] = useState(false);
  const [listOpen, setListOpen] = useState(false);
  const [savedOnly, setSavedOnly] = useState(false);
  const [saved, setSaved] = useState(new Map<string, Follow>());
  const listRef = useRef<HTMLDivElement>(null);
  const boardRef = useRef<HTMLDivElement>(null);
  const scrollRow = useRef(false);
  const locating = useRef("");
  const [transfers, setTransfers] = useState<Transfers>();
  const [transferError, setTransferError] = useState("");
  const [issue, setIssue] = useState<Alert | "">("");
  const supplySeq = useRef(0);

  const loadSupply = useCallback(async (force = false) => {
    const id = ++supplySeq.current;
    setWaiting(true); setProblem(""); setSupply(undefined); setTransfers(undefined);
    setTransferError(""); setExpanded(null);
    setChecking(true); setDemand(undefined); setSalesError("");
    void fetchDemand(force).then(batch => {
      if (id === supplySeq.current) setDemand(batch);
    }).catch(() => {
      if (id === supplySeq.current) setSalesError("销量核对失败，缺货分类待核");
    }).finally(() => { if (id === supplySeq.current) setChecking(false); });
    try {
      const response = await fetchSupply(force);
      if (id !== supplySeq.current) return;
      setSupply(response);
      // 先显示库存，货件核对异步补齐。丢弃上一轮或其他连接的结果。
      void fetchTransfers(force).then(batch => {
        if (id !== supplySeq.current) return;
        if (!response.scope || batch.scope !== response.scope) setTransferError("授权范围变化，请刷新库存页");
        else setTransfers(batch);
      }).catch(() => {
        if (id === supplySeq.current) setTransferError("货件核对失败，请刷新重试");
      });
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

  useEffect(() => {
    setPage(0); setExpanded(null);
  }, [issue, filter, checks, store, q, showDormant, sort, savedOnly, supply, demand, data]);
  const groups = useMemo(() => inventoryRows(data?.rows ?? [], supply), [data, supply]);
  const incomplete = !data || !!data.stale || data.stores.some(x => x.error);
  const all = useMemo(() => focusRows(groups, supply, demand, store, incomplete), [groups, supply, demand, store, incomplete]);
  const sameScope = !!supply?.scope && !!demand && demand.scope === supply.scope;
  const ready = !incomplete && sameScope && !supply.warnings.length &&
    !Object.values(supply.sources).some(x => x.stale) && !demand.sources.listings.stale;
  const historyReady = ready && !demand?.sources.history.stale;
  const audits = useMemo(() => transitChecks(all, store, supply, transfers, incomplete),
    [all, store, supply, transfers, incomplete]);
  const hasIssue = (g: BoardRow, k: Alert) => audits.get(g.id)!.issues.some(a => a.kind === k);
  const needle = q.trim().toLowerCase();
  const scoped = all.filter(g => (!store || g.listings.some(l => String(l.sid) === store)) &&
    (g.search.includes(needle) || audits.get(g.id)!.search.includes(needle)));
  const hidden = !needle ? scoped.filter(g => g.dormant && !audits.get(g.id)?.issues.length).length : 0;
  const visible = (g: BoardRow) => !g.dormant || showDormant || !!needle || !!audits.get(g.id)?.issues.length;
  const inStore = (f: InventoryRow) => !store || String(f.sid) === store;
  const missingSales = scoped.some(g => g.fba.some(f => inStore(f) && !!f.fulfillable && f.daily_sales == null));
  const coverageReady = !incomplete && sameScope && !demand.sources.listings.stale && !missingSales;
  const check = (g: BoardRow, k: Check) => CHECKS[k][1](g, inStore) || (k === "pending" && !!salesGap(g, store));
  const scope = supply?.scope || "";
  const savedHere = Array.from(saved).filter(([, value]) => value.scope === scope);
  const followed = (g: BoardRow) => saved.has(followKey(g, scope));
  const eligible = (g: BoardRow) => visible(g) && (!savedOnly || followed(g));
  const included = (g: BoardRow) => eligible(g) && (!issue || hasIssue(g, issue));
  const live = scoped.filter(g => included(g) && checks.every(k => check(g, k)));
  const matches = (g: BoardRow, k: Filter) => k === "all" || (k === "low"
    ? g.fba.some(f => inStore(f) && f.status === "low") : k === "ordered" ? check(g, "ordered") : g.focus === k);
  const chipCount = (k: Check) => {
    if (waiting || !supply || (k === "restock" && !coverageReady) || (k === "peer" && !ready) || (k === "quiet" && !historyReady)) return "—";
    const src = supply.sources;
    if ((incomplete && ["zero", "inbound", "excess", "restock", "mirrored"].includes(k))
        || (k === "ordered" && src.orders.stale) || (k === "inbound" && src.awd.stale)
        || (k === "awd" && src.awd.stale) || (k === "factory" && src.local.stale)
        || ((k === "buy" || k === "ship" || k === "ordered") && src.restock.stale)) return "—";
    return scoped.filter(g => included(g) && matches(g, filter) && check(g, k) &&
      checks.every(other => other === k || check(g, other))).length;
  };
  const baseline = scoped.filter(g => eligible(g) && matches(g, filter) && checks.every(k => check(g, k)));
  const missingFba = incomplete || !transfers?.sources.shipments || transfers.sources.shipments.stale;
  const missingAwd = !supply || supply.sources.awd.stale || !transfers || transfers.sources.transfers.stale || transfers.sources.transfers.status_stale;
  const issueCount = (k: Alert) => {
    const partial = k === "summary" ? incomplete || !supply || supply.sources.restock.stale
      : k === "shared" ? missingFba : missingAwd || missingFba;
    const n = baseline.filter(g => hasIssue(g, k)).length;
    return partial && !n ? "—" : fmtNum(n);
  };
  const pendingIssue = issue && issueCount(issue) === "—";
  const count = (k: Filter) => live.filter(g => matches(g, k)).length;
  const rows = sortedRows(live.filter(g => matches(g, filter)), store, sort);
  const currentPage = Math.min(page, Math.max(0, Math.ceil(rows.length / PAGE) - 1));
  const pageRows = rows.slice(currentPage * PAGE, (currentPage + 1) * PAGE);
  const busy = loading || waiting || checking;
  const openId = expanded === null && !busy ? pageRows[0]?.id : expanded;
  const hasOpen = pageRows.some(g => g.id === openId);
  const purchase = needle || filter === "ordered" ? purchaseSummary(rows, needle) : undefined;
  const stopped = ready && filter === "need" ? rows.filter(g => stationView(g, store).stopped).length : 0;
  const canSave = !busy && sameScope;
  const narrowed = !!(issue || q || store || checks.length || sort || filter !== "all" || savedOnly || showDormant);
  const availableGroups = useMemo(() => {
    const index = new Map<string, BoardRow | null>();
    for (const g of all) {
      const key = followKey(g, scope);
      index.set(key, index.has(key) ? null : g);
    }
    return index;
  }, [all, scope]);

  function reset() {
    setIssue(""); setFilter("all"); setChecks([]); setShowDormant(false); setQ(""); setStore("");
    setMore(false); setSort(null); setSavedOnly(false); setPage(0); setExpanded(null);
  }
  function updateSaved(key: string, item?: Follow) {
    setSaved(old => {
      const next = new Map(old);
      if (item) next.set(key, item); else next.delete(key);
      return next;
    });
  }
  function openList() {
    setListOpen(true);
    requestAnimationFrame(() => listRef.current?.scrollIntoView({ block: "start" }));
  }
  function locate(g: BoardRow, selectedStore: string) {
    reset(); setListOpen(false); setStore(selectedStore);
    setQ(g.msku || g.sku || g.listings[0]?.fnsku || "");
    scrollRow.current = true;
    locating.current = followKey(g, scope);
  }
  useEffect(() => {
    if (!locating.current) return;
    const i = rows.findIndex(g => followKey(g, scope) === locating.current);
    locating.current = "";
    if (i >= 0) { setPage(Math.floor(i / PAGE)); setExpanded(rows[i].id); }
    else scrollRow.current = false;
  });
  useEffect(() => {
    if (scrollRow.current && hasOpen) {
      scrollRow.current = false;
      requestAnimationFrame(() => boardRef.current?.querySelector(".inv-summary.is-open")?.scrollIntoView({ block: "start" }));
    }
  });
  const names = new Map(Object.entries(supply?.stores || {}));
  for (const x of data?.stores ?? []) names.set(String(x.sid), x.store);
  if (all.some(g => g.listings.some(l => l.sid === 0))) names.set("0", "未归属店铺");
  const stores = (data?.stores || []).filter((x) => !x.error);
  const failedStores = (data?.stores || []).filter((x) => x.error);

  const unverified = scoped.filter(g => g.focus === "verify").length;
  function tile(k: Filter) {
    if (k === "all") return fmtNum(live.length);
    const verified = k === "ordered" ? supply && !supply.sources.orders.stale && !supply.sources.restock.stale
      : k === "low" ? coverageReady : k === "older" ? historyReady : ready;
    return verified ? fmtNum(count(k)) : busy ? "…" : "—";
  }
  function goToPage(next: number) {
    setPage(next); setExpanded(null); scrollRow.current = true;
  }
  const storage = stores.filter((x) => x.storage_next_month != null);
  return (
    <div className="dsx-stack inv-page" ref={boardRef}
      onKeyDown={e => {
        if (e.key !== "Escape" || e.defaultPrevented || (e.target as HTMLElement).closest(".dsx-pop-wrap")) return;
        if (listOpen) setListOpen(false);
        else if (hasOpen) setExpanded("");
      }}>
      <div className="ads-toolbar">
        <div className="dsx-toolbar-start inv-params">
          <label title="按本站近 30 天销量估算 FBA 覆盖缺口，不改变领星采购建议">
            从今天起覆盖
            <input className="dsx-input" type="number" min={7} max={365} defaultValue={targetDays}
                   onBlur={(e) => commitDays(TARGET_KEY, e.currentTarget)}
                   onKeyDown={(e) => e.key === "Enter" && commitDays(TARGET_KEY, e.currentTarget)} />
            天
          </label>
          <span className="dsx-vsep" />
          <label title="本站 FBA 可售量 ÷ 近 30 天日均销量，低于此值标为快断货">
            低于
            <input className="dsx-input" type="number" min={1} max={180} defaultValue={warnDays}
                   onBlur={(e) => commitDays(WARN_KEY, e.currentTarget)}
                   onKeyDown={(e) => e.key === "Enter" && commitDays(WARN_KEY, e.currentTarget)} />
            天预警
          </label>
        </div>
        <div className="dsx-toolbar-end">
          {data?.synced_at && !data.stale && <span className="ads-asof">FBA 更新于 {fmtWhen(data.synced_at)}</span>}
          <Button aria-expanded={listOpen} onClick={() => listOpen ? setListOpen(false) : openList()}>
            <ListChecks size={16} /> 跟进清单 {savedHere.length}
          </Button>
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
      {!busy && !incomplete && sameScope && !demand.sources.listings.stale && missingSales &&
        <Notice tone="warn">部分分站缺少匹配的近 30 天销量，已暂停对应估算。快断货和覆盖不足仅列出已核实的记录。</Notice>}
      {!!supply?.warnings.length && <Notice tone="warn">{supply.warnings.join("。")}。</Notice>}
      {loading && !supply ? <Card><Skeleton rows={4} height={20} /></Card> : data || supply ? (
        <>
          {listOpen && <div ref={listRef} className="inv-list">
            <Card title={"跟进清单 · " + savedHere.length}
              desc={"已完成 " + savedHere.filter(([,t]) => t.done).length + " 项。仅本页保留，离开页面或重新加载后清空。"}
              actions={<Button kind="ghost" onClick={() => setListOpen(false)} aria-label="关闭跟进清单"><X size={16} /></Button>}>
              {!savedHere.length && <span>点击商品右侧的书签，或展开商品后加入跟进。</span>}
              {savedHere.map(([key, t]) => {
                const g = availableGroups.get(key);
                return <div key={key} className="inv-todo">
                  <div>
                    <label><input type="checkbox" checked={t.done} onChange={e => updateSaved(key, {...t, done: e.target.checked})} />
                      {t.done ? <s>{t.label}</s> : t.label}</label>
                    <textarea className="dsx-input" rows={2} aria-label={"跟进备注 " + t.label} maxLength={500}
                      value={t.note} onChange={e => updateSaved(key, {...t, note: e.target.value})} />
                  </div>
                  <Button size="sm" disabled={!g || busy} onClick={() => g && locate(g, t.store)}>{g ? "查看商品" : "关联待核"}</Button>
                  <Button size="sm" kind="ghost" aria-label={"移出跟进 " + t.label} onClick={() => updateSaved(key)}><Trash2 size={16} /></Button>
                </div>;
              })}
            </Card>
          </div>}
          <div className="inv-tiles" role="tablist" aria-label="库存分类">
            {tiles.map(([key, label, Icon, hint]) =>
              <button type="button" key={key} role="tab" aria-selected={filter === key} title={hint}
                className={"dsx-ftile " + key + (filter === key ? " on" : "") + (key === "need" && ready && count("need") ? " bad" : "")}
                onClick={() => setFilter(filter === key ? "all" : key)}>
                <span className="inv-symbol"><Icon size={20} /></span>
                <span><span className="dsx-ftile-label">{label}</span>
                  <span className="dsx-ftile-value dsx-num">{tile(key)}</span></span>
              </button>)}
          </div>
          <Card flush className="inv-card" title="库存与补货"
            actions={<>
              <div className="inv-search"><Search size={15} />
                <input className="dsx-input inv-find" placeholder="商品、SKU、ASIN、采购单、货件" aria-label="搜索商品、SKU、ASIN、采购单、货件" title="货件号和备货单号只查展开区有待核或未收明细的商品"
                  value={q} onChange={e => setQ(e.target.value)} />
                {q && <button type="button" onClick={() => setQ("")} aria-label="清空搜索"><X size={15} /></button>}
              </div>
              {names.size > 1 && <Select<string> icon="store" value={store} onChange={setStore}
                options={[{ value: "", label: "全部店铺" }, ...Array.from(names, ([value, label]) => ({value, label}))]} />}
              <Button aria-expanded={more} className="inv-more" onClick={() => setMore(!more)}>
                <SlidersHorizontal size={15} />筛选{checks.length || ""}
              </Button>
              <Button className="inv-fold" disabled={!rows.length} onClick={() => setExpanded(hasOpen ? "" : pageRows[0].id)}>
                {hasOpen ? <ChevronUp size={15} /> : <ChevronDown size={15} />}{hasOpen ? "收起详情" : "展开首行"}
              </Button>
            </>}>
            <div className="inv-chips inv-alerts" role="group" aria-label="库存异常提醒">
              <strong><TriangleAlert size={14} />异常提醒 <span>按组</span></strong>
              {alertKeys.map(k => {
                const n = issueCount(k);
                return <button type="button" key={k} aria-pressed={issue === k} disabled={issue !== k && (n === "—" || n === "0")}
                  onClick={() => setIssue(issue === k ? "" : k)}>{alerts[k]} <b>{n}</b></button>;
              })}
              <small role="status" title={transfers?.sources.transfers.status_synced_at ? "AWD 货件更新于 " + fmtWhen(transfers.sources.transfers.status_synced_at) : undefined}>{transferError || (!supply ? "库存依据待核" : !transfers ? "正在核对货件…" :
                transfers.warnings.join("。") || (missingAwd || missingFba ? "部分货件待核" :
                "近 180 天 FBA 货件 · " + fmtWhen(transfers.sources.shipments!.synced_at)))}</small>
            </div>
            {more && <div className="inv-chips">
              {keys.map(k => <button key={k} type="button" aria-pressed={checks.includes(k)}
                onClick={() => setChecks(old => old.includes(k) ? old.filter(v => v !== k) : [...old, k])}>
                {CHECKS[k][0]} <b>{chipCount(k)}</b>
              </button>)}
              <button type="button" aria-pressed={savedOnly} onClick={() => setSavedOnly(!savedOnly)}>已跟进 {savedHere.length}</button>
              {hidden > 0 && <button type="button" aria-pressed={showDormant} onClick={() => setShowDormant(!showDormant)}>
                {showDormant ? "隐藏" : "显示"}未动销 <b>{hidden}</b></button>}
            </div>}
            {narrowed && <div className="inv-refined">
              <span>{pendingIssue ? "异常数量待核" : "共 " + fmtNum(rows.length) + " 组"}</span>
              {store && <span>FBA 和销量按所选店铺，仓库与采购按整组</span>}
              {stopped > 0 && <span>{stopped} 组链接显示停售，先确认是否继续销售</span>}
              {purchase && <span>匹配采购单 {purchase.count} 行 · 明细未交 {fmtNum(purchase.total)} 件
                {supply?.sources.orders.stale && "（待核）"}</span>}
              {issue && <span>{alerts[issue]}</span>}
              {checks.map(k => <span key={k}>{CHECKS[k][0]}</span>)}
              {savedOnly && <span>已跟进</span>}
              {showDormant && <span>含未动销</span>}
              {sort && <span>{columns[sort.column]}{sort.descending ? "降序" : "升序"}</span>}
              <Button size="sm" kind="ghost" onClick={reset}>重置筛选</Button>
            </div>}
            {!rows.length ? <EmptyState icon="package" title={busy ? "正在核对库存与销量" : pendingIssue ? "该项异常尚未核齐" : "没有符合条件的记录"}
                desc={problem || (pendingIssue ? "可取消异常筛选查看库存，或稍后刷新重试。" : !ready ? "缺失的供应数据不能按零处理。" : "可调整上面的筛选条件。")} /> :
              <TableScroll className="inv-wrap">
                <table className="dsx-table inv-board">
                  <thead><tr>
                    <th>商品与站点</th>
                    {columns.map((title, column) => {
                      const active = sort?.column === column;
                      const Icon = !active ? ArrowUpDown : sort.descending ? ArrowDown : ArrowUp;
                      return <th key={title} className={"num sortable" + (active ? " on" : "")}
                        aria-sort={!active ? "none" : sort.descending ? "descending" : "ascending"}>
                        <button type="button" className="dsx-sort-button"
                          onClick={() => setSort(!active ? { column, descending: true } : sort.descending ? { column, descending: false } : null)}>
                          {title}<Icon size={12} />
                        </button>
                      </th>;
                    })}
                    <th>运营状态</th><th aria-label="跟进" />
                  </tr></thead>
                  <tbody>{pageRows.map(g => {
                    const key = followKey(g, scope);
                    return <InvRow key={g.id} g={g} store={store} targetDays={data?.params.target_days ?? targetDays} open={openId === g.id}
                      toggle={() => {
                        scrollRow.current = hasOpen && openId !== g.id;
                        setExpanded(openId === g.id ? "" : g.id);
                      }}
                      transfers={transfers} transit={audits.get(g.id)!} issue={issue} transferError={transferError}
                      supply={supply} ready={ready} purchaseMode={filter === "ordered" || !!purchase}
                      saved={saved.has(key)} showList={openList}
                      onSave={canSave && availableGroups.get(key) === g ? note => updateSaved(key, saved.has(key) ? undefined :
                        { label: (g.msku || g.sku) + " · " + (names.get(store) || g.scope), note, done: false, scope, store }) : undefined} />;
                  })}</tbody>
                </table>
              </TableScroll>}

            <div className="dsx-table-foot inv-foot" data-fab-avoid="footer" ref={rows.length > PAGE ? avoidActions : undefined}>
              <span>共 {rows.length} 组 · “—” 表示未核实，0 表示明确为零</span>
              {rows.length > PAGE && <>
                <Button size="sm" disabled={!currentPage} onClick={() => goToPage(currentPage - 1)}>上一页</Button>
                <span>{currentPage + 1} / {Math.ceil(rows.length / PAGE)}</span>
                <Button size="sm" disabled={(currentPage + 1) * PAGE >= rows.length} onClick={() => goToPage(currentPage + 1)}>下一页</Button>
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

function focusTone(focus: Focus) {
  return focus === "need" ? "bad" : focus === "quiet" || focus === "peer" ? "neutral" : "warn";
}

type RowProps = {
  g: BoardRow; store: string; targetDays: number; open: boolean; toggle: () => void; ready: boolean;
  transfers?: Transfers; transferError: string; supply?: Supply; transit: Transit; issue: Alert | "";
  saved: boolean; onSave?: (note: string) => void; showList: () => void; purchaseMode: boolean;
};

function InvRow(props: RowProps) {
  const { g, store, open, toggle, ready, purchaseMode, saved, onSave } = props;
  const view = stationView(g, store);
  const { f, low, available, po } = view;
  const plan = planFor(g, view, ready, purchaseMode, props.transit, props.issue);
  const title = f?.name || g.msku || g.sku;
  const status = low ? "low" : available === "分站" ? "unknown" : f?.status;
  const pendingPo = ready && !g.conflict && g.focus !== "verify" && !!po && (purchaseMode || g.focus === "quiet" || !f);
  const noSales = status === "unknown" && g.sales30 === 0 && view.sites.every(e => noRecentSales(e.f));
  const tone = pendingPo || (props.transit.issues.length && g.focus !== "need") ? "warn" : g.focus ? focusTone(g.focus) : noSales ? "neutral" : status ? STATUS_TONE[status] : "warn";
  const label = pendingPo ? "采购未交" : g.focus ? FOCUS[g.focus] : noSales ? "近 30 天无销量" : status ? STATUS_ZH[status] : "FBA 待核";
  const follow = onSave && (() => onSave(plan.tasks.map(t => t[1]).join("，")));
  return <Fragment>
    <tr className={"inv-summary" + (open ? " is-open" : "")} onClick={e => {
      if (!(e.target as Element).closest("button,a,input")) toggle();
    }}>
      <td><div className="inv-product">
        <RowToggle className="inv-toggle" expanded={open} onClick={toggle}
                   aria-label={(open ? "收起 " : "展开 ") + (g.msku || g.sku)} />
        <div>
          <ProductCell image={f?.image} title={title} asin={f?.asin || g.listings[0].asin}
            sub={g.msku === title ? "" : g.msku || g.sku} size={40} />
          <small title={g.scope}>{f?.store || g.scope}{g.listings.length > 1 && " · 共享 " + g.listings.length + " 站"}</small>
        </div>
      </div></td>
      {columns.map((name, i) => {
        const n = view.values[i];
        return <td key={name} className="num" data-label={name}
          title={i === 2 ? "领星在途记录，展开核对货件状态和未收数量" : i === 5 ? g.open != null ? "采购单明细未交" : g.ordered != null ? "补货汇总待交付" : "缺少明细" : undefined}>
          <b className={n == null ? "muted" : i === 1 && n === 0 ? "neg" : i >= 3 && n ? "pos" : ""}>{typeof n === "string" ? n : fmtNum(n)}</b>
        </td>;
      })}
      <td className="inv-state"><Pill tone={tone} dot>{label}</Pill>
        {low?.cover_days != null && <small className="inv-action">预计可售 {coverLabel(low.cover_days)}</small>}
        {!!props.transit.issues.length && <small className="inv-action">{alerts[props.issue || props.transit.issues[0].kind]}</small>}
      </td>
      <td><button className="inv-mark" aria-label={(saved ? "移出跟进 " : "加入跟进 ") + (g.msku || g.sku)}
        aria-pressed={saved} title={!onSave ? "商品归属待确认" : saved ? "移出跟进" : "加入跟进"} type="button"
        disabled={!onSave} onClick={follow}>{saved ? <BookmarkCheck size={17} /> : <Bookmark size={17} />}</button></td>
    </tr>
    {open && <tr className="inv-expanded"><td colSpan={9}>
      <InventoryDetail key={store} {...props} view={view} plan={plan} tone={tone} follow={follow} />
    </td></tr>}
  </Fragment>;
}
