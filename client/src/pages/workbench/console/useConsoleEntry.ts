/**
 * 任务台从外面进来的几条路：侧边栏「新建任务」、悬浮球的「新会话」、别的板块带着 ?q= / ?skill= 预填、
 * 以及要打开哪条历史会话（页面模式看地址栏，嵌入模式听外壳）。
 * 从 Console.tsx 拆出（2026-12-09 解耦复查）。
 */
import { useCallback, useEffect, useState } from "react";
import type { Location, NavigateFunction } from "react-router-dom";
import type { ComposerValue } from "../../../components/console/Composer";
import { CONSOLE_NEW_EVENT } from "../../../lib/navRegistry";

export function useConsoleEntry(opts: {
  embedded: boolean;
  /** 嵌入模式下要打开的历史会话（外壳的历史列表选中的那条） */
  embedSession: string;
  /** 数字一变就开新会话（嵌入模式专用） */
  resetSignal: number;
  onSessionChange?: (id: string) => void;
  location: Location;
  navigate: NavigateFunction;
}) {
  const { embedded, embedSession, resetSignal, onSessionChange, location, navigate } = opts;
  const urlSession = embedded ? embedSession : (new URLSearchParams(location.search).get("session") || "");

  // 新任务首次收到 id 时仍是原来的输入框和流。只有真正换会话才换整套会话状态。
  const [draft, setDraft] = useState<{ version: number; id?: string; model?: string; reset: number }>(
    { version: 0, reset: resetSignal });
  const draftKey = "draft:" + draft.version;
  const viewKey = urlSession && (urlSession !== draft.id || resetSignal !== draft.reset) ? "history:" + urlSession : draftKey;
  const newTask = useCallback((model?: string) => {
    setDraft(d => ({ version: d.version + 1, reset: resetSignal, model }));
    if (embedded) onSessionChange?.("");
    else if (window.location.search) navigate("/console", { replace: true });
  }, [embedded, onSessionChange, navigate, resetSignal]);

  useEffect(() => {
    const handler = () => newTask();
    // 嵌入模式**不听这个全局事件**：它是侧边栏「新建任务」按下时广播的，说的是
    // "页面那一份开一轮新的"。两份都听，就会出现"在悬浮球里点新会话，页面上正跑着
    // 的那轮也被清掉"这种互相干扰。嵌入模式改用 resetSignal（点对点）。
    if (!embedded) window.addEventListener(CONSOLE_NEW_EVENT, handler);
    return () => window.removeEventListener(CONSOLE_NEW_EVENT, handler);
  }, [newTask, embedded]);

  /**
   * 新会话的 id 定下来了。此前只存进内存 state，没进网址：切换页面再切回时组件重建，
   * 找不到该恢复哪条会话，界面回空白 —— 用户会以为指令没发出去，然后把同一句话再打一遍
   * （真实投诉就是这么来的）。同步写进 URL，让「新建会话」和「点历史会话」走同一套恢复逻辑。
   *
   * replace 不污染后退历史；读的是 window.location 而不是渲染闭包里的 urlSession ——
   * 这个回调活在流里，闭包是发消息那一刻的旧值。
   */
  const onNewSessionId = useCallback((id: string) => {
    if (!urlSession) setDraft(d => ({ version: d.version, id, reset: resetSignal }));
    if (embedded) onSessionChange?.(id);
    else if (new URLSearchParams(window.location.search).get("session") !== id) {
      navigate(`/console?session=${encodeURIComponent(id)}`, { replace: true });
    }
  }, [embedded, onSessionChange, navigate, urlSession, resetSignal]);

  return { urlSession, onNewSessionId, newTask, key: resetSignal + ":" + viewKey,
           initialModel: !urlSession && draft.reset === resetSignal ? draft.model : undefined };
}

/** 从别的板块带过来的预填，只在进入会话时应用。 */
export function useConsolePrefill(embedded: boolean, location: Location, navigate: NavigateFunction,
                                  setComposer: React.Dispatch<React.SetStateAction<ComposerValue>>) {
  useEffect(() => {
    if (embedded) return;
    const sp = new URLSearchParams(location.search);
    const q = sp.get("q");
    const skill = sp.get("skill");
    if (!q && !skill) return;
    setComposer((c) => ({ ...c, ...(q ? { text: q } : {}), ...(skill ? { skill } : {}) }));
    navigate("/console" + (sp.get("session") ? `?session=${encodeURIComponent(sp.get("session")!)}` : ""),
             { replace: true });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);
}
