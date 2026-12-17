import { isAxiosError } from "axios";
import { useCallback, useEffect, useRef, useState } from "react";
import { isCloudflareGatewayError } from "../../api/client";
import { errText } from "../../lib/errText";

const POLL_MS = 60_000;
const RETRY_MS = 6_000;
export type ReadError = "network" | { message: string } | null;

function isInterrupted(error: unknown) {
  if (!isAxiosError(error)) return false;
  if (error.response) return isCloudflareGatewayError(error.response);
  return error.code === "ERR_NETWORK" || error.code === "ECONNABORTED" || error.code === "ETIMEDOUT";
}

/** 只轮询账号和额度的缓存 GET。手动刷新、切号等操作由调用方单独处理。 */
export function useQuotaCache<T>(read: () => Promise<T>, enabled: boolean, adminOnly = false) {
  const [view, setData] = useState<T | null>(null);
  const [hidden, setHidden] = useState(false);
  const [readError, setReadError] = useState<ReadError>(null);
  const request = useRef(0);

  // 切号或保存返回的新数据优先于之前发出的读取请求。
  const setView = useCallback((next: T) => {
    request.current++;
    setData(next);
    setReadError(null);
  }, []);

  const load = useCallback(async () => {
    const id = ++request.current;
    try {
      const next = await read();
      if (id !== request.current) return;
      setView(next);
      setHidden(false);
    } catch (e) {
      if (id !== request.current) return;
      const status = isAxiosError(e) ? e.response?.status : undefined;
      if (status === 401 || status === 403 || (adminOnly && status === 404)) {
        setData(null);
        if (adminOnly) {
          setHidden(true);
          setReadError(null);
          return;
        }
      }
      setReadError(isInterrupted(e) ? "network" : { message: errText(e) });
    }
  }, [read, adminOnly, setView]);

  useEffect(() => {
    if (!enabled) return;
    void load();
    const poll = window.setInterval(load, POLL_MS);
    return () => { window.clearInterval(poll); request.current++; };
  }, [enabled, load]);

  // 同一段中断只补读一次。仍失败就等正常轮询，浏览器恢复联网时可提前读。
  const interrupted = readError === "network";
  useEffect(() => {
    if (!enabled || !interrupted) return;
    const retry = window.setTimeout(load, RETRY_MS);
    const online = () => { window.clearTimeout(retry); void load(); };
    window.addEventListener("online", online);
    return () => { window.clearTimeout(retry); window.removeEventListener("online", online); };
  }, [enabled, interrupted, load]);

  return { view, setView, load, hidden, readError: hidden ? null : readError };
}
