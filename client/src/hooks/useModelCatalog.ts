import { useCallback, useEffect, useRef, useState } from "react";
import { ivyeaModelProviders, ivyeaProviderModels, providerKeyReady, type IvyeaProvider } from "../api/ivyeaAgentAdmin";
import { onAgentChanged } from "../lib/agentEvents";
import { errText } from "../lib/errText";

type Directory = Awaited<ReturnType<typeof ivyeaModelProviders>>;

/** 缓存归服务端登录所有。重新打开、换号或从其他标签页回来时重新核对，忽略旧响应。 */
export function useModelCatalog(enabled: boolean, manage = false) {
  const [data, setData] = useState<Directory>();
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(false);
  const [refreshing, setRefreshing] = useState("");
  const [refreshed, setRefreshed] = useState("");
  const sequence = useRef(0);

  const load = useCallback(async (row?: IvyeaProvider) => {
    const id = ++sequence.current;
    setError(""); setRefreshed(""); setRefreshing(row?.id || "");
    if (!row) { setLoading(true); setData(undefined); }
    try {
      if (row && !row.catalog_source && !row.text_only) {
        const { ok, catalog } = await ivyeaProviderModels(row.id, true);
        if (!ok || !catalog?.ok || catalog.source !== "live" || !catalog.models?.length) {
          throw new Error("未获取到实时模型清单");
        }
        if (sequence.current !== id) return;
        setData(prev => prev && ({ ...prev, providers: prev.providers?.map(p =>
          p.id === row.id ? { ...p, models: catalog.models.filter(m => !p.disabled_models?.includes(m)) } : p) }));
      } else {
        const next = await ivyeaModelProviders(row?.text_only ? undefined : row?.id, manage);
        if (sequence.current !== id) return;
        if (!next.ok || !Array.isArray(next.providers)) throw new Error("读取模型清单失败，请稍后刷新。");
        setData(next);
        setError(next.directory_warning || "");
      }
      setRefreshed(row?.id || "");
    } catch (e) {
      if (sequence.current !== id) return;
      if (!row || row.catalog_source || row.text_only) setData(undefined);
      setError(errText(e, "读取模型清单失败，请稍后刷新。"));
    } finally {
      if (sequence.current === id) { setLoading(false); setRefreshing(""); }
    }
  }, [manage]);

  useEffect(() => {
    if (!enabled) { setData(undefined); setError(""); return; }
    const reload = () => { void load(); };
    const visible = () => { if (!document.hidden) reload(); };
    reload();
    const off = onAgentChanged(reload);
    document.addEventListener("visibilitychange", visible);
    return () => {
      sequence.current++;
      off();
      document.removeEventListener("visibilitychange", visible);
    };
  }, [enabled, load]);

  return { management: data?.management ?? [], configAliases: data?.config_aliases ?? {},
    textAgents: data?.text_agents ?? [], allProviders: [...(data?.providers ?? []), ...(data?.text_agents ?? [])],
    providers: data?.providers ?? [], active: data?.active, loading, error, refreshing, refreshed, load };
}

export function catalogNote(p: IvyeaProvider) {
  if (p.text_only) return [p.native_image ? "对话 · 生图" : "对话", p.account, (p.models?.length || 0) + " 个模型"].filter(Boolean).join(" · ");
  if (p.catalog_warning) return p.catalog_warning;
  if (!p.catalog_source) return "";
  return `${p.catalog_source === "live" ? "实时获取" : "最近获取"} · ${p.models?.length || 0} 个模型`;
}

/** 报告和复核沿用 agent 字段，保留原始型号的大小写和冒号。 */
export function useBusinessModels() {
  const { allProviders } = useModelCatalog(true);
  return allProviders.flatMap(p => {
    if (!providerKeyReady(String(p.key_status || ""))) return [];
    const source = [p.label || p.id, p.text_only && "对话", p.account].filter(Boolean).join(" · ");
    return (p.models || []).map(model => ({
      value: (p.text_only ? p.id : "model/" + p.id) + ":" + model,
      label: model, sub: source,
    }));
  });
}
