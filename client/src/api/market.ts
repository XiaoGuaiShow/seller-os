import type { ReportMode } from "./reportStream";

export interface HistoryEntry {
  id: string;
  mode: ReportMode;
  query: string;
  marketplace: string;
  provider: string;
  data_source: string;
  elapsed_s: number;
  ts: number;
  report: string;
}

export async function fetchHistory(): Promise<HistoryEntry[]> {
  const r = await fetch("/api/market/history", { credentials: "include" });
  if (!r.ok) throw new Error(`HTTP ${r.status}`);
  return r.json();
}

export async function saveHistoryEntry(entry: HistoryEntry): Promise<void> {
  await fetch("/api/market/history", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    credentials: "include",
    body: JSON.stringify({ ...entry, elapsed_s: entry.elapsed_s }),
  });
}

export async function deleteHistoryEntry(id: string): Promise<void> {
  await fetch(`/api/market/history/${encodeURIComponent(id)}`, {
    method: "DELETE",
    credentials: "include",
  });
}

export async function clearHistory(): Promise<void> {
  await fetch("/api/market/history", { method: "DELETE", credentials: "include" });
}

export interface PulseResult {
  keyword: string;
  marketplace: string;
  detail: Record<string, any> | null;
  detail_error: string | null;
  trend: Record<string, any> | null;
  trend_error: string | null;
}

export async function fetchPulse(keyword: string, marketplace: string): Promise<PulseResult> {
  const r = await fetch("/api/market/pulse", {
    method: "POST",
    credentials: "include",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ keyword, marketplace }),
  });
  if (!r.ok) throw new Error(`HTTP ${r.status}`);
  const data: PulseResult = await r.json();
  // Surface Sorftime API errors (e.g. expired key) instead of silent dashes
  if (!data.detail && data.detail_error) {
    const msg = data.detail_error.replace(/^keyword_detail:\s*/i, "");
    throw new Error(msg);
  }
  return data;
}
