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
} from "../../api/playbook";
import { getDataSource, setDataSource, dataSourceMeta, useDataSources, type DataSourceId } from "../../lib/dataSource";
import DataSourcePicker from "../../components/DataSourcePicker";
import { AgentPicker, useInsightOptions } from "../../components/insight/AnalysisPickers";
import { useAllSources } from "../../components/CrossCheck";
import { allSourcesChoice } from "../../lib/sourceScope";
import type { ReportMode } from "../../api/reportStream";
import { isLiveJob, reportHistoryItems, ReportResult } from "./ReportPanels";
import { ReportStatus, useReportStream } from "./ReportStream";
import { MARKETPLACES, currencyOf } from "../../lib/marketplaces";
import DeepAnalysisPanel, { type DeepAnalysisType } from "../../components/DeepAnalysisPanel";
import {
  insightDelete, insightError, insightJobs, insightKinds, insightStart, type InsightJob, type InsightJobMeta,
} from "../../api/insight";
import JobView from "./insight/JobView";

const EXAMPLE_QUERIES: Record<ReportMode, string[]> = {
  keyword: ["wireless earbuds", "yoga mat", "air fryer", "led desk lamp"],
  asin: ["B08N5WRWNW", "B09G9FPHY6", "B07ZPKN6YR"],
};

// Deep-analysis presets tailored to a 打法手册 (vs. market research).
const PLAYBOOK_ANALYSIS_TYPES: readonly DeepAnalysisType[] = [
  {
    id: "execute",
    icon: "▶",
    label: "落地执行",
    promptFn: (query, mkt, report) =>
      `以下是一份关于「${query}」（${mkt} 站）的亚马逊打法手册，请把它拆解成可直接落地的执行方案：\n1. 分阶段排期（备货/上架/广告开启/爬排名/旺季收割的时间线）\n2. 每阶段的具体动作清单与负责事项\n3. 关键检查点与达标指标（KPI）\n4. 预算与库存的分批投入建议\n\n---\n${report}`,
  },
  {
    id: "ads",
    icon: "▦",
    label: "广告细化",
    promptFn: (query, mkt, report) =>
      `以下是一份关于「${query}」（${mkt} 站）的亚马逊打法手册，请基于其广告策略进一步细化：\n1. 广告活动结构（SP/SB/SD 分层与命名）\n2. 关键词分组与匹配方式、初始竞价与每日预算\n3. 竞品 ASIN 精准拦截清单\n4. 否词与竞价的迭代规则（按 ACOS/出单表现）\n\n---\n${report}`,
  },
  {
    id: "risk",
    icon: "⚠",
    label: "风险推演",
    promptFn: (query, mkt, report) =>
      `以下是一份关于「${query}」（${mkt} 站）的亚马逊打法手册，请推演执行过程中的风险并给出应对：\n1. 主要风险点（库存/合规/竞争/广告成本失控等）\n2. 每个风险的预警信号与触发阈值\n3. 应对预案与止损动作\n4. 最坏情况下的退出/调整策略\n\n---\n${report}`,
  },
];

export default function Playbook() {
  const [mode, setMode] = useState<ReportMode>("keyword");
  const [query, setQuery] = useState("");
  const [price, setPrice] = useState("");
  const [cost, setCost] = useState("");
  const [marketplace, setMarketplace] = useState("US");
  const [pickedSource, setDataSourceState] = useState<DataSourceId>(getDataSource);
  const [agent, setAgent] = useState("");          // "" = 跟随全局智能体
  const agentOpts = useInsightOptions();
  // 数据源下拉第一项「全部已接的」（ADR-0072）：第一家能用的出报告，其余已接的一起核对核心数字；选某一家 = 只用它
  const all = useAllSources("playbook", mode);
  const sourceList = useDataSources();
  const firstReady = sourceList.map((s) => dataSourceMeta(s.id, "playbook")).find((m) => m.ready)?.id;
  const allChoice = allSourcesChoice(dataSourceMeta(firstReady ?? pickedSource, "playbook").name, all.usable.length);
  const allOn = all.on && allChoice.ready && !!firstReady;
  const dataSource: DataSourceId = allOn && firstReady ? firstReady : pickedSource;
  const changeDataSource = (id: DataSourceId) => { setDataSource(id); setDataSourceState(id); all.setOn(false); };
  const dsReady = dataSourceMeta(dataSource, "playbook").ready;
  const stream = useReportStream("playbook", dataSource);
  const { phase, provider, actualDataSource, report, elapsedS, liveTimer, isRunning } = stream;
  const [historyOpen, setHistoryOpen] = useState(false);
  const [history, setHistory] = useState<HistoryEntry[]>([]);
  // Sorftime 走统一报告任务：利润、ACoS、出价、预算全由程序按公式算（可在报告里逐行核对），AI 只解读
  const [insightOn, setInsightOn] = useState(false);
  const [jobId, setJobId] = useState<string | null>(null);
  const [jobRunning, setJobRunning] = useState(false);
  const [jobHist, setJobHist] = useState<InsightJobMeta[]>([]);
  const viaInsight = insightOn && dataSource === "sorftime";
  const cur = currencyOf(marketplace);
  // 新流程售价可不填（程序按对标竞品现价 / 主流价格带中位价算）；老流程（AI 直接写）仍然必填
  const priceOk = viaInsight ? (!price.trim() || Number(price) > 0) : !!price.trim();

  const handleSubmit = async () => {
    if (!query.trim() || !priceOk || isRunning) return;
    if (!dsReady) return;  // selected data source not wired yet — button is disabled
    // 「全部已接的」= 其余已接的几家一起核对核心数字；选了某一家 = 只用它（ADR-0072）。
    // 利润 / 出价仍只用出报告那一家算，交叉验证单列一节（以前新流程不做，用户在下拉里找不到「全部」以为没法比）
    const crossSources = allOn ? all.crossFor(dataSource) : [];
    if (viaInsight) {
      stream.reset();
      try {
        const meta = await insightStart("playbook", {
          mode, query: query.trim(), site: marketplace,
          price: price.trim() || null, cost: cost.trim() || null, agent, cross_sources: crossSources,
        });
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
      price: price.trim(), cost: cost.trim(),
      data_source: dataSource, cross_sources: crossSources, agent,
    });
  };

  // ── History ───────────────────────────────────────────────────────────────
  useEffect(() => {
    fetchHistory().then((entries) => {
      if (Array.isArray(entries) && entries.every(Boolean)) setHistory(entries);
    }).catch(() => {});
    insightKinds().then((k) => setInsightOn(!!k.configured)).catch(() => {});
    insightJobs({ group: "playbook" }).then((list) => {
      setJobHist(list);
      const live = list.find(isLiveJob);
      if (live) openJob(live);
    }).catch(() => {});
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const openJob = (j: InsightJobMeta) => {
    const p = j.params as { mode?: string; query?: string; site?: string; price?: number | null; cost?: number | null };
    setMode(p.mode === "asin" ? "asin" : "keyword");
    setQuery(p.query || "");
    if (p.site) setMarketplace(p.site);
    setPrice(p.price != null ? String(p.price) : "");
    setCost(p.cost != null ? String(p.cost) : "");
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
      mode, query, marketplace, price, cost,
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
    setPrice(entry.price);
    setCost(entry.cost);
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
      <PageHeader title="打法推荐"
        meta={isRunning ? <MetaItem tone="warn">生成中 · <span className="dsx-num">{liveTimer}s</span></MetaItem> : <MetaItem>{viaInsight ? "给一个产品，算清利润、广告打不打得平、每个词出多少价" : "给一个产品和目标售价，生成纯白帽的站内打法手册"}</MetaItem>}
        actions={<Button kind="ghost" icon="history" onClick={() => toggleHistory(idle, setHistoryOpen)}>历史{items.length > 0 && <span className="dsx-num"> {items.length}</span>}</Button>} />

      <section className="dsx-card mkx-hero">
        <div className="mkx-top">
          <Segmented<typeof mode> value={mode} onChange={(m) => { if (!isRunning) { setMode(m); setQuery(""); } }} options={[
            { value: "keyword", label: "产品名 / 类目词" }, { value: "asin", label: "竞品 ASIN" },
          ]} />
          <div className="mkx-src">
            <DataSourcePicker value={pickedSource} onChange={changeDataSource} disabled={isRunning} surface="playbook"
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
              placeholder={mode === "keyword" ? "产品名或类目词，如 wireless earbuds" : "竞品 ASIN，如 B08N5WRWNW"}
              disabled={isRunning}
              className="dsx-input"
            />
          </span>
          <label className="mkx-num"><span>目标售价</span><input
            value={price}
            onChange={(e) => setPrice(e.target.value)}
            onKeyDown={(e) => e.key === "Enter" && handleSubmit()}
            placeholder={`${cur} ${viaInsight ? "选填" : "必填"}`}
            inputMode="decimal"
            disabled={isRunning}
            className="dsx-input dsx-num"
            title={viaInsight
              ? `目标售价（${cur}，站点本币）。不填就按${mode === "asin" ? "这个竞品的现价" : "主流价格带的中位价"}算`
              : `目标售价（必填，${cur}，站点本币）`}
          /></label>
          <label className="mkx-num"><span>{viaInsight ? "采购+头程" : "单件成本"}</span><input
            value={cost}
            onChange={(e) => setCost(e.target.value)}
            onKeyDown={(e) => e.key === "Enter" && handleSubmit()}
            placeholder={`${cur} 选填`}
            inputMode="decimal"
            disabled={isRunning}
            className="dsx-input dsx-num"
            title={viaInsight
              ? `单件采购 + 头程（${cur}，站点本币；FBA 费和佣金程序另算，别加进来）。不填就按 1688 同款中位价 + FBA 费 ×0.4 估`
              : `单件成本估算（选填，${cur}：采购+头程+FBA，用于利润/ACOS 测算）`}
          /></label>
          {isRunning ? (
            <Button kind="danger" onClick={stream.stop}>停止</Button>
          ) : (
            <>
              <Button kind="primary" onClick={handleSubmit} disabled={!query.trim() || !priceOk || !dsReady || (viaInsight && jobRunning)}
                      title={!dsReady ? `数据源「${dataSourceMeta(dataSource, "playbook").name}」当前不可用`
                        : viaInsight && jobRunning ? "上一份还在生成，等它跑完（或在下面停止）再开新的" : undefined}>生成打法</Button>
            </>
          )}
        </div>
        {phase === "idle" && !report && !jobId && (
          <div className="mkx-ex">
            <span>试试</span>
            {EXAMPLE_QUERIES[mode].map((ex) => (
              <button key={ex} onClick={() => setQuery(ex)}>{ex}</button>
            ))}
            <span className="mkx-ex-hint">只用站内流量，纯白帽</span>
          </div>
        )}
        {!dsReady && (
          <Notice tone="warn">数据源「{dataSourceMeta(dataSource, "playbook").name}」当前不可用于打法推荐：{dataSourceMeta(dataSource, "playbook").note || "请切换数据源"}。</Notice>
        )}
      </section>

      <ReportStatus stream={stream} />

      {jobId && (
        <JobView id={jobId} onUpdate={onJobUpdate}
                 askPrompt={(j) => `附件是一份打法推荐报告「${j.title}」（利润、ACoS、出价、预算都由程序按公式算出）。请先读完，再回答我的问题：`} />
      )}

      {!jobId && <ReportResult stream={stream} query={query} marketplace={marketplace} price={price} />}

      {/* Deep-analysis hand-off (report → native agents session) */}
      {!jobId && phase === "done" && report && (
        <DeepAnalysisPanel
          types={PLAYBOOK_ANALYSIS_TYPES}
          query={query}
          marketplace={marketplace}
          report={report}
          slug={query}
        />
      )}

      {/* 历史：页面空着时摆在表单下面，看报告时收进右侧抽屉 */}
      <ReportHistory inline={idle} open={historyOpen} onClose={() => setHistoryOpen(false)}
                     onClear={items.length ? handleClearHistory : undefined}>
        {items}
      </ReportHistory>
    </div>
  );
}
