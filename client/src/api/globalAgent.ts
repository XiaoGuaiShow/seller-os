import { BRAND } from "../lib/brand";
import { api } from "./client";
import { announceAgentChanged } from "../lib/agentEvents";

/** 全局智能体（系统配置 → 智能体）。后端：routers/global_agent.py。 */

/** 智能体 id。不写成五家的联合类型：可插拔，加一家不该改前端（2026-12-09 解耦复查）。
 *  界面只认 capabilities 上的能力旗子，不按 id 分叉。 */
export type AgentId = string;

/** 仅提供展示资源，标识沿用已保存的会话与执行器名称。 */
export const agentLogos = new Map<AgentId, string>([
  ["ivyea", BRAND.logo], ["ivyea-agent", BRAND.logo],
]);

export interface AgentCaps {
  text: boolean; vision: boolean; tools: boolean; sessions: boolean; permissions: boolean;
  questions: boolean; rewind: boolean; inject: boolean; native_skills: boolean;
  /** 共享层（数据源 / 知识库 / 技能 / 记忆）是它自带的，不用接 */
  builtin_shared: boolean;
  /** 能在 ops 里单独指定它用哪个模型（不能的在它自己的配置里换） */
  model_override: boolean;
  /** 任务台对话走它自己的会话协议（不经外部会话桥） */
  native_console: boolean;
  /** 知识库住在它这儿 */
  native_knowledge: boolean;
  /** 自带视觉降级链（主脑不能看图时它自己旁路代看） */
  vision_chain: boolean; local_text?: boolean;
}

export interface AgentRow {
  id: AgentId;
  label: string;
  installed: boolean;
  path: string;
  version: string;
  /** null = 判断不了 */
  logged_in: boolean | null;
  account: string;
  model: string;
  ready: boolean;
  problem: string;
  fix: string;
  capabilities: AgentCaps;
  selected: boolean;
  model_override: string; models?: string[]; notice?: string;
  /** null = 要跑它的命令行才知道，单独查 */
  shared_layer: boolean | null;
}

export interface VisionRoute {
  /** agent = 全局智能体自己看；chain = 某家的视觉降级链代看；slot = 看图接口；none = 看不了 */
  kind: "agent" | "chain" | "slot" | "none";
  tier: number;
  label: string;
  by: string;
  /** 由哪一家看（kind 为 agent / chain 时） */
  agent: string;
}

export interface GlobalAgentOverview {
  current: AgentId;
  items: AgentRow[];
  vision: VisionRoute;
}

export interface SharedState { connected: boolean; builtin?: boolean; error?: string }

export interface ProbePart { ok: boolean; reply?: string; error?: string; kind?: string; seconds?: number; skipped?: boolean }
export interface ProbeResult { agent: AgentId; label: string; text: ProbePart; vision?: ProbePart }

export async function getGlobalAgent(fresh = false): Promise<GlobalAgentOverview> {
  const data: GlobalAgentOverview = (await api.get("/global-agent", { params: fresh ? { fresh: true } : {} })).data;
  rememberLabels(data.items || []);
  return data;
}

export async function selectGlobalAgent(agent: AgentId): Promise<{
  selected: AgentId; shared_layer: SharedState | null; overview: GlobalAgentOverview;
}> {
  const data = (await api.post("/global-agent/select", { agent })).data;
  announceAgentChanged();       // 任务台 / 悬浮球的模型位马上跟着换
  return data;
}

export async function getSharedState(agent: AgentId): Promise<SharedState> {
  return (await api.get(`/global-agent/${agent}/shared`)).data;
}

export async function connectShared(agent: AgentId): Promise<SharedState> {
  return (await api.post(`/global-agent/${agent}/connect`)).data;
}

export async function disconnectShared(agent: AgentId): Promise<SharedState> {
  return (await api.post(`/global-agent/${agent}/disconnect`)).data;
}

export async function setAgentModel(agent: AgentId, model: string): Promise<void> {
  await api.post(`/global-agent/${agent}/model`, { model });
  announceAgentChanged();
}

/** 任务台模型位：这条会话由谁跑、显示成什么、能不能逐轮选模型。普通用户也能读。 */
export type ConsoleAgent = {
  agent: AgentId; label: string;
  /** 模型位上的字：模型名，不知道就是这家的名字。 */
  chip: string;
  /** 完整的「谁 · 模型」（悬停提示 / 悬浮球头部）。 */
  display: string;
  per_turn_model: boolean; ready: boolean;
  text_agent?: string; selected_model?: string;
};

/** sessionId 空 = 新开的任务（看全局智能体）；给了 = 这条会话归哪家。 */
export async function getConsoleAgent(sessionId = ""): Promise<ConsoleAgent> {
  return (await api.get("/ivyea-agent/console/agent", { params: sessionId ? { session_id: sessionId } : {} })).data;
}

// 让长请求复用站内 SSE 心跳。只消费这次 POST 的最终事件，绝不重连或补发。
async function waitForAnswer<T extends object>(path: string, body: object, timeout: number, signal?: AbortSignal): Promise<T> {
  const { data } = await api.post<string | T>(path, body, { params: { stream: true }, timeout, signal });
  if (typeof data !== "string") return data; // 兼容仅返回 JSON 的旧版和测试台
  const line = data.split("\n").find(x => x.startsWith("data: "));
  if (!line) throw new Error("连接已断开，结果未确认，未自动重发。");
  const event = JSON.parse(line.slice(6)) as { result?: T; detail?: string };
  if (!event.result) throw new Error(event.detail || "未收到完整回答，未自动重发。");
  return event.result;
}

export async function probeAgent(agent: AgentId, vision: boolean): Promise<ProbeResult> {
  // 外部智能体一次冷启动 + 回答可能要半分钟以上
  return waitForAnswer<ProbeResult>(`/global-agent/${agent}/probe`, { vision }, 400_000);
}

/** 执行器 / provider 名 → 显示名（报告历史里存的是 id）。
 *  以后端 /global-agent 给的 label 为准（每次拉总览都记下）；这张表只是没拉过总览时的兜底，
 *  外加老记录里的执行器名（ivyea-agent）。加一家不用改这里。 */
const LABELS: Record<string, string> = {
  ivyea: BRAND.agentName, "ivyea-agent": BRAND.agentName,
  // 用量归档按原始来源去重。保留存储键，只在展示时翻译。
  "Ivyea Agent": BRAND.agentName, "IvyeaAgent": BRAND.agentName,
  "Ivyea Agent (归档)": `${BRAND.agentName} (归档)`,
  claude: "Claude Code", codex: "Codex",
  antigravity: "Antigravity", hermes: "Hermes", global: "全局智能体",
};

function rememberLabels(rows: { id: string; label: string }[]): void {
  for (const r of rows) if (r.id && r.label) LABELS[r.id] = r.label;
}

export function agentLabel(id: string | undefined | null): string {
  if (!id) return "";
  return LABELS[id] || id;
}

export async function askLocal(agent: string, model: string, prompt: string, signal: AbortSignal) {
  return (await waitForAnswer<{ text: string }>(`/global-agent/${encodeURIComponent(agent)}/text`,
    { model, prompt }, 210_000, signal)).text;
}
