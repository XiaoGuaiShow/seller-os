import ReportHistory, { toggleHistory } from "../../components/ReportHistory";
import MarketplacePicker from "../../components/MarketplacePicker";
import { Button, MetaItem, Notice, PageHeader, Segmented } from "../../components/ds";
import Icon from "../../components/Icon";
import { useEffect, useRef, useState } from "react";
import {
  fetchHistory,
  saveHistoryEntry,
  deleteHistoryEntry,
  clearHistory as apiClearHistory,
  type HistoryEntry,
} from "../../api/market";
import { MarkdownReport, markdownToCsv, marketReportHtml, relativeTime, triggerDownload } from "../../lib/reportFormat";
import { FLAG_URL, MARKETPLACES } from "../../lib/marketplaces";
import { getDataSource, setDataSource, dataSourceMeta, useDataSources, type DataSourceId } from "../../lib/dataSource";
import DataSourcePicker from "../../components/DataSourcePicker";
import { AgentPicker, useInsightOptions } from "../../components/insight/AnalysisPickers";
import { useAllSources } from "../../components/CrossCheck";
import { allSourcesChoice } from "../../lib/sourceScope";
import type { ReportMode } from "../../api/reportStream";
import { ReportStatus, useReportStream } from "./ReportStream";
import DeepAnalysisPanel from "../../components/DeepAnalysisPanel";
import {
  insightDelete, insightError, insightJobs, insightKinds, insightStart, type InsightJob, type InsightJobMeta,
} from "../../api/insight";
import JobView from "./insight/JobView";

// Local display shape — uses camelCase; converted from the snake_case API type.
interface LocalHistoryEntry {
  id: string;
  mode: ReportMode;
  query: string;
  marketplace: string;
  provider: string;
  data_source: string;
  elapsedS: number;
  ts: number;
  report: string;
}

function toLocal(e: HistoryEntry): LocalHistoryEntry {
  return { ...e, elapsedS: e.elapsed_s };
}

// ── Deep-analysis panel ───────────────────────────────────────────────────────

const ANALYSIS_TYPES = [
  {
    id: "market",
    icon: "◈",
    label: "市场诊断",
    promptFn: (query: string, mkt: string, report: string) =>
      `以下是一份关于「${query}」（${mkt} 站）的亚马逊市场调研报告，请基于内容进行深度市场诊断：\n1. 整体市场机会评估（规模、趋势）\n2. 竞争格局解读（头部玩家、集中度）\n3. 差异化切入点建议\n4. 主要风险提示\n\n---\n${report}`,
  },
  {
    id: "asin",
    icon: "⬡",
    label: "ASIN 深析",
    promptFn: (query: string, mkt: string, report: string) =>
      `以下是一份关于「${query}」（${mkt} 站）的亚马逊市场调研报告，请基于内容进行 ASIN 深度分析：\n1. 头部 ASIN 产品特征与共性\n2. 用户评价中的痛点与亮点\n3. 产品差异化改进方向\n4. 具体选品建议\n\n---\n${report}`,
  },
  {
    id: "ads",
    icon: "▦",
    label: "广告策略",
    promptFn: (query: string, mkt: string, report: string) =>
      `以下是一份关于「${query}」（${mkt} 站）的亚马逊市场调研报告，请基于内容制定广告策略：\n1. 核心关键词布局（品类词、长尾词优先级）\n2. 竞品流量拦截策略（ASIN 精准投放）\n3. 竞价策略与预算分配建议\n4. 广告结构优化方案\n\n---\n${report}`,
  },
] as const;

const EXAMPLE_QUERIES: Record<ReportMode, string[]> = {
  keyword: ["wireless earbuds", "yoga mat", "air fryer", "led desk lamp"],
  asin: ["B08N5WRWNW", "B09G9FPHY6", "B07ZPKN6YR"],
};

export default function Market() {
  // 自动化报告里的「看这个词」带着 ?q= 进来：填好，点不点「开始」由人定（要花额度）
  const [linked] = useState(() => new URLSearchParams(window.location.search));
  const [mode, setMode] = useState<ReportMode>(linked.get("mode") === "asin" ? "asin" : "keyword");
  const [query, setQuery] = useState(linked.get("q") || "");
  const [marketplace, setMarketplace] = useState("US");
  const [pickedSource, setDataSourceState] = useState<DataSourceId>(getDataSource);
  const [agent, setAgent] = useState("");          // "" = 跟随全局智能体
  const agentOpts = useInsightOptions();
  // 数据源下拉第一项「全部已接的」（ADR-0072）：第一家能用的出报告，其余已接的一起核对核心数字；选某一家 = 只用它
  const all = useAllSources("market", mode);
  const sourceList = useDataSources();
  const firstReady = sourceList.map((s) => dataSourceMeta(s.id, "market")).find((m) => m.ready)?.id;
  const allChoice = allSourcesChoice(dataSourceMeta(firstReady ?? pickedSource, "market").name, all.usable.length);
  const allOn = all.on && allChoice.ready && !!firstReady;
  const dataSource: DataSourceId = allOn && firstReady ? firstReady : pickedSource;
  const changeDataSource = (id: DataSourceId) => { setDataSource(id); setDataSourceState(id); all.setOn(false); };
  const dsReady = dataSourceMeta(dataSource, "market").ready;
  const stream = useReportStream("market", dataSource);
  const { phase, provider, actualDataSource, actualSourceLabel, report, reportRef, elapsedS, liveTimer, isRunning } = stream;
  const [pickerOpen, setPickerOpen] = useState(false);
  const [copyLabel, setCopyLabel] = useState("复制");
  const [dlMenuOpen, setDlMenuOpen] = useState(false);
  const [historyOpen, setHistoryOpen] = useState(false);
  const [history, setHistory] = useState<LocalHistoryEntry[]>([]);
  // Sorftime 走统一报告任务（程序算数、AI 只解读，后台跑、落盘）：当前打开的任务 + 它的历史
  const [insightOn, setInsightOn] = useState(false);
  const [jobId, setJobId] = useState<string | null>(null);
  const [jobRunning, setJobRunning] = useState(false);
  const [jobHist, setJobHist] = useState<InsightJobMeta[]>([]);
  const viaInsight = insightOn && dataSource === "sorftime";

  const pickerRef = useRef<HTMLDivElement>(null);
  const dlMenuRef = useRef<HTMLDivElement>(null);

  // Close marketplace picker on outside click
  useEffect(() => {
    if (!pickerOpen) return;
    const handler = (e: MouseEvent) => {
      if (pickerRef.current && !pickerRef.current.contains(e.target as Node)) {
        setPickerOpen(false);
      }
    };
    document.addEventListener("mousedown", handler);
    return () => document.removeEventListener("mousedown", handler);
  }, [pickerOpen]);

  // Close download menu on outside click
  useEffect(() => {
    if (!dlMenuOpen) return;
    const handler = (e: MouseEvent) => {
      if (dlMenuRef.current && !dlMenuRef.current.contains(e.target as Node)) {
        setDlMenuOpen(false);
      }
    };
    document.addEventListener("mousedown", handler);
    return () => document.removeEventListener("mousedown", handler);
  }, [dlMenuOpen]);

  const handleSubmit = async () => {
    if (!query.trim() || isRunning) return;
    if (!dsReady) return;  // selected data source not wired yet — button is disabled
    // 「全部已接的」= 其余已接的几家一起核对核心数字；选了某一家 = 只用它（ADR-0072）
    const crossSources = allOn ? all.crossFor(dataSource) : [];
    if (viaInsight) {
      stream.reset();
      try {
        const meta = await insightStart(mode === "asin" ? "market_asin" : "market_keyword",
          { query: query.trim(), site: marketplace, cross_sources: crossSources, agent });
        setJobHist((prev) => [meta, ...prev.filter((x) => x.id !== meta.id)]);
        setJobRunning(true);
        setJobId(meta.id);
      } catch (e) {
        setJobId(null);
        stream.fail(insightError(e, "没能开始生成"));
      }
      return;
    }
    setJobId(null);
    await stream.start({
      mode, query: query.trim(), marketplace,
      data_source: dataSource, cross_sources: crossSources, agent,
    });
  };

  const handleCopy = () => {
    navigator.clipboard.writeText(report).then(() => {
      setCopyLabel("已复制");
      setTimeout(() => setCopyLabel("复制"), 2000);
    }).catch(() => {});
  };

  const stem = `market-${(query.trim() || "report").replace(/\s+/g, "-")}-${marketplace}`;

  const handleDownloadMd = () => {
    triggerDownload(report, `${stem}.md`, "text/markdown");
    setDlMenuOpen(false);
  };

  const handleDownloadCsv = () => {
    triggerDownload(markdownToCsv(report), `${stem}.csv`, "text/csv;charset=utf-8");
    setDlMenuOpen(false);
  };

  const handleDownloadHtml = () => {
    const html = marketReportHtml(report, query, marketplace, provider, elapsedS, actualSourceLabel);
    triggerDownload(html, `${stem}.html`, "text/html;charset=utf-8");
    setDlMenuOpen(false);
  };

  // ── History ───────────────────────────────────────────────────────────────
  // Load on mount; migrate any leftover localStorage entries on first run
  useEffect(() => {
    const LEGACY_KEY = "ops-market-history";
    fetchHistory().then(async (serverEntries) => {
      // One-time migration: upload localStorage entries not already on the server
      try {
        const raw = localStorage.getItem(LEGACY_KEY);
        if (raw) {
          const local: any[] = JSON.parse(raw);
          const serverIds = new Set(serverEntries.map((e) => e.id));
          const toMigrate = local.filter((e) => e.id && !serverIds.has(e.id));
          for (const e of toMigrate) {
            await saveHistoryEntry({
              id: e.id,
              mode: e.mode,
              query: e.query,
              marketplace: e.marketplace,
              provider: e.provider ?? "",
              data_source: e.data_source ?? "sorftime",
              elapsed_s: e.elapsedS ?? e.elapsed_s ?? 0,
              ts: e.ts,
              report: e.report ?? "",
            }).catch(() => {});
          }
          localStorage.removeItem(LEGACY_KEY);
          if (toMigrate.length > 0) {
            // Reload merged list from server
            return fetchHistory();
          }
        }
      } catch {}
      return serverEntries;
    }).then((entries) => setHistory(entries.map(toLocal))).catch(() => {});
  }, []);

  useEffect(() => {
    insightKinds().then((k) => setInsightOn(!!k.configured)).catch(() => {});
    insightJobs({ group: "market" }).then((list) => {
      setJobHist(list);
      // 上次离开时还在跑的那份：回来直接接着看进度（自动化带 ?q= 进来的不抢）
      const live = list.find((j) => j.status === "queued" || j.status === "running");
      if (live && !linked.get("q")) openJob(live);
    }).catch(() => {});
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const openJob = (j: InsightJobMeta) => {
    const p = j.params as { keyword?: string; asin?: string; site?: string };
    setMode(j.kind === "market_asin" ? "asin" : "keyword");
    setQuery(p.asin || p.keyword || "");
    if (p.site) setMarketplace(p.site);
    stream.reset();
    setJobRunning(j.status === "queued" || j.status === "running");
    setJobId(j.id);
    setHistoryOpen(false);
  };

  const onJobUpdate = (j: InsightJob) => {
    setJobRunning(j.status === "queued" || j.status === "running");
    setJobHist((prev) => prev.map((x) => (x.id === j.id
      ? { ...x, status: j.status, verdict: j.verdict, spent: j.spent, finished_at: j.finished_at, steps: j.steps } : x)));
  };

  // Save when a report finishes
  useEffect(() => {
    if (phase !== "done" || !report) return;
    const ts = Date.now();
    const apiEntry: HistoryEntry = {
      id: ts.toString(),
      mode, query, marketplace,
      provider, data_source: actualDataSource, elapsed_s: elapsedS ?? 0,
      ts, report,
    };
    saveHistoryEntry(apiEntry).catch(() => {});
    setHistory((prev) => [toLocal(apiEntry), ...prev].slice(0, 60));
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [phase]);

  const handleLoadHistory = (entry: LocalHistoryEntry) => {
    setJobId(null);
    setMode(entry.mode);
    setQuery(entry.query);
    setMarketplace(entry.marketplace);
    const loadedSource = (entry.data_source || "sorftime") as DataSourceId;
    setDataSource(loadedSource);
    setDataSourceState(loadedSource);
    stream.restore(entry, loadedSource);
    setHistoryOpen(false);
  };

  const handleDeleteHistory = (id: string, e: React.MouseEvent) => {
    e.stopPropagation();
    deleteHistoryEntry(id).catch(() => {});
    setHistory((prev) => prev.filter((h) => h.id !== id));
  };

  const handleClearHistory = () => {
    apiClearHistory().catch(() => {});
    setHistory([]);
    // 新报告逐份删（还在跑的留着，删了后台也停不下来）
    const done = jobHist.filter((j) => j.status !== "queued" && j.status !== "running");
    done.forEach((j) => { insightDelete(j.id).catch(() => {}); });
    setJobHist((prev) => prev.filter((j) => j.status === "queued" || j.status === "running"));
    if (jobId && done.some((j) => j.id === jobId)) setJobId(null);
  };

  const handleDeleteJob = (id: string, e: React.MouseEvent) => {
    e.stopPropagation();
    insightDelete(id).catch(() => {});
    setJobHist((prev) => prev.filter((j) => j.id !== id));
    if (jobId === id) setJobId(null);
  };

  // 抽屉里新报告和老记录按时间合成一列
  const merged: ({ k: "job"; ts: number; j: InsightJobMeta } | { k: "old"; ts: number; e: LocalHistoryEntry })[] = [
    ...jobHist.map((j) => ({ k: "job" as const, ts: new Date(j.created_at).getTime(), j })),
    ...history.map((e) => ({ k: "old" as const, ts: e.ts, e })),
  ].sort((a, b) => b.ts - a.ts);

  // 没打开报告、没在生成：历史直接摆在表单下面（ReportHistory）
  const idle = !jobId && !report && !isRunning;
  const currentMkt = MARKETPLACES.find((m) => m.code === marketplace)!;

  return (
    <div className="market-page mkx dsx-enter">
      <PageHeader title="市场调研"
        meta={isRunning ? <MetaItem tone="warn">生成中 · <span className="dsx-num">{liveTimer}s</span></MetaItem> : <MetaItem>一个关键词或 ASIN，出一份多维度的市场调研报告</MetaItem>}
        actions={<Button kind="ghost" icon="history" onClick={() => toggleHistory(idle, setHistoryOpen)}>历史{merged.length > 0 && <span className="dsx-num"> {merged.length}</span>}</Button>} />

      <section className="dsx-card mkx-hero">
        <div className="mkx-top">
          <Segmented<typeof mode> value={mode} onChange={(m) => { if (!isRunning) { setMode(m); setQuery(""); } }} options={[
            { value: "keyword", label: "关键词" }, { value: "asin", label: "ASIN" },
          ]} />
          <div className="mkx-src">
            <DataSourcePicker value={pickedSource} onChange={changeDataSource} disabled={isRunning} surface="market"
                              all={{ on: allOn, choice: allChoice, onPick: () => all.setOn(true) }} />
            <AgentPicker opts={agentOpts} value={agent} onChange={setAgent} />
            <MarketplacePicker value={marketplace} onChange={setMarketplace} options={MARKETPLACES} />
          </div>
        </div>
        <div className="mkx-row">
          <span className="dsx-search mkx-q">
            <Icon name="search" size={17} />
            <input
              value={query}
              onChange={(e) => setQuery(e.target.value)}
              onKeyDown={(e) => e.key === "Enter" && handleSubmit()}
              placeholder={mode === "keyword" ? "输入关键词，如 wireless earbuds" : "输入 ASIN，如 B08N5WRWNW"}
              disabled={isRunning}
              className="dsx-input"
            />
          </span>

          {isRunning ? (
            <Button kind="danger" onClick={stream.stop}>停止</Button>
          ) : (
            <>
              <Button kind="primary" onClick={handleSubmit} disabled={!query.trim() || !dsReady || (viaInsight && jobRunning)}
                      title={!dsReady ? `数据源「${dataSourceMeta(dataSource, "market").name}」当前不可用`
                        : viaInsight && jobRunning ? "上一份还在生成，等它跑完（或在下面停止）再开新的" : undefined}>生成报告</Button>
            </>
          )}
        </div>
        {phase === "idle" && !report && !jobId && (
          <div className="mkx-ex">
            <span>试试</span>
            {EXAMPLE_QUERIES[mode].map((ex) => (
              <button key={ex} onClick={() => setQuery(ex)}>{ex}</button>
            ))}
            
          </div>
        )}
        {!dsReady && (
          <Notice tone="warn">数据源「{dataSourceMeta(dataSource, "market").name}」当前不可用于市场调研：{dataSourceMeta(dataSource, "market").note || "请切换数据源"}。</Notice>
        )}
      </section>

      <ReportStatus stream={stream} />

      {jobId && (
        <JobView id={jobId} onUpdate={onJobUpdate}
                 askPrompt={(j) => `附件是一份市场调研报告「${j.title}」（数字都由程序从 Sorftime 算出）。请先读完，再回答我的问题：`} />
      )}

      {/* Report */}
      {!jobId && (report || phase === "synthesizing") && (
        <div className="market-report-wrap wb-enter">
          <div className="market-report-toolbar">
            <span className="market-report-meta">
              {phase === "done" && elapsedS !== null
                ? `数据：${actualSourceLabel} · AI：${provider} · ${elapsedS}s · ${query}`
                : phase === "synthesizing"
                  ? `${provider || "AI"} 生成中…`
                  : ""}
            </span>
            {report && (
              <div className="market-report-actions">
                <button onClick={handleCopy} className="market-btn market-btn-copy">
                  {copyLabel}
                </button>
                {/* Download dropdown */}
                <div className="market-dl-wrap" ref={dlMenuRef}>
                  <button
                    className="market-btn market-btn-copy market-btn-dl"
                    onClick={() => setDlMenuOpen((o) => !o)}
                  >
                    下载<span className="market-dl-arrow"><Icon name={dlMenuOpen ? "chev-up" : "chev-down"} size={14} /></span>
                  </button>
                  {dlMenuOpen && (
                    <div className="market-dl-menu">
                      <button className="market-dl-item" onClick={handleDownloadMd}>
                        <span className="market-dl-ext md">.md</span>
                        <span className="market-dl-label">Markdown 原文</span>
                      </button>
                      <button className="market-dl-item" onClick={handleDownloadCsv}>
                        <span className="market-dl-ext csv">.csv</span>
                        <span className="market-dl-label">表格数据</span>
                      </button>
                      <button className="market-dl-item" onClick={handleDownloadHtml}>
                        <span className="market-dl-ext html">.html</span>
                        <span className="market-dl-label">网页报告</span>
                      </button>
                    </div>
                  )}
                </div>
              </div>
            )}
          </div>
          <div ref={reportRef} className="market-report-body">
            {!report && phase === "synthesizing" ? (
              <div aria-busy="true" aria-live="polite">
                <div className="skeleton line lg" />
                <div className="skeleton line md" />
                <div className="skeleton line lg" />
                <div className="skeleton line sm" />
                <div className="skeleton line md" />
                <div className="skeleton line lg" />
              </div>
            ) : (
              <>
                <MarkdownReport text={report} />
                {phase === "synthesizing" && <span className="cursor-blink">▋</span>}
              </>
            )}
          </div>
        </div>
      )}


      {/* Deep analysis panel — visible after report is done */}
      {!jobId && phase === "done" && report && (
        <DeepAnalysisPanel types={ANALYSIS_TYPES} query={query} marketplace={marketplace} report={report} />
      )}

      {/* 历史：页面空着时摆在表单下面，看报告时收进右侧抽屉 */}
      <ReportHistory inline={idle} open={historyOpen} onClose={() => setHistoryOpen(false)}
                     onClear={merged.length ? handleClearHistory : undefined}>
        {merged.map((row) => {
              if (row.k === "job") {
                const j = row.j;
                const p = j.params as { keyword?: string; asin?: string; site?: string };
                const asin = j.kind === "market_asin";
                const live = j.status === "queued" || j.status === "running";
                return (
                  <div key={"j" + j.id} className={"market-history-item" + (j.id === jobId ? " is-on" : "")} onClick={() => openJob(j)}>
                    <div className="market-history-item-top">
                      <span className={"market-history-mode " + (asin ? "asin" : "keyword")}>{asin ? "ASIN" : "词"}</span>
                      <span className="market-history-item-query" title={p.asin || p.keyword}>{p.asin || p.keyword}</span>
                      {!live && (
                        <button className="market-history-item-del" onClick={(e) => handleDeleteJob(j.id, e)} title="删除" aria-label="删除">
                          <Icon name="x" size={13} />
                        </button>
                      )}
                    </div>
                    <div className="market-history-item-meta">
                      <span><img src={FLAG_URL(p.site || "US")} alt="" style={{width:16,height:12,verticalAlign:"middle"}} /> {p.site}</span>
                      <span>{live ? "生成中" : j.status === "done" ? (j.verdict?.label || "已完成") : j.status === "failed" ? "失败" : "已停止"}</span>
                      {j.spent > 0 && <span>{j.spent} 点</span>}
                      <span className="market-history-item-time">{relativeTime(row.ts)}</span>
                    </div>
                  </div>
                );
              }
              const entry = row.e;
              const mkt = MARKETPLACES.find((m) => m.code === entry.marketplace);
              return (
                <div
                  key={entry.id}
                  className="market-history-item"
                  onClick={() => handleLoadHistory(entry)}
                >
                  <div className="market-history-item-top">
                    <span className={"market-history-mode " + entry.mode}>
                      {entry.mode === "keyword" ? "词" : "ASIN"}
                    </span>
                    <span className="market-history-item-query" title={entry.query}>
                      {entry.query}
                    </span>
                    <button
                      className="market-history-item-del"
                      onClick={(e) => handleDeleteHistory(entry.id, e)}
                      title="删除" aria-label="删除"
                    >
                      <Icon name="x" size={13} />
                    </button>
                  </div>
                  <div className="market-history-item-meta">
                    <span><img src={FLAG_URL(mkt?.code || "US")} alt="" style={{width:16,height:12,verticalAlign:"middle"}} /> {entry.marketplace}</span>
                    {entry.provider && <span>{entry.provider}</span>}
                    <span>数据：{dataSourceMeta((entry.data_source || "sorftime") as DataSourceId, "market").name}</span>
                    {entry.elapsedS > 0 && <span>{entry.elapsedS}s</span>}
                    <span className="market-history-item-time">{relativeTime(entry.ts)}</span>
                  </div>
                </div>
              );
        })}
      </ReportHistory>
    </div>
  );
}
