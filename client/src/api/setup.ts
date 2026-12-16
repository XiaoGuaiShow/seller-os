import { api } from "./client";

export interface SetupChecks {
  password_set: boolean;
  any_agent_found: boolean;
  agents: Record<string, boolean>;
  image_set: boolean;
}

export interface SetupStatusResp {
  needs_setup: boolean;
  setup_done: boolean;
  checks: SetupChecks;
}

export async function getSetupStatus(): Promise<SetupStatusResp> {
  const { data } = await api.get<SetupStatusResp>("/setup/status");
  return data;
}

export async function completeSetup(): Promise<void> {
  await api.post("/setup/complete", {});
}

// Returns the EventSource URL for streaming agent install logs.
export function installAgentStreamUrl(agent: string): string {
  return `/api/setup/install-stream?agent=${encodeURIComponent(agent)}`;
}

// ── 使用手册 ──────────────────────────────────────────────────────────────

export type HelpDocMeta = { name: string; title: string };

export async function listHelpDocs(): Promise<HelpDocMeta[]> {
  const { data } = await api.get("/help/docs");
  return data.docs || [];
}

export async function getHelpDoc(name: string): Promise<string> {
  const { data } = await api.get(`/help/doc/${name}`);
  return data.markdown || "";
}
