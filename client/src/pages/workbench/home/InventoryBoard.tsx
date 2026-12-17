import { Fragment, useCallback, useEffect, useMemo, useRef, useState } from "react";
import { fetchInventory, type InventoryResult, type InventoryRow, type InventoryStatus } from "../../../api/insights";
import { useFabAvoid } from "../../../lib/fabPosition";
import { errText } from "../../../lib/errText";
import { FailedStores, fmtMoney, fmtNum, fmtWhen } from "../../../components/insights/ui";
import { Button, Card, EmptyState, FilterTiles, Notice, Pill, ProductCell, Select, Skeleton, TableScroll } from "../../../components/ds";
import { fetchSupply, fetchTransfers, type Supply, type Transfers } from "../../../api/inventorySupply";
import { inventoryRows, type BoardRow } from "./inventoryRows";
import "./inventoryBoard.css";

const CHECKS = {
  awd: ["AWD 有货", (g: BoardRow) => !!g.awdQty],
  factory: ["工厂有货", (g: BoardRow) => !!g.factoryQty],
  ordered: ["采购未交", (g: BoardRow) => !!g.ordered || !!g.open],
  buy: ["建议采购", (g: BoardRow) => !!g.buy],
  ship: ["建议发货", (g: BoardRow) => !!g.ships.length],
  pending: ["数据待核", (g: BoardRow) => g.pending],
} as const;
type Check = keyof typeof CHECKS;
const keys = Object.keys(CHECKS) as Check[];
const PAGE = 50;
const SOURCE: Record<string, string> = { restock: "补货", awd: "AWD", local: "本地仓", overseas: "其他海外仓", locks: "AWD 锁定", orders: "采购明细" };
type Filter = "all" | InventoryStatus | "restock";

const STATUS_ZH: Record<InventoryStatus, string> = { out: "当前无可售库存", low: "快断货", excess: "冗余", ok: "正常", unknown: "待核" };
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

  useEffect(() => { setPage(0); }, [filter, checks, store, q, showDormant, supply, data]);
  const all = useMemo(() => inventoryRows(data?.rows ?? [], supply), [data, supply]);
  const needle = q.trim().toLowerCase();
  const scoped = all.filter(g => (!store || g.listings.some(l => String(l.sid) === store)) && g.search.includes(needle));
  const hidden = scoped.filter(g => g.dormant).length;
  const live = scoped.filter(g => (showDormant || !g.dormant) && checks.every(key => CHECKS[key][1](g)));
  const matches = (g: BoardRow, k: Filter) => k === "all" || g.fba.some(f => (!store || String(f.sid) === store)
    && (k === "restock" ? !!f.restock : f.status === k));
  const chipCount = (k: Check) => {
    if (waiting || !supply) return "—";
    const src = supply.sources;
    if ((k === "awd" && src.awd.stale) || (k === "factory" && src.local.stale)
        || ((k === "buy" || k === "ship" || k === "ordered") && src.restock.stale)) return "—";
    return scoped.filter(g => matches(g, filter) && CHECKS[k][1](g) &&
      checks.every(other => other === k || CHECKS[other][1](g))).length;
  };
  const count = (k: Filter) => live.filter(g => matches(g, k)).length;
  const rows = live.filter(g => matches(g, filter));
  const names = new Map(Object.entries(supply?.stores || {}));
  for (const x of data?.stores ?? []) names.set(String(x.sid), x.store);
  if (all.some(g => g.listings.some(l => l.sid === 0))) names.set("0", "未归属店铺");
  const stores = (data?.stores || []).filter((x) => !x.error);
  const failedStores = (data?.stores || []).filter((x) => x.error);

  const pending = data?.rows.some(r => !r.dormant && r.restock == null) || !!data?.stale || failedStores.length > 0;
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
          <Button icon="regenerate" onClick={() => { void load(true); void loadSupply(true); }} disabled={loading || waiting}>{loading || waiting ? "读取中…" : "刷新"}</Button>
        </div>
      </div>

      {data?.stale && (
        <Notice tone="warn">
          库存不完整或使用了缓存，相关店铺暂停估算。{data.synced_at && <>数据时间 {fmtWhen(data.synced_at)}。</>}
          {data.stale}
        </Notice>
      )}
      {err && <Notice tone="bad">{err}</Notice>}

      {waiting && <Notice>正在核对分仓、采购和领星建议，FBA 数据可先查看。</Notice>}
      {problem && <Notice tone="warn">{problem}。尚未核实的数量显示为“—”。</Notice>}
      {!!supply?.warnings.length && <Notice tone="warn">{supply.warnings.join("。")}。</Notice>}
      {loading && !supply ? <Card><Skeleton rows={4} height={20} /></Card> : data || supply ? (
        <>
          <FilterTiles<Filter> value={filter} onChange={v => setFilter(v === filter ? "all" : v)} items={[
            { key: "all", label: "商品 / 共享组", value: fmtNum(live.length) },
            { key: "out", label: "无可售库存", value: data ? fmtNum(count("out")) : "—", tone: count("out") ? "bad" : undefined },
            { key: "low", label: "快断货", value: data ? fmtNum(count("low")) : "—", hint: "仅看 FBA 当前可售天数" },
            { key: "excess", label: "冗余 / 长库龄", value: data ? fmtNum(count("excess")) : "—" },
            { key: "restock", label: "FBA 覆盖不足", value: !data || (pending && !count("restock")) ? "—" : fmtNum(count("restock")) },
          ]} />
          <Card flush title="库存与采购" desc="共享库存每组只列一次。预留、在途和采购未交不计入 FBA 当前可售。"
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
              {!!checks.length && <button type="button" onClick={() => setChecks([])}>清除组合</button>}
            </div>
            {!rows.length ? <EmptyState icon="package" title={waiting ? "分仓数据加载中" : "没有符合条件的记录"}
                desc={problem || (pending ? "缺失的供应数据不能按零处理。" : "可调整上面的筛选条件。")} /> :
              <TableScroll className="inv-wrap">
                <table className="dsx-table inv-board">
                  <thead><tr>
                    <th>商品 / 店铺</th>
                    <th className="num">FBA 可售<small>在途</small></th>
                    <th className="num">AWD 可用<small>实际在途</small></th>
                    <th className="num">工厂可用<small>锁定</small></th>
                    <th className="num">采购待交付<small>已下单</small></th>
                    <th className="num">预测日均<small>近 30 天销量</small></th>
                    <th className="num">建议采购<small>建议发货</small></th>
                    <th>库存状态<small>预计断货</small></th>
                  </tr></thead>
                  <tbody>{rows.slice(page * PAGE, (page + 1) * PAGE).map(g =>
                    <InvRow key={g.id} g={g} store={store} open={expanded.includes(g.id)} toggle={() => toggle(g)}
                      transfers={transfers} transferError={transferError} loading={loading || waiting} supply={supply} />
                  )}</tbody>
                </table>
              </TableScroll>}
            <div className="dsx-table-foot inv-foot" data-fab-avoid="footer" ref={hidden > 0 || rows.length > PAGE ? avoidActions : undefined}>
              <span>共 {rows.length} 组 · “—” 表示未核实，0 表示明确为零</span>
              {hidden > 0 && <Button size="sm" kind="ghost" onClick={() => setShowDormant(!showDormant)}>
                {showDormant ? "隐藏" : "显示"} {hidden} 个全零商品</Button>}
              {rows.length > PAGE && <>
                <Button size="sm" disabled={!page} onClick={() => setPage(page - 1)}>上一页</Button>
                <span>{page + 1} / {Math.ceil(rows.length / PAGE)}</span>
                <Button size="sm" disabled={(page + 1) * PAGE >= rows.length} onClick={() => setPage(page + 1)}>下一页</Button>
              </>}
            </div>
            <div className="inv-sources">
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
  const varying = !store && g.fba.some(x => x.fulfillable !== f?.fulfillable || x.inbound !== f?.inbound);
  const title = f?.name || g.msku || g.sku;
  const status = varying ? "unknown" : f?.status;
  const send = g.ships.map(d => d.label.replace("本地仓发 ", "本地→").replace("本地仓发海外仓", "本地→海外").replace("海外仓发 ", "海外→") + " " + fmtNum(d.quantity));
  const ows = transfers?.sources.transfers.rows.filter(o => g.awd.some(a => a.wid === o.wid &&
    a.sid === o.sid && a.sku === o.sku && a.product === o.product && !!a.fnsku && a.fnsku === o.fnsku));
  const sourceQty = (value: number | undefined | null) => !supply && loading && value == null ? "…" : fmtNum(value);
  const awd = g.awd.length > 0;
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
      <td className="num" data-label="FBA 可售"><b className={!varying && f?.fulfillable === 0 ? "inv-zero" : ""}>
        {varying ? "分站查看" : fmtNum(f?.fulfillable)}</b><small>在途 {varying ? "—" : fmtNum(f?.inbound)}</small></td>
      <td className="num" data-label="AWD 可用"><b>{sourceQty(g.awdQty)}</b>
        <small>在途 {sourceQty(g.awdInbound)}</small>
        {g.warehouseAvailable != null && <small className="inv-action">仓库可用 {fmtNum(g.warehouseAvailable)} · 待核</small>}
        {!awd && r?.overseas != null && <small>海外合计 {fmtNum(r.overseas)}</small>}</td>
      <td className="num" data-label="工厂可用"><b>{sourceQty(g.factoryQty)}</b>
        <small>锁定 {sourceQty(g.locked)}</small>
        {g.factoryQty == null && r?.local != null && <small>本地合计 {fmtNum(r.local)}</small>}</td>
      <td className="num" data-label="采购待交付"><b>{sourceQty(g.ordered)}</b>
        <small>{g.open != null ? "明细未交 " + fmtNum(g.open) : g.ordered ? "明细待核" : g.ordered === 0 ? "领星汇总" : "待核"}</small></td>
      <td className="num" data-label="预测日均"><b>{fmtNum(r?.avg, 2)}</b><small>30 天 {fmtNum(r?.sales)}</small></td>
      <td className="num" data-label="建议采购"><b className={g.buy ? "inv-restock" : ""}>
        {g.allowed && r?.excluded ? "无需补货" : sourceQty(g.buy)}</b>
        {send.length ? send.map(x => <small key={x}>{x}</small>) : <small>{g.allowed && !r?.excluded ? "发货 0" : "发货 —"}</small>}
      </td>
      <td><Pill tone={status ? STATUS_TONE[status] : "warn"} dot>{status ? STATUS_ZH[status] : "FBA 待核"}</Pill>
        {r?.risk === 1 && <small className="inv-action">预计断货 {r.risk_date || "日期待核"}</small>}
        {f && f.restock == null && !varying && !f.dormant && <small>{pendingReason(f)}</small>}
        {!loading && g.pending && status !== "unknown" && <small className="inv-action">{supply?.warnings.length ? "部分来源待核" : "数据待核"}</small>}
      </td>
    </tr>
    {open && <tr className="inv-expanded"><td colSpan={8}>
      <div className="inv-detail">
        <div className="inv-across">
          <strong>{g.msku || g.sku}</strong> · {g.scope}{shared && "（共享库存，按组计一次）"}
          {g.product && <> · 商品编号 {g.product}</>}{g.sku && <> · SKU {g.sku}</>}
          {g.listings.map(l => <small key={l.sid}>{l.sid ? "#" + l.sid : "未归属店铺"}　{l.asin}　{l.fnsku || "FNSKU 待核"}</small>)}
          {[...new Set(g.problems), ...(r?.issues ?? [])].map((x, i) => <span key={i} className="inv-action">{x}　</span>)}
        </div>
        <section><strong>FBA 库存与覆盖</strong>
          {g.fba.map(x => <p key={x.sid}>{x.store} · {STATUS_ZH[x.status]}<br/>
            可售 {fmtNum(x.fulfillable)}　预留 {fmtNum(x.reserved)}　不可售 {fmtNum(x.unsellable)}<br/>
            在途 {fmtNum(x.inbound)}（处理中 {fmtNum(x.inbound_parts?.working)} / 已发出 {fmtNum(x.inbound_parts?.shipped)} / 接收中 {fmtNum(x.inbound_parts?.receiving)}）<br/>
            估算日均 {fmtNum(x.daily_sales, 2)}　可售预计撑 {x.cover_days == null ? "—" : fmtNum(x.cover_days, 2) + " 天"}<br/>
            FBA 覆盖缺口 {x.restock == null ? pendingReason(x) : fmtNum(x.restock)}
            {x.restock != null && x.recommended_action && <> · {actionZh(x.recommended_action)}</>}
          </p>)}
          {r && <p>补货行可售 {fmtNum(r.available)}　补货有效量 {fmtNum(r.effective)}　补货行在途 {fmtNum(r.inbound)}</p>}
          <small>覆盖缺口只按当前可售估算，不能代替采购建议。</small>
        </section>
        <section><strong>AWD 与海外仓</strong>
          {g.awd.map((a, i) => <p key={i}>{a.name} #{a.wid} · 店铺 #{a.sid}<br/>
            可用 {fmtNum(a.available)}　待发货 {fmtNum(a.reserved)}<br/>
            实际在途 {fmtNum(a.inbound)}　标发在途 {fmtNum(a.marked)}　转 FBA 在途 {fmtNum(a.to_fba)}</p>)}
          {g.warehouses.filter(w => w.kind !== 1).map((w, i) => <p key={i}>{w.name} #{w.wid} · {w.kind === 6 ? "AWD" : "其他海外仓"}<br/>
            仓库可用 {fmtNum(w.available)}　锁定 {fmtNum(w.locked)}　调拨在途 {fmtNum(w.transfer)}</p>)}
          {awd && <small>{transferError || transfers?.warnings.join("。") || (transfers ? "备货单更新 " + fmtWhen(transfers.sources.transfers.synced_at) : "正在读取备货单…")}</small>}
          {ows?.map((o, i) => <p key={i}>{o.order} · 备货 {fmtNum(o.sent)}　已收 {fmtNum(o.received)}　预计到货 {o.due || "待核"}</p>)}
          {awd && ows?.length === 0 && <small>未匹配到待收货的 AWD 备货单</small>}
          <small>海外仓汇总可用 {fmtNum(r?.overseas)} · 在途 {fmtNum(r?.transit)}，与分仓不累加。</small>
        </section>
        <section><strong>工厂与其他本地仓</strong>
          {g.warehouses.filter(w => w.kind === 1).map((w, i) => <p key={i}>{w.name} #{w.wid} · {w.factory ? "工厂仓" : "本地仓"}<br/>
            实际库存 {fmtNum(w.total)}　可用 {fmtNum(w.available)}　锁定 {fmtNum(w.locked)}　待到货 {fmtNum(w.pending)}　调拨在途 {fmtNum(w.transfer)}</p>)}
          <small>本地仓汇总可用 {fmtNum(r?.local)}。工厂列只计仓名明确标为工厂仓的本地仓。</small>
        </section>
        <section><strong>已采购 · 待交付 {fmtNum(g.ordered)}</strong>
          {g.orders.map(o => <p key={o.order + "/" + o.line}>{o.order} · {o.name} #{o.wid}<br/>
            订购 {fmtNum(o.ordered)}　入库 {fmtNum(o.received)}　未交 {fmtNum(o.pending)}<br/>
            退货 {fmtNum(o.returned)}　换货 {fmtNum(o.exchanged)}　预计到货 {o.due || "待核"}</p>)}
          <small>仅列近 365 天更新的待到货单。以领星补货待交付为准，仓库待到货不重复计入。</small>
        </section>
        <section className="inv-across"><strong>领星建议 · {r?.sync || "更新时间待核"}</strong>
          <div className="inv-directions">{r?.directions.map(d => <p key={d.label}>{d.label}<br/>
            {!g.allowed ? "待核" : r.excluded ? "无需补货" : <>{fmtNum(d.quantity)} 件 {d.date}</>}</p>)}</div>
          <small>近 30 天售出 {fmtNum(r?.sales)} 件 · 预测日均 {fmtNum(r?.avg, 2)} 件。建议日期不代表预计到货日。</small>
          {supply?.warnings.map(w => <small key={w} className="inv-action">{w}</small>)}
        </section>
      </div>
    </td></tr>}
  </Fragment>;
}
