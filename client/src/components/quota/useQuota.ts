/** AI 额度的数据和动作：AI 用量与账号里的整块面板、悬浮球旁的小标，用的是同一份。
 *  只读后端缓存（便宜，60 秒拉一次）；真正去问各家命令行是后台 20–40 分钟一次，或者点「刷新」。 */
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { getQuota, refreshQuota, saveQuotaSettings, type QuotaProvider, type QuotaView } from "../../api/quota";
import { errText } from "../../lib/errText";
import { useQuotaCache, type ReadError } from "./useQuotaCache";

const HOST_CHANGED = "quota:host-changed";

/** 同页的仪表和悬浮卡共同接收已核实的结果。 */
export function hostQuotaChanged(view?: QuotaView) {
  window.dispatchEvent(new CustomEvent(HOST_CHANGED, { detail: view }));
}

export interface QuotaState {
  view: QuotaView | null;
  busy: boolean;
  readError: ReadError;
  err: string;
  refresh: () => Promise<void>;
  save: (body: { auto?: boolean; alert_pct?: number[] }) => Promise<boolean>;
  /** 只重读后端缓存（不起命令行）。切换账号后后端会自己重读当前账号，过几秒拉一下就是新数 */
  reload: () => void;
  /** 读到额度的几家，剩余最少的排前面 */
  live: QuotaProvider[];
  /** 仪表和悬浮小标的默认账号。 */
  defaultProvider: QuotaProvider | undefined;
  thresholds: number[];
}

export function useQuota(enabled = true): QuotaState {
  const { view, setView, load, readError } = useQuotaCache(getQuota, enabled);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState("");

  // 切换前开始的手动刷新或保存不应覆盖新账号。
  const generation = useRef(0);
  useEffect(() => {
    if (!enabled) return;
    const changed = (event: Event) => {
      generation.current++;
      const next = (event as CustomEvent<QuotaView>).detail;
      if (next) { setView(next); setErr(""); } else void load();
    };
    window.addEventListener(HOST_CHANGED, changed);
    return () => window.removeEventListener(HOST_CHANGED, changed);
  }, [load, enabled, setView]);

  const refresh = useCallback(async () => {
    const at = generation.current;
    setBusy(true); setErr("");
    try {
      const v = await refreshQuota();
      if (at !== generation.current) { void load(); return; }
      setView(v);
      if (v.cooldown) setErr(`刚刚刷新过，${Math.ceil(v.cooldown)} 秒后再试`);
    } catch (e) { setErr(errText(e)); } finally { setBusy(false); }
  }, [load, setView]);

  const save = useCallback(async (body: { auto?: boolean; alert_pct?: number[] }) => {
    const at = generation.current;
    try {
      const next = await saveQuotaSettings(body);
      if (at === generation.current) setView(next); else void load();
      setErr(""); return true;
    } catch (e) { setErr(errText(e)); return false; }
  }, [load, setView]);

  const live = useMemo(() => (view?.providers || [])
    .filter((p) => p.status === "ok" && p.windows.length)
    .sort((a, b) => (a.left_pct ?? 101) - (b.left_pct ?? 101)), [view]);

  // 从完整列表识别当前账号，切号后等待读数时也不能借用其他账号的额度。
  const current = view?.providers.find((p) => p.id.startsWith("orca:") && p.id.endsWith(":current"));
  const defaultProvider = current ?? live[0];
  const reload = useCallback(() => { void load(); }, [load]);

  return { view, busy, readError, err, refresh, save, reload, live, defaultProvider, thresholds: view?.thresholds || [20, 10, 5] };
}
