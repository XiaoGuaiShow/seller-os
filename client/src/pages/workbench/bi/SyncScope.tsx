import { useState } from "react";
import {
  biPreview, biSync, type BiCoverage, type BiFilter, type BiPreview, type BiStatus, type BiStore,
  type StoreDay, type SyncMode,
} from "../../../api/bi";
import { Button, Notice, Segmented } from "../../../components/ds";
import { errText } from "../../../lib/errText";
import "./syncScope.css";

const states = {
  missing: "尚未同步", complete: "完整", failed: "失败", retained: "沿用上次成功数据", other_currency: "币种不符",
};

function PreviewDays({ days, stores }: { days: StoreDay[]; stores: BiStore[] }) {
  const names = new Map(stores.map((s) => [s.sid, s.name]));
  return (
    <div className="bi-day-list">
      <table className="dsx-table">
        <thead><tr><th>店铺</th><th>业务日</th><th>数据状态</th><th>本次计划</th></tr></thead>
        <tbody>{days.map((d) => (
          <tr key={d.sid + "/" + d.day}>
            <td>{names.get(d.sid)} #{d.sid}</td><td>{d.day}</td>
            <td>{d.error ? <details><summary>{states[d.state]}</summary>{d.error}</details> : states[d.state]}</td>
            <td>{d.read ? (d.last_success ? "重新读取" : "补齐") : "跳过"}</td>
          </tr>
        ))}</tbody>
      </table>
    </div>
  );
}

export function syncLabel(status: BiStatus) {
  const currency = status.currency === "USD" ? "美元" : "人民币";
  if (status.connection.ok === false) return "领星连接异常，同步暂停";
  if (status.progress.running) return currency + "数据同步中";
  if (!status.lingxing_configured || !status.lingxing_enabled) return "领星数据源未启用";
  if (status.progress.last_error) return "上轮同步遇到问题";
  return status.enabled ? "等待自动同步" : "自动同步未开启";
}

function estimate({ started_at, done, total }: BiStatus["progress"]) {
  const elapsed = Date.now() / 1000 - started_at;
  if (total && done >= total) return "正在收尾";
  if (!done || !started_at || !Number.isFinite(elapsed) || elapsed <= 0) return "正在估算剩余时间";
  const seconds = elapsed * (total - done) / done;
  return seconds < 60 ? "预计本轮剩余不到 1 分钟" : `预计本轮还需约 ${Math.ceil(seconds / 60)} 分钟`;
}

// 完整度只看查询范围内各店的逐日状态。仓库的最晚日期不代表前面的日期已补齐。
function DateCoverage({ coverage }: { coverage: BiCoverage }) {
  const byDay = new Map<string, boolean>();
  for (const { day, state } of coverage.days) {
    if (day) byDay.set(day, byDay.get(day) !== false && state === "complete");
  }
  if (!byDay.size) return null;
  const dates = [...byDay.keys()].filter((d) => byDay.get(d)).sort();
  const last = dates.at(-1);
  return (
    <span className="bi-date-coverage" title={dates.length ? "已完整日期 " + dates.join("、") : undefined}>
      <span>已完整 {dates.length}/{byDay.size} 天</span>
      {last && <> · <span>最新完整日 <time dateTime={last}>{last}</time></span></>}
    </span>
  );
}

function SyncProgress({ status, coverage }: { status: BiStatus; coverage?: BiCoverage }) {
  const p = status.progress;
  const failed = p.failed?.length ?? 0;
  const percent = p.total > 0 ? Math.floor(100 * p.done / p.total) : null;
  return (
    <section className="bi-sync-progress" aria-label="同步进度">
      <div className="bi-sync-line" role="status">
        <strong>{p.trigger === "manual" ? "手动同步" : "自动同步"}{percent !== null && ` ${percent}%`}</strong>
        {p.total > 0 ? <span>本轮已处理 {p.done}/{p.total} 个店铺日</span> : <span>正在核对店铺和日期</span>}
        {failed > 0 && <span className="bi-sync-failed">成功 {p.done - failed} · 失败 {failed}</span>}
        <span className="bi-sync-eta">{estimate(p)}</span>
      </div>
      <progress aria-label="本轮已处理店铺日" value={p.total ? p.done : undefined} max={p.total || 1} />
      {coverage && <div className="bi-sync-line">
        {coverage.days.length > 0 && <span>所选范围 <DateCoverage coverage={coverage} /></span>}
        <span>{coverage.available ? "数据自动刷新" : "数据入库后自动刷新"}</span>
        {coverage.available > 0 && coverage.reason && <span>{coverage.reason}</span>}
      </div>}
    </section>
  );
}

export function CoverageNotice({ coverage, status }: { coverage: BiCoverage; status: BiStatus }) {
  const { stores, progress } = status;
  if (progress.running && status.connection.ok !== false) {
    return <SyncProgress status={status} coverage={coverage} />;
  }
  if (coverage?.reason && !coverage.available && status.enabled && status.lingxing_configured &&
      status.lingxing_enabled && status.connection.ok !== false && !progress.last_error &&
      !coverage.days.some((d) => d.state === "failed")) {
    return <section className="bi-sync-progress" role="status">
      <div className="bi-sync-line">
        <strong>所选范围尚无 {status.currency} 数据</strong>
        <DateCoverage coverage={coverage} />
      </div>
      <span>最近 {status.backfill_days} 天的数据会分批同步，入库后图表自动刷新。
        {coverage.days.some((d) => d.state === "other_currency") && "也可以切回原币种查看已有记录。"}
      </span>
    </section>;
  }
  if (!coverage?.reason) return null;
  const { reason, days, previous_gaps: gaps } = coverage;
  const missing = days.filter((d) => d.state !== "complete");
  const affected = [...new Set((missing.length ? missing : gaps).map((d) => d.sid))];
  const names = affected.slice(0, 2).map((sid) => stores.find((s) => s.sid === sid)?.name || "#" + sid);
  return (
    <Notice tone="warn">
      {progress.last_error && !progress.running && <>上轮同步异常{progress.total > 0 && <>，失败 {progress.failed?.length ?? 0} 个店铺日，未执行 {progress.total - progress.done} 个</>} · </>}
      {coverage.complete < coverage.total && <DateCoverage coverage={coverage} />}
      {reason}
      {names.length > 0 && <> · {names.join("、")}{affected.length > names.length && <>等 {affected.length} 家店</>}</>}
    </Notice>
  );
}

type ScopeProps = {
  status: BiStatus; filter: BiFilter; onStart: (progress: BiStatus["progress"]) => void;
};

export function SyncScope({ storePicker, ...props }: ScopeProps & { storePicker: React.ReactNode }) {
  const [busy, setBusy] = useState(false);
  const { status, filter } = props;
  // 换店时保留多选菜单和键盘焦点，仍按原来的范围键重置预览。请求中锁定选店。
  return (
    <div className="bi-sync-body">
      {!status.progress.running && storePicker && (
        <fieldset className="bi-sync-stores" disabled={busy} aria-label="选择店铺">
          <strong>选择店铺</strong>
          {storePicker}
          <span>与页头筛选同步</span>
        </fieldset>
      )}
      <ScopePreview key={JSON.stringify([filter, status.currency, status.progress.started_at])}
                    {...props} busy={busy} setBusy={setBusy} />
    </div>
  );
}

function ScopePreview({ status, filter, onStart, busy, setBusy }: ScopeProps & {
  busy: boolean; setBusy: (v: boolean) => void;
}) {
  const [mode, setMode] = useState<SyncMode>("missing");
  const [preview, setPreview] = useState<BiPreview | null>(null);
  const [error, setError] = useState("");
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
    <div className="bi-scope">
      {p.running ? <SyncProgress status={status} />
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
              <details>
                <summary>核对取数计划</summary>
                <PreviewDays days={preview.days} stores={preview.stores} />
              </details>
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
  );
}
