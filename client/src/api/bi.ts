// 经营分析（BI）。字段与 server/app/services/bi/{query,sync}.py 一一对应。
import { api } from "./client";

/** 一行聚合结果：求和项 + 后端算好的比率（比率都是「总和 ÷ 总和」）。 */
export interface BiMetrics {
  volume: number;
  order_items: number;
  amount: number;
  net_amount: number;
  sessions_total: number;
  page_views_total: number;
  impressions: number;
  clicks: number;
  spend: number;
  ad_sales_amount: number;
  ad_order_quantity: number;
  gross_profit: number;
  predict_gross_profit: number;
  return_count: number;
  aov: number | null;
  cvr: number | null;
  ctr: number | null;
  cpc: number | null;
  acos: number | null;
  tacos: number | null;
  roas: number | null;
  ad_order_share: number | null;
  margin: number | null;
  settled_margin: number | null;
  refund_rate: number | null;
  buy_box: number | null;
}

export interface BiDay extends BiMetrics {
  day: string;
  /** 这一天所有选中的店铺都同步到了。false 时 0 可能只是「还没拉到」。 */
  complete: boolean;
  synced_stores: number;
}

export interface BiRow extends BiMetrics {
  pending?: boolean;
  sid: number;
  store: string;
  country: string;
  asin?: string;
  parent_asin?: string;
  item_name?: string;
  image?: string;
  avg_star?: number | null;
  reviews_count?: number | null;
  cate_rank?: number | null;
  afn_fulfillable_quantity?: number | null;
  available_days?: number | null;
  amount_prev?: number;
  amount_delta?: number;
  amount_change?: number | null;
}

export type SyncMode = "missing" | "refresh" | "retry";
type Scope = { start: string; end: string; currency: string; sids: number[] };
export interface BiStore {
  sid: number; name: string; country: string; currency: string; group_key?: string; group_name?: string;
  erp_name?: string; code?: string; has_ads?: boolean; verified?: boolean; erp_account_name?: string; real_sid?: number; tz?: string; last_day?: string;
}
export interface StoreDay {
  sid: number; day: string; currency: string; error: string; last_success: number | null; read?: boolean;
  state: "complete" | "retained" | "failed" | "missing" | "other_currency";
}
export interface BiPreview {
  scope: Scope; stores: BiStore[]; days: StoreDay[]; total: number; mode: SyncMode; preview_id: string;
}
export interface BiCoverage {
  available: number; total: number; complete: number; comparable: boolean; reason: string;
  days: StoreDay[]; previous_gaps: StoreDay[];
}
export interface BiOverview {
  coverage: BiCoverage;
  start: string;
  end: string;
  currency: string;
  totals: BiMetrics;
  prev?: { start: string; end: string; totals: BiMetrics; series: BiDay[] };
  series: BiDay[];
  stores: BiRow[];
  movers?: { up: BiRow[]; down: BiRow[] };
  complete_days: number;
  days: number;
}

export interface BiTable {
  coverage: BiCoverage;
  dim: "asin" | "parent" | "store";
  total: number;
  rows: BiRow[];
  currency: string;
  start: string;
  end: string;
}

export interface BiStatus {
  personal?: { appid: string; has_secret: boolean; bound: boolean };
  enabled: boolean;
  lingxing_configured: boolean;
  lingxing_enabled: boolean;
  connection: { ok: boolean | null; error: string; checked_at: number; hint: string };
  currency: "USD" | "CNY";
  backfill_days: number;
  catalog_error: string;
  progress: { scope?: Scope; unattempted?: [number, string][]; failed?: [number, string][]; retained?: [number, string][]; running: boolean; done: number; total: number; started_at: number; finished_at: number; last_error: string; trigger: string };
  coverage: {
    stores: { sid: number; first: string; last: string; days: number; synced_at: number }[];
    rows: number;
    currency: string;
    last_error: { sid: number; day: string; error: string; synced_at: number } | null;
  };
  stores: BiStore[];
}

export type BiFilter = { start: string; end: string; sids: number[]; compare: boolean };

const qp = (f: BiFilter) => ({
  start: f.start, end: f.end, sids: f.sids.join(","), compare: f.compare,
});

export async function saveBiConnection(body: { enabled: false } | { enabled: true; appid: string; secret: string }) {
  const { data } = await api.put<{ enabled: boolean }>("/bi/connection", body);
  if (data.enabled !== body.enabled) throw new Error("未确认连接状态，请刷新核对");
}

export async function verifyBiCatalog() {
  const { data } = await api.post<{ verified: number }>("/bi/catalog", {}, { timeout: 130000 });
  if (!Number.isInteger(data.verified) || data.verified < 1) throw new Error("没有已核验的店铺");
  return data.verified;
}

export async function setPersonalCurrency(currency: BiStatus["currency"]) {
  const { data } = await api.patch<{ currency: BiStatus["currency"] }>("/bi/currency", { currency });
  return data.currency;
}

export async function biStatus(signal?: AbortSignal) {
  const { data } = await api.get<BiStatus>("/bi/status", { signal });
  return data;
}

export async function biPreview({ start, end, sids }: BiFilter, mode: SyncMode) {
  const { data } = await api.post<BiPreview>("/bi/sync", { start, end, sids, mode });
  return data;
}

export async function biSync({ scope: { start, end, sids }, mode, preview_id }: BiPreview) {
  const { data } = await api.post<{ ok: boolean; progress: BiStatus["progress"] }>("/bi/sync",
    { start, end, sids, mode, preview_id });
  return data;
}

export async function biOverview(f: BiFilter) {
  const { data } = await api.get<BiOverview>("/bi/overview", { params: qp(f) });
  return data;
}

export async function biTable(f: BiFilter, opts: { dim: BiTable["dim"]; sort: string; desc: boolean; limit?: number; q?: string }) {
  const { data } = await api.get<BiTable>("/bi/table", {
    params: { ...qp(f), dim: opts.dim, sort: opts.sort, desc: opts.desc, limit: opts.limit ?? 200, q: opts.q || "" },
  });
  return data;
}

export function biExportUrl(f: BiFilter, dim: BiTable["dim"], sort: string, q = "", desc = true): string {
  const p = new URLSearchParams({ start: f.start, end: f.end, sids: f.sids.join(","), compare: String(f.compare), dim, sort, desc: String(desc), q });
  return `/api/bi/export?${p}`;
}
