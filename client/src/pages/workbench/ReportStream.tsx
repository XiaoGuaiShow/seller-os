import { useEffect, useRef, useState } from "react";
import { streamReport, type ReportRequests, type SseEvent } from "../../api/reportStream";
import CrossProgress, { crossReducer, type CrossState } from "../../components/CrossProgress";
import Icon from "../../components/Icon";
import { dataSourceMeta, type DataSourceId } from "../../lib/dataSource";

type ReportKind = keyof ReportRequests;

interface ReportState {
  phase: "idle" | "collecting" | "synthesizing" | "done" | "error";
  fromHistory: boolean;
  progress: Extract<SseEvent, { type: "progress" }> | null;
  cross: CrossState | null;
  provider: string;
  attemptingProvider: string;
  actualDataSource: DataSourceId;
  actualSourceLabel: string;
  report: string;
  warnings: string[];
  elapsedS: number | null;
  errorMsg: string;
}

function initialState(kind: ReportKind, source: DataSourceId): ReportState {
  return {
    phase: "idle", fromHistory: false, progress: null, cross: null, provider: "", attemptingProvider: "",
    actualDataSource: source, actualSourceLabel: dataSourceMeta(source, kind).name,
    report: "", warnings: [], elapsedS: null, errorMsg: "",
  };
}

function applyEvent(state: ReportState, event: SseEvent): ReportState {
  switch (event?.type) {
    case "phase": return { ...state, phase: event.phase };
    case "progress": return { ...state, progress: event };
    case "crosscheck": return { ...state, cross: crossReducer(state.cross, event) };
    case "attempt": return { ...state, attemptingProvider: event.provider };
    case "source": return { ...state, actualDataSource: event.actual as DataSourceId, actualSourceLabel: event.label };
    case "token": return { ...state, provider: event.provider, report: state.report + event.text };
    case "warn": return { ...state, warnings: [...state.warnings, event.detail] };
    case "error": return { ...state, phase: "error", errorMsg: event.detail };
    case "done": return {
      ...state, phase: "done", provider: event.provider, elapsedS: event.elapsed_s,
      actualDataSource: (event.data_source || state.actualDataSource) as DataSourceId,
      actualSourceLabel: event.data_source_label || state.actualSourceLabel,
    };
    default: return state;
  }
}

function networkError(kind: ReportKind, actualSourceLabel: string) {
  return kind === "market"
    ? "与服务器的连接中断：可能是生成太久被反向代理掐断，也可能是服务在重启。已经跑完的那次会在历史记录里；没有就重跑一次。"
    : `与服务器的连接中断。常见原因：(1) AI 合成耗时过长被反代掐断；(2) ${actualSourceLabel} 暂不可用导致采集失败；(3) 服务端 502/503。请检查 SellerOS 服务日志，或稍后重试。`;
}

// 只管理直接生成的报告。后台任务、表单校验和历史持久化仍由各页面负责。
export function useReportStream<K extends ReportKind>(kind: K, dataSource: DataSourceId) {
  const [state, setState] = useState(() => initialState(kind, dataSource));
  const [liveTimer, setLiveTimer] = useState(0);
  const abortRef = useRef<AbortController | null>(null);
  const reportRef = useRef<HTMLDivElement>(null);
  const { phase, report } = state;
  const isRunning = phase === "collecting" || phase === "synthesizing";

  useEffect(() => {
    if (reportRef.current && phase === "synthesizing") {
      reportRef.current.scrollTop = reportRef.current.scrollHeight;
    }
  }, [report, phase]);

  useEffect(() => {
    if (!isRunning) return;
    const started = Date.now();
    setLiveTimer(0);
    const id = setInterval(() => setLiveTimer(Math.round((Date.now() - started) / 1000)), 1000);
    return () => clearInterval(id);
  }, [isRunning, phase]);

  function reset() {
    setState((s) => ({ ...s, phase: "idle", errorMsg: "", report: "", warnings: [] }));
  }

  function fail(errorMsg: string) {
    setState((s) => ({ ...s, phase: "error", errorMsg }));
  }

  function restore(entry: Pick<ReportState, "provider" | "elapsedS" | "report">, source: DataSourceId) {
    setState({
      ...initialState(kind, source), phase: "done", fromHistory: true,
      provider: entry.provider, elapsedS: entry.elapsedS, report: entry.report,
    });
  }

  function stop() {
    abortRef.current?.abort();
    setState((s) => ({ ...s, phase: "idle" }));
  }

  async function start(params: ReportRequests[K]) {
    abortRef.current?.abort();
    const ctrl = new AbortController();
    abortRef.current = ctrl;
    setState({ ...initialState(kind, dataSource), phase: "collecting" });
    try {
      await streamReport(kind, params, (event) => {
        if (!ctrl.signal.aborted) setState((s) => applyEvent(s, event));
      }, ctrl.signal);
    } catch (err) {
      if (ctrl.signal.aborted || (err instanceof Error && err.name === "AbortError")) return;
      const raw = err instanceof Error ? err.message : String(err);
      fail(/network error|Failed to fetch|TypeError/i.test(raw) ? networkError(kind, state.actualSourceLabel) : raw);
    }
  }

  // 回看和生成完成都显示成稿。只有新生成的非空报告需要写入历史。
  const shouldSave = phase === "done" && !state.fromHistory && !!report;
  return { ...state, kind, isRunning, shouldSave, liveTimer, reportRef, start, stop, reset, fail, restore };
}

type StatusProps = ReportState & { kind: ReportKind; isRunning: boolean; liveTimer: number };

export function ReportStatus({ stream }: { stream: StatusProps }) {
  const { kind, isRunning, phase, progress, actualSourceLabel, provider, report,
    cross, attemptingProvider, liveTimer, warnings, errorMsg } = stream;
  const progressPct = progress
    ? Math.round((progress.done / progress.total) * 100)
    : phase === "synthesizing" ? 100 : 15;

  return (
    <>
      {isRunning && (
        <div className="market-progress-wrap">
          <div className="market-progress-label">
            <span>
              {phase === "collecting"
                ? progress
                  ? `采集中 · ${progress.step}（${progress.done}/${progress.total}）`
                  : `连接 ${actualSourceLabel}…`
                : `AI 合成中${provider ? `（${provider}）` : ""}…`}
            </span>
            <span className="market-progress-pct">
              {progress ? `${progressPct}%` : phase === "synthesizing" ? "合成中" : ""}
            </span>
          </div>
          <div className="market-progress-bar">
            <div
              className={"market-progress-fill" + (phase === "synthesizing" ? " shimmer" : "")}
              style={{ width: `${progressPct}%` }}
            />
          </div>
          {cross && <CrossProgress state={cross} />}
          {/* 超过 20 秒还没出字时说明在等什么 */}
          {phase === "synthesizing" && !report && attemptingProvider && liveTimer >= 20 && (
            <div className="market-progress-hint">
              主脑正在写，整篇通常 2-6 分钟{kind === "market" && "（命中知识引证时只输出终稿，前面看不到字是正常的）"}。已等待 {liveTimer}s
            </div>
          )}
        </div>
      )}

      {warnings.length > 0 && (
        <div className="market-warnings">
          {warnings.map((w, i) => <div key={i} className="rf-warn-line"><Icon name="alert" size={14} />{w}</div>)}
        </div>
      )}

      {phase === "error" && (
        <div className="market-error">{errorMsg || "发生未知错误"}</div>
      )}
    </>
  );
}
