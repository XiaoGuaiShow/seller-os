import { useCallback, useEffect, useState } from "react";
import { biStatus, verifyBiCatalog, type BiStatus } from "../../api/bi";
import { errText } from "../../lib/errText";

/** 只读本人目录。过期时明确核验，不因渲染表单自动请求领星。 */
export function usePersonalStores(active = true) {
  const [status, setStatus] = useState<BiStatus>();
  const [busy, setBusy] = useState(active);
  const [error, setError] = useState("");
  const load = useCallback(async (verify: boolean, signal?: AbortSignal) => {
    setBusy(true);
    setError("");
    try {
      if (verify) await verifyBiCatalog();
      const next = await biStatus(signal);
      if (!signal?.aborted) setStatus(next);
    } catch (e) {
      if (!signal?.aborted) {
        setStatus(undefined);
        setError(errText(e, "未能核实店铺目录"));
      }
    } finally {
      if (!signal?.aborted) setBusy(false);
    }
  }, []);
  useEffect(() => {
    if (!active) return;
    const controller = new AbortController();
    void load(false, controller.signal);
    return () => controller.abort();
  }, [active, load]);
  const stores = status?.stores.filter((s) => s.verified) ?? [];
  return {
    status, stores, busy, error: error || status?.catalog_error,
    configured: status?.lingxing_configured && status.lingxing_enabled,
    verify: () => load(true),
  };
}
