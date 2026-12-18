import type { InventoryRow } from "../../../api/insights";
import type { Alert, Transit } from "./inventoryTransit";
import type { BoardRow } from "./inventoryRows";

export type Panel = "fba" | "stock" | "po" | "report";
export const columns = ["30 天销量", "FBA 可售", "FBA 在途", "AWD 可用", "工厂可用", "采购未交"];
export type Sort = { column: number; descending: boolean };
export type Task = [Panel | "shipment", string, string];
export type Plan = { title: string; body: string; tasks: Task[]; trial?: number };

// FBA 与销量跟随店铺选择，仓库与单据始终保留原组范围。不同站的共享量不能相加。
export function stationView(g: BoardRow, store: string) {
  const sites = g.evidence.filter(e => !store || String(e.f.sid) === store);
  const f = sites[0]?.f as InventoryRow | undefined;
  const split = (key: "fulfillable" | "inbound") => sites.some(x => x.f[key] !== f?.[key]);
  const available = split("fulfillable") ? "分站" : f?.fulfillable;
  const inbound = split("inbound") ? "分站" : f?.inbound;
  const low = sites.filter(x => x.f.status === "low")
    .sort((a, b) => (a.f.cover_days ?? Infinity) - (b.f.cover_days ?? Infinity))[0]?.f;
  const stopped = sites.length > 0 && sites.every(e => e.link?.status === 0);
  const po = g.open ?? g.ordered;
  return { sites, f, available, inbound, low, stopped, po,
    values: [g.sales30, available, inbound, g.awdQty, g.factoryQty, po] };
}
export type View = ReturnType<typeof stationView>;

export function sortedRows(rows: BoardRow[], store: string, sort: Sort | null) {
  if (!sort) return rows;
  // 未知和分站值不参与数值排序，两个方向都留在末尾。
  return rows.map(row => ({ row, n: stationView(row, store).values[sort.column] }))
    .sort(({n:a}, {n:b}) => typeof a !== "number" ? Number(typeof b === "number")
      : typeof b !== "number" ? -1 : (sort.descending ? b - a : a - b))
    .map(x => x.row);
}

// 临时分组的 id 含行序号，在重读时可能指向另一款。清单按连接和完整商品标识定位。
export function followKey(g: BoardRow, scope: string) {
  return JSON.stringify([scope, g.report?.id, g.msku, g.sku, g.product,
    g.listings.map(l => [l.sid, l.asin, l.fnsku]).sort()]);
}

export function purchaseSummary(rows: BoardRow[], needle: string) {
  const lines = rows.flatMap(g => g.orders).filter(o => !needle || o.order.toLowerCase() === needle);
  if (!lines.length) return;
  const total = lines.every(o => o.pending != null) ? lines.reduce((n, o) => n + o.pending!, 0) : null;
  return { count: lines.length, total };
}

// 接近预警线时避免四舍五入成“可售 21 天”却触发低于 21 天预警。
export function coverLabel(days: number) {
  if (days < 1) return "不足 1 天";
  const whole = Math.floor(days);
  if (days > whole + 0.99) return "不足 " + (whole + 1) + " 天";
  return Number(days.toFixed(2)) + " 天";
}

export function trialDays(units: number, sold: number) {
  return (units * 30 / sold).toFixed(1);
}

export function salesGap(g: BoardRow, store: string) {
  // 单站销量不能和整组销量比较。
  if ((store && g.listings.length > 1) || g.sales30 == null || g.report?.sales == null
    || g.evidence.length !== g.listings.length) return null;
  return Math.abs(g.sales30 - g.report.sales);
}

const station: Task = ["fba", "核对分站可售与预留", "分开查看调仓、处理中和买家订单占用。"];
const source: Task = ["stock", "核实可调货源", "查 AWD、工厂和本地仓可用量，确认能否发往目标站。"];
const check: Task = ["report", "核对补货依据", "查看领星汇总、建议数量和数据差异。"];
const listing: Task = ["fba", "核对链接状态", "确认商品是否仍在经营，是否需要恢复销售。"];

export function planFor(g: BoardRow, v: View, ready: boolean, purchaseMode: boolean, audit?: Transit, selected?: Alert | ""): Plan {
  const { sites, po, low, stopped, f, available } = v;
  const orders: Task = ["po", po ? `追踪未交的 ${po} 件` : "核对采购单", "查看订单未交数量和约定日期，避免重复下单。"];
  const buy: Task = g.buy ? ["report", `复核领星建议采购的 ${g.buy} 件`, "先查现货和交期，建议量不计入采购未交。"] : orders;
  const plan = (title: string, body: string, ...tasks: Task[]): Plan => ({ title, body, tasks });
  if (!ready || g.focus === "verify" || g.conflict) {
    return plan("库存依据待核，先确认数据来源", g.focus === "verify" ? g.reason : "部分来源尚未核齐，请先核对明细。", station, check);
  }
  if (po && (purchaseMode || g.focus === "quiet" || !f)) {
    const order = g.orders.find(o => o.pending);
    const due = order ? order.order + (order.due ? " · 预计到货 " + order.due : " · 未提供交期，向采购确认。")
      : "数量来自补货汇总，未匹配完整订单明细。";
    return plan(`还有 ${po} 件未交，先核对交期`, due, orders, f ? station : source);
  }
  if (!f) return plan("未匹配到 FBA 分站数据", "核对店铺、SKU 和 FNSKU，暂无法确认可售量。", source, orders);
  const inbound = sites.find(e => e.f.inbound)?.f;
  const transit: Task = inbound ? ["fba", `查看 ${inbound.store} 在途 ${inbound.inbound} 件`, "核对已发出和接收中数量，确认上架时间。"]
    : g.awdInbound ? ["stock", `核实 AWD 在途 ${g.awdInbound} 件是否发出`, "对照备货单和实际承运回执。"] : po ? orders : source;
  if (stopped && (g.focus === "need" || g.focus === "arriving")) {
    return plan("链接显示停售，先确认是否恢复销售", `近 30 天售出 ${g.sales30} 件。先核实经营计划，再决定是否追加采购。`, listing, transit);
  }
  const issue = audit?.issues.find(i => i.kind === selected) ?? audit?.issues[0];
  if (issue && g.focus !== "need" && (selected || issue.kind !== "summary")) {
    const actions: Record<Alert, [string, string, Task]> = {
      closed: ["货件已关闭，先核对收货差额", "关闭后仍未收齐的数量不计入后续来货。",
        ["shipment", "核对签收凭据和差额", "展开货件，按单号查签收及差异处理记录。"]],
      dispatch: ["货件已创建，先确认是否交运", "未见运输或接收状态，暂不能按这批货安排上架。",
        ["shipment", "向仓配确认发运进度", "展开货件，按单号核实承运和揽收时间。"]],
      transfer: ["转仓记录待核，先查 FBA 接收", "同一批货可能同时出现在 AWD 转仓和 FBA 在途，不能重复相加。", source],
      shared: ["多站显示同量，先核实本站来货", "确认货件目的站，避免把同一批库存重复计算。", station],
      summary: ["分站库存和汇总不同", "先核对补货同步时间和共享范围，再决定补货数量。", check],
      mismatch: ["在途数量待核，先查货件进度", "对照发出和接收数量，暂不推算上架时间。",
        ["shipment", "核对货件与在途记录", "查看未收量和对应货件状态。"]],
    };
    const [title, body, task] = actions[issue.kind];
    return plan(title, body, task, task === station ? source : station);
  }
  if (g.focus === "need") {
    const moving = sites.find(e => e.f.transferring)?.f;
    if (moving?.transferring) {
      const n = moving.transferring;
      const trial = sites.length === 1 && g.sales30 && available === 0 ? n : undefined;
      const body = trial ? `如果 ${n} 件全部转为可售，按近 30 天销量估算，约够卖 ${trialDays(n, g.sales30!)} 天。`
        : moving.store + " 有调仓记录，分站数量不能相加。";
      return { ...plan(`当前无可售，先查 ${n} 件调仓进度`, body,
        ["fba", "确认调仓何时转为可售", "查 FBA 调仓进度，向仓配确认预计上架日。"], buy), trial };
    }
    const held = sites.find(e => e.f.customer_orders)?.f;
    return held ? plan("当前无可售，先查订单占用", `${held.store} 有 ${held.customer_orders} 件被订单占用，无法供应新订单。`, station, buy)
      : plan("当前无可售，先核对补货来源", g.reason, sites.some(x => x.f.processing || x.f.researching) ? station : source, buy);
  }
  if (g.focus === "arriving") {
    if (audit?.evidence.some(e => e.note)) {
      return plan("来货数量待核，先查货件进度",
        "在途记录不能保证按时上架，请对照下方单据和承运回执。",
        ["stock", "核对货件和转仓记录", "确认已交运数量，已关闭的未收差额单独追查。"], station);
    }
    if (inbound) return plan(`${inbound.store} 在途 ${inbound.inbound} 件，跟进上架时间`,
      g.awd.some(a => a.to_fba) ? "AWD 转 FBA 与在途可能重合，不要重复安排发货。" : "在途尚不可售，请确认接收进度。", transit, source);
    if (g.awdQty) return plan(`AWD 可用 ${g.awdQty} 件，核实能否转入 FBA`, "核对目标站及已调拨数量，避免重复安排。", source, station);
    return plan(g.awdInbound ? "已记录海外在途，先核实是否发货" : "有补货记录，先核实到货进度",
      g.awdInbound ? `AWD 在途 ${g.awdInbound} 件，备货记录不能证明实际交运。` : g.reason, transit, station);
  }
  if (g.focus === "peer") return plan("同款另有库存，先核对在售链接", g.reason, station, source);
  if (g.focus === "older") return plan("近期无销量，先确认是否持续断货",
    `近 90 天售出 ${g.sales90} 件，近 30 天无销量。仅凭销量无法确定断货时长。`, listing, transit);
  if (g.focus === "quiet") return plan("近 90 天无销量，先查链接状态", "当前无可售，确认需求后再安排补货。", listing, transit);
  if (low) return plan(`${low.store} ${low.cover_days == null ? "快断货" : "预计可售 " + coverLabel(low.cover_days)}`,
    low.inbound ? "在途尚未转为可售，请核对上架时间能否赶在断货前。" : "按本站近 30 天销量估算，请核对下一批货的上架时间。", station, transit);
  if (available == null || available === "分站") return plan("各站可售数量待核", "按分站查看库存及销售数据。", station, source);
  if (sites.some(e => e.f.status === "excess")) return plan("库存偏多，复核后续补货", "核对库龄及未交采购，确认是否需要调整计划。", station, orders);
  if (g.sales30 === 0) return plan("近 30 天无销量，暂不估算可售天数", "先核对链接和销售情况，确认是否有库存积压。", listing, station);
  return plan("核对可售天数与下批到货", "对照分站销量和在途进度确认补货时间。", station, po ? orders : source);
}
