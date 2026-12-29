import { agentLabel } from "../../api/globalAgent";
import Icon from "../../components/Icon";
import { Card, PageHeader, Skeleton } from "../../components/ds";
import { useEffect, useMemo, useRef, useState } from "react";
import { monitorTokenUsage, type TokenUsageData } from "../../api/client";
import { getAiLog, type AiCall } from "../../api/settings";
import { useAuth } from "../../App";
import QuotaPanel from "../../components/quota/QuotaPanel";

/** 排行里每个模型 / 智能体一种颜色（分类色板：绿 → 蓝 → 橙 → 紫，蓝紫不相邻），一眼分得出谁是谁。
 *  v4 曾统一成一种绿，丢了区分度，已恢复。 */
const SERIES = ["var(--ds-series-1)", "var(--ds-series-2)", "var(--ds-series-3)", "var(--ds-series-4)"];
/** 填充色 → 压白底能读的文字色（同色相加深一档）。 */
const inkOf = (fill: string) => `color-mix(in oklab, ${fill} 78%, #000)`;

export default function AiUsage() {
  const { role } = useAuth();
  const [tokenUsage, setTokenUsage] = useState<TokenUsageData | null>(null);
  const [usageError, setUsageError] = useState(false);

  useEffect(() => {
    const loadUsage = () => monitorTokenUsage().then(data => {
      setTokenUsage(data);
      setUsageError(false);
    }).catch(() => setUsageError(true));
    void loadUsage();
    const timer = window.setInterval(loadUsage, 30_000);
    return () => window.clearInterval(timer);
  }, []);

  return (
    <div className="smx dsx-enter">
      <PageHeader title="AI 用量与账号" />
      <QuotaPanel />

      {usageError && <p role="status">Token 用量刷新失败，稍后自动重试。{tokenUsage && "当前显示上一次的统计。"}</p>}
      {tokenUsage ? <TokenUsagePanel data={tokenUsage} /> : !usageError && (
        <>
          <div className="smx-section-hd"><h2>Token 使用量</h2><p>正在汇总各智能体的会话记录…</p></div>
          <Card><Skeleton rows={4} height={18} /></Card>
        </>
      )}

      {role === "admin" && <RecentCalls />}
    </div>
  );
}

function RecentCalls() {
  const [aiLog, setAiLog] = useState<AiCall[] | null>(null);
  const [failed, setFailed] = useState(false);

  useEffect(() => {
    const loadLog = () => getAiLog().then(calls => {
      setAiLog(calls);
      setFailed(false);
    }).catch(() => setFailed(true));
    void loadLog();
    const timer = window.setInterval(loadLog, 9_000);
    return () => window.clearInterval(timer);
  }, []);

  return (
    <Card>
      <div className="ct">最近 AI 调用</div>
      {failed && <p role="status">调用记录刷新失败，稍后自动重试。{aiLog && "当前显示上一次的记录。"}</p>}
      {!aiLog ? (!failed && <Skeleton rows={2} />) : aiLog.length === 0 ? (
        <div style={{ color: "var(--t3)", fontSize: "var(--type-label)", padding: "4px 0" }}>
          暂无记录（启动后还没有 AI 文本调用）
        </div>
      ) : (
        <div style={{ display: "flex", flexDirection: "column", gap: 5, flex: 1, minHeight: 0, overflowY: "auto" }}>
          {aiLog.map((c, i) => (
            <div
              key={i}
              style={{ display: "flex", alignItems: "center", gap: 10, fontSize: "var(--type-body)", flexWrap: "wrap" }}
              title={c.failures?.length ? "之前失败：\n" + c.failures.join("\n") : ""}
            >
              <span style={{ color: c.ok ? "var(--x-good)" : "var(--red)", width: 14, display: "inline-grid" }}><Icon name={c.ok ? "check" : "x"} size={13} /></span>
              <span style={{ color: "var(--t3)", minWidth: 120 }}>{c.ts.replace("T", " ")}</span>
              <span style={{ fontWeight: 600, color: "var(--t)", minWidth: 80 }}>{c.provider}</span>
              {c.failures && c.failures.length > 0 && (
                <span style={{ color: "var(--amber)" }}>降级 {c.failures.length} 次</span>
              )}
              {c.chars > 0 && <span style={{ color: "var(--t3)" }}>{c.chars} 字</span>}
            </div>
          ))}
        </div>
      )}
    </Card>
  );
}

function fmtTokens(n: number): string {
  if (n < 1000) return String(n);
  if (n < 1_000_000) return (n / 1000).toFixed(1) + "K";
  if (n < 1_000_000_000) return (n / 1_000_000).toFixed(2) + "M";
  return (n / 1_000_000_000).toFixed(2) + "B";
}

function fmtCredits(n?: number): string {
  if (!n) return "-";
  return n >= 100 ? n.toFixed(1) : n.toFixed(3);
}

/* ── Token 日历热力图（GitHub 贡献图式）─────────────────────────────────
   一格 = 一天，深浅 = 当天总 token。取代原来那条只画 14 根柱子的柱状图：
   数据源完全一样（data.daily 的 total_tokens），但时间跨度从 14 天变成 26 周。 */
const HEAT_MAX_WEEKS = 26;
const HEAT_MIN_WEEKS = 8;
const HEAT_WD = ["一", "", "三", "", "五", "", "日"];

function ymd(d: Date): string {
  const m = String(d.getMonth() + 1).padStart(2, "0");
  const day = String(d.getDate()).padStart(2, "0");
  return `${d.getFullYear()}-${m}-${day}`;
}

/** 分位阈值。**不能用 max 线性分档**：真机日用量从 5 万到 19 亿跨四个数量级，
 *  线性五档会把一半的日子压进最浅一格，整张图看着像没在用。样本去重后不足 5 个
 *  时分位数没意义（阈值会撞在一起），退回线性。 */
function heatThresholds(vals: number[]): number[] {
  const nz = vals.filter((v) => v > 0).sort((a, b) => a - b);
  if (nz.length === 0) return [0, 0, 0, 0];
  if (new Set(nz).size < 5) {
    const max = nz[nz.length - 1];
    return [0.2, 0.4, 0.6, 0.8].map((p) => max * p);
  }
  const q = (p: number) => nz[Math.min(nz.length - 1, Math.floor(p * nz.length))];
  return [q(0.2), q(0.4), q(0.6), q(0.8)];
}

function heatLevel(v: number, th: number[]): number {
  if (v <= 0) return 0;
  return v <= th[0] ? 1 : v <= th[1] ? 2 : v <= th[2] ? 3 : v <= th[3] ? 4 : 5;
}

type HeatCell = { key: string; date: Date; row: Record<string, any> | null };

function TokenHeatmap({ daily }: { daily: Array<Record<string, any>> }) {
  const scrollRef = useRef<HTMLDivElement | null>(null);
  const [tip, setTip] = useState<{ x: number; y: number; cell: HeatCell } | null>(null);

  const view = useMemo(() => {
    const byDay = new Map<string, Record<string, any>>();
    for (const r of daily) byDay.set(r.day, r);

    const today = new Date();
    today.setHours(0, 0, 0, 0);
    // 列 = 周，行 = 周一…周日。末列恒为今天所在的这一周。
    const dowMon = (today.getDay() + 6) % 7; // 周一 = 0
    const thisMon = new Date(today);
    thisMon.setDate(thisMon.getDate() - dowMon);

    // 窗口最多 26 周，但**数据不够就收缩**：归档只到 91 天时，画满 26 周等于
    // 左半张图全是空格子，看着像掉了数据。以最早有记录的那一周为界。
    let weeks = HEAT_MAX_WEEKS;
    const oldest = daily.reduce<string | null>(
      (a, r) => ((r.total_tokens || 0) > 0 && (!a || r.day < a) ? r.day : a), null);
    if (oldest) {
      const [oy, om, od] = oldest.split("-").map(Number);
      const od0 = new Date(oy, om - 1, od);
      // 起点要对齐到**最早那天所在周的周一** —— 直接拿那天算跨度，会把它前面
      // 同一周的日子挤到窗口外（实测 91 天的归档只画出 89 天）。
      od0.setDate(od0.getDate() - ((od0.getDay() + 6) % 7));
      const span = Math.round((thisMon.getTime() - od0.getTime()) / 86400000 / 7) + 1;
      weeks = Math.min(HEAT_MAX_WEEKS, Math.max(HEAT_MIN_WEEKS, span));
    }
    const start = new Date(thisMon);
    start.setDate(start.getDate() - (weeks - 1) * 7);

    const columns: Array<Array<HeatCell | null>> = [];
    const vals: number[] = [];
    let sum = 0;
    let activeDays = 0;
    let peak: HeatCell | null = null;

    for (let w = 0; w < weeks; w++) {
      const col: Array<HeatCell | null> = [];
      for (let d = 0; d < 7; d++) {
        const dt = new Date(start);
        dt.setDate(start.getDate() + w * 7 + d);
        if (dt.getTime() > today.getTime()) {
          col.push(null); // 未来的日子：占位撑住网格，但不画格子
          continue;
        }
        const key = ymd(dt);
        const row = byDay.get(key) || null;
        const v = row?.total_tokens || 0;
        if (v > 0) {
          vals.push(v);
          sum += v;
          activeDays += 1;
          if (!peak || v > (peak.row?.total_tokens || 0)) peak = { key, date: dt, row };
        }
        col.push({ key, date: dt, row });
      }
      columns.push(col);
    }

    // 月份标签：按月把列切成连续段，段首打标签。**窄段整段不打**（首尾那半个月
    // 常常只占 1 列，标签会压到下一个月头上）—— 跳过的是标签，不是月份本身，
    // 所以不会再出现「2月 → 4月」这种把整个 3 月吞掉的错位。
    const months: Array<{ col: number; text: string }> = [];
    const colMonth = columns.map((col) => (col.find((c) => c) as HeatCell | undefined)?.date.getMonth() ?? -1);
    let segStart = 0;
    for (let i = 1; i <= colMonth.length; i++) {
      if (i < colMonth.length && colMonth[i] === colMonth[segStart]) continue;
      if (colMonth[segStart] >= 0 && i - segStart >= 3) {
        months.push({ col: segStart, text: `${colMonth[segStart] + 1}月` });
      }
      segStart = i;
    }

    return { columns, months, thresholds: heatThresholds(vals), sum, activeDays, peak, weeks };
  }, [daily]);

  // 默认滚到最右边 —— 最近的日子才是要看的。
  useEffect(() => {
    const el = scrollRef.current;
    if (el) el.scrollLeft = el.scrollWidth;
  }, [view]);

  const { columns, months, thresholds, sum, activeDays, peak, weeks } = view;

  return (
    <div className="heat" onMouseLeave={() => setTip(null)}>
      <div className="heat-wrap">
        <div className="heat-wd">
          {HEAT_WD.map((w, i) => (
            <span key={i}>{w}</span>
          ))}
        </div>
        <div className="heat-scroll" ref={scrollRef}>
          <div className="heat-months">
            {months.map((m) => (
              <span key={m.col} style={{ left: `calc(${m.col} * (var(--hc) + var(--hg)))` }}>
                {m.text}
              </span>
            ))}
          </div>
          <div className="heat-grid">
            {columns.map((col, w) =>
              col.map((cell, d) => {
                if (!cell) return <div key={`${w}-${d}`} className="heat-cell heat-void" />;
                const v = cell.row?.total_tokens || 0;
                return (
                  <div
                    key={`${w}-${d}`}
                    className={`heat-cell heat-l${heatLevel(v, thresholds)}`}
                    onMouseEnter={(e) => {
                      const r = (e.currentTarget as HTMLElement).getBoundingClientRect();
                      setTip({ x: r.left + r.width / 2, y: r.top, cell });
                    }}
                  />
                );
              })
            )}
          </div>
        </div>
      </div>

      <div className="heat-foot">
        <span>
          近 {weeks} 周合计 <b>{fmtTokens(sum)}</b>
          <span className="neu">
            {" · "}{activeDays} 天有记录{activeDays ? ` · 日均 ${fmtTokens(Math.round(sum / activeDays))}` : ""}
            {peak ? ` · 峰值 ${fmtTokens(peak.row?.total_tokens || 0)}（${peak.key.slice(5)}）` : ""}
          </span>
        </span>
        <span className="heat-legend">
          少
          <i className="heat-cell heat-l0" />
          <i className="heat-cell heat-l1" />
          <i className="heat-cell heat-l2" />
          <i className="heat-cell heat-l3" />
          <i className="heat-cell heat-l4" />
          <i className="heat-cell heat-l5" />
          多
        </span>
      </div>

      {/* 贴着视口顶部的格子（页面刚滚到卡片露头时）气泡会飞出屏幕 —— 翻到格子下方 */}
      {tip && (
        <div
          className="heat-tip"
          style={
            tip.y < 110
              ? { left: tip.x, top: tip.y + 19, transform: "translate(-50%, 0)" }
              : { left: tip.x, top: tip.y - 8 }
          }
        >
          <div style={{ color: "var(--t2)" }}>{tip.cell.key}</div>
          {tip.cell.row ? (
            <>
              <div>
                总计 <b style={{ color: "var(--acc)" }}>{fmtTokens(tip.cell.row.total_tokens)}</b> Token
              </div>
              <div style={{ color: "var(--t2)" }}>
                入 {fmtTokens(tip.cell.row.input_tokens)} · 出 {fmtTokens(tip.cell.row.output_tokens)} · 缓存{" "}
                {fmtTokens((tip.cell.row.cache_read_tokens || 0) + (tip.cell.row.cache_write_tokens || 0))}
              </div>
              <div style={{ color: "var(--t2)" }}>
                {tip.cell.row.sessions} 次会话 · ${(tip.cell.row.cost_usd || 0).toFixed(2)}
              </div>
            </>
          ) : (
            <div style={{ color: "var(--t3)" }}>无使用记录</div>
          )}
        </div>
      )}
    </div>
  );
}

function TokenUsagePanel({ data }: { data: TokenUsageData }) {
  const [tab, setTab] = useState<"daily" | "weekly" | "monthly">("daily");
  const list: Array<Record<string, any>> = tab === "daily" ? data.daily : tab === "weekly" ? data.weekly : data.monthly;
  const labelKey = tab === "daily" ? "day" : tab === "weekly" ? "week" : "month";

  const today = data.daily[0];
  const thisWeek = data.weekly[0];
  const thisMonth = data.monthly[0];
  const todayTop = data.today_agents?.[0];
  const totals = data.totals;

  return (
    <>
      <div className="smx-section-hd"><h2>Token 使用量</h2><p>所有智能体的累计用量和参考花费，含缓存读写</p></div>

      {/* Grand totals — cumulative across all sources & full history */}
      {totals && (
        <div className="g4 mb14">
          <div className="met">
            <div className="ml">累计总 Token</div>
            <div className="mv" style={{ color: "var(--acc)" }}>{fmtTokens(totals.total_tokens)}</div>
            <div className="ms neu">{totals.sessions} 次会话 · 含缓存读写</div>
          </div>
          <div className="met">
            <div className="ml">累计参考金额</div>
            <div className="mv" style={{ color: "var(--amber)" }}>${totals.cost_usd.toFixed(2)}</div>
            <div className="ms neu">含缓存折算</div>
          </div>
          <div className="met">
            <div className="ml">累计输入</div>
            <div className="mv" style={{ color: "var(--blue)" }}>{fmtTokens(totals.input_tokens)}</div>
            <div className="ms neu">缓存读取 {fmtTokens(totals.cache_read_tokens)}</div>
          </div>
          <div className="met">
            <div className="ml">累计输出</div>
            <div className="mv" style={{ color: "var(--purple)" }}>{fmtTokens(totals.output_tokens)}</div>
            <div className="ms neu">缓存写入 {fmtTokens(totals.cache_write_tokens)}</div>
          </div>
        </div>
      )}

      {/* Summary metrics */}
      <div className="g4 mb14">
        <div className="met">
          <div className="ml">今日 Token</div>
          <div className="mv" style={{ color: "var(--acc)" }}>{fmtTokens(today?.total_tokens || 0)}</div>
          <div className="ms neu">{today?.sessions || 0} 次会话</div>
        </div>
        <div className="met">
          <div className="ml">本周 Token</div>
          <div className="mv" style={{ color: "var(--blue)" }}>{fmtTokens(thisWeek?.total_tokens || 0)}</div>
          <div className="ms neu">{thisWeek?.sessions || 0} 次会话</div>
        </div>
        <div className="met">
          <div className="ml">本月 Token</div>
          <div className="mv" style={{ color: "var(--purple)" }}>{fmtTokens(thisMonth?.total_tokens || 0)}</div>
          <div className="ms neu">{thisMonth?.sessions || 0} 次会话</div>
        </div>
        <div className="met">
          <div className="ml">今日最高</div>
          <div className="mv" style={{ color: "var(--amber)" }}>{agentLabel(todayTop?.agent) || "-"}</div>
          <div className="ms neu">{todayTop ? fmtTokens(todayTop.total_tokens) : "暂无"} Token</div>
        </div>
      </div>

      <div className="g2 mb14 smx-token-grid">
        {/* Chart + Table */}
        <div className="card">
          <div className="ct">每日 Token 使用量</div>

          {/* 日历热力图：一格一天，深浅 = 当天总 token */}
          <TokenHeatmap daily={data.daily} />

          {/* 明细表 —— 日/周/月三档只切这张表，热力图恒为日粒度 */}
          <div className="heat-tabs">
            <span>明细</span>
            <div style={{ display: "flex", gap: 0 }}>
              {(["daily", "weekly", "monthly"] as const).map((t) => (
                <button
                  key={t}
                  onClick={() => setTab(t)}
                  className={`tab${tab === t ? " active" : ""}`}
                  style={{ padding: "3px 10px", fontSize: "var(--type-caption)", borderBottom: "none" }}
                >
                  {t === "daily" ? "日" : t === "weekly" ? "周" : "月"}
                </button>
              ))}
            </div>
          </div>

          <div className="dsx-table-wrap">
            <table className="tbl" style={{ marginTop: 6 }}>
              <thead>
                <tr>
                  <th>{tab === "daily" ? "日期" : tab === "weekly" ? "周" : "月份"}</th>
                  <th className="num">输入</th>
                  <th className="num">输出</th>
                  <th className="num">缓存</th>
                  <th className="num">总计</th>
                  <th className="num">费用</th>
                  <th className="num">会话</th>
                </tr>
              </thead>
              <tbody>
                {list.slice(0, 10).map((row: any, i: number) => (
                  <tr key={i}>
                    <td className="dsx-num" style={{ whiteSpace: "nowrap" }}>{row[labelKey]}</td>
                    <td className="num">{fmtTokens(row.input_tokens)}</td>
                    <td className="num">{fmtTokens(row.output_tokens)}</td>
                    <td className="num">
                      {fmtTokens((row.cache_read_tokens || 0) + (row.cache_write_tokens || 0))}
                    </td>
                    <td className="num" style={{ fontWeight: 500, color: "var(--x-good, var(--acc))" }}>{fmtTokens(row.total_tokens)}</td>
                    <td className="num" style={{ color: "var(--x-warn, var(--amber))" }}>${(row.cost_usd || 0).toFixed(2)}</td>
                    <td className="num">{row.sessions}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>

        {/* Model breakdown */}
        <div className="card">
          <div className="ct">模型分布（全量）</div>
          {data.models.length > 0 ? (
            <>
              {data.models.slice(0, 8).map((m, i) => {
                const pct = Math.min(100, (m.total_tokens / (data.models[0]?.total_tokens || 1)) * 100);
                                const c = SERIES[i % SERIES.length];
                return (
                  <div className="gauge-row" key={i}>
                    <div className="gauge-label rf-ellipsis" style={{ width: 132 }} title={m.model}>{m.model}</div>
                    <div className="gauge-bar">
                      <div className="gauge-fill" style={{ width: `${pct}%`, background: c }} />
                    </div>
                    <div className="gauge-val dsx-num" style={{ color: inkOf(c), width: 64 }}>{fmtTokens(m.total_tokens)}</div>
                  </div>
                );
              })}
              <div className="dsx-table-wrap" style={{ borderTop: "1px solid var(--b)", marginTop: 10, paddingTop: 8 }}>
                <table className="tbl">
                  <thead>
                    <tr><th>模型</th><th>会话</th><th>Token</th><th>费用</th></tr>
                  </thead>
                  <tbody>
                    {data.models.slice(0, 8).map((m, i) => (
                      <tr key={i}>
                        <td>{m.model}</td>
                        <td>{m.sessions}</td>
                        <td style={{ color: "var(--acc)" }}>{fmtTokens(m.total_tokens)}</td>
                        <td style={{ color: "var(--amber)" }}>${(m.cost_usd || 0).toFixed(2)}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </>
          ) : (
            <div style={{ color: "var(--t3)", fontSize: "var(--type-label)" }}>暂无数据</div>
          )}
        </div>
      </div>

      <div className="g2 mb14">
        <div className="card">
          <div className="ct">今日智能体 Token 排行</div>
          {data.today_agents && data.today_agents.length > 0 ? (
            data.today_agents.map((a, i) => {
              const pct = Math.min(100, (a.total_tokens / (data.today_agents[0]?.total_tokens || 1)) * 100);
                            const c = SERIES[i % SERIES.length];
              return (
                <div key={a.agent}>
                  <div className="gauge-row">
                    <div className="gauge-label" style={{ width: 90 }}>{agentLabel(a.agent)}</div>
                    <div className="gauge-bar">
                      <div className="gauge-fill" style={{ width: `${pct}%`, background: c }} />
                    </div>
                    <div className="gauge-val dsx-num" style={{ color: inkOf(c), width: 72 }}>{fmtTokens(a.total_tokens)}</div>
                  </div>
                  {a.credits > 0 && (
                    <div style={{ color: "var(--t3)", fontSize: "var(--type-label)", margin: "-2px 0 5px 90px" }}>
                      {fmtCredits(a.credits)} credits
                    </div>
                  )}
                </div>
              );
            })
          ) : (
            <div style={{ color: "var(--t3)", fontSize: "var(--type-label)" }}>今日暂无可统计 token</div>
          )}
          <div style={{ marginTop: 8, color: "var(--t3)", fontSize: "var(--type-label)" }}>
            按服务器本地日期统计，时区：{data.timezone || "Asia/Shanghai"}
          </div>
        </div>

        <div className="card">
          <div className="ct">智能体累计排行（全部历史）</div>
          {data.agents && data.agents.length > 0 ? (
            data.agents.map((a, i) => {
              const pct = Math.min(100, (a.total_tokens / (data.agents[0]?.total_tokens || 1)) * 100);
                            const c = SERIES[i % SERIES.length];
              return (
                <div key={a.agent}>
                  <div className="gauge-row">
                    <div className="gauge-label" style={{ width: 90 }}>{agentLabel(a.agent)}</div>
                    <div className="gauge-bar">
                      <div className="gauge-fill" style={{ width: `${pct}%`, background: c }} />
                    </div>
                    <div className="gauge-val dsx-num" style={{ color: inkOf(c), width: 72 }}>{fmtTokens(a.total_tokens)}</div>
                  </div>
                  {a.credits > 0 && (
                    <div style={{ color: "var(--t3)", fontSize: "var(--type-label)", margin: "-2px 0 5px 90px" }}>
                      {fmtCredits(a.credits)} credits
                    </div>
                  )}
                </div>
              );
            })
          ) : (
            <div style={{ color: "var(--t3)", fontSize: "var(--type-label)" }}>暂无数据</div>
          )}
        </div>
      </div>

      {data.coverage && data.coverage.length > 0 && (
        <div className="card" style={{ marginTop: 10 }}>
          <div className="ct">统计数据源覆盖</div>
          <div className="dsx-table-wrap">
            <table className="tbl">
              <thead>
                <tr><th>来源</th><th>状态</th><th className="num">会话</th><th className="num">Token</th><th className="num">Credits</th></tr>
              </thead>
              <tbody>
                {data.coverage.map((row) => (
                  <tr key={`${row.source}-${row.path}`}>
                    <td title={row.path}>{agentLabel(row.source)}</td>
                    <td><CoverageStatus status={row.status} /></td>
                    <td className="num">{row.sessions}</td>
                    <td className="num" style={{ color: row.total_tokens ? "var(--x-good, var(--acc))" : "var(--t3)" }}>{fmtTokens(row.total_tokens || 0)}</td>
                    <td className="num" style={{ color: row.credits ? "var(--x-warn, var(--amber))" : "var(--t3)" }}>{fmtCredits(row.credits)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      )}
    </>
  );
}

/** 用量统计数据源的覆盖状态：后端给的是英文枚举，这里翻成中文徽标。 */
const COVERAGE_ZH: Record<string, { text: string; tone: "good" | "warn" | "bad" | "info" | "" }> = {
  included: { text: "已统计", tone: "good" },
  missing: { text: "未找到", tone: "" },
  "from-archive": { text: "来自归档", tone: "info" },
  "estimated-from-context-usage": { text: "按上下文估算", tone: "warn" },
};

function CoverageStatus({ status }: { status: string }) {
  const m = COVERAGE_ZH[status];
  return <span className={"dsx-pill" + (m?.tone ? " " + m.tone : "")} title={status}>{m?.text || status}</span>;
}
