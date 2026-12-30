import { isAxiosError } from "axios";
import { api } from "./client";
import { accountSession } from "../lib/accountStorage";
import type { StoreRequest } from "./schedules";

export type Mode = "general" | "knowledge" | "amazon_operator";
export type Session = { id: string; title: string; mode: Mode; archived: boolean };
export type Message = {
  id: string;
  role: "user" | "assistant";
  content: string;
  citations?: { path: string; snippet: string }[];
};
type Thread = { session: Session; messages: Message[] };

const base = "/brain/chat/sessions";
const path = (id: string) => base + "/" + encodeURIComponent(id);

export async function listThreads() {
  return (await api.get<{ sessions: Session[] }>(base, { params: { include_archived: true } })).data.sessions;
}

export async function openThread(id: string) {
  return (await api.get<Thread>(path(id))).data;
}

export async function startThread(mode: Mode) {
  return (await api.post<Thread>(base, { title: "新对话", mode })).data;
}

export async function archiveThread(id: string, archived: boolean) {
  return (await api.patch<Thread>(path(id), { archived })).data;
}

type Memory = { text: string; revision: string };

export async function readMemory() {
  return (await api.get<Memory>("/brain/memory")).data;
}

export async function saveMemory(text: string, revision: string) {
  return (await api.put<Memory>("/brain/memory", { text, revision })).data;
}

/** A provider rejection is distinct from an expired TradeOS session or a temporary outage. */
export function needsModelSettings(error: unknown): boolean {
  return isAxiosError(error) && error.response?.status === 424;
}

export async function answer(id: string, content: string, report?: StoreRequest, semantic = false) {
  return (await api.post<{ user_message: Message; assistant_message: Message }>(
    path(id) + "/messages", { content, report, semantic }, { timeout: 300000 },
  )).data;
}


// 报告内容只留在当前账号、当前标签内。URL 只持有一次性的草稿编号。
export function reportDraftUrl(text: string) {
  const id = crypto.randomUUID();
  accountSession.setItem("report." + id, text.length <= 8000 ? text :
    text.slice(0, 7930) + "\n（原报告较长，本次只带入前段，请核对后发送。）");
  return "/console?report=" + id;
}
