import Icon from "../../components/Icon";
import { useAuth } from "../../App";
import PersonalSource from "./PersonalSource";
import { Button, MetaItem, Notice, PageHeader } from "../../components/ds";
import { useCallback, useEffect, useRef, useState } from "react";
import { useDialogs } from "../../components/ConfirmDialog";
import SheetSelect from "../../components/SheetSelect";
import { marketplaceOptions } from "../../lib/marketplaces";
import {
  auditDownloadUrl,
  auditCancel,
  auditGet,
  auditList,
  auditRunners,
  auditSources,
  auditStart,
  auditClearFailed,
  auditDelete,
  type AuditFull,
  type AuditJobMeta,
  type AuditSourceOption,
  type AuditStructured,
  type CosmoNode,
  type EvidenceGroup,
  type RufusQA,
  type RunnerName,
  type RunnerStatus,
} from "../../api/client";
import AdAuditPanel from "./AdAuditPanel";
import DeepAnalysis from "./DeepAnalysis";
import SelectionPanel from "./selection/SelectionPanel";
import DeepAnalysisPanel from "../../components/DeepAnalysisPanel";
import { errText } from "../../lib/errText";

const MARKETPLACES = ["US", "UK", "DE", "FR", "CA", "JP", "ES", "IT", "MX", "AU", "AE", "BR", "SA"];

type PollState =
  | { kind: "idle" }
  | { kind: "starting" }
  | { kind: "polling"; jobId: string; data: AuditFull | null }
  | { kind: "done"; jobId: string; data: AuditFull }
  | { kind: "failed"; jobId: string; data: AuditFull; error: string };

export default function Tools() {
  const { personal } = useAuth();
  const [revision, setRevision] = useState(0);
  return (
    <div className="tlx dsx-enter">
      <PageHeader title="分析工具" meta={<MetaItem>长任务在后台跑，可以切走，跑完的报告留在历史里</MetaItem>}
        actions={personal ? <PersonalSource onSaved={() => setRevision(v => v + 1)} /> : undefined} />

      {/* Primary tool: full-width ASIN audit */}
      <AsinAuditPanel revision={revision} />

      {/* 选品分析：海选细分市场 → 深度评估 → 立项结论 */}
      <SelectionPanel revision={revision} />

      {/* Secondary: ad search-term report audit */}
      <AdAuditPanel />

      {/* Deep Analysis Tools */}
      <DeepAnalysis key={revision} />
    </div>
  );
}

/* ===================== ASIN Audit Panel ===================== */

function AsinAuditPanel({ revision }: { revision: number }) {
  const { personal } = useAuth();
  const { confirm, notify } = useDialogs();
  const [asin, setAsin] = useState("");
  const [marketplace, setMarketplace] = useState("US");
  const [mode, setMode] = useState<"full" | "rewrite_only">("full");
  const [runner, setRunner] = useState<RunnerName>("auto");
  const [runners, setRunners] = useState<RunnerStatus[]>([]);
  const [source, setSource] = useState(personal ? "sorftime" : "");               // 取证优先用哪家；"" = 全部已接的
  const [sources, setSources] = useState<AuditSourceOption[]>([]);
  const [state, setState] = useState<PollState>({ kind: "idle" });
  const [history, setHistory] = useState<AuditJobMeta[]>([]);
  const [historyOpen, setHistoryOpen] = useState(false);
  const pollTimer = useRef<number | null>(null);

  const loadHistory = useCallback(async () => {
    try {
      const r = await auditList(20);
      setHistory(r.items ?? []);
    } catch {
      /* ignore */
    }
  }, []);

  const loadRunners = useCallback(async () => {
    try {
      const rs = await auditRunners();
      setRunners(Array.isArray(rs) ? rs : []);
    } catch {
      /* ignore */
    }
  }, []);

  const loadSources = useCallback(async () => {
    try {
      const rs = await auditSources();
      setSources(Array.isArray(rs) ? rs : []);
    } catch {
      /* 老后端没有这个接口：不显示选择器，照旧用全部已接的数据源 */
    }
  }, []);

  useEffect(() => {
    loadHistory();
    loadRunners();
    loadSources();
  }, [loadHistory, loadRunners, loadSources, revision]);

  // Polling loop
  const startPolling = useCallback((jobId: string) => {
    const tick = async () => {
      try {
        const data = await auditGet(jobId);
        if (data.status === "done") {
          setState({ kind: "done", jobId, data });
          loadHistory();
          return;
        }
        if (data.status === "failed" || data.status === "cancelled") {
          setState({
            kind: "failed",
            jobId,
            data,
            error: data.error || data.status,
          });
          loadHistory();
          return;
        }
        setState({ kind: "polling", jobId, data });
        pollTimer.current = window.setTimeout(tick, 3000);
      } catch (e: any) {
        setState({
          kind: "failed",
          jobId,
          data: { job_id: jobId } as AuditFull,
          error: errText(e, "轮询失败"),
        });
      }
    };
    tick();
  }, [loadHistory]);

  useEffect(() => () => {
    if (pollTimer.current) window.clearTimeout(pollTimer.current);
  }, []);

  const onStart = async () => {
    const val = asin.trim().toUpperCase();
    if (!/^[A-Z0-9]{10}$/.test(val)) {
      notify("ASIN 必须是 10 位字母数字");
      return;
    }
    setState({ kind: "starting" });
    try {
      const r = await auditStart(val, marketplace, mode, runner, source);
      startPolling(r.job_id);
    } catch (e: any) {
      notify(errText(e, "启动失败"));
      setState({ kind: "idle" });
    }
  };

  const openHistoryItem = async (jobId: string) => {
    if (pollTimer.current) window.clearTimeout(pollTimer.current);
    setHistoryOpen(false);
    try {
      const data = await auditGet(jobId);
      if (data.status === "running" || data.status === "queued") {
        setState({ kind: "polling", jobId, data });
        startPolling(jobId);
      } else if (data.status === "done") {
        setState({ kind: "done", jobId, data });
      } else {
        setState({ kind: "failed", jobId, data, error: data.error || data.status });
      }
    } catch (e: any) {
      notify("加载任务失败");
    }
  };

  const isRunning = state.kind === "starting" || state.kind === "polling";
  const currentData = state.kind !== "idle" && state.kind !== "starting" ? state.data : null;

  return (
    <section className="dsx-card tlx-card">
      <div className="tlx-hd">
        <span className="tlx-ic"><Icon name="an-audit" size={20} /></span>
        <div className="tlx-titles">
          <h2>ASIN 深度审计</h2>
          <p>11 个板块的多维度体检 + 广告方案和改写稿 · 预计 5–15 分钟</p>
        </div>
        <Button kind="ghost" icon="history" onClick={() => { setHistoryOpen((v) => !v); if (!historyOpen) loadHistory(); }}>
          历史 {history.length > 0 && <span className="dsx-num">{history.length}</span>}
        </Button>
      </div>

      {/* Input row */}
      <div data-tour="tools-asin" className="tlx-form">
        <label className="tlx-f"><span>ASIN</span>
        <input
          className="dsx-input tlx-asin"
          placeholder="B0XXXXXXXX"
          value={asin}
          maxLength={10}
          onChange={(e) => setAsin(e.target.value.toUpperCase())}
          onKeyDown={(e) => e.key === "Enter" && !isRunning && onStart()}
          disabled={isRunning}
        /></label>
        <label className="tlx-f"><span>站点</span>
        <SheetSelect
          className="inp"
          value={marketplace}
          onChange={setMarketplace}
          disabled={isRunning}
          style={{ width: 100 }}
          flags
          title="选择站点"
          options={marketplaceOptions(MARKETPLACES)}
        /></label>
        <label className="tlx-f"><span>深度</span>
        <SheetSelect
          className="inp"
          value={mode}
          onChange={(v) => setMode(v as "full" | "rewrite_only")}
          disabled={isRunning}
          style={{ width: 140 }}
          title="分析模式"
          options={[
            { value: "full", label: "完整 11 板块" },
            { value: "rewrite_only", label: "精简 + 改写稿" },
          ]}
        /></label>
        {sources.length > 0 && (
          <label className="tlx-f"><span>数据源</span>
          <SheetSelect
            className="inp"
            value={source}
            onChange={setSource}
            disabled={isRunning}
            title="取证范围，指定一家时仅使用该来源"
            style={{ width: 150 }}
            options={sources.map((s) => ({
              value: s.id,
              label: s.ready ? s.label : `不可用 · ${s.label}`,
              sub: s.ready ? undefined : s.note,
              disabled: !s.ready,
            }))}
          /></label>
        )}
        <label className="tlx-f"><span>交给谁跑</span>
        <SheetSelect
          className="inp"
          value={runner}
          onChange={(v) => setRunner(v as RunnerName)}
          disabled={isRunning || runners.length === 0}
          title="选择执行审计的智能体"
          style={{ width: 220 }}
          options={
            runners.length === 0
              ? [{ value: "auto", label: "自动" }]
              : runners.map((r) => ({
                  value: r.name,
                  label: `${r.available ? "" : "不可用 · "}${r.label}${!r.available && r.reason ? `（${r.reason}）` : ""}`,
                  disabled: !r.available,
                }))
          }
        /></label>
        {(() => {
          const r = runners.find((x) => x.name === runner);
          if (r && r.available && r.data_source_ready === false && r.data_source_hint) {
            return <span className="tlx-warn">{r.data_source_hint}</span>;
          }
          return null;
        })()}
        <Button kind="primary" icon="send" onClick={onStart} disabled={isRunning}>
          {isRunning ? "分析中…" : "启动审计"}
        </Button>
      </div>

      {/* History dropdown */}
      {historyOpen && (
        <div className="tlx-history">
          {history.length === 0 ? (
            <div style={{ padding: 12, fontSize: "var(--type-label)", color: "var(--t3)" }}>暂无历史任务</div>
          ) : (
            <>
            <div
              style={{
                display: "flex",
                alignItems: "center",
                padding: "6px 8px",
                borderBottom: "1px solid var(--b)",
                background: "var(--bg3)",
                position: "sticky",
                top: 0,
                zIndex: 1,
              }}
            >
              <span style={{ fontSize: "var(--type-label)", color: "var(--t3)" }}>
                共 {history.length} 条，失败 {history.filter((h) => h.status === "failed" || h.status === "cancelled").length} 条
              </span>
              <button
                className="tbtn"
                style={{ marginLeft: "auto" }}
                disabled={!history.some((h) => h.status === "failed" || h.status === "cancelled")}
                onClick={async () => {
                  if (!await confirm({ title: "清空记录", message: "确定清空所有失败/已取消的任务记录？此操作不可撤销。", confirmText: "清空", danger: true })) return;
                  try {
                    const r = await auditClearFailed();
                    await loadHistory();
                    notify(`已清除 ${r.removed} 条失败记录`);
                  } catch (e: any) {
                    notify(errText(e, "清除失败"));
                  }
                }}
              >
                清空失败
              </button>
            </div>
            <table className="dsx-table">
              <thead>
                <tr>
                  <th>ASIN</th>
                  <th>站点</th>
                  <th>状态</th>
                  <th>时间</th>
                  <th style={{ width: 60 }}></th>
                </tr>
              </thead>
              <tbody>
                {history.map((h) => (
                  <tr key={h.job_id}>
                    <td className="dsx-num">{h.asin}</td>
                    <td>{h.marketplace}</td>
                    <td><StatusTag status={h.status} /></td>
                    <td className="muted dsx-num">
                      {new Date(h.created_at).toLocaleString("zh-CN", { month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit" })}
                    </td>
                    <td>
                      <button className="tbtn" onClick={() => openHistoryItem(h.job_id)}>
                        查看
                      </button>
                      <button className="tbtn" style={{ marginLeft: 4, color: "var(--red)" }} onClick={async () => {
                        if (!await confirm({ title: "删除记录", message: `删除 ${h.asin} 的审计记录？`, confirmText: "删除", danger: true })) return;
                        try { await auditDelete(h.job_id); loadHistory(); } catch { notify("删除失败"); }
                      }}>删除</button>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
            </>
          )}
        </div>
      )}

      {/* Status / progress */}
      {isRunning && (
        <Notice tone="neutral" icon="schedule" action={state.kind === "polling" ? (
          <Button kind="ghost" size="sm" onClick={async () => {
            try { await auditCancel(state.jobId); } catch (e: any) { notify(errText(e, "停止失败")); }
          }}>停止</Button>
        ) : undefined}>
          <span className="lx-spin-dot" />
          {state.kind === "starting" ? "正在启动…" : state.data?.progress || "分析中…"}
          {state.kind === "polling" && state.data?.started_at && (
            <span className="tlx-dim">　{new Date(state.data.started_at).toLocaleTimeString("zh-CN", { hour: "2-digit", minute: "2-digit" })} 开始，可以先切走</span>
          )}
        </Notice>
      )}

      {/* Failure */}
      {state.kind === "failed" && (
        <Notice tone={state.data?.status === "cancelled" ? "neutral" : "bad"}>{state.error}</Notice>
      )}

      {/* Result panel */}
      {currentData && state.kind === "done" && (
        <ResultPanel data={currentData} onCollapse={() => setState({ kind: "idle" })} />
      )}
      {state.kind === "done" && state.data.raw_md && (
        <AsinDeepAnalysisPanel data={state.data} />
      )}
      {currentData && state.kind === "polling" && currentData.raw_md && (
        <div style={{ marginTop: 12 }}>
          <div className="ct">实时输出片段</div>
          <pre
            style={{
              maxHeight: 200,
              overflow: "auto",
              fontSize: "var(--type-label)",
              padding: 10,
              background: "var(--bg3)",
              border: "1px solid var(--b)",
              borderRadius: "var(--r)",
              whiteSpace: "pre-wrap",
            }}
          >{currentData.raw_md.slice(-3000)}</pre>
        </div>
      )}
    </section>
  );
}

/* ===================== ASIN deep analysis panel ===================== */


const ASIN_ANALYSIS_TYPES = [
  {
    id: "listing",
    icon: "◈",
    label: "Listing 优化",
    promptFn: (asin: string, mkt: string, report: string) =>
      `以下是 ASIN ${asin}（${mkt} 站）的深度审计报告：\n\n${report}\n\n请基于此报告给出 Listing 优化方案：\n1. 标题优化建议（关键词布局、核心卖点排序）\n2. 五点描述改写方向\n3. Q&A / 评论痛点转化为卖点的机会\n4. 图片方案优先级建议`,
  },
  {
    id: "competition",
    icon: "⬡",
    label: "竞品策略",
    promptFn: (asin: string, mkt: string, report: string) =>
      `以下是 ASIN ${asin}（${mkt} 站）的深度审计报告：\n\n${report}\n\n请基于此报告分析竞争格局并制定差异化策略：\n1. 当前产品相对竞品的优劣势\n2. 竞品流量来源与关键词差距\n3. 差异化切入点（功能 / 价格 / 包装 / 用户群）\n4. 短中长期竞争应对路径`,
  },
  {
    id: "ads",
    icon: "▦",
    label: "广告布局",
    promptFn: (asin: string, mkt: string, report: string) =>
      `以下是 ASIN ${asin}（${mkt} 站）的深度审计报告：\n\n${report}\n\n请基于此报告制定广告投放策略：\n1. 核心词 / 长尾词 / 竞品 ASIN 投放优先级\n2. 活动结构建议（SP / SB / SD 分层）\n3. 预算分配与竞价策略建议\n4. 广告与 Listing 协同优化要点`,
  },
];

// Post-audit deep-analysis — uses the shared panel for consistency with
// 市场调研 / 打法推荐 (report handed off as a document to the agents session).
function AsinDeepAnalysisPanel({ data }: { data: AuditFull }) {
  if (!data.raw_md) return null;
  return (
    <DeepAnalysisPanel
      types={ASIN_ANALYSIS_TYPES}
      query={data.asin}
      marketplace={data.marketplace}
      report={data.raw_md}
      slug={data.asin}
    />
  );
}

/* ===================== Result tables ===================== */

function ResultPanel({ data, onCollapse }: { data: AuditFull; onCollapse: () => void }) {
  const s = data.structured || {};
  const hasStructured =
    s.overview || s.scorecard?.length || s.priorities?.length || s.ad_plan || s.rewrites
    || s.semantic_blind_spots?.length || s.cosmo_nodes?.length || s.rufus_qa?.length
    || s.behavior_signals?.length || s.competitor_diff?.length;

  return (
    <div style={{ marginTop: 14 }}>
      {/* Header + downloads */}
      <div
        style={{
          display: "flex",
          alignItems: "center",
          gap: 10,
          marginBottom: 10,
          paddingBottom: 8,
          borderBottom: "1px solid var(--b)",
        }}
      >
        <span className="tag tg">✓ 完成</span>
        <span style={{ fontSize: "var(--type-body)", color: "var(--t)" }}>
          {data.asin} · {data.marketplace}
        </span>
        <span style={{ fontSize: "var(--type-label)", color: "var(--t3)" }}>
          {data.finished_at && `· ${new Date(data.finished_at).toLocaleString("zh-CN")}`}
        </span>
        <div style={{ marginLeft: "auto", display: "flex", gap: 6 }}>
          <a
            className="tbtn"
            href={auditDownloadUrl(data.job_id, "xlsx")}
            download
            title="多 sheet Excel 表格，可直接在 Excel / WPS 打开"
            style={{ textDecoration: "none" }}
          >
            📊 Excel
          </a>
          <a
            className="tbtn"
            href={auditDownloadUrl(data.job_id, "html")}
            download
            title="单文件网页版，内嵌样式，浏览器直接打开，便于转发"
            style={{ textDecoration: "none" }}
          >
            🌐 HTML
          </a>
          <a
            className="tbtn"
            href={auditDownloadUrl(data.job_id, "md")}
            download
            style={{ textDecoration: "none" }}
          >
            📄 Markdown
          </a>
          <a
            className="tbtn"
            href={auditDownloadUrl(data.job_id, "json")}
            download
            style={{ textDecoration: "none" }}
          >
            🧾 JSON
          </a>
          <button className="tbtn" onClick={onCollapse}>↑ 收起</button>
        </div>
      </div>

      {!hasStructured ? (
        <div
          style={{
            padding: 10,
            fontSize: "var(--type-label)",
            color: "var(--t3)",
            background: "var(--bg3)",
            border: "1px solid var(--b)",
            borderRadius: "var(--r)",
            marginBottom: 10,
          }}
        >
          <Icon name="alert" size={13} className="rf-ic-inline" />未能解析结构化数据，仅展示原始 markdown（可下载查看）
        </div>
      ) : (
        <>
          {/* Component 1: ListingProfile — 基础画像 + 评分卡 + 文案/Q&A/Reviews/竞品 */}
          <ListingProfile
            overview={s.overview}
            scorecard={s.scorecard}
            semanticBlindSpots={s.semantic_blind_spots}
            cosmoNodes={s.cosmo_nodes}
            rufusQa={s.rufus_qa}
            behaviorSignals={s.behavior_signals}
            competitorDiff={s.competitor_diff}
            rewrites={s.rewrites}
          />

          {/* Component 2: VisualReport — 视觉与图片方案 */}
          {s.rewrites?.image_plan && <VisualReport imagePlan={s.rewrites.image_plan} />}

          {/* Component 3: TrafficStructureChart — 流量结构 */}
          {s.scorecard && s.scorecard.length > 0 && <TrafficStructureChart scorecard={s.scorecard} />}

          {/* Component 4: KeywordPositionMatrix — 关键词阵地 */}
          {s.ad_plan && <KeywordPositionMatrix adPlan={s.ad_plan} />}

          {/* Component 5: RiskSignalBoard — 风险信号 */}
          {s.priorities && s.priorities.length > 0 && <RiskSignalBoard priorities={s.priorities} />}
        </>
      )}

      {/* Raw markdown collapsed */}
      {data.raw_md && (
        <details style={{ marginTop: 14 }}>
          <summary style={{ fontSize: "var(--type-label)", color: "var(--t3)", cursor: "pointer" }}>
            查看原始 Markdown 报告
          </summary>
          <pre
            style={{
              marginTop: 6,
              maxHeight: 500,
              overflow: "auto",
              fontSize: "var(--type-label)",
              padding: 10,
              background: "var(--bg3)",
              border: "1px solid var(--b)",
              borderRadius: "var(--r)",
              whiteSpace: "pre-wrap",
            }}
          >{data.raw_md}</pre>
        </details>
      )}
    </div>
  );
}

function ScoreBar({ score }: { score: number }) {
  const s = Math.max(0, Math.min(10, Number(score) || 0));
  const pct = s * 10;
  const color =
    s >= 8 ? "var(--x-good)" : s >= 5 ? "var(--amber)" : "var(--red)";
  return (
    <div style={{ display: "flex", alignItems: "center", gap: 6 }}>
      <div
        style={{
          width: 50,
          height: 5,
          background: "var(--bg3)",
          borderRadius: 2,
          overflow: "hidden",
        }}
      >
        <div style={{ width: `${pct}%`, height: "100%", background: color }} />
      </div>
      <span style={{ fontSize: "var(--type-label)", color, minWidth: 22 }}>{s.toFixed(1)}</span>
    </div>
  );
}

/* ===================== Small UI atoms ===================== */

function StatusTag({ status }: { status: string }) {
  const cls =
    status === "done" ? "tg" :
    status === "failed" ? "tr" :
    status === "running" ? "tb-tag" :
    status === "queued" ? "tp" : "ta";
  const label =
    status === "done" ? "完成" :
    status === "failed" ? "失败" :
    status === "running" ? "运行中" :
    status === "queued" ? "排队" :
    status === "cancelled" ? "已取消" : status;
  return <span className={"tag " + cls}>{label}</span>;
}

/* ===================== 5 Visualization Components ===================== */

function ListingProfile({
  overview, scorecard, semanticBlindSpots, cosmoNodes, rufusQa,
  behaviorSignals, competitorDiff, rewrites,
}: {
  overview?: AuditStructured["overview"];
  scorecard?: AuditStructured["scorecard"];
  semanticBlindSpots?: EvidenceGroup[];
  cosmoNodes?: CosmoNode[];
  rufusQa?: RufusQA[];
  behaviorSignals?: EvidenceGroup[];
  competitorDiff?: EvidenceGroup[];
  rewrites?: AuditStructured["rewrites"];
}) {
  return (
    <div className="card" style={{ padding: "12px 14px", marginBottom: 12 }}>
      <div style={{ fontSize: "var(--type-body)", color: "var(--t)", marginBottom: 10, fontWeight: 600 }}>
        📋 Listing 全景画像
      </div>

      {/* Overview */}
      {overview && (
        <table className="tbl" style={{ marginBottom: 10 }}>
          <tbody>
            {overview.category && <tr><td style={{ width: 100, color: "var(--t3)" }}>类目</td><td>{overview.category}</td></tr>}
            {overview.title_summary && <tr><td style={{ color: "var(--t3)" }}>标题</td><td>{overview.title_summary}</td></tr>}
            {overview.key_specs && <tr><td style={{ color: "var(--t3)" }}>核心规格</td><td>{overview.key_specs}</td></tr>}
            {overview.price && <tr><td style={{ color: "var(--t3)" }}>价格</td><td>{overview.price}</td></tr>}
            {overview.top_risk && <tr><td style={{ color: "var(--t3)" }}>头号风险</td><td style={{ color: "var(--red)" }}>{overview.top_risk}</td></tr>}
          </tbody>
        </table>
      )}

      {/* Scorecard */}
      {scorecard && scorecard.length > 0 && (
        <>
          <div style={{ fontSize: "var(--type-label)", color: "var(--t2)", marginBottom: 4 }}>评分卡</div>
          <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fill, minmax(200px, 1fr))", gap: 6, marginBottom: 10 }}>
            {scorecard.map((it) => (
              <div key={it.dimension} style={{ padding: "6px 8px", background: "var(--bg3)", borderRadius: "var(--r)", border: "1px solid var(--b)" }}>
                <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: 3 }}>
                  <span style={{ fontSize: "var(--type-label)", color: "var(--t)" }}>{it.dimension}</span>
                  <ScoreBar score={it.score} />
                </div>
                <div style={{ fontSize: "var(--type-caption)", color: "var(--t3)", lineHeight: 1.4 }}>{it.note}</div>
              </div>
            ))}
          </div>
        </>
      )}

      {/* Semantic blind spots (板块③ Listing文案) */}
      {semanticBlindSpots && semanticBlindSpots.length > 0 && (
        <EvidenceSection title="🔍 语义检索盲区" groups={semanticBlindSpots} groupKey="aspect" />
      )}

      {/* COSMO nodes (板块④ A+内容) */}
      {cosmoNodes && cosmoNodes.length > 0 && (
        <>
          <div style={{ fontSize: "var(--type-label)", color: "var(--t2)", margin: "8px 0 4px" }}>🧠 COSMO 知识图谱</div>
          <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fill, minmax(180px, 1fr))", gap: 6, marginBottom: 8 }}>
            {cosmoNodes.map((n) => (
              <div key={n.node} style={{ padding: "6px 8px", background: "var(--bg3)", borderRadius: "var(--r)", border: "1px solid var(--b)" }}>
                <div style={{ fontSize: "var(--type-label)", color: "var(--acc)", marginBottom: 3 }}>{n.node} · {n.label_cn}</div>
                {n.bullets.map((b, i) => (
                  <div key={i} style={{ fontSize: "var(--type-caption)", color: b.label === "推断建议" ? "var(--amber)" : "var(--t3)", marginBottom: 2 }}>
                    <span style={{ opacity: 0.7 }}>[{b.label}]</span> {b.text}
                  </div>
                ))}
              </div>
            ))}
          </div>
        </>
      )}

      {/* Rufus Q&A (板块⑤) */}
      {rufusQa && rufusQa.length > 0 && (
        <>
          <div style={{ fontSize: "var(--type-label)", color: "var(--t2)", margin: "8px 0 4px" }}>🤖 Rufus 问答能力</div>
          <table className="tbl" style={{ marginBottom: 8 }}>
            <thead><tr><th>问题</th><th style={{ width: 50 }}>判定</th><th>证据</th></tr></thead>
            <tbody>
              {rufusQa.map((r, i) => (
                <tr key={i}>
                  <td style={{ fontSize: "var(--type-label)" }}>{r.question}</td>
                  <td><span className={`tag ${r.verdict === "能" ? "tg" : r.verdict === "不能" ? "tr" : "ta"}`}>{r.verdict}</span></td>
                  <td style={{ fontSize: "var(--type-caption)", color: "var(--t3)" }}>{r.evidence}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </>
      )}

      {/* Behavior signals (板块⑥ Reviews) */}
      {behaviorSignals && behaviorSignals.length > 0 && (
        <EvidenceSection title="👥 用户行为信号" groups={behaviorSignals} groupKey="category" />
      )}

      {/* Competitor diff (板块⑦ 价格与变体/竞品) */}
      {competitorDiff && competitorDiff.length > 0 && (
        <EvidenceSection title="⚔️ 竞品差异化" groups={competitorDiff} groupKey="topic" />
      )}

      {/* Rewrites preview */}
      {rewrites && (
        <details style={{ marginTop: 8 }}>
          <summary style={{ fontSize: "var(--type-label)", color: "var(--t3)", cursor: "pointer" }}>✍️ 改写建议（标题 / 五点 / A+ / 后台词）</summary>
          <div style={{ marginTop: 6, padding: 8, background: "var(--bg3)", borderRadius: "var(--r)", fontSize: "var(--type-label)" }}>
            {rewrites.title && <div style={{ marginBottom: 4 }}><b>标题：</b>{rewrites.title}</div>}
            {rewrites.bullets && rewrites.bullets.length > 0 && (
              <div style={{ marginBottom: 4 }}><b>五点：</b><ul style={{ margin: "2px 0", paddingLeft: 16 }}>{rewrites.bullets.map((b, i) => <li key={i}>{b}</li>)}</ul></div>
            )}
            {rewrites.backend_terms && <div style={{ marginBottom: 4 }}><b>后台词：</b><span style={{ color: "var(--t3)" }}>{rewrites.backend_terms}</span></div>}
            {rewrites.aplus_plan && rewrites.aplus_plan.length > 0 && (
              <div><b>A+ 方案：</b><ul style={{ margin: "2px 0", paddingLeft: 16 }}>{rewrites.aplus_plan.map((a, i) => <li key={i}>{a}</li>)}</ul></div>
            )}
          </div>
        </details>
      )}
    </div>
  );
}

function VisualReport({ imagePlan }: { imagePlan: NonNullable<NonNullable<AuditStructured["rewrites"]>["image_plan"]> }) {
  return (
    <div className="card" style={{ padding: "12px 14px", marginBottom: 12 }}>
      <div style={{ fontSize: "var(--type-body)", color: "var(--t)", marginBottom: 8, fontWeight: 600 }}>
        🖼️ 视觉与图片方案
      </div>
      <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(250px, 1fr))", gap: 10 }}>
        {imagePlan.main_image && imagePlan.main_image.length > 0 && (
          <ImageColumn title="主图" icon="📸" items={imagePlan.main_image} />
        )}
        {imagePlan.aux_images && imagePlan.aux_images.length > 0 && (
          <ImageColumn title="辅图" icon="🔲" items={imagePlan.aux_images} />
        )}
        {imagePlan.scene_images && imagePlan.scene_images.length > 0 && (
          <ImageColumn title="场景图" icon="🌄" items={imagePlan.scene_images} />
        )}
      </div>
    </div>
  );
}

function ImageColumn({ title, icon, items }: { title: string; icon: string; items: string[] }) {
  return (
    <div style={{ padding: "8px 10px", background: "var(--bg3)", borderRadius: "var(--r)", border: "1px solid var(--b)" }}>
      <div style={{ fontSize: "var(--type-label)", color: "var(--t2)", marginBottom: 4 }}>{icon} {title}</div>
      <ol style={{ margin: 0, paddingLeft: 16 }}>
        {items.map((it, i) => (
          <li key={i} style={{ fontSize: "var(--type-caption)", color: "var(--t3)", marginBottom: 3, lineHeight: 1.4 }}>{it}</li>
        ))}
      </ol>
    </div>
  );
}

function TrafficStructureChart({ scorecard }: { scorecard: NonNullable<AuditStructured["scorecard"]> }) {
  // Radar-like horizontal bar chart for the 7 dimensions
  const max = 10;
  return (
    <div className="card" style={{ padding: "12px 14px", marginBottom: 12 }}>
      <div style={{ fontSize: "var(--type-body)", color: "var(--t)", marginBottom: 8, fontWeight: 600 }}>
        📈 流量结构 · 7 维雷达
      </div>
      <div style={{ display: "flex", flexDirection: "column", gap: 4 }}>
        {scorecard.map((it) => {
          const pct = (Math.min(it.score, max) / max) * 100;
          const color = it.score >= 8 ? "var(--x-good)" : it.score >= 5 ? "var(--amber)" : "var(--red)";
          return (
            <div key={it.dimension} style={{ display: "flex", alignItems: "center", gap: 8 }}>
              <span style={{ fontSize: "var(--type-caption)", color: "var(--t3)", width: 90, textAlign: "right", flexShrink: 0 }}>{it.dimension}</span>
              <div style={{ flex: 1, height: 12, background: "var(--bg3)", borderRadius: 3, overflow: "hidden", position: "relative" }}>
                <div style={{ width: `${pct}%`, height: "100%", background: color, borderRadius: 3, transition: "width .3s" }} />
                <span style={{ position: "absolute", right: 4, top: 0, fontSize: "var(--type-caption)", lineHeight: "12px", color: "var(--t3)" }}>{it.score.toFixed(1)}</span>
              </div>
            </div>
          );
        })}
      </div>
    </div>
  );
}

function KeywordPositionMatrix({ adPlan }: { adPlan: NonNullable<AuditStructured["ad_plan"]> }) {
  const exact = adPlan.keywords_exact || [];
  const broad = adPlan.keywords_phrase_broad || [];
  const targets = adPlan.product_targeting || [];
  const negImm = adPlan.negatives_immediate || [];
  const negWatch = adPlan.negatives_watch || [];
  if (!exact.length && !broad.length && !targets.length) return null;

  return (
    <div className="card" style={{ padding: "12px 14px", marginBottom: 12 }}>
      <div style={{ fontSize: "var(--type-body)", color: "var(--t)", marginBottom: 8, fontWeight: 600 }}>
        🎯 关键词阵地矩阵
      </div>
      {adPlan.objective && <div style={{ fontSize: "var(--type-label)", color: "var(--t2)", marginBottom: 8 }}>目标：{adPlan.objective}</div>}

      {/* Campaigns */}
      {adPlan.campaigns && adPlan.campaigns.length > 0 && (
        <div style={{ marginBottom: 8 }}>
          <div style={{ fontSize: "var(--type-label)", color: "var(--t3)", marginBottom: 4 }}>广告活动</div>
          <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fill, minmax(220px, 1fr))", gap: 6 }}>
            {adPlan.campaigns.map((c, i) => (
              <div key={i} style={{ padding: "6px 8px", background: "var(--bg3)", borderRadius: "var(--r)", border: "1px solid var(--b)", fontSize: "var(--type-caption)" }}>
                <div style={{ color: "var(--t)", marginBottom: 2 }}>{c.name}</div>
                <div style={{ color: "var(--t3)" }}>{c.type} · {c.targeting} · {c.bid_range} · {c.budget}</div>
              </div>
            ))}
          </div>
        </div>
      )}

      {/* Keywords table */}
      {(exact.length > 0 || broad.length > 0) && (
        <table className="tbl" style={{ marginBottom: 8 }}>
          <thead><tr><th>关键词</th><th style={{ width: 60 }}>出价</th><th style={{ width: 50 }}>类型</th><th>理由</th></tr></thead>
          <tbody>
            {exact.map((k, i) => (
              <tr key={`e${i}`}><td style={{ fontSize: "var(--type-label)" }}>{k.keyword}</td><td>{k.bid}</td><td><span className="tag tg" style={{ fontSize: "var(--type-caption)" }}>精准</span></td><td style={{ fontSize: "var(--type-caption)", color: "var(--t3)" }}>{k.reason}</td></tr>
            ))}
            {broad.map((k, i) => (
              <tr key={`b${i}`}><td style={{ fontSize: "var(--type-label)" }}>{k.keyword}</td><td>{k.bid}</td><td><span className="tag tp" style={{ fontSize: "var(--type-caption)" }}>扩量</span></td><td style={{ fontSize: "var(--type-caption)", color: "var(--t3)" }}>{k.reason}</td></tr>
            ))}
          </tbody>
        </table>
      )}

      {/* Negatives */}
      {(negImm.length > 0 || negWatch.length > 0) && (
        <div style={{ display: "flex", gap: 12, flexWrap: "wrap" }}>
          {negImm.length > 0 && (
            <div><span style={{ fontSize: "var(--type-caption)", color: "var(--red)" }}>🚫 立即否定：</span><span style={{ fontSize: "var(--type-caption)", color: "var(--t3)" }}>{negImm.join("、")}</span></div>
          )}
          {negWatch.length > 0 && (
            <div><span style={{ fontSize: "var(--type-caption)", color: "var(--amber)" }}>👁 观察否定：</span><span style={{ fontSize: "var(--type-caption)", color: "var(--t3)" }}>{negWatch.join("、")}</span></div>
          )}
        </div>
      )}
    </div>
  );
}

function RiskSignalBoard({ priorities }: { priorities: NonNullable<AuditStructured["priorities"]> }) {
  const p0 = priorities.filter((p) => p.level === "P0");
  const p1 = priorities.filter((p) => p.level === "P1");
  const p2 = priorities.filter((p) => p.level !== "P0" && p.level !== "P1");

  return (
    <div className="card" style={{ padding: "12px 14px", marginBottom: 12 }}>
      <div style={{ fontSize: "var(--type-body)", color: "var(--t)", marginBottom: 8, fontWeight: 600 }}>
        <Icon name="alert" size={13} className="rf-ic-inline" />风险信号看板
      </div>
      <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(280px, 1fr))", gap: 8 }}>
        {p0.length > 0 && <RiskColumn level="P0" color="var(--red)" items={p0} />}
        {p1.length > 0 && <RiskColumn level="P1" color="var(--amber)" items={p1} />}
        {p2.length > 0 && <RiskColumn level="P2" color="var(--t3)" items={p2} />}
      </div>
    </div>
  );
}

function RiskColumn({ level, color, items }: { level: string; color: string; items: NonNullable<AuditStructured["priorities"]> }) {
  return (
    <div style={{ padding: "8px 10px", background: "var(--bg3)", borderRadius: "var(--r)", border: `1px solid ${color}22` }}>
      <div style={{ fontSize: "var(--type-label)", color, fontWeight: 600, marginBottom: 6 }}>{level} · {items.length} 项</div>
      {items.map((it, i) => (
        <div key={i} style={{ marginBottom: 6, paddingBottom: 6, borderBottom: i < items.length - 1 ? "1px solid var(--b)" : "none" }}>
          <div style={{ fontSize: "var(--type-label)", color: "var(--t)", marginBottom: 2 }}>{it.issue}</div>
          <div style={{ fontSize: "var(--type-caption)", color: "var(--t3)", marginBottom: 2 }}>{it.evidence}</div>
          <div style={{ fontSize: "var(--type-caption)", color: "var(--acc)" }}>→ {it.action}</div>
        </div>
      ))}
    </div>
  );
}

function EvidenceSection({ title, groups, groupKey }: { title: string; groups: EvidenceGroup[]; groupKey: string }) {
  return (
    <>
      <div style={{ fontSize: "var(--type-label)", color: "var(--t2)", margin: "8px 0 4px" }}>{title}</div>
      {groups.map((g, gi) => {
        const label = (g as any)[groupKey] || `#${gi + 1}`;
        return (
          <div key={gi} style={{ marginBottom: 6, paddingLeft: 8, borderLeft: "2px solid var(--b)" }}>
            <div style={{ fontSize: "var(--type-label)", color: "var(--t)", marginBottom: 2 }}>{label}</div>
            {g.bullets.map((b, bi) => (
              <div key={bi} style={{ fontSize: "var(--type-caption)", color: b.label === "推断建议" ? "var(--amber)" : "var(--t3)", marginBottom: 1 }}>
                <span style={{ opacity: 0.6 }}>[{b.label}]</span> {b.text}
              </div>
            ))}
          </div>
        );
      })}
    </>
  );
}
