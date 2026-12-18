import { api } from "./client";

type Qty = number | null;
export interface Listing { sid: number; fnsku: string; asin: string }
export interface Restock {
  id: string; msku: string; scope: string; listings: Listing[];
  available: Qty; effective: Qty; inbound: Qty; local: Qty; overseas: Qty; transit: Qty;
  ordered: Qty; sales: Qty; avg: Qty; risk: Qty; risk_date: string; sync: string;
  issues: string[]; trusted: boolean; excluded: Qty;
  directions: { label: string; quantity: Qty; date: string }[];
}
interface Product { sid: number; wid: number; product: number; sku: string; fnsku: string }
export interface Awd extends Product {
  msku: string; asin: string; name: string; available: Qty; reserved: Qty; inbound: Qty; marked: Qty; to_fba: Qty;
}
export interface Warehouse extends Product {
  name: string; kind: number; factory: boolean; total: Qty; available: Qty; locked: Qty; pending: Qty; transfer: Qty;
}
export interface Purchase extends Product {
  order: string; line: number; name: string; ordered: Qty; received: Qty; pending: Qty;
  returned: Qty; exchanged: Qty; due: string;
}
export interface Transfer extends Product {
  order: string; sent: Qty; received: Qty; due: string;
  shipment?: string; status?: string;
}
export interface FbaShipment extends Listing {
  msku: string; sku: string; shipment: string; status: string;
  sent: Qty; received: Qty; from_awd: boolean | null;
}
interface Source<T> { rows: T[]; synced_at: string; stale: boolean }
interface Batch<T> { scope: string; stores: Record<string, string>; warnings: string[]; sources: T }
export type Supply = { procurement_trace_enabled?: boolean } & Batch<{
  restock: Source<Restock>; awd: Source<Awd>; local: Source<Warehouse>;
  overseas: Source<Warehouse>; locks: Source<Warehouse>; orders: Source<Purchase>;
}>;
export interface SalesListing extends Listing {
  msku: string; channel: string; status: Qty; condition: Qty; available: Qty; sales30: Qty;
}
export type Demand = Batch<{
  listings: Source<SalesListing>;
  history: Source<{sid: number; msku: string; asin: string; sales90: Qty}>;
}> & { through: string };

export async function fetchDemand(force: boolean) {
  return (await api.get<Demand>("/store/inventory/supply", { params: { part: "demand", force: force ? 1 : 0 }, timeout: 155000 })).data;
}
export type Transfers = Batch<{ transfers: Source<Transfer> & { status_stale?: boolean; status_synced_at?: string }; shipments?: Source<FbaShipment> }>;

export async function fetchSupply(force: boolean) {
  return (await api.get<Supply>("/store/inventory/supply", { params: { force: force ? 1 : 0 }, timeout: 190000 })).data;
}
export async function fetchTransfers(force: boolean) {
  return (await api.get<Transfers>("/store/inventory/supply", { params: { part: "transfers", force: force ? 1 : 0 }, timeout: 190000 })).data;
}

export interface TraceReply {
  sid: number;
  procurement_order_no: string;
  source: "persisted_system_data";
  status: "succeeded" | "review_required";
  summary: string;
  warnings: string[];
  sections: { title: string; lines: string[] }[];
  queried_at: string;
  request_id: string;
}

export async function fetchProcurementTrace(sid: number, number: string, scope: string) {
  const { data } = await api.post<TraceReply>("/store/inventory/procurement-trace",
    { sid, procurement_order_no: number, scope }, { timeout: 40000 });
  if (data.sid !== sid || data.procurement_order_no !== number || data.source !== "persisted_system_data") {
    throw new Error("店铺或采购单回执不一致，请重新核对");
  }
  return data;
}
