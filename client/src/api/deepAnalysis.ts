/* Deep Analysis API client */
import { api } from "./client";

export type SseEvent =
  | { type: "phase"; phase: string }
  | { type: "attempt"; provider: string }
  | { type: "token"; text: string; provider: string }
  | { type: "error"; detail: string }
  | { type: "done"; provider: string; elapsed_s: number };

export async function consumeSSE(
  resp: Response,
  onEvent: (evt: SseEvent) => void,
): Promise<void> {
  const reader = resp.body?.getReader();
  if (!reader) return;
  const decoder = new TextDecoder();
  let buffer = "";
  while (true) {
    const { done, value } = await reader.read();
    if (done) break;
    buffer += decoder.decode(value, { stream: true });
    const lines = buffer.split("\n");
    buffer = lines.pop() || "";
    for (const line of lines) {
      const trimmed = line.trim();
      if (!trimmed || trimmed.startsWith(":")) continue;
      if (trimmed.startsWith("data:")) {
        try {
          const evt = JSON.parse(trimmed.slice(5).trim());
          onEvent(evt);
        } catch { /* ignore */ }
      }
    }
  }
}

// ── 保存的深度分析报告 ────────────────────────────────────────────────────

export interface DeepHistoryEntry {
  id: string;
  tool: string;
  title: string;
  query: string;
  country: string;
  provider: string;
  elapsed_s: number;
  ts: number;
  report: string;
}

export async function listDeepHistory(): Promise<DeepHistoryEntry[]> {
  const { data } = await api.get("/deep-analysis/history");
  return Array.isArray(data) ? data : [];
}

export async function deleteDeepHistory(id: string): Promise<void> {
  await api.delete(`/deep-analysis/history/${encodeURIComponent(id)}`);
}
