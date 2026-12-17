import type { InventoryRow } from "../../../api/insights";
import type { Awd, Listing, Purchase, Restock, Supply, Warehouse } from "../../../api/inventorySupply";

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
    g.fba.some(f => f.status === "unknown") || g.awd.some(a => a.available == null || a.inbound == null) ||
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
export type BoardRow = ReturnType<typeof summarize>;

/** 主行是唯一分组依据。同一店铺的多个候选或标识冲突都保留为待核，绝不按相似商品名合并。 */
export function inventoryRows(fba: InventoryRow[], supply?: Supply): BoardRow[] {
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
  const rank = (g: BoardRow) => g.dormant ? 6 : g.fba.some(f => f.status === "out") ? 0 :
    g.fba.some(f => f.status === "low") ? 1 : g.buy || g.ships.length ? 2 : g.ordered || g.open ? 3 : g.pending ? 4 : 5;
  return result.sort((a, b) => rank(a) - rank(b));
}
