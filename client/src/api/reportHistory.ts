import type { ReportMode, ReportRequests } from "./reportStream";

export interface MarketEntry {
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

export type PlaybookEntry = MarketEntry & { price: string; cost: string };
export type ReportEntry = MarketEntry | PlaybookEntry;

export const HISTORY_LIMIT = 60;

export function reportHistory(kind: keyof ReportRequests) {
  const path = `/api/${kind}/history`;
  async function request(init?: RequestInit, suffix = "") {
    const response = await fetch(path + suffix, {
      credentials: "include", signal: AbortSignal.timeout?.(30_000), ...init,
    });
    if (!response.ok) throw new Error(`HTTP ${response.status}`);
    return response.json();
  }

  async function list(): Promise<ReportEntry[]> {
    const records = await request();
    if (!Array.isArray(records) || !records.every((row) => typeof row?.id === "string" && row.id)) {
      throw new Error("历史列表无效");
    }
    return records;
  }

  async function save(entry: ReportEntry) {
    const receipt = await request({
      method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(entry),
    });
    if (receipt?.id !== entry.id) throw new Error("报告编号不匹配");
  }

  async function remove(id: string | null) {
    // 清空必须显式传 null，缺少单条编号时绝不能退化成清空。
    if (id !== null && !id) throw new Error("缺少报告编号");
    const receipt = await request({ method: "DELETE" }, id === null ? "" : "/" + encodeURIComponent(id));
    if (receipt?.ok !== true) throw new Error("未确认删除");
  }

  return { list, save, remove };
}

const LEGACY_KEY = "ops-market-history";

// 旧版市场调研以编号识别记录。写入后可能因 60 条上限被淘汰，必须回读后才能移除本地副本。
export async function importMarketHistory(entries: MarketEntry[]) {
  const raw = localStorage.getItem(LEGACY_KEY);
  if (!raw) return { entries, pending: false };
  const local: (MarketEntry & { elapsedS?: number })[] = JSON.parse(raw);
  if (!Array.isArray(local)) throw new Error("旧版历史格式无效");
  const api = reportHistory("market");
  const known = new Set(entries.map((e) => e.id));
  const oldest = entries.length >= HISTORY_LIMIT ? Math.min(...entries.map((e) => e.ts)) : -Infinity;
  let attempted = false;
  for (const e of local) {
    if (!e?.id || known.has(e.id) || e.ts < oldest) continue;
    known.add(e.id);
    attempted = true;
    try {
      await api.save({
        id: e.id, mode: e.mode, query: e.query, marketplace: e.marketplace, ts: e.ts,
        provider: e.provider ?? "", data_source: e.data_source ?? "sorftime",
        elapsed_s: e.elapsedS ?? e.elapsed_s ?? 0, report: e.report ?? "",
      });
    } catch {
      // 断网时服务端可能已写入。继续导入其余记录，按最终回读结果保留未确认项。
    }
  }
  if (attempted) entries = await api.list();
  const stored = new Set(entries.map((e) => e.id));
  const remaining = local.filter((e) => !e?.id || !stored.has(e.id));
  if (localStorage.getItem(LEGACY_KEY) !== raw) return { entries, pending: true };
  if (!remaining.length) localStorage.removeItem(LEGACY_KEY);
  else if (remaining.length < local.length) localStorage.setItem(LEGACY_KEY, JSON.stringify(remaining));
  return { entries, pending: remaining.length > 0 };
}
