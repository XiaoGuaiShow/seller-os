import { accountLocal } from "../../../lib/accountStorage";
/**
 * 轮次跑着的时候用户又说的话（追加指令）。
 *
 * 两条去处，界面上分得很清（用户必须知道自己那句话什么时候起作用）：
 *   · 这条会话此刻有活轮 → agent 收下，在两个工具步之间插进**当前这一轮**；
 *   · 没有活轮（老 agent、或这一轮刚好收尾了）→ 排队，本轮一结束就当下一轮发出去。
 *
 * `accepted` 才算送达，收到 agent 的 `injected` 事件（带同一个 id）才算真被读到。
 * 没被读到的，收尾时一律补发 —— 宁可晚一轮，也不能无声吞掉一句用户说过的话。
 *
 * 队列按会话落盘（关标签页 / 刷新之后还在）；**只恢复还没进 agent 的**。
 * 从 Console.tsx 拆出（2026-12-09）。
 */
import { useCallback, useEffect, useState } from "react";
import { ivyeaChatInject } from "../../../api/ivyeaAgent";
import { errText } from "../../../lib/errText";
import { QUEUE_KEY, uid, type QueuedFollowUp, type Turn } from "../consoleModel";
import { leftoverFollowUps, mergeRestoredQueue } from "./derive";
import type { Notify } from "./useConsoleCatalog";

export function useFollowUpQueue(opts: {
  sessionId: string;
  busy: boolean;
  turns: Turn[];
  ready: boolean;
  send: (text: string, onDispatch: () => void) => Promise<void> | void;
  notify: Notify;
}) {
  const { sessionId, busy, turns, ready, send, notify } = opts;
  const key = sessionId ? QUEUE_KEY + ":" + sessionId : "";
  // 每次打开历史会话都会创建独立的组件。首帧直接恢复，避免写盘先清掉旧队列。
  // 尚无 id 的首轮只在本输入框内排队，收到 id 后再写入对应的会话。
  const [queue, setQueue] = useState<QueuedFollowUp[]>(() => {
    if (!key) return [];
    try { return mergeRestoredQueue([], JSON.parse(accountLocal.getItem(key) || "[]"), uid); }
    catch { return []; }
  });

  const followUp = useCallback(async (raw: string) => {
    const text = raw.trim();
    if (!text) return;
    const id = uid();
    setQueue((q) => [...q, { id, text, state: "sending" }]);
    if (!sessionId) {
      setQueue((q) => q.map((it) => (it.id === id ? { ...it, state: "queued" } : it)));
      return;
    }
    try {
      const out = await ivyeaChatInject({ session_id: sessionId, text });
      setQueue((q) => q.map((it) => (it.id === id
        ? (out?.accepted
            ? { ...it, state: "injected" as const, agentId: String(out?.item?.id || "") }
            : { ...it, state: "queued" as const })
        : it)));
      if (!out?.accepted && out?.reason && out.reason !== "no_live_turn") {
        notify("warn", `这句话没能插进当前这一轮（${out.reason}），已排到下一轮。`);
      }
    } catch (e: any) {
      // 送不进去不等于这句话作废 —— 排队，本轮结束后照发。
      setQueue((q) => q.map((it) => (it.id === id ? { ...it, state: "queued" } : it)));
      notify("warn", errText(e, "追加指令没送进这一轮，已排到下一轮"));
    }
  }, [sessionId, notify]);

  // 一轮结束：没被这一轮读到的追加指令当成下一轮发出去。
  useEffect(() => {
    if (!ready || busy || !queue.length || queue.some(q => q.state === "sending")) return;
    const leftovers = leftoverFollowUps(queue, turns);
    if (!leftovers.length) { setQueue([]); return; }
    // 输入校验没通过时保留原队列。只移除这次确实开始发送的那一批。
    void send(leftovers.map(q => q.text).join("\n"), () => {
      setQueue(cur => cur.filter(item => !queue.includes(item)));
    });
  }, [busy, ready, queue, turns, send]);

  useEffect(() => {
    if (!key) return;
    try {
      // 已经被这一轮收下的（injected）属于那一轮，不进待发盘 —— 留着的话刷新之后会再发一遍。
      const keep = queue.filter((q) => q.state !== "injected");
      if (keep.length) accountLocal.setItem(key, JSON.stringify(keep));
      else accountLocal.removeItem(key);
    } catch { /* 存不下就退回内存态 */ }
  }, [queue, key]);

  const remove = useCallback((id: string) => setQueue((q) => q.filter((it) => it.id !== id)), []);
  /** 停掉这一轮时一并作废排着的追加指令；返回作废了几条。 */
  const clear = useCallback(() => { const n = queue.length; setQueue([]); return n; }, [queue.length]);

  return { queue, followUp, remove, clear };
}
