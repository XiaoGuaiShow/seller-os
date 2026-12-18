import type { InventoryRow } from "../../../api/insights";
import type { FbaShipment, Supply, Transfer, Transfers } from "../../../api/inventorySupply";
import type { BoardRow } from "./inventoryRows";

export const alerts = {
  closed: "关闭未收齐", dispatch: "发运待确认", transfer: "转仓待核",
  shared: "跨站同量", summary: "汇总差异", mismatch: "在途差异",
} as const;
export type Alert = keyof typeof alerts;
export const alertKeys = Object.keys(alerts) as Alert[];
type Leg = Pick<FbaShipment, "sent" | "received"> & { status?: string; shipment?: string; order?: string };
type Finding = { kind: Alert; detail: string };
type Evidence = {
  station: string; source: string; recorded: number | null;
  supported: number | null; lines: Leg[]; note: string;
};
export type Transit = { issues: Finding[]; evidence: Evidence[]; search: string };

const stage: Record<string, string> = {
  CREATED: "已创建", CREATING: "创建中", WORKING: "计划中", READY_TO_SHIP: "待发货",
  SHIPPED: "已发货", IN_TRANSIT: "运输中", DELIVERED: "已送达", CHECKED_IN: "已登记",
  RECEIVING: "接收中", CLOSED: "已关闭", CANCELLED: "已取消", DELETED: "已删除",
};
export function stageLabel(s?: string) { return s && Object.hasOwn(stage, s) ? stage[s] : "状态待核"; }
const live = (i: Leg) => ["SHIPPED", "IN_TRANSIT", "DELIVERED", "CHECKED_IN", "RECEIVING"].includes(i.status ?? "");
const planned = (i: Leg) => ["CREATED", "CREATING", "WORKING", "READY_TO_SHIP"].includes(i.status ?? "");
export function remaining(i: Leg) {
  return i.sent == null || i.received == null ? null : Math.max(0, i.sent - i.received);
}
function supported(lines: Leg[]) {
  if (lines.some(i => !i.shipment || stageLabel(i.status) === "状态待核" || remaining(i) == null)) return null;
  return lines.reduce((n, i) => n + (live(i) ? remaining(i)! : 0), 0);
}
type Identity = Pick<InventoryRow, "sid" | "msku" | "fnsku" | "asin"> & { sku?: string };
const identity = (x: Identity) => JSON.stringify([x.sid, x.msku, x.asin, x.fnsku]);
const sameLink = (x: Identity, y: Identity) => !!x.msku && !!x.fnsku && !!x.asin &&
  x.msku === y.msku && x.fnsku === y.fnsku && x.asin === y.asin && !(x.sku && y.sku && x.sku !== y.sku);

export function sameAvailable(g: BoardRow, selected: (f: InventoryRow) => boolean) {
  return g.fba.some(f => selected(f) && (f.fulfillable ?? 0) > 0 &&
    g.fba.some(p => p.sid !== f.sid && sameLink(f, p) && f.fulfillable === p.fulfillable));
}
function index<T>(rows: T[], key: (i: T) => string) {
  const map = new Map<string, T[]>();
  for (const row of rows) {
    const k = key(row);
    if (!map.has(k)) map.set(k, []);
    map.get(k)!.push(row);
  }
  return map;
}
const warehouseKey = (x: Pick<Transfer, "sid" | "wid" | "product" | "fnsku" | "sku">) =>
  JSON.stringify([x.sid, x.wid, x.product, x.fnsku, x.sku]);

/** 按原始店铺和商品标识核对。跨站仅提供线索，绝不借用另一站的货件。 */
export function transitChecks(groups: BoardRow[], store: string, supply?: Supply, batch?: Transfers, incomplete = false) {
  const sources = supply?.scope && supply.scope === batch?.scope ? batch.sources : undefined;
  const fbaOk = !incomplete && !!sources?.shipments && !sources.shipments.stale;
  const awdOk = !!sources?.transfers && !sources.transfers.stale && !sources.transfers.status_stale &&
    !supply?.sources.awd.stale;
  const shipments = index(fbaOk ? sources!.shipments!.rows : [], identity);
  const transfers = index(awdOk ? sources!.transfers.rows : [], warehouseKey);
  const fbaRows = groups.flatMap(g => g.fba);
  const peers = index(fbaRows, f => f.msku);
  const checks = new Map<string, Transit>();
  const selected = (sid: number) => !store || String(sid) === store;
  const matched = (f: Identity) => (shipments.get(identity(f)) ?? [])
    .filter(s => sameLink(s, f));
  for (const g of groups) {
    const issues: Finding[] = [], evidence: Evidence[] = [];
    const warn = (kind: Alert, detail: string) => issues.push({ kind, detail });
    const r = g.report;
    const sites = g.fba.filter(f => selected(f.sid));
    if (r && !incomplete && !supply?.sources.restock.stale && !g.conflict) {
      const gaps = sites.flatMap(f => {
        const fields = [];
        if (f.fulfillable != null && r.available != null && f.fulfillable !== r.available)
          fields.push("可售 " + f.fulfillable + "，汇总 " + r.available);
        if (f.inbound != null && r.inbound != null && f.inbound !== r.inbound)
          fields.push("在途 " + f.inbound + "，汇总 " + r.inbound);
        return fields.length ? [f.store + " " + fields.join(" · ")] : [];
      });
      if (gaps.length) warn("summary", gaps.join("。") + "。核对共享范围和补货更新时间 " + r.sync + "。");
    }
    function track(station: string, source: string, recorded: number | null, lines: Leg[], enabled: boolean) {
      const pending = lines.filter(i => remaining(i) !== 0 || (i.received === 0 && planned(i)));
      if (!recorded && !pending.length) return;
      const active = enabled && lines.length ? supported(lines) : null;
      const note = !enabled ? "货件数据未核齐" : !lines.length ? "未匹配本站货件" :
        active == null ? "部分数量或状态待核" : "";
      evidence.push({ station, source, recorded, supported: active, lines: pending, note });
      if (!enabled) return;
      for (const i of pending) {
        const n = remaining(i);
        if (i.status === "CLOSED" && n) warn("closed", station + " " + i.shipment + " 关闭后仍差 " + n + " 件，请核对收货回执。");
        if (planned(i) && n) warn("dispatch", station + " " + (i.shipment || source) + " 有 " + n + " 件尚无交运依据，请查承运记录。");
      }
      return active;
    }
    for (const f of sites) {
      const lines = matched(f);
      const n = track(f.store, "发往 FBA", f.inbound, lines, fbaOk);
      if (n === undefined || f.inbound == null) continue;
      const candidates = f.inbound && !lines.some(i => live(i) && remaining(i) !== 0) ? (peers.get(f.msku) ?? []).filter(p =>
        p.sid !== f.sid && sameLink(f, p) && p.inbound === f.inbound && (supported(matched(p)) ?? 0) > 0) : [];
      if (candidates.length) {
        warn("shared", f.store + " 与 " + candidates.map(p => p.store).join("、") + " 均记录 " +
          f.inbound + " 件，未核实本站对应货件。可能共享同一批货，请勿跨站相加。");
      } else if (n !== f.inbound && (f.inbound || n)) {
        warn("mismatch", f.store + " FBA 在途记录 " + f.inbound + " 件，" +
          (n == null ? "缺少对应货件依据。" : "运输或接收中未收 " + n + " 件，请核对发收时间。"));
      }
    }
    for (const a of g.awd.filter(a => selected(a.sid))) {
      const rows = a.fnsku ? transfers.get(warehouseKey(a)) ?? [] : [];
      const n = track(a.name, "发往 AWD", a.inbound, rows, awdOk);
      if (n !== undefined && a.inbound != null && n !== a.inbound && !rows.some(i => planned(i) || i.status === "CLOSED"))
        warn("mismatch", a.name + " 在途记录 " + a.inbound + " 件，请核对备货单与货件进度。");
      if (!a.to_fba || !fbaOk || supply?.sources.awd.stale) continue;
      const links = matched(a);
      const direct = links.filter(i => i.from_awd === true);
      const qty = !direct.length || links.some(i => i.from_awd == null) ? null : supported(direct);
      if (qty !== a.to_fba) warn("transfer", a.name + " 记录转 FBA " + a.to_fba + " 件，" +
        (qty == null ? "未核齐对应的转仓货件" : "对应活跃货件未收 " + qty + " 件") + "，请核实转仓进度，勿重复计入 FBA 在途。");
    }
    issues.sort((a, b) => alertKeys.indexOf(a.kind) - alertKeys.indexOf(b.kind));
    // 只索引展开行能看到的明细，避免同票已收齐的其他商品挤掉待核项。
    const search = evidence.flatMap(e => e.lines.flatMap(i => [i.order, i.shipment]))
      .filter(Boolean).join(" ").toLowerCase();
    checks.set(g.id, { issues, evidence, search });
  }
  return checks;
}
