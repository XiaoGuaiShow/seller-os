import { useState } from "react";
import {
  biPreview, biSync, type BiCoverage, type BiFilter, type BiPreview, type BiStatus, type BiStore,
  type StoreDay, type SyncMode,
} from "../../../api/bi";
import { Button, Card, Notice, Segmented } from "../../../components/ds";
import { errText } from "../../../lib/errText";
import "./syncScope.css";

const states = {
  missing: "尚未同步", complete: "完整", failed: "失败", retained: "沿用上次成功数据", other_currency: "币种不符",
};

function DayList({ days, stores, preview = false }: { days: StoreDay[]; stores: BiStore[]; preview?: boolean }) {
  const names = new Map(stores.map((s) => [s.sid, s.name]));
  return (
    <div className="bi-day-list">
      <table className="dsx-table">
        <thead><tr><th>店铺</th><th>业务日</th><th>本地状态</th><th>币种</th><th>上次成功（本机时间）</th>
          {preview && <th>本次计划</th>}</tr></thead>
        <tbody>{days.map((d) => (
          <tr key={d.sid + "/" + d.day}>
            <td>{names.get(d.sid)} #{d.sid}</td><td>{d.day}</td>
            <td>{d.error ? <details><summary>{states[d.state]}</summary>{d.error}</details> : states[d.state]}</td>
            <td>{d.currency || "—"}</td>
            <td>{d.last_success ? new Date(d.last_success * 1000).toLocaleString() : "—"}</td>
            {preview && <td>{d.read ? (d.last_success ? "重新读取" : "补齐") : "跳过"}</td>}
          </tr>
        ))}</tbody>
      </table>
    </div>
  );
}

export function CoverageNotice({ coverage, stores }: { coverage: BiCoverage; stores: BiStore[] }) {
  if (!coverage) return null;
  const { reason, days, previous_gaps: gaps, complete, total } = coverage;
  const missing = days.filter((d) => d.state !== "complete");
  const affected = new Set(missing.map((d) => d.sid));
  return (
    <div className="bi-coverage">
      {reason && <Notice tone="warn">{reason}{affected.size > 0 && <> · 缺口涉及
        {[...affected].map((sid) => stores.find((s) => s.sid === sid)?.name || "#" + sid).join("、")}</>}</Notice>}
      {total > 0 && <details>
        <summary>本期完整 {complete}/{total} 个店铺日 · 查看逐日状态{gaps.length ? "与上期缺口" : ""}</summary>
        <DayList days={days} stores={stores} />
        {!!gaps.length && <><strong>上期缺口</strong><DayList days={gaps} stores={stores} /></>}
      </details>}
    </div>
  );
}

export function SyncScope({ status, filter, onStart }: {
  status: BiStatus; filter: BiFilter; onStart: (progress: BiStatus["progress"]) => void;
}) {
  const [mode, setMode] = useState<SyncMode>("missing");
  const [preview, setPreview] = useState<BiPreview | null>(null);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const p = status.progress;
  const selected = status.stores.filter((s) => filter.sids.includes(s.sid));
  const verified = selected.length === filter.sids.length && selected.every((s) => s.verified);
  const issue = status.catalog_error || (!filter.sids.length ? "请选择要同步的店铺。全部店铺仅用于查看本地历史。" :
    !verified ? "所选店铺含未核验的历史记录，请重新选店或核验目录。" : "");
  const failed = p.failed?.length ?? 0;
  const same = p.scope && p.scope.start === filter.start && p.scope.end === filter.end &&
    p.scope.currency === status.currency && p.scope.sids.length === filter.sids.length &&
    filter.sids.every((sid) => p.scope?.sids.includes(sid));
  const retry = same && failed > 0;
  async function submit() {
    setError(""); setBusy(true);
    try {
      if (preview) {
        const { progress } = await biSync(preview);
        setPreview(null);
        onStart(progress);
      } else {
        setPreview(await biPreview(filter, mode));
      }
    } catch (e) {
      setPreview(null);
      setError(errText(e, "无法同步，请检查范围后重试"));
    } finally { setBusy(false); }
  }
  const read = preview?.days.filter((d) => d.read) ?? [];
  const again = read.filter((d) => d.last_success).length;
  return (
    <Card title="同步所选范围" desc={status.enabled ? "自动同步已单独开启，沿用原设置" : "仅按确认范围读取，不开启自动同步"}>
      <div className="bi-scope">
        {p.running ? <Notice>正在执行{p.scope ? "手动" : "定时"}同步 · {p.done}/{p.total} 个店铺日，结束后可重新预览</Notice>
          : <>
            {same && <Notice tone={failed || p.last_error ? "warn" : "good"}>
              上轮成功 {p.done - failed} · 失败 {failed}（保留旧值 {p.retained?.length ?? 0}） · 未执行 {p.total - p.done}
              {p.last_error && <> · {p.last_error}</>}
            </Notice>}
            {same && !!p.unattempted?.length && <details>
              <summary>查看未执行的店铺日</summary>
              {p.unattempted.map(([sid, day]) => <div key={sid + day}>#{sid} · {day}</div>)}
            </details>}
            {issue ? <Notice>{issue}</Notice> : <>
              <div className="bi-scope-actions">
                <Segmented<SyncMode> value={mode} onChange={(m) => { if (busy) return; setMode(m); setPreview(null); setError(""); }}
                  options={[{ value: "missing", label: "补齐缺失" }, { value: "refresh", label: "重新同步所选范围" },
                    ...(retry ? [{ value: "retry" as const, label: "重试失败项" }] : [])]} />
                {!preview && <Button kind="primary" disabled={busy} onClick={submit}>预览同步范围</Button>}
              </div>
              {preview && <>
                <strong>{preview.stores[0].erp_account_name} · {preview.stores[0].country} · {preview.stores.length} 家店 · {preview.scope.start} 至 {preview.scope.end} · {preview.days.length} 个店铺日</strong>
                <div>{preview.stores.map((s) => s.name + "（SID " + s.real_sid + "）").join("、")} · {preview.stores[0].tz} · 折算 {preview.scope.currency}</div>
                <div>已完整 {preview.days.filter((d) => d.state === "complete").length} · 本次补齐 {read.length - again} · 重新读取 {again} · 跳过 {preview.days.length - read.length}</div>
                <DayList days={preview.days} stores={preview.stores} preview />
                <div className="bi-scope-actions">
                  {preview.total > 0 ? <Button kind="primary" disabled={busy} onClick={submit}>确认同步 {preview.total} 个店铺日</Button> :
                    <strong>所选范围无需取数</strong>}
                  <Button disabled={busy} onClick={() => setPreview(null)}>取消预览</Button>
                </div>
              </>}
            </>}
            {error && <Notice tone="bad">{error}</Notice>}
          </>}
      </div>
    </Card>
  );
}
