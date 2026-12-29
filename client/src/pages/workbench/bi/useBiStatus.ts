import { useEffect, useState } from "react";
import { biStatus, type BiStatus } from "../../../api/bi";
import { errText } from "../../../lib/errText";

// 只读本地仓。后台可能在打开页面后才启动，也可能在切到别的标签页时跑完一轮。
export function useBiStatus(paused: boolean) {
  const [status, setStatus] = useState<BiStatus | null>(null);
  const [error, setError] = useState("");
  const [revision, setRevision] = useState(0);

  useEffect(() => {
    const refresh = () => setRevision(v => v + 1);
    window.addEventListener("seller-os:bi-connection", refresh);
    return () => window.removeEventListener("seller-os:bi-connection", refresh);
  }, []);

  useEffect(() => {
    if (paused) return;
    let timer: number | undefined;
    let request: AbortController | undefined;
    async function poll() {
      if (document.hidden || request) return;
      const current = new AbortController();
      request = current;
      let delay = 15000;
      try {
        const next = await biStatus(current.signal);
        if (current.signal.aborted) return;
        setStatus(next);
        setError("");
        delay = next.progress.running ? 5000 : 20000;
      } catch (e) {
        if (!current.signal.aborted) setError(errText(e, "暂时无法更新同步进度，稍后自动重试"));
      } finally {
        if (!current.signal.aborted) {
          request = undefined;
          timer = window.setTimeout(poll, delay);
        }
      }
    }
    function stop() {
      window.clearTimeout(timer);
      request?.abort();
      request = undefined;
    }
    function visibility() {
      if (document.hidden) stop();
      else void poll();
    }
    void poll();
    document.addEventListener("visibilitychange", visibility);
    return () => {
      stop();
      document.removeEventListener("visibilitychange", visibility);
    };
  }, [paused, revision]);

  // 手动启动或保存币种后立即核对。即使保存响应很快，React 合并了两次 paused 更新也能重新取数。
  function reload(progress?: BiStatus["progress"]) {
    setStatus((s) => s && progress ? { ...s, progress } : null);
    setRevision((n) => n + 1);
  }
  // done 也计入失败，必须重读完整度。即便错过了运行态，结束时间和仓库快照也能识别变化。
  const tick = status ? JSON.stringify([
    status.progress.started_at, status.progress.done, status.progress.finished_at,
    status.coverage.stores, status.coverage.rows, status.coverage.last_error?.synced_at,
    status.stores.map((s) => s.sid),
  ]) : "";
  return { status, error, tick, reload };
}
