/** 多账号的数据和动作：AI 用量与账号里的账号区、悬浮球小卡里的「切到…」，用的是同一份。
 *  只读后端缓存（60 秒拉一次）；接口只给管理员，不是管理员（403）就整块不露面。 */
import { useCallback, useState } from "react";
import {
  getAccounts, refreshAccounts, saveAccountSettings, setTerminalHook, switchAccount,
  type AccountSettingsBody, type AccountsView,
} from "../../api/accounts";
import { errText } from "../../lib/errText";
import { useQuotaCache, type ReadError } from "./useQuotaCache";

export interface AccountsState {
  view: AccountsView | null;
  /** 接口不给看（不是管理员 / 老后端没有这个接口） */
  hidden: boolean;
  readError: ReadError;
  err: string;
  /** 正在做的事：refresh / switch:<账号编号> */
  busy: string;
  refresh: () => Promise<void>;
  switchTo: (provider: string, id: string) => Promise<AccountsView | null>;
  saveSettings: (body: AccountSettingsBody) => Promise<boolean>;
  /** 终端会话撞上限也自动接着做：装 / 卸那一家的钩子 */
  setHook: (provider: string, on: boolean) => Promise<boolean>;
  setView: (v: AccountsView) => void;
  setErr: (s: string) => void;
}

export function useAccounts(enabled = true): AccountsState {
  const { view, setView, hidden, readError } = useQuotaCache(getAccounts, enabled, true);
  const [err, setErr] = useState("");
  const [busy, setBusy] = useState("");

  const refresh = useCallback(async () => {
    setBusy("refresh"); setErr("");
    try { setView(await refreshAccounts()); } catch (e) { setErr(errText(e)); } finally { setBusy(""); }
  }, [setView]);

  const switchTo = useCallback(async (provider: string, id: string) => {
    setBusy("switch:" + id); setErr("");
    try { const v = await switchAccount(provider, id); setView(v); return v; }
    catch (e) { setErr(errText(e)); return null; }
    finally { setBusy(""); }
  }, [setView]);

  const saveSettings = useCallback(async (body: AccountSettingsBody) => {
    try { setView(await saveAccountSettings(body)); setErr(""); return true; } catch (e) { setErr(errText(e)); return false; }
  }, [setView]);

  const setHook = useCallback(async (provider: string, on: boolean) => {
    try { setView(await setTerminalHook(provider, on)); setErr(""); return true; } catch (e) { setErr(errText(e)); return false; }
  }, [setView]);

  return { view, hidden, readError, err, busy, refresh, switchTo, saveSettings, setHook, setView, setErr };
}
