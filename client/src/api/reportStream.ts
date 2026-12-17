export type ReportMode = "keyword" | "asin";

interface ReportParams {
  mode: ReportMode;
  query: string;
  marketplace: string;
  data_source?: string;
  /** 交叉验证再比哪几家（空 = 只用 data_source 一家） */
  cross_sources?: string[];
  /** 写报告的智能体；"" = 跟随全局 */
  agent?: string;
}

export interface ReportRequests {
  market: ReportParams;
  playbook: ReportParams & { price: string; cost: string; data_source: string };
}

const endpoints = {
  market: "/api/market/research",
  playbook: "/api/playbook/generate",
};

export type SseEvent =
  | { type: "phase"; phase: "collecting" | "synthesizing" }
  | { type: "progress"; step: string; done: number; total: number }
  | { type: "attempt"; provider: string }
  | { type: "source"; requested: string; actual: string; label: string; cross?: string[] }
  | { type: "crosscheck"; phase: "start"; sources: string[] }
  | { type: "crosscheck"; phase: "source"; source: string; ok: boolean; error?: string | null }
  | { type: "crosscheck"; phase: "done"; counts: { agree: number; differ: number; diverge: number }; compared: number }
  | { type: "token"; text: string; provider: string }
  | { type: "warn"; detail: string }
  | { type: "error"; detail: string }
  | { type: "done"; provider: string; elapsed_s: number; data_source?: string; data_source_label?: string };

export async function streamReport<K extends keyof ReportRequests>(
  kind: K,
  req: ReportRequests[K],
  onEvent: (event: SseEvent) => void,
  signal?: AbortSignal,
): Promise<void> {
  const resp = await fetch(endpoints[kind], {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    credentials: "include",
    body: JSON.stringify(req),
    signal,
  });
  if (!resp.ok) {
    const text = await resp.text().catch(() => "");
    throw new Error(`HTTP ${resp.status}: ${text}`);
  }
  const reader = resp.body!.getReader();
  const decoder = new TextDecoder();
  let buf = "";
  while (true) {
    const { done, value } = await reader.read();
    if (done) break;
    buf += decoder.decode(value, { stream: true });
    const parts = buf.split("\n\n");
    buf = parts.pop() ?? "";
    for (const part of parts) {
      const line = part.trim();
      if (!line.startsWith("data:")) continue;
      let event: SseEvent;
      try {
        event = JSON.parse(line.slice(5).trim());
      } catch {
        continue; // 跳过损坏的事件，后续分块仍可用
      }
      onEvent(event);
    }
  }
}
