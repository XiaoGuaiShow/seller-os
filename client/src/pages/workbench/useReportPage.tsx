import { useEffect, useRef, useState } from "react";
import {
  insightDelete, insightError, insightJobs, insightKinds, insightStart, type InsightJob, type InsightJobMeta,
} from "../../api/insight";
import { HISTORY_LIMIT, importMarketHistory, reportHistory, type MarketEntry, type ReportEntry } from "../../api/reportHistory";
import { canImportLegacy, personalWorkspace } from "../../lib/accountStorage";
import type { ReportMode, ReportRequests } from "../../api/reportStream";
import { useAllSources } from "../../components/CrossCheck";
import { Button, Notice } from "../../components/ds";
import ReportHistory, { toggleHistory } from "../../components/ReportHistory";
import { dataSourceMeta, getDataSource, setDataSource, useDataSources, type DataSourceId } from "../../lib/dataSource";
import { allSourcesChoice } from "../../lib/sourceScope";
import { isLiveJob, reportHistoryItems } from "./ReportPanels";
import type { useReportStream } from "./ReportStream";

export function useReportSource(kind: keyof ReportRequests, mode: ReportMode) {
  const [picked, setPicked] = useState(getDataSource);
  const all = useAllSources(kind, mode);
  const first = useDataSources().map((s) => dataSourceMeta(s.id, kind)).find((m) => m.ready);
  const choice = allSourcesChoice((first ?? dataSourceMeta(picked, kind)).name, all.usable.length);
  const on = all.on && choice.ready && !!first;
  const id = on ? first.id : picked;

  function restore(source: DataSourceId) {
    setDataSource(source);
    setPicked(source);
  }

  return {
    id, meta: dataSourceMeta(id, kind), restore,
    // 选单源时不向其他服务发请求。回看旧报告不改「全部已接的」偏好。
    crossSources: on ? all.crossFor(id) : [],
    picker: {
      surface: kind, value: picked,
      onChange: (value: DataSourceId) => { restore(value); all.setOn(false); },
      all: personalWorkspace() ? undefined : { on, choice, onPick: () => all.setOn(true) },
    },
  };
}

type Stream = Omit<ReturnType<typeof useReportStream>, "start">;
type Fields = Pick<MarketEntry, "mode" | "query" | "marketplace"> & { price?: string; cost?: string };

export function useReportHistory(stream: Stream, fields: Fields, options: {
  resume: boolean;
  selectJob: (job: InsightJobMeta) => void;
  selectEntry: (entry: ReportEntry) => void;
}) {
  const { kind, report } = stream;
  const api = reportHistory(kind);
  const [open, setOpen] = useState(false);
  const [entries, setEntries] = useState<ReportEntry[]>([]);
  const [jobs, setJobs] = useState<InsightJobMeta[]>([]);
  const [jobId, setJobId] = useState<string | null>(null);
  const [configured, setConfigured] = useState(false);
  const [loadError, setLoadError] = useState("");
  const [deleteError, setDeleteError] = useState("");
  const [unsaved, setUnsaved] = useState<ReportEntry[]>([]);
  const [busy, setBusy] = useState(false);
  const [loadState, setLoadState] = useState<"pending" | "ready" | "failed">("pending");
  const interacted = useRef(false);
  const pending = useRef(false);

  // 同一次操作的连续点击可能早于按钮重新渲染。
  async function runOnce(action: () => Promise<void>) {
    if (pending.current) return;
    pending.current = true;
    setBusy(true);
    try {
      await action();
    } finally {
      pending.current = false;
      setBusy(false);
    }
  }

  function openJob(job: InsightJobMeta) {
    interacted.current = true;
    options.selectJob(job);
    stream.reset();
    setJobId(job.id);
    setOpen(false);
  }

  useEffect(() => {
    let active = true;
    async function load() {
      const rows = await api.list();
      if (!active) return;
      setEntries(rows);
      if (kind !== "market" || !canImportLegacy()) return;
      try {
        const result = await importMarketHistory(rows);
        if (!active) return;
        if (result.entries !== rows) setEntries(result.entries);
        if (result.pending) setLoadError("部分旧报告未确认导入，已保留在本浏览器。");
      } catch {
        if (active) setLoadError("旧报告导入未完成，本地记录已保留。请刷新后重试。");
        return false;
      }
    }
    insightKinds().then((r) => { if (active) setConfigured(!!r.configured); }).catch(() => {});
    const tasks = insightJobs({ group: kind }).then((list) => {
      if (!active) return;
      setJobs(list);
      const live = list.find(isLiveJob);
      if (live && options.resume && !interacted.current) openJob(live);
    });
    Promise.allSettled([load(), tasks]).then((results) => {
      if (!active) return;
      const failed = results.some((r) => r.status === "rejected" || r.value === false);
      if (failed) setLoadError((msg) => msg || "历史记录未完整加载，请刷新后重试。");
      setLoadState(failed ? "failed" : "ready");
    });
    return () => { active = false; };
  // 每页只加载一次，不随表单变化重新导入旧记录。
  }, [kind]);

  async function startJob(name: string, params: Record<string, unknown>) {
    interacted.current = true;
    stream.reset();
    try {
      const meta = await insightStart(name, params);
      setJobs((prev) => [meta, ...prev.filter((j) => j.id !== meta.id)]);
      setJobId(meta.id);
    } catch (error) {
      setJobId(null);
      stream.fail(insightError(error, "没能开始生成"));
    }
  }

  function onJobUpdate({ id, status, verdict, spent, finished_at, steps }: InsightJob) {
    setJobs((prev) => prev.map((j) => j.id === id ? { ...j, status, verdict, spent, finished_at, steps } : j));
  }

  async function save(entry: ReportEntry) {
    try {
      await api.save(entry);
      setEntries((prev) => [entry, ...prev.filter((e) => e.id !== entry.id)].sort((a, b) => b.ts - a.ts).slice(0, HISTORY_LIMIT));
      setUnsaved((prev) => prev.filter((e) => e.id !== entry.id));
    } catch {
      setUnsaved((prev) => prev.some((e) => e.id === entry.id) ? prev : [...prev, entry]);
    }
  }

  useEffect(() => {
    if (!stream.shouldSave) return;
    const ts = Date.now();
    void runOnce(() => save({
      ...fields, id: String(ts), ts, report, provider: stream.provider,
      data_source: stream.actualDataSource, elapsed_s: stream.elapsedS ?? 0,
    }));
    // 仅在生成完成时保存当时的参数和正文。重试复用原编号。
  }, [stream.shouldSave]);

  async function remove(target: "all" | { job: string } | { entry: string }) {
    setDeleteError("");
    const requests: Promise<void>[] = [];
    if (target === "all" || "entry" in target) {
      const id = target === "all" ? null : target.entry;
      requests.push(api.remove(id).then(() => {
        setEntries((prev) => id === null ? [] : prev.filter((e) => e.id !== id));
      }));
    }
    for (const { id } of jobs.filter((j) => !isLiveJob(j))) {
      if (target !== "all" && (!("job" in target) || target.job !== id)) continue;
      requests.push(insightDelete(id).then(() => {
        setJobs((prev) => prev.filter((j) => j.id !== id));
        setJobId((current) => current === id ? null : current);
      }));
    }
    const results = await Promise.allSettled(requests);
    if (results.some((r) => r.status === "rejected")) {
      setDeleteError(target === "all" ? "历史未全部清空，未确认删除的记录已保留。请重试。" : "未确认删除，记录已保留。请重试。");
    }
  }

  function closeJob() {
    interacted.current = true;
    setJobId(null);
  }

  const locked = loadState === "pending" || busy || stream.isRunning;
  const items = reportHistoryItems({
    kind, jobId, jobs, entries, openJob, locked,
    openEntry: (entry) => { closeJob(); options.selectEntry(entry); setOpen(false); },
    deleteJob: (job) => runOnce(() => remove({ job })),
    deleteEntry: (entry) => runOnce(() => remove({ entry })),
  });
  const idle = !jobId && !report && !stream.isRunning;
  const feedback = (
    <>
      {loadError && <Notice tone="warn">{loadError}</Notice>}
      {deleteError && <Notice tone="bad">{deleteError}</Notice>}
      {unsaved.map((entry) => (
        <Notice key={entry.id} tone="bad" action={
          <Button kind="ghost" disabled={locked} onClick={() => runOnce(() => save(entry))}>重试保存</Button>
        }>
          「{entry.query}」未确认保存。刷新或离开前请重试保存或下载报告。
        </Notice>
      ))}
    </>
  );
  return {
    jobId, jobRunning: jobs.some((j) => j.id === jobId && isLiveJob(j)),
    startJob: (name: string, params: Record<string, unknown>) => runOnce(() => startJob(name, params)),
    onJobUpdate, closeJob, configured, busy: locked,
    feedback: !open || idle ? feedback : null,
    toggle: <Button kind="ghost" icon="history" onClick={() => toggleHistory(idle, setOpen)}>
      历史{items.length > 0 && <span className="dsx-num"> {items.length}</span>}
    </Button>,
    panel: <ReportHistory inline={idle} open={open} onClose={() => setOpen(false)}
      feedback={open ? feedback : null}
      onClear={items.length && !locked && loadState === "ready" ? () => runOnce(() => remove("all")) : undefined}>{items}</ReportHistory>,
  };
}
