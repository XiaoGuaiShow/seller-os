import { api } from "./client";

export type AgentInfo = {
  id: string;
  display_name: string;
  binary_path: string;
  default_model: string | null;
  models: string[];
  caps: Record<string, any>;
  enabled: boolean;
};

// 深度分析续问只能选择原生会话页可打开的智能体。
export async function fetchAgents(): Promise<AgentInfo[]> {
  const { data } = await api.get<{ agents: AgentInfo[] }>("/agents/catalog");
  return data.agents;
}
