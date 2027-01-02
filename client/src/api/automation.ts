import { api } from "./client";

export type StepState = "normal" | "trial" | "off" | "stopped" | "error";
export type Verdict = "act" | "ok" | "nodata" | "error";

export type ReportAction =
  | { type: "call"; label: string; name: string; args: Record<string, unknown>; detail?: string; done_at?: number }
  | { type: "ticket"; label: string; intent: Record<string, unknown>; done_at?: number }
  | { type: "link"; label: string; to: string; done_at?: number };

export type ReportItem = {
  id: string; title: string; level: "high" | "mid" | "low"; why: string; group: string; image: string;
  facts: { label: string; value: string }[]; actions: ReportAction[]; streak?: number; is_new?: boolean;
};

export type ProductLine = {
  sid: number; shop: string; category: string; category_id: string; end: string; currency: string;
  strategy: "战略增长" | "稳定盈利" | "盈利修复" | "观察验证" | "逐步退出"; source: "rules" | "model";
  rationale: string; next: string; review: string; counterpoint: string; previous?: string;
  evidence: string[]; gaps: string[]; members: number; parents: number;
  units: number | null; profit: number | null; stock: number | null;
};

export type ProfitCase = {
  impact?: string; change?: string;
  line_context?: string;
  judgment?: { finding: string; advice: string; risk: string; review: string; sources: string[] };
  restock?: {
    source: "model" | "rules"; product?: string; verdict: string; rationale: string; next: string; review: string;
    evidence: string[]; gaps: string[]; simulation?: string[]; previous?: string;
  };
  key: string; shop: string; sid: number; parent: string; asin: string; title: string; summary: string;
  evidence: string[]; next: string; risk: string; review: string; item_ids: string[]; repeat: boolean;
};
export type ProfitOutcome = {
  shop: string; parent: string; asin: string; advice: string; review: string;
  before: string; after: string; status: string; feedback: string; run_id: string;
};
export type ProfitBriefData = {
  cadence?: "daily" | "weekly" | "manual"; next_daily?: string; monitor?: string;
  highlights?: ProfitCase[]; coverage?: string[]; outcomes?: ProfitOutcome[];
  product_lines?: ProductLine[]; line_gaps?: string[];
  analysis?: {
    status: "complete" | "partial" | "unavailable" | "skipped";
    model: string; calls: number; limit: number; reads: number; message: string; at: string;
  };
  decisions: ProfitCase[]; tracking: ProfitCase[]; archived: ProfitCase[]; gaps: string[];
  total: number; checked: number; until: number; next_check: string;
};

export type Report = {
  brief?: ProfitBriefData;
  verdict: Verdict; headline: string; stats: { label: string; value: string; sub: string }[]; items: ReportItem[];
  gone: string[]; notes: string[]; tables: { title: string; columns: string[]; rows: string[][] }[];
  body: string; fix: string; fix_link: string; at: number; muted?: number; new_count?: number; profit_review?: boolean;
};

/** 一次运行的摘要；报告正文点开才取。 */
export type AutoRun = {
  id: string; at: number; status: "done" | "error" | "running" | "skipped" | "stopped"; trigger?: string; seconds?: number;
  headline: string; verdict: Verdict; count: number; decision_count?: number; new: number; session_id?: string; live?: boolean; report?: Report | null;
};
export type AutoRunDetail = AutoRun & { report: Report | null; text: string; error: string };

export type AutoParam = { key: string; label: string; value: number; min: number; max: number; unit: string };

export type AutoStep = {
  id: string;
  lane: string;
  kind: "schedule" | "flag" | "neg" | "watch" | "custom";
  name: string;
  desc: string;
  state: StepState;
  state_word: string;
  done: number | null;
  pending: number;
  last_at: number;
  last: AutoRun | null;
  when: string;
  cron: string;
  link: string;
  note: string;
  blocked: string;
  error?: string;
  toggle: boolean;
  runnable: boolean;
  running: boolean;
  stoppable?: boolean;
  progress: string;
  writes: boolean;
  mode: "trial" | "normal" | null;
  task_id?: string;
  prompt?: string;
  runs: AutoRun[];
  params?: AutoParam[];
  muted?: { id: string; title: string }[];
  pending_items?: { title: string; link: string; at: number }[];
};

export type AutoOverview = {
  lanes: { id: string; name: string }[];
  steps: AutoStep[];
  header: {
    running: { label: string; link: string; progress: string }[];
    running_count: number; enabled: number; done_today: number; act: number;
    pending: number; pending_by: { approvals?: number; tickets?: number; mail?: number };
  };
  generated_at: number;
};

const step = (id: string) => `/automation/steps/${encodeURIComponent(id)}`;

export async function getAutomation(force = false) {
  return (await api.get<AutoOverview>("/automation/overview", { params: force ? { force: 1 } : {} })).data;
}
export async function getStep(id: string) {
  return (await api.get<AutoStep>(step(id))).data;
}
/** 常驻监控 / 同步类：打开就现读一份。 */
export async function getLiveReport(id: string) {
  return (await api.get<{ report: Report | null }>(`${step(id)}/live`)).data.report;
}
export async function getRun(id: string) {
  return (await api.get<AutoRunDetail>(`/automation/runs/${encodeURIComponent(id)}`)).data;
}

export type ProfitFeedback = {
  item_id: string; revision: number; verdict: "correct" | "wrong" | "pending";
  net_minutes: number | null; note: string;
  benefit: { kind: "profit" | "avoided_loss"; amount: string; evidence: string; verified: boolean } | null;
};
export type ProfitReviewData = {
  start: string; end: string; day: string; correct: number; wrong: number; pending: number;
  net_minutes: number; minutes_count: number;
  benefits: { sid: string; currency: string; kind: "profit" | "avoided_loss"; amount: string }[];
  lessons: { day: string; title: string; verdict: ProfitFeedback["verdict"]; note: string; sid: string }[];
  items: { item_id: string; currency: string; sid: string; title: string; period: string | null }[];
  reviews: (ProfitFeedback & { updated_at: string })[];
  history_count: number;
};
export type ProfitHistory = {
  page: number; has_more: boolean;
  history: (ProfitReviewData["reviews"][number] & ProfitReviewData["items"][number] & { day: string; run_id: string })[];
};
const reviewPath = (id: string) => `/automation/runs/${encodeURIComponent(id)}/profit-review`;
export async function getProfitReview(id: string) {
  return (await api.get<ProfitReviewData>(reviewPath(id))).data;
}
export async function getProfitHistory(id: string, page: number) {
  return (await api.get<ProfitHistory>(reviewPath(id), { params: { history_page: page } })).data;
}
export async function saveProfitReview(id: string, body: ProfitFeedback) {
  return (await api.post<ProfitReviewData>(reviewPath(id), body)).data;
}

export async function enableStep(id: string, enabled: boolean) {
  return (await api.post<AutoStep>(`${step(id)}/enable`, { enabled })).data;
}
export async function setStepMode(id: string, mode: "trial" | "normal") {
  return (await api.post<AutoStep>(`${step(id)}/mode`, { mode })).data;
}
export async function runStep(id: string) {
  return (await api.post<{ ok: boolean }>(`${step(id)}/run`)).data;
}
export async function stopStep(id: string) {
  return (await api.post<{ ok: boolean }>(`${step(id)}/stop`)).data;
}
export async function configStep(id: string, body: { at?: string; weekday?: number; params?: Record<string, number> }) {
  return (await api.post<AutoStep>(`${step(id)}/config`, body)).data;
}
export async function muteItem(id: string, itemId: string, title: string, off = false) {
  return (await api.post<{ ok: boolean }>(`${step(id)}/mute`, { item_id: itemId, title, off })).data;
}
export async function actOnRun(runId: string, itemId: string, index: number) {
  return (await api.post<{ ok: boolean; message: string; link?: string; done_at: number }>(
    `/automation/runs/${encodeURIComponent(runId)}/act`, { item_id: itemId, index }, { timeout: 120000 })).data;
}
