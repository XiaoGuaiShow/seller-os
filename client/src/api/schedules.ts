import { api } from "./client";

export type ReadKind = "overview" | "profit" | "inventory" | "ads" | "promotions";
export type StoreRequest = { kind: ReadKind; sid: number; days: number };
export type BusinessPlan = { kind: ReadKind | "sync"; sid: number; days: number };
export type BusinessDetails = BusinessPlan & { label: string; store: string; market: string; currency: string };
export type ScheduleTask = {
  id: string;
  name: string;
  cron: string;
  prompt: string;
  business?: BusinessDetails;
  skill: string;
  workspace: string;
  enabled: boolean;
  principal: string;
  created: number;
  updated: number;
  last_run: number;
  next_run: number;
  /** 服务端算好的"下次什么时候跑"，直接展示。 */
  next_text?: string;
};

export type ScheduleRun = {
  id: string;
  task_id: string;
  trigger: string;
  status: "running" | "done" | "error" | string;
  started: number;
  finished: number;
  session_id: string;
  output: string;
  error: string;
};

export type ScheduleScope = "personal" | "host";

export function scheduleApi(scope: ScheduleScope) {
  const base = scope === "host" ? "/host/schedules" : "/schedules";
  const taskPath = (id: string) => base + "/" + encodeURIComponent(id);

  async function listSchedules() {
    const { data } = await api.get<{ ok: boolean; tasks: ScheduleTask[]; timezone?: string }>(base);
    return data;
  }

  async function createSchedule(body: {
    name: string; cron: string; prompt?: string; business?: BusinessPlan;
    skill?: string; workspace?: string; enabled?: boolean;
  }) {
    const { data } = await api.post<{ ok: boolean; task: ScheduleTask }>(base, body);
    return data.task;
  }

  async function patchSchedule(id: string, patch: Partial<{
    name: string; cron: string; prompt: string; business: BusinessPlan; skill: string; workspace: string; enabled: boolean;
  }>) {
    const { data } = await api.patch<{ ok: boolean; task: ScheduleTask }>(taskPath(id), patch);
    return data.task;
  }

  async function deleteSchedule(id: string) {
    const { data } = await api.delete<{ ok: boolean }>(taskPath(id));
    return data;
  }

  async function scheduleRuns(id: string, limit = 20) {
    const { data } = await api.get<{ ok: boolean; runs: ScheduleRun[] }>(
      taskPath(id) + "/runs", { params: { limit } });
    return data.runs || [];
  }

  async function runScheduleNow(id: string) {
    // 手动触发和自动跑走同一条路，可能要几分钟。
    const { data } = await api.post<{ ok: boolean; run: ScheduleRun }>(
      taskPath(id) + "/run", {}, { timeout: 600000 });
    return data.run;
  }

  /** 保存前预览：这个 cron 接下来几次到底什么时候跑。 */
  async function previewCron(expr: string) {
    const { data } = await api.post<{ ok: boolean; next?: string[]; error?: string; timezone?: string }>(
      base + "/preview-cron", null, { params: { expr } });
    return data;
  }

  return { listSchedules, createSchedule, patchSchedule, deleteSchedule, scheduleRuns, runScheduleNow, previewCron };
}

/** 常用节奏预设 —— 大多数人不想手写 cron。 */
export const CRON_PRESETS: { label: string; cron: string }[] = [
  { label: "每天 09:00", cron: "0 9 * * *" },
  { label: "每个工作日 09:00", cron: "0 9 * * 1-5" },
  { label: "每周一 09:00", cron: "0 9 * * 1" },
  { label: "每月 1 号 09:00", cron: "0 9 1 * *" },
  { label: "每 4 小时", cron: "0 */4 * * *" },
];
