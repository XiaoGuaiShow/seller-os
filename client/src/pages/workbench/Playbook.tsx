import MarketplacePicker from "../../components/MarketplacePicker";
import { Button, MetaItem, Notice, PageHeader, Segmented } from "../../components/ds";
import Icon from "../../components/Icon";
import { useState } from "react";
import type { DataSourceId } from "../../lib/dataSource";
import DataSourcePicker from "../../components/DataSourcePicker";
import { AgentPicker, useInsightOptions } from "../../components/insight/AnalysisPickers";
import type { ReportMode } from "../../api/reportStream";
import { ReportResult } from "./ReportPanels";
import { useReportHistory, useReportSource } from "./useReportPage";
import { ReportStatus, useReportStream } from "./ReportStream";
import { MARKETPLACES, currencyOf } from "../../lib/marketplaces";
import DeepAnalysisPanel, { type DeepAnalysisType } from "../../components/DeepAnalysisPanel";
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
  const [agent, setAgent] = useState("");
  const agentOpts = useInsightOptions();
  const source = useReportSource("playbook", mode);
  const stream = useReportStream("playbook", source.id);
  const { phase, report, liveTimer, isRunning } = stream;
  const history = useReportHistory(stream, { mode, query, marketplace, price, cost }, {
    resume: true,
    selectJob(j) {
      const p = j.params as { mode?: string; query?: string; site?: string; price?: number | null; cost?: number | null };
      setMode(p.mode === "asin" ? "asin" : "keyword");
      setQuery(p.query || "");
      if (p.site) setMarketplace(p.site);
      setPrice(p.price != null ? String(p.price) : "");
      setCost(p.cost != null ? String(p.cost) : "");
    },
    selectEntry(entry) {
      setMode(entry.mode);
      setQuery(entry.query);
      setMarketplace(entry.marketplace);
      if ("price" in entry) {
        setPrice(entry.price);
        setCost(entry.cost);
      }
      const loadedSource = (entry.data_source || "sorftime") as DataSourceId;
      source.restore(loadedSource);
      stream.restore({ ...entry, elapsedS: entry.elapsed_s }, loadedSource);
    },
  });
  const { jobId, jobRunning, onJobUpdate } = history;
  const viaInsight = history.configured && source.id === "sorftime";
  const cur = currencyOf(marketplace);
  // 新流程售价可不填（程序按对标竞品现价 / 主流价格带中位价算）；老流程（AI 直接写）仍然必填
  const priceOk = viaInsight ? (!price.trim() || Number(price) > 0) : !!price.trim();

  const handleSubmit = async () => {
    if (!query.trim() || !priceOk || isRunning || !source.meta.ready || history.busy) return;
    if (viaInsight) {
      if (jobRunning) return;
      return history.startJob("playbook", {
        mode, query: query.trim(), site: marketplace,
        price: price.trim() || null, cost: cost.trim() || null, agent, cross_sources: source.crossSources,
      });
    }
    history.closeJob();
    await stream.start({
      mode, query: query.trim(), marketplace,
      price: price.trim(), cost: cost.trim(),
      data_source: source.id, cross_sources: source.crossSources, agent,
    });
  };

  return (
    <div className="market-page mkx dsx-enter">
      <PageHeader title="打法推荐"
        meta={isRunning ? <MetaItem tone="warn">生成中 · <span className="dsx-num">{liveTimer}s</span></MetaItem> : <MetaItem>{viaInsight ? "给一个产品，算清利润、广告打不打得平、每个词出多少价" : "给一个产品和目标售价，生成纯白帽的站内打法手册"}</MetaItem>}
        actions={history.toggle} />

      <section className="dsx-card mkx-hero">
        <div className="mkx-top">
          <Segmented<typeof mode> value={mode} onChange={(m) => { if (!isRunning) { setMode(m); setQuery(""); } }} options={[
            { value: "keyword", label: "产品名 / 类目词" }, { value: "asin", label: "竞品 ASIN" },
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
              <Button kind="primary" onClick={handleSubmit} disabled={!query.trim() || !priceOk || !source.meta.ready || history.busy || (viaInsight && jobRunning)}
                      title={!source.meta.ready ? `数据源「${source.meta.name}」当前不可用`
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
        {!source.meta.ready && (
          <Notice tone="warn">数据源「{source.meta.name}」当前不可用于打法推荐：{source.meta.note || "请切换数据源"}。</Notice>
        )}
      </section>

      {history.feedback}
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

      {history.panel}
    </div>
  );
}
