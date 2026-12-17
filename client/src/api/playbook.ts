import type { ReportMode } from "./reportStream";

export interface HistoryEntry {
  id: string;
  mode: ReportMode;
  query: string;
  marketplace: string;
  price: string;
  cost: string;
  provider: string;
  data_source: string;
  elapsed_s: number;
  ts: number;
  report: string;
}

export async function fetchHistory(): Promise<HistoryEntry[]> {
  const r = await fetch("/api/playbook/history", { credentials: "include" });
  if (!r.ok) throw new Error(`HTTP ${r.status}`);
  return r.json();
}

export async function saveHistoryEntry(entry: HistoryEntry): Promise<void> {
  await fetch("/api/playbook/history", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    credentials: "include",
    body: JSON.stringify(entry),
  });
}

export async function deleteHistoryEntry(id: string): Promise<void> {
  await fetch(`/api/playbook/history/${encodeURIComponent(id)}`, {
    method: "DELETE",
    credentials: "include",
  });
}

export async function clearHistory(): Promise<void> {
  await fetch("/api/playbook/history", { method: "DELETE", credentials: "include" });
}
