import { api } from "./client";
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

export async function answer(id: string, content: string, report?: StoreRequest, semantic = false) {
  return (await api.post<{ user_message: Message; assistant_message: Message }>(
    path(id) + "/messages", { content, report, semantic }, { timeout: 300000 },
  )).data;
}
