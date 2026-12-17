import MarketplacePicker from "../../components/MarketplacePicker";
import { Button, MetaItem, Notice, PageHeader, Segmented } from "../../components/ds";
import Icon from "../../components/Icon";
import { useState } from "react";
import type { DataSourceId } from "../../lib/dataSource";
import { MARKETPLACES } from "../../lib/marketplaces";
import DataSourcePicker from "../../components/DataSourcePicker";
import { AgentPicker, useInsightOptions } from "../../components/insight/AnalysisPickers";
import type { ReportMode } from "../../api/reportStream";
import { ReportResult } from "./ReportPanels";
import { useReportHistory, useReportSource } from "./useReportPage";
import { ReportStatus, useReportStream } from "./ReportStream";
import DeepAnalysisPanel from "../../components/DeepAnalysisPanel";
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
  const [agent, setAgent] = useState("");
  const agentOpts = useInsightOptions();
  const source = useReportSource("market", mode);
  const stream = useReportStream("market", source.id);
  const { phase, report, liveTimer, isRunning } = stream;
  const history = useReportHistory(stream, { mode, query, marketplace }, {
    resume: !linked.get("q"),
    selectJob(j) {
      const p = j.params as { keyword?: string; asin?: string; site?: string };
      setMode(j.kind === "market_asin" ? "asin" : "keyword");
      setQuery(p.asin || p.keyword || "");
      if (p.site) setMarketplace(p.site);
    },
    selectEntry(entry) {
      setMode(entry.mode);
      setQuery(entry.query);
      setMarketplace(entry.marketplace);
      const loadedSource = (entry.data_source || "sorftime") as DataSourceId;
      source.restore(loadedSource);
      stream.restore({ ...entry, elapsedS: entry.elapsed_s }, loadedSource);
    },
  });
  const { jobId, jobRunning, onJobUpdate } = history;
  const viaInsight = history.configured && source.id === "sorftime";

  const handleSubmit = async () => {
    if (!query.trim() || isRunning || !source.meta.ready || history.busy) return;
    if (viaInsight) {
      if (jobRunning) return;
      return history.startJob(mode === "asin" ? "market_asin" : "market_keyword",
        { query: query.trim(), site: marketplace, cross_sources: source.crossSources, agent });
    }
    history.closeJob();
    await stream.start({
      mode, query: query.trim(), marketplace,
      data_source: source.id, cross_sources: source.crossSources, agent,
    });
  };

  return (
    <div className="market-page mkx dsx-enter">
      <PageHeader title="市场调研"
        meta={isRunning ? <MetaItem tone="warn">生成中 · <span className="dsx-num">{liveTimer}s</span></MetaItem> : <MetaItem>一个关键词或 ASIN，出一份多维度的市场调研报告</MetaItem>}
        actions={history.toggle} />

      <section className="dsx-card mkx-hero">
        <div className="mkx-top">
          <Segmented<typeof mode> value={mode} onChange={(m) => { if (!isRunning) { setMode(m); setQuery(""); } }} options={[
            { value: "keyword", label: "关键词" }, { value: "asin", label: "ASIN" },
          ]} />
          <div className="mkx-src">
            <DataSourcePicker {...source.picker} disabled={isRunning} />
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
              <Button kind="primary" onClick={handleSubmit} disabled={!query.trim() || !source.meta.ready || history.busy || (viaInsight && jobRunning)}
                      title={!source.meta.ready ? `数据源「${source.meta.name}」当前不可用`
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
        {!source.meta.ready && (
          <Notice tone="warn">数据源「{source.meta.name}」当前不可用于市场调研：{source.meta.note || "请切换数据源"}。</Notice>
        )}
      </section>

      {history.feedback}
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

      {history.panel}
    </div>
  );
}
