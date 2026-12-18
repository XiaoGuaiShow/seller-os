import type { InventoryRow } from "../../../api/insights";
import type { Demand, SalesListing, Awd, Listing, Purchase, Restock, Supply, Warehouse } from "../../../api/inventorySupply";

type Group = {
  id: string; msku: string; sku: string; scope: string; listings: Listing[];
  report?: Restock; fba: InventoryRow[]; awd: Awd[]; warehouses: Warehouse[]; orders: Purchase[];
  problems: string[]; product?: number; conflict?: boolean;
};

function group(id: string, msku: string, listings: Listing[], scope: string, report?: Restock): Group {
  return { id, msku, sku: "", listings, scope, report, fba: [], awd: [], warehouses: [], orders: [], problems: [] };
}

type Amount = number | null;
function total<T>(rows: T[], value: (r: T) => Amount) {
  const values = rows.map(value);
  if (!values.length || values.some(v => v == null)) return null;
  return values.reduce<number>((sum, v) => sum + v!, 0);
}
const conflict = (a?: string, b?: string) => !!a && !!b && a !== b;

export function noRecentSales(f: InventoryRow) {
  return f.daily_sales === 0 && f.fulfillable != null && f.fulfillable > 0 &&
    f.inbound != null && f.reserved != null && f.unsellable != null;
}

function summarize(g: Group, supply?: Supply) {
  const r = g.report;
  const factory = g.warehouses.filter(w => w.factory);
  const ordered = r?.ordered ?? null;
  const open = total(g.orders, o => o.pending);
  if (ordered != null && (open ?? 0) !== ordered) g.problems.push("采购明细与补货待交付未核齐");
  if (g.orders.some(o => o.returned || o.exchanged || o.pending == null || o.ordered == null || o.received == null
    || o.received + o.pending !== o.ordered)) g.problems.push("采购收货或退换数量待核");
  if (!r) g.problems.push("未关联补货记录");
  if (!g.fba.length) g.problems.push("未关联 FBA 明细");
  if (r && g.fba.some(f => f.fulfillable !== r.available || f.inbound !== r.inbound)) {
    g.problems.push("FBA 和补货行的可售或在途不同，请核对更新时间与共享范围");
  }
  if (g.fba.some(f => f.fulfillable !== g.fba[0].fulfillable || f.inbound !== g.fba[0].inbound)) {
    g.problems.push("各站 FBA 数量不同，展开核对");
  }
  // 共享站可能在同一个仓库重复返回同一批库存。保留原行，不加总也不擅自选一条。
  function unique<T extends {wid: number}>(items: T[], label: string) {
    if (new Set(items.map(w => w.wid)).size === items.length) return items;
    g.problems.push(label + "同仓多行，数量待核");
    return [];
  }
  const awdRows = unique(g.awd, "AWD");
  const factoryRows = unique(factory, "工厂");
  const awd = total(awdRows, a => a.available);
  const inbound = total(awdRows, a => a.inbound);
  // 仓库明细可能列出 AWD 专用列表没有的商品。仅展示单仓原值，不替代专用列表或参与合计。
  const physical = g.warehouses.filter(w => w.kind === 6);
  const warehouseAvailable = !g.awd.length && physical.length === 1 ? physical[0].available : null;
  if (!g.awd.length && physical.length) g.problems.push("仅有 AWD 仓库明细，专用列表未匹配");
  const local = total(factoryRows, w => w.available);
  const locked = total(factoryRows, w => w.locked);
  if (r?.local && !factory.length) g.problems.push("本地仓可用量未确认归属工厂");
  if ((r?.overseas || r?.transit) && !g.awd.length && !g.warehouses.some(w => w.kind === 3)) {
    g.problems.push("海外仓数量未核实仓型");
  }
  const allowed = r?.trusted && !supply?.sources.restock.stale && !g.conflict;
  const directions = allowed && !r.excluded ? r.directions : [];
  const ships = directions.slice(1).filter(d => d.quantity);
  const pending = !!g.problems.length || !allowed || !!supply?.warnings.length ||
    g.fba.some(f => f.status === "unknown" && !noRecentSales(f)) ||
    g.awd.some(a => a.available == null || a.inbound == null) ||
    g.warehouses.some(w => w.available == null || w.locked == null);
  const dormant = !!r && !supply?.warnings.length && g.fba.length > 0 && g.fba.every(f => f.dormant) &&
    [r.ordered, r.local, r.overseas, r.transit, r.inbound, r.available, r.effective].every(n => n === 0) &&
    !g.orders.length && !g.problems.length && !r.risk && r.trusted &&
    (r.excluded || r.directions.every(d => d.quantity === 0)) &&
    g.awd.every(a => [a.available,a.reserved,a.inbound,a.to_fba,a.marked].every(n => n === 0)) &&
    g.warehouses.every(w => [w.total,w.available,w.locked,w.pending,w.transfer].every(n => n === 0));
  const search = [g.msku, g.scope, g.sku, ...g.listings.flatMap(l => [l.asin, l.fnsku]),
    ...g.fba.flatMap(f => [f.name, f.asin, f.sku, f.store]), ...g.orders.map(o => o.order),
    ...g.warehouses.map(w => w.name), ...g.awd.map(a => a.name)].join(" ").toLowerCase();
  return { ...g, ordered, open, awdQty: awd, awdInbound: inbound, warehouseAvailable, factoryQty: local, locked,
    allowed, buy: directions[0]?.quantity, ships, pending, dormant: !!dormant, search };
}
type GroupRow = ReturnType<typeof summarize>;

/** 主行是唯一分组依据。同一店铺的多个候选或标识冲突都保留为待核，绝不按相似商品名合并。 */
export function inventoryRows(fba: InventoryRow[], supply?: Supply): GroupRow[] {
  const sources = supply?.sources;
  const groups = (sources?.restock.rows ?? []).map(r => group(r.id, r.msku, r.listings, r.scope, r));
  const byStore = new Map<number, Group[]>();
  function index(g: Group) {
    for (const l of g.listings) {
      const list = byStore.get(l.sid) ?? [];
      list.push(g);
      byStore.set(l.sid, list);
    }
  }
  groups.forEach(index);
  for (const f of fba) {
    if (f.channel === "FBM") continue;
    const match = (byStore.get(f.sid) ?? []).filter(g => g.report && g.msku === f.msku);
    const g = match[0];
    const link = g?.listings.find(l => l.sid === f.sid);
    if (match.length === 1 && link && f.fnsku && f.fnsku === link.fnsku && !conflict(f.asin, link.asin)
      && !conflict(f.sku, g.sku) && !g.fba.some(x => x.sid === f.sid)) {
      g.fba.push(f);
      g.sku ||= f.sku || "";
    } else {
      const standalone = group("fba-" + groups.length, f.msku, [{ sid: f.sid, asin: f.asin, fnsku: f.fnsku || "" }], f.store);
      standalone.fba.push(f);
      standalone.sku = f.sku || "";
      if (match.length) {
        standalone.problems.push("FBA 与补货标识冲突");
        g.conflict = true;
        g.problems.push("FBA 与补货标识冲突");
      }
      groups.push(standalone);
      index(standalone);
    }
  }

  function attach(record: Warehouse | Awd | Purchase) {
    const { sid, fnsku, sku, product } = record;
    const msku = "msku" in record ? record.msku : "";
    const asin = "asin" in record ? record.asin : "";
    const matches = (byStore.get(sid) ?? []).filter(g => {
      const l = g.listings.find(x => x.sid === sid)!;
      if (conflict(msku, g.msku) || conflict(g.sku, sku) || conflict(l.fnsku, fnsku) || conflict(l.asin, asin)) return false;
      if (g.product && g.product !== product) {
        if (fnsku && fnsku === l.fnsku) {
          g.conflict = true;
          g.problems.push("同一 FNSKU 对应的商品编号冲突");
        }
        return false;
      }
      return (fnsku && l.fnsku === fnsku) || (g.sku === sku && g.product === product);
    });
    let g = matches[0];
    if (matches.length !== 1) {
      for (const candidate of matches) {
        candidate.conflict = true;
        candidate.problems.push("同一条明细对应多个商品");
      }
      g = group("supply-" + groups.length, msku, [{ sid, fnsku, asin }], sid === 0 ? "未归属店铺 · 单独核对" : supply!.stores[sid] || "店铺待核");
      g.problems.push(matches.length ? "对应多个商品，归属待核" : "单独的仓库或采购记录");
      groups.push(g);
      if (!matches.length) index(g);
    }
    g.product = product;
    g.sku = sku;
    if ("order" in record) g.orders.push(record);
    else if ("kind" in record) g.warehouses.push(record);
    else g.awd.push(record);
  }
  if (sources) {
    for (const src of [sources.awd, sources.local, sources.overseas, sources.locks, sources.orders]) {
      src.rows.forEach(attach);
    }
  }
  const result = groups.map(g => summarize(g, supply));
  const rank = (g: GroupRow) => g.dormant ? 6 : g.fba.some(f => f.status === "out") ? 0 :
    g.fba.some(f => f.status === "low") ? 1 : g.buy || g.ships.length ? 2 : g.ordered || g.open ? 3 : g.pending ? 4 : 5;
  return result.sort((a, b) => rank(a) - rank(b));
}

export const FOCUS = {
  need: "补货待处理", arriving: "到货待跟进", older: "疑似长期断货",
  peer: "同款另有库存", quiet: "近期无销量", verify: "缺货待核",
} as const;
export type Focus = keyof typeof FOCUS;
type Evidence = {
  f: InventoryRow; link?: SalesListing; sales30: Amount; sales90: Amount;
  alternatives: SalesListing[];
};
export type BoardRow = GroupRow & {
  focus?: Focus; evidence: Evidence[]; sales30: Amount; sales90: Amount; reason: string;
};

const key = (sid: number, value: string) => sid + "/" + value;
function comparable(a: SalesListing, b: SalesListing) {
  if (a.condition != null && b.condition != null) return a.condition === b.condition;
  // Amazon Grade and Resell 使用 amzn.gr 前缀。未知成色只能提示核对，不能据此调货。
  return ![a, b].some(x => x.msku.toLowerCase().startsWith("amzn.gr."));
}

/** 先在完整店铺内查同款，再按所选店铺算销量。筛选词、分页都不能改变同款判断。 */
export function focusRows(groups: GroupRow[], supply?: Supply, demand?: Demand, store = "", incomplete = false): BoardRow[] {
  const scopeOk = !!supply?.scope && demand && supply.scope === demand.scope;
  const src = scopeOk ? demand.sources : undefined;
  const links = new Map((src?.listings.rows ?? []).map(x => [key(x.sid, x.msku), x]));
  const history = new Map((src?.history.rows ?? []).map(x => [key(x.sid, x.msku), x]));
  const byAsin = new Map<string, SalesListing[]>();
  const listingsOk = !!src && !src.listings.stale && !incomplete;
  function lookup(f: InventoryRow) {
    const x = links.get(key(f.sid, f.msku));
    if (x?.channel === "FBA" && x.asin && x.asin === f.asin && x.fnsku && x.fnsku === f.fnsku) return x;
  }
  for (const g of groups) {
    for (const f of g.fba) {
      const x = lookup(f);
      if (listingsOk && x?.status === 1 && (x.available ?? 0) > 0 && (f.fulfillable ?? 0) > 0) {
        const k = key(x.sid, x.asin);
        const list = byAsin.get(k) ?? [];
        list.push(x);
        byAsin.set(k, list);
      }
    }
  }
  const supplyOk = !!supply && !supply.warnings.length && !Object.values(supply.sources).some(x => x.stale);
  const rows = groups.map((g): BoardRow => {
    const evidence = g.fba.map((f): Evidence => {
      const link = lookup(f);
      const prev = history.get(key(f.sid, f.msku));
      const alternatives = link && f.fulfillable === 0
        ? (byAsin.get(key(f.sid, f.asin)) ?? []).filter(x => x.msku !== f.msku && comparable(link, x)) : [];
      const sales30 = listingsOk ? link?.sales30 ?? null : null;
      const sales90 = listingsOk && !src?.history.stale && link && prev?.asin === f.asin ? prev.sales90 : null;
      // 分站销量和库存异步刷新。展示日均保留两位，乘回 30 后取整可核对原始整数销量。
      const mismatch = f.daily_sales != null && (sales30 == null || Math.round(f.daily_sales * 30) !== sales30);
      const station: InventoryRow = mismatch ? { ...f, daily_sales: null, cover_days: null, restock: null,
        status: f.status === "out" || f.status === "excess" ? f.status : "unknown" } : f;
      return { f: station, link, sales30, sales90, alternatives };
    });
    const chosen = evidence.filter(x => !store || String(x.f.sid) === store);
    const sales30 = total(chosen, x => x.sales30), sales90 = total(chosen, x => x.sales90);
    const row: BoardRow = { ...g, fba: evidence.map(e => e.f), evidence, sales30, sales90, reason: "",
      pending: g.pending || evidence.some((e, i) => e.f !== g.fba[i]) };
    if (!chosen.some(x => x.f.fulfillable === 0)) return row;
    const mark = (focus: Focus, reason: string): BoardRow => ({
      ...row, focus, reason, dormant: false, pending: row.pending || focus === "verify" || focus === "peer",
    });
    if (!supplyOk
        || !listingsOk || g.conflict || sales30 == null || chosen.length !== g.listings.filter(x => !store || String(x.sid) === store).length
        || chosen.some(x => x.f.fulfillable !== 0 || x.link?.available !== 0 || x.f.inbound == null)) {
      return mark("verify", "销量、库存来源或分站数量待核");
    }
    if (!sales30 && sales90 == null) return mark("verify", "90 天销量待核");
    if (!sales30 && !sales90) {
      // 仅折叠已经确认停售、且没有待交付或仓库动作的旧链接。缺汇总仍保留查询入口。
      const inactive = !g.report && chosen.every(x => x.link?.status === 0 && x.f.dormant && x.f.researching === 0)
        && !g.awd.length && !g.orders.length && g.warehouses.every(w =>
          [w.available, w.total, w.locked, w.pending, w.transfer].every(n => n === 0));
      return { ...mark("quiet", "近 90 天无销量，保留库存和采购记录"), dormant: inactive || g.dormant };
    }
    const selling = chosen.filter(x => sales30 ? x.sales30 : x.sales90);
    if (selling.every(x => x.alternatives.length)) return mark("peer", "同店同 ASIN 另有在售库存，请核对成色与配送");
    if (!sales30) return mark("older", "近 30 天无销量，前 60 天有销量，核对是否继续销售");
    const r = g.report;
    // 共享汇总只说明组内有货。若来货仅见于别站，不能推断本站有覆盖。
    const required = selling.filter(x => !x.alternatives.length);
    const hasLocalSource = ({f}: Evidence) => f.inbound ||
      g.awd.some(a => a.sid === f.sid && (a.available || a.inbound || a.to_fba)) ||
      g.warehouses.some(w => w.sid === f.sid && (w.available || w.transfer || w.pending)) ||
      g.orders.some(o => o.sid === f.sid && o.pending);
    const reason = g.awdQty ? "AWD 有可用库存，核对转仓进度"
      : g.fba.some(x => x.inbound) || g.awd.some(x => x.to_fba) || r?.inbound ? "有 FBA 在途，核对接收时间"
      : g.awdInbound || r?.transit ? "已记录海外在途，请核对发运和接收进度"
      : g.factoryQty || g.warehouses.some(x => x.available || x.transfer) || r?.local || r?.overseas ? "其他仓有可用量或调拨，核对发货安排"
      : g.open || g.ordered || g.warehouses.some(x => x.pending) ? "有待到货记录，核对交期" : "";
    if (reason && g.listings.length > 1 && !required.every(hasLocalSource)) {
      return mark("verify", "共享组有库存或来货，销售站点的覆盖待核");
    }
    if (reason) return mark("arriving", reason);
    if (!r || r.available !== 0 || [r.inbound, r.local, r.overseas, r.transit, r.ordered].some(n => n == null)
        || g.orders.some(x => x.pending == null) || g.awd.some(x => x.available == null || x.inbound == null || x.to_fba == null)
        || g.warehouses.some(x => x.available == null || x.pending == null || x.transfer == null)) {
      return mark("verify", "缺少完整的分仓或采购数量");
    }
    return mark("need", chosen.some(x => x.f.transferring || x.f.processing) ? "调仓或处理中，核对可售恢复时间"
      : chosen.some(x => x.f.researching) ? "有库存正在调查，核对可售恢复时间"
      : chosen.some(x => x.f.customer_orders) ? "买家订单已占用库存，未见后续补货"
      : "未见本站可调库存、在途或采购未交，请核实补货需求");
  });
  const rank = (g: BoardRow) => g.focus === "need" ? 0 : g.focus === "arriving" ? 1 : g.focus === "older" ? 2
    : g.evidence.some(({ f }) => (!store || String(f.sid) === store) && f.status === "low") ? 3 : g.open || g.ordered ? 4 : g.focus ? 6 : 5;
  return rows.sort((a, b) => rank(a) - rank(b) || (rank(a) <= 2
    ? (b.sales30 ?? 0) - (a.sales30 ?? 0) || (b.sales90 ?? 0) - (a.sales90 ?? 0) : 0));
}
