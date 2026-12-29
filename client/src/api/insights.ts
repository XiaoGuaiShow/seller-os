import type { SalesBasis } from "./home";
// 2026-11 整改新增：我的店铺·利润/库存、ASIN 详情、收件箱。
// 字段与 server/app/services/{store_insights_service,inbox_service}.py、routers/asin.py 一一对应。
import { api } from "./client";
import { personalWorkspace } from "../lib/accountStorage";

// ── 库存 ─────────────────────────────────────────────────────────────────────

export type InventoryStatus = "out" | "low" | "excess" | "ok" | "unknown";

export interface InventoryRow {
  sku?: string;
  fnsku?: string;
  channel?: string;
  customer_orders?: number | null;
  transferring?: number | null;
  processing?: number | null;
  researching?: number | null;
  inbound_parts?: { shipped: number | null; receiving: number | null; working: number | null };
  sid: number;
  store: string;
  currency: string;
  msku: string;
  asin: string;
  name: string;
  image: string;
  /** 未提供的库存数量为 null，只有明确的零才表示没有库存。 */
  fulfillable: number | null;
  inbound: number | null;
  reserved: number | null;
  unsellable: number | null;
  days_of_supply: number | null;
  daily_sales: number | null;
  cover_days: number | null;
  restock: number | null;
  excess: number;
  age_181_365: number;
  age_365_plus: number;
  storage_next_month: number | null;
  health: string;
  recommended_action: string;
  sell_through: number | null;
  status: InventoryStatus;
  dormant: boolean;
}

export interface StoreSummaryRow {
  storage_next_month?: number | null;
  sid: number;
  store: string;
  currency?: string;
  synced_at?: string;
  error?: string;
  [k: string]: unknown;
}

export interface InventoryResult {
  rows: InventoryRow[];
  stores: StoreSummaryRow[];
  summary: { skus: number; out: number; low: number; excess: number; restock_skus: number; dormant: number };
  params: { target_days: number; warn_days: number };
  synced_at: string;
  /** 分页不完整或回退到旧缓存时说明原因，受影响行的 restock 为空。 */
  stale: string;
}

export async function fetchInventory(opts: { targetDays?: number; warnDays?: number; force?: boolean } = {}) {
  const { data } = await api.get<InventoryResult>(personalWorkspace() ? "/bi/store/inventory" : "/store/inventory", {
    params: { target_days: opts.targetDays ?? 60, warn_days: opts.warnDays ?? 21, force: opts.force ? 1 : 0 },
    timeout: 180000,
  });
  return data;
}

// ── 利润 ─────────────────────────────────────────────────────────────────────

export interface ProfitRow {
  sid: number;
  store: string;
  currency: string;
  asin: string;
  sales: number | null;
  ads_cost: number | null;
  profit: number | null;
  margin: number | null;
  margin_conflict?: boolean;
  partial?: boolean;
  start?: string;
  end?: string;
  synced_at?: string;
  tacos: number | null;
}

export interface ProfitResult {
  rows: ProfitRow[];
  stores: (StoreSummaryRow & {
    asins?: number; sales?: number | null; ads_cost?: number | null; profit?: number | null;
    source?: "store" | "products" | "missing";
    start?: string; end?: string; detail_synced_at?: string;
    store_gap?: string; detail_gap?: string; margin_conflict?: boolean;
    margin?: number | null; tacos?: number | null; losing?: number | null;
  })[];
  summary: { asins: number; losing: number | null; stores: number };
  window: string;
  days: number;
  stale: string;
}

export async function fetchProfit(opts: { days?: number; force?: boolean } = {}) {
  const { data } = await api.get<ProfitResult>(personalWorkspace() ? "/bi/store/profit" : "/store/profit", {
    params: { days: opts.days ?? 7, force: opts.force ? 1 : 0 },
    timeout: 180000,
  });
  return data;
}

// ── ASIN 详情 ────────────────────────────────────────────────────────────────

export interface AsinHistoryPoint extends SalesBasis {
  ts: number;
  marketplace: string;
  data_source: string;
  price: number | null;
  bsr: number | null;
  est_sales: number | null;
  rating: number | null;
  review_count: number | null;
}

export interface AsinDetail {
  asin: string;
  marketplace: string;
  monitor: {
    watch: { id: string; asin: string; marketplace: string; data_source: string; kind: "own" | "competitor"; label: string; ts: number }[];
    history: AsinHistoryPoint[];
    latest: { ts?: number; marketplace?: string; data_source?: string; metrics?: Record<string, any> };
    changes: { ts: number; metric: string; from: number; to: number }[];
  };
  listing: { id: string; asin: string; marketplace: string; status: string; title: string | null; created_at: number; updated_at: number }[];
  analyses: { id: string; tool: string; title: string; query: string; country: string; ts: number }[];
  audits: { job_id: string; asin: string; marketplace: string; status: string; created_at: string; finished_at: string | null; mode: string }[];
  /** 只有管理员有。 */
  store?: { inventory: InventoryRow[]; profit: ProfitRow[]; inventory_synced_at: string; profit_synced_at: string };
  errors: Record<string, string>;
}

export async function fetchAsinDetail(asin: string, marketplace = "") {
  const { data } = await api.get<AsinDetail>(`/asin/${encodeURIComponent(asin)}`, {
    params: marketplace ? { marketplace } : {},
  });
  return data;
}

// ── 收件箱 ───────────────────────────────────────────────────────────────────

export type InboxKind = "approval" | "ticket" | "connection" | "alert" | "schedule" | "mail" | "quota";

export interface InboxItem {
  id: string;
  kind: InboxKind;
  level: "crit" | "warn" | "info";
  title: string;
  body: string;
  ts: number;
  link: string;
  /** 必须处理的事（审批 / 工单 / 连接失败）：处理掉才会消失，标已读不算。 */
  sticky?: boolean;
  read: boolean;
}

export interface InboxResult {
  items: InboxItem[];
  unread: number;
  errors: Record<string, string>;
}

export async function fetchInbox() {
  const { data } = await api.get<InboxResult>("/inbox");
  return data;
}

export async function markInboxRead(ids: string[]) {
  const { data } = await api.post<{ ok: boolean; added: number }>("/inbox/read", { ids });
  return data;
}

export async function markInboxAllRead() {
  const { data } = await api.post<{ ok: boolean; added: number }>("/inbox/read-all", {});
  return data;
}

/** 收件箱有变化（读了 / 处理了）时广播，侧栏徽标据此立刻刷新，而不是等下一轮轮询。 */
export const INBOX_CHANGED_EVENT = "seller-os:inbox-changed";
