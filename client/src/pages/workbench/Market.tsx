import ReportHistory, { toggleHistory } from "../../components/ReportHistory";
import MarketplacePicker from "../../components/MarketplacePicker";
import { Button, MetaItem, Notice, PageHeader, Segmented } from "../../components/ds";
import Icon from "../../components/Icon";
import { useEffect, useState } from "react";
import {
  fetchHistory,
  saveHistoryEntry,
  deleteHistoryEntry,
  clearHistory as apiClearHistory,
  type HistoryEntry,
} from "../../api/market";
import { MARKETPLACES } from "../../lib/marketplaces";
import { getDataSource, setDataSource, dataSourceMeta, useDataSources, type DataSourceId } from "../../lib/dataSource";
import DataSourcePicker from "../../components/DataSourcePicker";
import { AgentPicker, useInsightOptions } from "../../components/insight/AnalysisPickers";
import { useAllSources } from "../../components/CrossCheck";
import { allSourcesChoice } from "../../lib/sourceScope";
import type { ReportMode } from "../../api/reportStream";
import { isLiveJob, reportHistoryItems, ReportResult } from "./ReportPanels";
import { ReportStatus, useReportStream } from "./ReportStream";
import DeepAnalysisPanel from "../../components/DeepAnalysisPanel";
import {
  insightDelete, insightError, insightJobs, insightKinds, insightStart, type InsightJob, type InsightJobMeta,
} from "../../api/insight";
import JobView from "./insight/JobView";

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
  const { phase, provider, actualDataSource, report, elapsedS, liveTimer, isRunning } = stream;
  const [historyOpen, setHistoryOpen] = useState(false);
  const [history, setHistory] = useState<HistoryEntry[]>([]);
  // Sorftime 走统一报告任务（程序算数、AI 只解读，后台跑、落盘）：当前打开的任务 + 它的历史
  const [insightOn, setInsightOn] = useState(false);
  const [jobId, setJobId] = useState<string | null>(null);
  const [jobRunning, setJobRunning] = useState(false);
  const [jobHist, setJobHist] = useState<InsightJobMeta[]>([]);
  const viaInsight = insightOn && dataSource === "sorftime";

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
    }).then((entries) => {
      if (Array.isArray(entries) && entries.every(Boolean)) setHistory(entries);
    }).catch(() => {});
  }, []);

  useEffect(() => {
    insightKinds().then((k) => setInsightOn(!!k.configured)).catch(() => {});
    insightJobs({ group: "market" }).then((list) => {
      setJobHist(list);
      // 上次离开时还在跑的那份：回来直接接着看进度（自动化带 ?q= 进来的不抢）
      const live = list.find(isLiveJob);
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
    setJobRunning(isLiveJob(j));
    setJobId(j.id);
    setHistoryOpen(false);
  };

  const onJobUpdate = (j: InsightJob) => {
    setJobRunning(isLiveJob(j));
    setJobHist((prev) => prev.map((x) => (x.id === j.id
      ? { ...x, status: j.status, verdict: j.verdict, spent: j.spent, finished_at: j.finished_at, steps: j.steps } : x)));
  };

  useEffect(() => {
    if (!stream.shouldSave) return;
    const ts = Date.now();
    const apiEntry: HistoryEntry = {
      id: ts.toString(),
      mode, query, marketplace,
      provider, data_source: actualDataSource, elapsed_s: elapsedS ?? 0,
      ts, report,
    };
    saveHistoryEntry(apiEntry).catch(() => {});
    setHistory((prev) => [apiEntry, ...prev].slice(0, 60));
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [stream.shouldSave]);

  const handleLoadHistory = (entry: HistoryEntry) => {
    setJobId(null);
    setMode(entry.mode);
    setQuery(entry.query);
    setMarketplace(entry.marketplace);
    const loadedSource = (entry.data_source || "sorftime") as DataSourceId;
    setDataSource(loadedSource);
    setDataSourceState(loadedSource);
    stream.restore({ ...entry, elapsedS: entry.elapsed_s }, loadedSource);
    setHistoryOpen(false);
  };

  const handleDeleteHistory = (id: string) => {
    deleteHistoryEntry(id).catch(() => {});
    setHistory((prev) => prev.filter((h) => h.id !== id));
  };

  const handleClearHistory = () => {
    apiClearHistory().catch(() => {});
    setHistory([]);
    // 新报告逐份删（还在跑的留着，删了后台也停不下来）
    const done = jobHist.filter((j) => !isLiveJob(j));
    done.forEach((j) => { insightDelete(j.id).catch(() => {}); });
    setJobHist((prev) => prev.filter(isLiveJob));
    if (jobId && done.some((j) => j.id === jobId)) setJobId(null);
  };

  const handleDeleteJob = (id: string) => {
    insightDelete(id).catch(() => {});
    setJobHist((prev) => prev.filter((j) => j.id !== id));
    if (jobId === id) setJobId(null);
  };

  const items = reportHistoryItems({
    kind: stream.kind, jobId, jobs: jobHist, entries: history,
    openJob, openEntry: handleLoadHistory, deleteJob: handleDeleteJob, deleteEntry: handleDeleteHistory,
  });

  // 没打开报告、没在生成：历史直接摆在表单下面（ReportHistory）
  const idle = !jobId && !report && !isRunning;

  return (
    <div className="market-page mkx dsx-enter">
      <PageHeader title="市场调研"
        meta={isRunning ? <MetaItem tone="warn">生成中 · <span className="dsx-num">{liveTimer}s</span></MetaItem> : <MetaItem>一个关键词或 ASIN，出一份多维度的市场调研报告</MetaItem>}
        actions={<Button kind="ghost" icon="history" onClick={() => toggleHistory(idle, setHistoryOpen)}>历史{items.length > 0 && <span className="dsx-num"> {items.length}</span>}</Button>} />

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

      {!jobId && <ReportResult stream={stream} query={query} marketplace={marketplace} />}

      {/* Deep analysis panel — visible after report is done */}
      {!jobId && phase === "done" && report && (
        <DeepAnalysisPanel types={ANALYSIS_TYPES} query={query} marketplace={marketplace} report={report} />
      )}

      {/* 历史：页面空着时摆在表单下面，看报告时收进右侧抽屉 */}
      <ReportHistory inline={idle} open={historyOpen} onClose={() => setHistoryOpen(false)}
                     onClear={items.length ? handleClearHistory : undefined}>
        {items}
      </ReportHistory>
    </div>
  );
}
