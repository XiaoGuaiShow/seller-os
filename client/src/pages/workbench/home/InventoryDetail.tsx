import { useEffect, useRef, useState } from "react";
import {
  Bookmark, BookmarkCheck, Boxes, ChartColumn, ChartNoAxesCombined, ChevronDown, ChevronRight,
  ChevronUp, ClipboardList, Factory, Info, Layers3, ListChecks, ReceiptText, Ship, ShoppingBag,
  TriangleAlert, Truck, Warehouse,
} from "lucide-react";
import { Button } from "../../../components/ds";
import { fmtNum, fmtWhen } from "../../../components/insights/ui";
import type { InventoryRow } from "../../../api/insights";
import type { Supply, Transfers } from "../../../api/inventorySupply";
import { alerts, remaining, sameAvailable, stageLabel, type Transit } from "./inventoryTransit";
import type { BoardRow } from "./inventoryRows";
import { coverLabel, salesGap, trialDays, type Panel, type Plan, type View } from "./inventoryView";

const panels = [
  ["fba", "FBA 分站", Layers3], ["stock", "仓库与调拨", Warehouse],
  ["po", "采购单", ReceiptText], ["report", "领星建议与差异", ChartNoAxesCombined],
] as const;

function Trial({ units, sold }: { units: number; sold: number }) {
  const [n, setN] = useState(units);
  return <label className="inv-trial">
    <span>调仓恢复试算</span>
    <input type="range" aria-label="模拟转为可售的件数" min={0} max={units} step={1} value={n}
      onChange={e => setN(e.currentTarget.valueAsNumber)} />
    <output>{n} 件 · 约 {trialDays(n, sold)} 天</output>
  </label>;
}

type DetailProps = {
  g: BoardRow; store: string; targetDays: number; view: View; plan: Plan; tone: string;
  saved: boolean; follow?: () => void; showList: () => void;
  transfers?: Transfers; transferError: string; transit: Transit; supply?: Supply;
};

export default function InventoryDetail(props: DetailProps) {
  const { g, store, view, plan, tone, saved, follow, showList, supply, transit } = props;
  const [selected, setSelected] = useState<{ panel: Panel; node?: number }>();
  const article = useRef<HTMLElement>(null);
  const sheet = useRef<HTMLDivElement>(null);
  function showShipments() {
    const entries = article.current?.querySelectorAll<HTMLDetailsElement>(".inv-shipment");
    if (!entries?.length) return;
    entries.forEach(entry => { entry.open = true; });
    entries[0].querySelector("summary")?.focus({ preventScroll: true });
    entries[0].scrollIntoView({ block: "center" });
  }
  const panel = selected?.panel;
  const r = g.report;
  const gap = salesGap(g, store);
  const shared = g.listings.length > 1;
  const warn = g.pending || !!gap || !!r?.issues.length || (!!r?.risk_date && view.available === 0);
  const nodes = [
    ["采购未交", view.po, ClipboardList, "po", g.orders.length], ["工厂可用", g.factoryQty, Factory, "stock", g.warehouses.some(w => w.factory)],
    ["海外在途记录", g.awdInbound ?? r?.transit, Ship, "stock", g.awd.length], ["AWD 可用", g.awdQty, Warehouse, "stock", g.awd.length],
    ["FBA 在途记录", view.inbound, Truck, "fba", view.f], ["FBA 可售", view.available, ShoppingBag, "fba", view.f],
  ] as const;
  function nodeStyle(i: number, n: string | number | null | undefined) {
    if (i === 5 && n === 0) return "empty";
    if (typeof n !== "number" || n <= 0) return "";
    if (i === 2 || i === 4) {
      const legs = transit.evidence.filter(e => e.source === (i === 2 ? "发往 AWD" : "发往 FBA"));
      if (!legs.length || legs.some(e => !e.supported || e.recorded !== e.supported)) return "unverified";
    }
    return "positive";
  }
  function select(key: Panel, node?: number) {
    const closing = panel === key && (node == null || selected?.node === node);
    setSelected(closing ? undefined : { panel: key, node });
  }
  useEffect(() => {
    if (selected) sheet.current?.scrollIntoView({ block: "nearest" });
  }, [selected]);

  const hints = [];
  if (view.inbound === "分站") hints.push(view.sites.map(({f}) => f.store + " 在途 " + fmtNum(f.inbound)).join("，"));
  if (shared && store) hints.push("FBA 与销量按所选店铺展示，分仓、采购与建议为整组数据");
  if (sameAvailable(g, f => !store || String(f.sid) === store))
    hints.push("同一商品多站可售量相同，可能共享库存，请勿相加");
  else if (shared && !store) hints.push("共享库存不跨站累加");
  const fromReport = [];
  if (g.awdInbound == null && r?.transit != null) fromReport.push("海外在途");
  if (g.open == null && g.ordered != null) fromReport.push("采购未交");
  if (fromReport.length) hints.push(fromReport.join("和") + "取自补货汇总");
  if (supply && !supply.sources.awd.stale && !g.awd.length) {
    hints.push("未匹配 AWD 分仓明细" + (g.warehouseAvailable != null ? "，仓库记录可用 " + fmtNum(g.warehouseAvailable) + " 件待核" : ""));
  }
  if (g.orders.length && g.ordered != null && g.open !== g.ordered) hints.push("未交明细与汇总不一致，请核单");
  if (!hints.length) hints.push("各环节可能涉及同一批货，数量不相加");

  return <article ref={article} className="inv-detail" onKeyDown={e => {
    if (panel && e.key === "Escape") { e.stopPropagation(); setSelected(undefined); }
  }}>
    <header className="inv-hero">
      <span className={"inv-symbol " + tone}>{tone === "bad" || tone === "warn" ? <TriangleAlert /> : <Info />}</span>
      <div><h3>{plan.title}</h3><p>{plan.body}</p></div>
      <Button className="inv-follow" disabled={!follow} kind={saved ? "secondary" : "primary"} onClick={saved ? showList : follow}>
        {saved ? <BookmarkCheck size={15} /> : <Bookmark size={15} />}{saved ? "已加入 · 查看清单" : "加入跟进"}
      </Button>
    </header>
    <TransitEvidence transit={transit} />
    <div className="inv-flow">
      <h4><Boxes />货在哪里 <small>点击环节查看明细 · 单位为件</small></h4>
      <div className="inv-nodes">
        {nodes.map(([label, n, Icon, key, matched], i) =>
          <button key={label} type="button" className={nodeStyle(i, n)}
            onClick={() => select(key, i)} aria-expanded={selected?.node === i}>
            <Icon /><span>{label}<b className={typeof n === "number" ? "" : "unknown"}>
              {typeof n === "string" ? n : n != null ? fmtNum(n) :
                !supply || g.conflict || matched || supply.warnings.length ? "待核" : "未匹配"}
            </b></span>
          </button>)}
      </div>
      <div className="inv-explain"><Info size={14} />{hints.join("。")}。</div>
    </div>
    <div className="inv-dual">
      <div><h4><ListChecks />运营下一步</h4>
        {plan.tasks.map(([key, title, hint], i) => <button className="inv-task" type="button" key={title}
          aria-expanded={key === "shipment" ? undefined : key === panel}
          onClick={() => key === "shipment" ? showShipments() : select(key)}>
          <span>{i + 1}</span><div><strong>{title}</strong><small>{hint}</small></div><ChevronRight size={16} />
        </button>)}
      </div>
      <div><h4><ChartColumn />销量与覆盖 <small>{shared && !store ? "关联 " + g.listings.length + " 站" : view.f?.store}</small></h4>
        <Numbers values={[["近 30 天销量", g.sales30], ["近 90 天销量", g.sales90],
          ["近 30 天日均", g.sales30 == null ? null : g.sales30 / 30]]} />
        {plan.trial && g.sales30 ? <Trial key={plan.trial} units={plan.trial} sold={g.sales30} />
          : <div className="inv-caption">{g.sales30 == null ? "暂无可靠的销量数据。" :
            !g.sales30 ? "近 30 天无销量，不推算可售天数。" :
            view.available === 0 ? "当前无可售，在途和预留不计入可售天数。" :
            view.sites.length === 1 && view.f ? <Coverage row={view.f} target={props.targetDays} /> :
            "共享库存请查看 FBA 分站明细，各站按本站销量估算。"}</div>}
      </div>
    </div>
    <div className="inv-links">{panels.map(([key, label, Icon]) =>
      <button type="button" key={key} aria-expanded={panel === key} onClick={() => select(key)}>
        <Icon size={14} />{label}
        {key === "report" && warn && <Info className="inv-action" aria-label="有待核信息" size={13} />}
        {panel === key ? <ChevronUp size={13} /> : <ChevronDown size={13} />}
      </button>)}</div>
    {panel && <div className="inv-evidence" ref={sheet}>
      <div className="inv-origin"><span>{g.sku && <>本地 SKU {g.sku}　</>}{g.product && <>商品编号 {g.product}　</>}{g.scope}</span>
        <button type="button" onClick={() => setSelected(undefined)}>收起依据 <ChevronUp size={14} /></button>
      </div>
      {panel === "fba" && <Stations g={g} target={props.targetDays} />}
      {panel === "stock" && <Warehouses {...props} />}
      {panel === "po" && <Orders g={g} />}
      {panel === "report" && <Suggestions {...props} />}
    </div>}
  </article>;
}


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

function Coverage({ row, target }: { row: InventoryRow; target: number }) {
  if (row.fulfillable === 0) return <>当前无可售库存</>;
  if (row.fulfillable != null && row.daily_sales === 0) return <>近 30 天无销量，不推算可售天数</>;
  if (row.cover_days == null) return <>{row.fulfillable == null ? "可售数量待核" : "近 30 天销量待核"}，暂不估算</>;
  return <>FBA 预计可售 {coverLabel(row.cover_days)} · {row.restock == null
    ? (row.inbound ? "在途上架时间待核" : "库存明细待核") + "，暂不估算缺口"
    : row.restock ? "覆盖 " + target + " 天还差 " + fmtNum(row.restock) + " 件" : "已覆盖 " + target + " 天"}</>;
}

function Numbers({values}: {values: [string, number | null | undefined][]}) {
  return <dl className="inv-numbers">{values.map(([label, value]) =>
    <div key={label}><dt>{label}</dt><dd>{fmtNum(value, 2)}</dd></div>)}</dl>;
}

function Stations({ g, target }: { g: BoardRow; target: number }) {
  return <section className="inv-stations">
    <h4>FBA 分站明细 <small>按本站近 30 天日均销量估算。预留和在途不计入可售，FBA 缺口不等于采购量。</small></h4>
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
          <small>近 30 天日均 {fmtNum(x.daily_sales, 2)} · <Coverage row={x} target={target} />
            {x.restock != null && x.recommended_action && <> · 亚马逊提示「{actionZh(x.recommended_action)}」</>}</small>
        </div>
        {alternatives.map(a => <small className="inv-action" key={a.msku}>同店另有 {a.msku} 可售 {fmtNum(a.available)} 件 · {a.condition == null || link?.condition == null ? "成色待核" : "成色相同"}，未合并库存</small>)}
      </div>)}
    {!g.fba.length && <small>尚未匹配 FBA 分站库存</small>}
    {g.listings.filter(l => !g.fba.some(x => x.sid === l.sid)).map(l =>
      <small key={l.sid}>{l.sid ? "#" + l.sid : "未归属店铺"}　{l.asin}　{l.fnsku || "FNSKU 待核"}</small>)}
  </section>;
}

function TransitEvidence({ transit }: { transit: Transit }) {
  if (!transit.issues.length && !transit.evidence.length) return null;
  return <section className="inv-transit">
    {transit.issues.map(({ kind, detail }, i) =>
      <div className="inv-finding" key={i}><strong>{alerts[kind]}</strong><span>{detail}</span></div>)}
    {transit.evidence.map((e, i) =>
      <details key={i} className="inv-shipment">
        <summary>
          <strong>{e.source} · {e.station}</strong>
          <span>记录 {fmtNum(e.recorded)} 件</span>
          <span>{e.note || "有发运依据的未收量 " + fmtNum(e.supported) + " 件"}</span>
          <b>{Array.from(new Set(e.lines.map(x => stageLabel(x.status)))).join(" / ") || "查看依据"}</b>
        </summary>
        {e.lines.map((x, n) => <div key={n}>
          <strong>{stageLabel(x.status)}</strong>
          <span>{x.shipment || "货件号待核"}{x.order && " · " + x.order}</span>
          <span>单据 {fmtNum(x.sent)} · 已收 {fmtNum(x.received)} · 未收 {fmtNum(remaining(x))}</span>
        </div>)}
        <small>仅统计已发货、运输、送达或接收中的未收数量。未匹配不代表没有来货，跨站和转仓不相加。</small>
      </details>)}
  </section>;
}

function Warehouses({ g, transfers, transferError }: DetailProps) {
  const r = g.report;
  const ows = transfers?.sources.transfers.rows.filter(o => g.awd.some(a => a.wid === o.wid &&
    a.sid === o.sid && a.sku === o.sku && a.product === o.product && !!a.fnsku && a.fnsku === o.fnsku));
  const awd = g.awd.length > 0;
  const local = g.warehouses.filter(w => w.kind === 1);
  const overseas = g.warehouses.filter(w => w.kind !== 1 && !g.awd.some(a => a.wid === w.wid &&
    a.sid === w.sid && a.available === w.available && a.inbound === w.transfer && w.locked === 0));
  return <div className="inv-panels">
    <section>
      <h4>AWD 与海外仓</h4>
      {g.awd.map((a,i) => <div className="inv-entry" key={i}>
        <strong>{a.name}</strong><small>仓库 #{a.wid} · 店铺 #{a.sid}</small>
        <Numbers values={[["可用", a.available], ["待发", a.reserved], ["转 FBA", a.to_fba]]} />
        {!!a.to_fba && <small>转 FBA 可能已计入 FBA 在途，请勿重复相加</small>}
        <small>记录在途 {fmtNum(a.inbound)} · 标发 {fmtNum(a.marked)} {!!(a.inbound || a.marked) && "· 请核实发运状态"}</small>
      </div>)}
      {overseas.map((w,i) => <small key={i}>{w.name} #{w.wid} · 仓库可用 {fmtNum(w.available)} · 锁定 {fmtNum(w.locked)} · 调拨在途 {fmtNum(w.transfer)}</small>)}
      {!awd && !overseas.length && <small>未匹配海外仓明细，不能据此判定可用量为零。</small>}
      {ows?.map((o,i) => <div className="inv-entry" key={i}>
        <strong>{o.order}</strong><small>备货 {fmtNum(o.sent)} · 已收 {fmtNum(o.received)} · {stageLabel(o.status)} {o.shipment} {o.due && o.status !== "CLOSED" && " · 单据预计 " + o.due}</small>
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
  </div>;
}

function Orders({ g }: { g: BoardRow }) {
  return <section>
    <h4>采购与交付</h4>
    {g.orders.map(o => <div className="inv-entry" key={o.order + "/" + o.line}>
      <strong>{o.order}</strong><small>{o.name} #{o.wid}</small>
      <Numbers values={[["订购", o.ordered], ["已入库", o.received], ["未交", o.pending]]} />
      <small>退货 {fmtNum(o.returned)} · 换货 {fmtNum(o.exchanged)} · 预计到货 {o.due || "待核"}</small>
    </div>)}
    {!g.orders.length && <small>近 365 天更新的采购单中未匹配待到货明细</small>}
    <footer>明细未交 {fmtNum(g.open)} · 汇总待交付 {fmtNum(g.ordered)} · 建议采购 {fmtNum(g.buy)}。待到货不重复计入，建议量不代表已下单。</footer>
  </section>;
}

function Suggestions({ g, supply, view, store }: DetailProps) {
  const r = g.report;
  const gap = salesGap(g, store);
  const issues = [...new Set([...g.problems, ...(r?.issues ?? []), ...(supply?.warnings ?? [])])];
  if (r) {
    if (view.available === 0 && r.risk_date) issues.unshift(
      "当前 FBA 可售已为 0。" + r.risk_date + " 是模型预计断货日，不能据此判断今天仍有货。");
    if (r.effective != null && r.effective !== view.available) issues.push(
      "有效库存 " + fmtNum(r.effective) + " 件用于补货测算，不能当成当前可售。");
    if (gap) issues.push("近 30 天分站销量 " + fmtNum(g.sales30) + " 件，汇总 " + fmtNum(r.sales) +
      " 件，相差 " + fmtNum(gap) + " 件。请核对统计时间和范围。");
    if (g.allowed && !r.excluded && r.directions.some((d, i) => i > 0 && d.quantity && (i === 3 ? r.overseas : r.local) === 0)) {
      issues.push("建议发货的调出仓汇总可用量为 0，先确认货源再排发货。");
    }
  }
  return <section className="inv-advice">
    <h4>领星补货建议 <small>{r?.sync || "未匹配补货汇总"}</small></h4>
    {r && <>
      <div className="inv-directions">{r.directions.map(d => <div key={d.label}>
        <span>{d.label}</span><strong>{!g.allowed ? "待核" : r.excluded ? "无需补货" : d.quantity == null ? "待核" : fmtNum(d.quantity) + " 件"}</strong>
        {g.allowed && !r.excluded && d.date && <small>{d.date}</small>}
      </div>)}</div>
      <small>补货汇总可售 {fmtNum(r.available)} · 有效 {fmtNum(r.effective)} · 在途 {fmtNum(r.inbound)} · 汇总近 30 天销量 {fmtNum(r.sales)} · 预测日均 {fmtNum(r.avg, 2)}</small>
      <small>建议量不代表已下单或已发运，建议日期不代表到货日期。</small>
      {r.risk_date && view.available !== 0 && <small>领星预计断货 {r.risk_date}</small>}
    </>}
    {!!issues.length && <div className="inv-notes">{issues.map(x => <small key={x}>{x}</small>)}</div>}
  </section>;
}
