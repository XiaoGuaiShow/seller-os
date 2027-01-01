import { groupedStoreOptions } from "../../lib/storeGroups";
import { useEffect, useMemo, useRef, useState } from "react";
import * as lx from "../../api/lingxing";
import { getSettings } from "../../api/settings";
import { sidCurrencyMap, fmtBudget, symbolOf, type Cur } from "./lingxingCurrency";
import { useConfirm } from "../../components/ConfirmDialog";
import { useLingXing } from "./home/lingxingContext";
import Icon from "../../components/Icon";
import { Button, Card, EmptyState, Notice, Pill, Segmented, Select } from "../../components/ds";
import { useToast } from "../../components/toast";
import { TicketStatus, TICKET_STATUS_ZH, fmtDur, fmtTs, humanErr } from "./lingxingUi";
import { checkLabel, isNegativeMatch, matchLabel, optionLabel, riskTone } from "../../lib/lingxingLabels";
import { agentLabel } from "../../api/globalAgent";

const STATUS_FILTERS: [string, string][] = [
  ["awaiting_human", "待确认"], ["reviewing", "复核中"], ["executed", "已执行"],
  ["pending_verification", "待核验"], ["rollback_failed", "回滚失败"],
  ["verified_applied", "人工核验已生效"], ["verified_not_applied", "人工核验未生效"],
  ["rejected", "已驳回"], ["rolled_back", "已回滚"], ["review_rejected", "复核否决"], ["guardrail_blocked", "护栏拦截"], ["failed", "失败"],
];

/** 写开关开多久：2 小时 / 今天内 / 一直开着（0 = 不自动关）。 */
type OpTtl = "2h" | "today" | "forever";
const TTL_OPTIONS: { value: OpTtl; label: string }[] = [
  { value: "2h", label: "开 2 小时" }, { value: "today", label: "开到今天 24 点" }, { value: "forever", label: "一直开着" },
];
function ttlMinutes(p: OpTtl): number {
  if (p === "forever") return 0;
  if (p === "today") {
    const end = new Date(); end.setHours(24, 0, 0, 0);
    return Math.max(30, Math.round((end.getTime() - Date.now()) / 60000));
  }
  return 120;
}

function actorLabel(actor: string) {
  return actor.replace(/^human-batch:/, "人工批量 · ").replace(/^human:/, "人工 · ")
    .replace(/^automation:/, "自动化 · ").replace(/^agent$/, "AI 助手");
}

function VerifyPending({ ticket, summary, busy, submit }: {
  ticket: any; summary: string; busy: boolean; submit: (body: Record<string, string>) => void;
}) {
  const confirm = useConfirm();
  const [outcome, setOutcome] = useState("");
  const [evidence, setEvidence] = useState("");
  const action = ticket.result?.action === "rollback" ? "回滚" : ticket.result?.action === "execute" ? "执行" : "旧请求";
  const label = outcome === "applied" ? "已生效" : "未生效";
  async function verify() {
    if (!outcome || !evidence.trim() || busy) return;
    if (await confirm({
      title: "确认人工核验结论",
      message: [summary, action + " · " + label, evidence.trim(),
        "已核对领星记录中的店铺、对象、时间和请求。结案后不能修改，不会重发或自动回滚。"].join("\n"),
      confirmText: "确认结案", danger: true,
    })) submit({ outcome, evidence: evidence.trim(), updated_at: ticket.updated_at });
  }
  return <div className="lxt-block">
    <div className="lxt-block-hd">人工核验 · {action}</div>
    <p>请核对领星操作日志或原始回执。只看当前值无法确认本次请求是否生效。依据不足请保持待核验。</p>
    <Select<string> value={outcome} onChange={setOutcome} options={[
      { value: "", label: "选择核验结论" }, { value: "applied", label: action + "已生效" },
      { value: "not_applied", label: action + "未生效" },
    ]} />
    <input className="dsx-input" aria-label="核验依据" value={evidence} maxLength={500}
      placeholder="日志时间、回执编号及核对结果，请勿填写密钥" onChange={e => setEvidence(e.target.value)} />
    <Button disabled={!outcome || !evidence.trim() || busy} onClick={verify}>登记核验结果</Button>
  </div>;
}

type ProfitEvidence = {
  owner: { currency: string };
  family: { parent: string; currency: string; profit: number; units: number; amount: number };
  metric: { spend: number; sales: number; orders: number; clicks: number };
  start: string; end: string; target_acos: number; lag: number;
};

function ProfitFacts({ basis }: { basis: ProfitEvidence }) {
  const { owner, family, metric } = basis;
  if (!owner?.currency || !family?.currency || !metric) return <Notice tone="warn">盈利分析依据不完整，请核对原报告。</Notice>;
  return <div className="lxt-block">
    <div className="lxt-block-hd">建单依据</div>
    <div className="ad-scope">{basis.start} 至 {basis.end} · 剔除最近 {basis.lag} 天 · 父体 {family.parent}</div>
    <dl className="rp-facts">
      {[
        ["父体订单预估毛利", family.profit + " " + family.currency], ["父体销量", family.units], ["父体销售额", family.amount + " " + family.currency],
        ["广告花费", metric.spend + " " + owner.currency], ["归因销售", metric.sales + " " + owner.currency], ["点击", metric.clicks], ["归因订单", metric.orders],
        ["目标 ACOS", Number.isFinite(basis.target_acos) ? (basis.target_acos * 100).toFixed(2) + "%" : "—"],
      ].map(([label, value]) => <div key={label}><dt>{label}</dt><dd>{value ?? "—"}</dd></div>)}
    </dl>
  </div>;
}

export default function LingXingOperate({ focusTicket, onFocusConsumed, approvalOnly = false, onSelect }: {
  approvalOnly?: boolean;
  onSelect?: (id: string) => void;
  focusTicket?: string; onFocusConsumed?: () => void;
}) {
  // status / sellers 走板块级 provider —— 这个组件以前自己每 5 秒轮一次
  // /lingxing/status，而外面的 tab 徽标也在轮同一条。合并后两份会叠在一起打
  // 领星的限流接口（约 340ms/次），挤掉真正要用配额的读操作。
  const { status, sellers, error, loading, reload: reloadLx } = useLingXing();
  const [tickets, setTickets] = useState<any[]>([]);
  const [sel, setSel] = useState<any | null>(null);
  const detailRequest = useRef(0);
  const listRequest = useRef(0);
  const [readError, setReadError] = useState("");
  const [filter, setFilter] = useState<string>("");
  const [outcomes, setOutcomes] = useState<any[]>([]);
  const [checked, setChecked] = useState<Record<string, boolean>>({});
  const [runs, setRuns] = useState<any[]>([]);
  const [runId, setRunId] = useState("");
  const [opTypes, setOpTypes] = useState<any[]>([]);
  const [mForm, setMForm] = useState<any>({ op_type: "keyword_bid" });
  const [showManual, setShowManual] = useState(false);
  const [busy, setBusy] = useState(false);
  const toast = useToast();
  const curMap = useMemo(() => sidCurrencyMap(sellers), [sellers]);
  function currency(i: any): Cur | undefined {
    const code = i?.before?.currency;
    return code ? { code, sym: symbolOf(code) || code + " " } : curMap[String(i?.sid)];
  }
  const confirm = useConfirm();

  useEffect(() => {
    if (approvalOnly) void refreshTickets();
    else void load();
    // 只轮工单：status 由 provider 统一刷新。
    const t = setInterval(() => { void refreshTickets(); }, 5000);
    return () => clearInterval(t);
  }, []);
  async function load() {
    try {
      const [t, r, ot] = await Promise.all([
        lx.listTickets(), lx.listAutoRuns(),
        lx.listOpTypes().catch(() => []),
      ]);
      setTickets(t); setRuns(r);
      setOpTypes(ot);
      if (!runId && r[0]) setRunId(r[0].id);
    } catch (e: any) { toast("error", humanErr(e)); }
  }
  // 手工建单的默认店铺跟着 provider 的店铺列表走（它可能比本组件先到）。
  useEffect(() => {
    if (!approvalOnly && !mForm.sid && sellers[0]) setMForm((f: any) => ({ ...f, sid: sellers[0].sid }));
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [sellers]);
  async function refreshTickets() {
    const request = ++listRequest.current;
    try {
      const t = await lx.listTickets();
      if (request !== listRequest.current) return;
      setTickets(t);
      setReadError("");
    } catch (e) { if (request === listRequest.current) setReadError(humanErr(e)); }
  }

  useEffect(() => {
    if (busy || !sel || !["reviewing", "executing", "pending_verification", "awaiting_human"].includes(sel.status)) return;
    const fresh = tickets.find(t => t.id === sel.id);
    if ((!fresh && approvalOnly) || (fresh && (fresh.status !== sel.status ||
        (sel.status === "pending_verification" && fresh.updated_at !== sel.updated_at)))) void openTicket(sel.id, true);
  }, [tickets]);

  /* 从「优化建议」跳转过来时，自动打开刚生成的工单 */
  useEffect(() => {
    if (focusTicket) { void openTicket(focusTicket); onFocusConsumed?.(); }
    else if (approvalOnly) { ++detailRequest.current; setSel(null); }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [focusTicket]);

  async function toggleOperate(on: boolean, ttlMinutes?: number) {
    setBusy(true);
    try {
      if (on && approvalOnly) {
        const [latest, { settings }] = await Promise.all([lx.getStatus(), getSettings()]);
        if (settings.lingxing_fast_lane_enabled !== false) {
          throw new Error("请先到专员的目标与审批设置关闭免复核，再开启主机写操作");
        }
        if (latest.operate_active || !latest.require_human || !latest.master_enabled ||
            latest.scope_stores !== status?.scope_stores || latest.circuit_reason !== status?.circuit_reason) {
          throw new Error("写操作设置已变化，请重新核对后开启");
        }
      }
      await lx.setOperateSwitch(on, ttlMinutes);
      await reloadLx();   // 写开关变了，顶栏那三个芯片也得跟着变
      toast(on ? "warn" : "success", on ? "操作开关已开启（可写态）" : "操作开关已关闭（恢复只读）");
    } catch (e) {
      toast("error", humanErr(e));
      await reloadLx();
    } finally { setBusy(false); }
  }
  async function genFromRun() {
    if (!runId) return;
    setBusy(true);
    try { const r = await lx.ticketsFromRun(runId); toast("success", `已生成 ${r.created} 张工单（后台复核中）`); await refreshTickets(); }
    catch (e: any) { toast("error", humanErr(e)); } finally { setBusy(false); }
  }
  async function submitManual() {
    setBusy(true);
    try {
      const r = await lx.createManualTicket(mForm);
      toast("success", `工单 ${r.id} 已进入后台复核`);
      setShowManual(false); await refreshTickets(); setSel(r);
    } catch (e: any) { toast("error", humanErr(e)); } finally { setBusy(false); }
  }
  const mSet = (k: string, v: any) => setMForm((f: any) => ({ ...f, [k]: v }));
  async function report(tid: string, download: boolean) {
    try {
      const url = URL.createObjectURL(await lx.getTicketReport(tid, download));
      if (download) {
        const a = document.createElement("a"); a.href = url; a.download = `lingxing-op-${tid}.html`; a.click();
      } else { window.open(url, "_blank"); }
      setTimeout(() => URL.revokeObjectURL(url), 15000);
    } catch (e: any) { toast("error", humanErr(e)); }
  }
  async function openTicket(id: string, silent = false) {
    const request = ++detailRequest.current;
    if (!silent) setSel(null);
    try {
      const ticket = await lx.getTicket(id);
      if (request !== detailRequest.current) return;
      if (ticket.id !== id) throw new Error("返回的工单编号不符，请刷新核对");
      setSel(ticket);
    } catch (e) {
      if (request !== detailRequest.current) return;
      setSel(null);
      toast("error", humanErr(e));
    }
  }
  async function act(id: string, action: string, body: any = {}, okMsg?: string) {
    if (busy) return;
    const request = ++detailRequest.current;
    setBusy(true);
    try {
      const result = await lx.ticketAction(id, action, body);
      if (result.id !== id) throw new Error("返回的工单编号不符，请刷新核对");
      if (request === detailRequest.current) setSel(result);
      const expected: Record<string, string> = { confirm: "executed", reject: "rejected", rollback: "rolled_back" };
      if (okMsg && expected[action] && result.status !== expected[action]) {
        toast("warn", result.error || result.status_label || "操作结果尚未核实，请查看工单");
      } else if (okMsg) toast("success", okMsg);
      await refreshTickets(); await reloadLx();
    } catch (e) {
      toast("error", humanErr(e) + (action === "confirm" && !body.dry_run ? "。请核对原单，勿重复提交。" : ""));
      if (request === detailRequest.current) await openTicket(id, true);
      await refreshTickets();
      await reloadLx();
    } finally { setBusy(false); }
  }

  const active = !!status?.operate_active;
  const allowed = (status?.scope_stores || "").split(/[,，]/).map(s => s.trim()).filter(Boolean);
  const blocked = !status?.master_enabled ? "请先核对主机领星数据开关" : !status.require_human
    ? "请先在专员设置中启用逐项人工确认" : !allowed.length ? "请先在专员设置中选择可写店铺" : "";
  const needsReview = sel?.status === "awaiting_human" && sel.intent?.specialist &&
    (sel.guardrail?.ok !== true || sel.reviews?.approved !== true || sel.reviews?.reviews?.length !== 3);
  const canSend = active && (!approvalOnly || (!blocked && !readError && !error && !needsReview &&
    allowed.includes(String(sel?.intent?.sid))));
  const remain = status?.operate_remaining_seconds || 0;
  const noExpiry = !!status?.operate_no_expiry;
  const [ttlPick, setTtlPick] = useState<OpTtl>("2h");
  const shown = filter ? tickets.filter((t) => t.status === filter) : tickets;
  const counts = useMemo(() => {
    const c: Record<string, number> = {};
    for (const t of tickets) c[t.status] = (c[t.status] || 0) + 1;
    return c;
  }, [tickets]);

  // 专员工单从任一入口都只逐项审批，避免与手工工单一起批量执行。
  const batchable = (t: { status: string; intent?: { specialist?: unknown } }) =>
    !approvalOnly && t.status === "awaiting_human" && !t.intent?.specialist;
  const selectable = shown.filter(batchable);
  const chosenIds = selectable.filter((t) => checked[t.id]).map((t) => t.id);
  function decisionLine(t: any) {
    const i = t.intent;
    if (!i) return "#" + t.id + " · 工单依据缺失，请重新建单";
    const campaign = i.before?.campaign_id || i.campaign_id;
    const group = i.before?.ad_group_id || i.ad_group_id;
    const scope = ["店铺 " + storeName(i.sid) + " · SID " + i.sid, i.before?.profile_id && "广告账户 " + i.before.profile_id, i.before?.currency, campaign && "活动 " + campaign,
      group ? "广告组 " + group : i.campaign_level && "整个活动",
      i.target_id && i.target_id !== campaign && i.target_id !== group && "对象 " + i.target_id].filter(Boolean).join(" / ");
    const change = i.keyword_text ? changeOf(t) + (i.bid != null ? " · " + fmtBudget(i.bid, currency(i)) : "")
      : changeRows(i.before, i.change, currency(i)).map(x => x.label + " " + x.from + " → " + x.to).join("，");
    if (approvalOnly) return ["#" + t.id + " · " + (t.review_label || "复核记录不足"), scope, i.op_label + " · " + change].join("\n");
    return ["#" + t.id, scope, i.op_label, change, t.review_label || "复核记录不足"].join(" · ");
  }
  async function confirmTicket() {
    if (!sel || busy || !canSend) return;
    setBusy(true);
    try {
      if (sel.intent?.specialist && (await getSettings()).settings.lingxing_profit_trial) {
        toast("warn", "商品盈利管理专员仅试用，旧专员工单暂停执行。");
        return;
      }
      if (!await confirm({ title: "确认执行写操作",
        message: "将真实写入领星。\n" + decisionLine(sel) + "\n确定执行？",
        confirmText: "确认执行", danger: true, icon: "⚠" })) return;
    } catch (e) {
      toast("error", "未能核实执行条件，本次未提交。" + humanErr(e));
      return;
    } finally { setBusy(false); }
    await act(sel.id, "confirm", { dry_run: false }, "已执行");
  }
  async function batch(action: "confirm" | "reject") {
    if (!chosenIds.length) return;
    if (chosenIds.length > 50) { toast("warn", "每次最多选择 50 张工单，本批未执行"); return; }
    if (action === "confirm") {
      if (!active) { toast("warn", "请先开启操作开关"); return; }
      const selected = selectable.filter(t => checked[t.id]);
      const ok = await confirm({
        title: `批量确认执行 ${chosenIds.length} 张工单`,
        message: <>
          请逐项核对，确认后将写入领星。
          <div className="lxt-confirm-items" tabIndex={0} aria-label="待执行工单">
            {selected.map(t => <div key={t.id}>{decisionLine(t)}</div>)}
          </div>
          遇到拦截、失败或结果不明即停止，余单不执行。
        </>,
        confirmText: "确认执行", danger: true, icon: "⚠",
      });
      if (!ok) return;
    }
    setBusy(true);
    try {
      setOutcomes([]);
      const r = await lx.batchTicketAction(action, chosenIds);
      const fails = (r.results || []).filter((x: any) => !x.ok);
      toast(fails.length ? "warn" : "success", `批量${action === "confirm" ? "执行" : "驳回"}：成功 ${r.done}/${r.total}`);
      setOutcomes(r.results || []);
      setChecked({}); await refreshTickets(); await reloadLx();
      if (sel) void openTicket(sel.id, true);
    } catch (e: any) {
      toast("error", humanErr(e) + "。请核对各单结果，勿重复提交。");
      setChecked({});
      await refreshTickets(); await reloadLx();
      if (sel) void openTicket(sel.id, true);
    } finally { setBusy(false); }
  }

  const nameOf = (t: any) => t.intent?.target_name || t.intent?.campaign_name || t.intent?.target_id || t.intent?.campaign_id || t.id;
  const changeOf = (t: any) => t.intent?.keyword_text
    ? `新增「${t.intent.keyword_text}」${matchLabel(t.intent.match_type)}` : fmtChange(t.intent?.change, currency(t.intent));
  const storeName = (sid: any) => sellers.find((x) => String(x.sid) === String(sid))?.name || sid;

  return (
    <div className="dsx-stack lxt">
      {(readError || error) && <Notice tone="bad" action={<Button size="sm" onClick={() => { void reloadLx(); void refreshTickets(); }}>重试</Button>}>
        {readError || error}
      </Notice>}
      {status?.circuit_reason && (
        <Notice tone="bad"><b>熔断已触发：</b>{status.circuit_reason}　重新开启操作开关即确认并清除。</Notice>
      )}

      {/* 写操作开关：这一页唯一的「危险」开关，单独一张卡，开着的时候整张卡变成警示色 */}
      <section className={"dsx-card lxt-switch" + (active ? " on" : "")}>
        <div className="lxt-switch-main">
          <span className="lxt-switch-ic"><Icon name={active ? "mode-full" : "mode-readonly"} size={18} /></span>
          <div>
            <div className="lxt-switch-title">写操作开关 · {active ? "已开启，可以写入领星" : "关闭，只读"}</div>
            <div className="lxt-switch-desc">
              {active
                ? (noExpiry ? "一直开着，直到你手动关闭。" : <>剩余 <b className="dsx-num">{fmtDur(remain)}</b> 后自动关闭。</>)
                : approvalOnly ? loading ? "核对主机状态…" : blocked || "逐项人工确认，开启后 30 分钟自动关闭。" : "要执行工单时再打开，可以选开多久。"}
              {!approvalOnly && !status?.master_enabled && " 注意：数据总开关没开，写操作仍会被拦截。"}
            </div>
          </div>
        </div>
        <ol className="lxt-gates" aria-label="每一笔写操作都要过的关">
          <li><b>1</b>按规则复核</li>
          <li><b>2</b>确定性护栏</li>
          <li><b>3</b>核对执行权限</li>
          <li className="end" title="执行前先抓回滚快照，失败自动熔断"><Icon name="step-ok" size={13} />执行</li>
        </ol>
        <div className="lxt-switch-act">
          {active
            ? <Button onClick={() => toggleOperate(false)} disabled={busy}>关闭</Button>
            : approvalOnly ? <Button kind="danger" disabled={busy || !!blocked || !!readError || !!error} onClick={async () => {
                if (await confirm({ title: "临时开启主机广告写操作", danger: true, confirmText: "开启 30 分钟",
                  message: "这会开启整个主机的领星广告写操作。白名单内店铺仍需人工确认，30 分钟后自动关闭。\n"
                    + "可写店铺 SID " + allowed.join("、") + (status?.circuit_reason ? "\n开启后将清除上次熔断，请确认已核实原因。" : "") })) {
                  await toggleOperate(true, 30);
                }
              }}>开启写操作</Button>
            : <>
                <Select<OpTtl> value={ttlPick} onChange={setTtlPick} options={TTL_OPTIONS} />
                <Button kind="danger" disabled={busy} onClick={async () => {
                  const ttl = ttlMinutes(ttlPick);
                  const how = ttl === 0 ? "一直开着，直到你手动关闭" : ttlPick === "today" ? "开到今天 24 点" : "开 2 小时后自动关闭";
                  const extra = ttl === 0 ? "\n\n注意：一直开着期间，如果执行档位切到了「自主执行」，Agent 可以不经你确认直接执行工单。" : "";
                  if (await confirm({ title: "开启操作开关", message: `${how}。执行前仍须核对操作范围、复核结果和当前档位。确定开启？${extra}`,
                                      confirmText: "开启", danger: true, icon: "⚠" })) toggleOperate(true, ttl);
                }}>开启写操作</Button>
              </>}
        </div>
      </section>

      {approvalOnly ? (
        <div className="auto-bar">
          <Select<string> value={filter} onChange={v => { setFilter(v); if (v && sel?.status !== v) onSelect?.(""); }} options={[
            { value: "", label: "全部工单 · " + tickets.length },
            ...STATUS_FILTERS.map(([k, label]) => ({ value: k, label: label + " · " + (counts[k] || 0) })),
          ]} />
          <Button size="sm" disabled={busy} onClick={() => { void refreshTickets(); void reloadLx(); if (sel) void openTicket(sel.id); }}>刷新</Button>
        </div>
      ) : <div className="ads-toolbar">
        <div className="dsx-toolbar-start">
          <Segmented<string> value={filter} onChange={(v) => setFilter(v)} options={[
            { value: "", label: "全部", count: tickets.length },
            ...STATUS_FILTERS.map(([k, l]) => ({ value: k, label: l, count: counts[k] || 0 })),
          ]} />
        </div>
        <div className="dsx-toolbar-end">
          {runs.length > 0 && (
            <>
              <Select<string> icon="assistant" value={runId} onChange={setRunId}
                label={runId ? `AI 分析 ${fmtTs(runs.find((r) => String(r.id) === runId)?.started_at)}` : "选一次 AI 分析"}
                options={runs.map((r) => ({ value: String(r.id), label: fmtTs(r.started_at), sub: r.summary?.slice(0, 30) || r.status }))} />
              <Button onClick={genFromRun} disabled={busy || !runId}>从它生成工单</Button>
            </>
          )}
          <Button kind={showManual ? "secondary" : "primary"} icon={showManual ? "close" : "plus"} onClick={() => setShowManual((v) => !v)}>{showManual ? "收起" : "新建工单"}</Button>
        </div>
      </div>}

      {!approvalOnly && showManual && (() => {
        const op = opTypes.find((o) => o.key === mForm.op_type);
        return (
          <Card title="新建写操作工单" desc="提交后先检查操作范围和幅度，再按当前规则复核"
                actions={<Button kind="primary" onClick={submitManual} disabled={busy || !mForm.sid}>提交进复核</Button>}>
            <div className="lxt-form">
              <label>操作类型
                <Select<string> value={mForm.op_type} onChange={(v) => setMForm({ op_type: v, sid: mForm.sid })}
                  options={opTypes.map((o) => ({ value: o.key, label: o.label }))} /></label>
              <label>店铺
                <Select<string> value={String(mForm.sid ?? "")} onChange={(v) => mSet("sid", Number(v))}
                  label={storeName(mForm.sid) || "选择店铺"}
                  options={groupedStoreOptions(sellers, (x) => String(x.sid))} /></label>
              {(op?.fields || []).map((f: any) => (
                <label key={f.name}>{f.label}{f.required && <span className="lxt-req">*</span>}
                  {f.type === "select"
                    ? <Select<string> value={String(mForm[f.name] ?? "")} onChange={(v) => mSet(f.name, v)}
                        label={optionLabel(mForm[f.name] || "")} options={f.options.map((o: string) => ({ value: o, label: optionLabel(o) }))} />
                    : <input className="dsx-input" value={mForm[f.name] ?? ""} onChange={(e) => mSet(f.name, e.target.value)}
                        inputMode={f.type === "number" ? "decimal" : undefined} placeholder={f.type === "number" ? "数字" : ""} />}
                </label>
              ))}
              <label className="wide">依据 / 理由
                <input className="dsx-input" value={mForm.rationale ?? ""} onChange={(e) => mSet("rationale", e.target.value)} placeholder="为什么这么做（复核会读）" /></label>
            </div>
            <div className="lxt-form-hint">
              {op?.category === "add"
                ? `加词 / 否词是新增操作${op?.reversible ? "（回滚 = 归档这个否定词）" : "（不能一键回滚，撤销要去领星暂停或归档）"}；活动 / 广告组 ID 可在「领星工具 → 数据浏览」查到。`
                : "改竞价 / 预算：当前值自动读取真实值来算幅度护栏；目标 ID 在「领星工具 → 数据浏览」的 SP 关键词 / 定向 / 广告组里查；回滚以执行前的真实值为快照。"}
            </div>
          </Card>
        );
      })()}

      <div className="lxt-split">
        <Card flush title={filter ? TICKET_STATUS_ZH[filter] || filter : "工单"} desc={`${shown.length} 张`}
              actions={selectable.length > 0 && (
                <label className="lxo-check">
                  <input type="checkbox" checked={chosenIds.length === selectable.length && selectable.length > 0}
                    onChange={(e) => { const n: Record<string, boolean> = {}; if (e.target.checked) selectable.forEach((t) => { n[t.id] = true; }); setChecked(n); }} />
                  全选待确认
                </label>
              )}>
          {chosenIds.length > 0 && (
            <div className="lxt-batch">
              <span>已选 <b className="dsx-num">{chosenIds.length}</b> 张</span>
              <Button size="sm" kind="danger" onClick={() => batch("confirm")} disabled={busy || !active}
                      title={active ? "" : "先开启写操作开关"}>确认执行</Button>
              <Button size="sm" onClick={() => batch("reject")} disabled={busy}>驳回</Button>
            </div>
          )}
          {shown.length === 0 ? <EmptyState compact icon="todo" title={filter ? "这个状态下没有工单" : "还没有工单"} desc={filter ? undefined : approvalOnly ? "从商品盈利管理专员的建议中选择要复核的调整。" : "在「广告 → 优化建议」里勾选建议生成，或者点右上角新建。"} /> : (
            <ul className="lxt-list">
              {shown.map((t) => (
                <li key={t.id} className={sel?.id === t.id ? "on" : ""}>
                  {!approvalOnly && <span className="lxt-list-check">
                    {batchable(t) && (
                      <input type="checkbox" checked={!!checked[t.id]} onClick={(e) => e.stopPropagation()}
                        onChange={(e) => setChecked((c) => ({ ...c, [t.id]: e.target.checked }))} />
                    )}
                  </span>}
                  <button disabled={busy} className="lxt-list-main" onClick={() => onSelect && t.id !== focusTicket ? onSelect(t.id) : void openTicket(t.id)}>
                    <span className="lxt-list-top">
                      <span className="lxt-list-name">{nameOf(t)}</span>
                      <TicketStatus s={t.status} />
                    </span>
                    <span className="lxt-list-sub">{approvalOnly && t.intent?.sid && storeName(t.intent.sid) + " · "}{t.intent?.op_label ? `${t.intent.op_label} · ` : ""}{changeOf(t)}</span>
                  </button>
                </li>
              ))}
            </ul>
          )}
        </Card>

        <section className="dsx-card lxt-detail">
          {outcomes.length > 0 && <div className="lxt-block lxt-d-hd" role="status">
            <div className="lxt-block-hd">本批处理结果</div>
            {outcomes.map(r => <div key={r.id}>
              <TicketStatus s={r.status} /> #{r.id}{r.error && " · " + r.error}
            </div>)}
          </div>}
          {!sel ? <EmptyState icon="todo" title="选一张工单" desc="选择工单，查看改动、复核依据和执行结果。" /> : (
            <div className="dsx-enter" key={sel.id}>
              <div className="lxt-d-hd">
                <div className="lxt-d-title">
                  <h2>{nameOf(sel)}</h2>
                  <div className="lxt-d-meta">
                    <TicketStatus s={sel.status} />
                    {sel.intent?.op_label && <Pill tone="info">{sel.intent.op_label}</Pill>}
                    <span className="lxt-d-store"><Icon name="store" size={13} />{storeName(sel.intent?.sid)}</span>
                    <span className="lxt-d-id dsx-num">#{sel.id}</span>
                  </div>
                </div>
              </div>

              <div className="lxt-d-body">
                {sel.status !== "reviewing" && (
                  <div className="lxt-block">
                    <div className="lxt-block-hd">{sel.review_label || "复核记录不足"}</div>
                    {approvalOnly && <div className="ad-scope">
                      SID {sel.intent?.sid} · {sel.intent?.before?.currency}
                      {sel.intent?.before?.profile_id && " · 广告账户 " + sel.intent.before.profile_id}
                      {sel.intent?.target_id && " · 对象 " + sel.intent.target_id}
                    </div>}
                    {sel.decided_by && <div>处理人 {actorLabel(sel.decided_by)}</div>}
                    {sel.result?.previous_actor && <div>原执行人 {actorLabel(sel.result.previous_actor)}</div>}
                    {sel.result?.prev?.response?.request_id && <div>原执行回执编号 {sel.result.prev.response.request_id}</div>}
                    {sel.result?.response?.request_id && <div>回执编号 {String(sel.result.response.request_id)}</div>}
                    {sel.result?.started_at && <div>请求登记时间 {fmtTs(sel.result.started_at)}</div>}
                    {sel.result?.body && !sel.result.dry_run && <details>
                      <summary>核对请求和回执</summary>
                      <pre className="lxt-pre">{JSON.stringify(sel.result, null, 2)}</pre>
                    </details>}
                  </div>
                )}
                {sel.status === "reviewing" ? (
                  <Notice tone="warn" icon="schedule"><span className="lx-spin-dot" />正在后台核对工单，完成后这里自动刷新。</Notice>
                ) : (
                  <div className="lxt-change">
                    {sel.intent?.keyword_text ? (
                      <>
                        <div className="lxt-change-row">
                          <span>{isNegativeMatch(sel.intent.match_type) ? "否定" : "新增"}</span>
                          <span className="lxt-kw">
                            <b>「{sel.intent.keyword_text}」</b>
                            {sel.intent.match_type && (
                              <span className={"lxt-mt " + (isNegativeMatch(sel.intent.match_type) ? "neg" : "pos")}>{matchLabel(sel.intent.match_type)}</span>
                            )}
                          </span>
                        </div>
                        <div className="lxt-change-row"><span>位置</span><span className="lxt-where dsx-num">活动 {sel.intent.campaign_id}{sel.intent.ad_group_id ? ` / 组 ${sel.intent.ad_group_id}` : ""}</span></div>
                        {sel.intent.bid != null && <div className="lxt-change-row"><span>竞价</span><b className="lxt-to dsx-num">{fmtBudget(sel.intent.bid, currency(sel.intent))}</b></div>}
                      </>
                    ) : (
                      // 每个改了的字段一行：「预算 $30 → $25.5（−15%）」。以前是把「改前全部状态」和
                      // 「改后」两串字拼在一起，读出来是「开启 · 预算 $30 → 预算 → $25.5」。
                      changeRows(sel.intent?.before, sel.intent?.change, currency(sel.intent)).map((r) => (
                        <div className="lxt-change-row" key={r.label}>
                          <span>{r.label}</span>
                          <span className="lxt-fromto dsx-num">
                            <span className="lxt-from">{r.from}</span> <span className="lxo-arrow">→</span> <b className="lxt-to">{r.to}</b>
                            {r.pct != null && <span className={"lxt-pct " + (r.pct < 0 ? "down" : "up")}>{r.pct > 0 ? "+" : "−"}{Math.abs(r.pct).toFixed(0)}%</span>}
                          </span>
                        </div>
                      ))
                    )}
                    <div className="lxt-change-row"><span>依据</span><span className="lxt-why">{sel.intent?.rationale || "—"}</span></div>
                  </div>
                )}

                {sel.intent?.specialist && <ProfitFacts basis={sel.intent.specialist} />}
                {sel.guardrail && (
                  <div className="lxt-block">
                    {(() => {
                      const checks: any[] = sel.guardrail?.checks || [];
                      const bad = checks.filter((c) => !c.ok).length;
                      return (
                        <div className="lxt-block-hd">确定性护栏
                          <Pill tone={bad ? "bad" : "good"}>{bad ? `${bad} 项没过` : `${checks.length} 项全过`}</Pill>
                        </div>
                      );
                    })()}
                    <ul className="lxt-checks">
                      {(sel.guardrail?.checks || []).map((c: any, i: number) => (
                        <li key={i} className={c.ok ? "ok" : "no"} title={c.name}>
                          <Icon name={c.ok ? "step-ok" : "step-err"} size={15} />
                          <span>{checkLabel(c.name)}</span>
                          {c.detail && <small>{c.detail}</small>}
                        </li>
                      ))}
                    </ul>
                  </div>
                )}

                {Array.isArray(sel.reviews?.reviews) && sel.review_label !== "复核记录不足" && (
                  <div className="lxt-block">
                    <div className="lxt-block-hd">复核明细</div>
                    <div className="lxt-reviews">
                      {(sel.reviews?.reviews || []).map((r: any, i: number) => (
                        <div key={i} className={"lxt-review " + (r.approve ? "ok" : "no")}>
                          <div className="lxt-review-hd">
                            <b>{r.reviewer}</b>
                            <Pill tone={r.approve ? "good" : "bad"}>{r.approve ? "批准" : "否决"}</Pill>
                          </div>
                          <div className="lxt-review-meta">
                            {r.provider && <span>{r.provider === "none" ? "不可用" : r.provider === "fallback" ? "SellerAgent" : agentLabel(r.provider)}</span>}
                            <span>风险 <b className={"dsx-num lxt-risk is-" + riskTone(r.risk_score)}>{Math.round((r.risk_score ?? 1) * 100)}%</b></span>
                          </div>
                          {r.reasons && <div className="lxt-review-why">{r.reasons}</div>}
                        </div>
                      ))}
                    </div>
                  </div>
                )}

                {sel.result?.dry_run && (
                  <div className="lxt-block">
                    <div className="lxt-block-hd">预览：将发送的请求</div>
                    <pre className="lxt-pre">{JSON.stringify(sel.result.body, null, 1)}</pre>
                  </div>
                )}
                {sel.error && <Notice tone={sel.status === "pending_verification" ? "warn" : "bad"}>{sel.error}</Notice>}
                {sel.status === "pending_verification" && <VerifyPending key={sel.id + sel.updated_at} ticket={sel}
                  busy={busy} summary={decisionLine(sel)} submit={body => act(sel.id, "verify", body, "已登记人工核验结果")} />}
                {sel.result?.verification && <div className="lxt-block">
                  <div className="lxt-block-hd">{sel.result.action === "rollback" ? "回滚" : "请求"} · {sel.status_label}</div>
                  <div>核验人 {actorLabel(sel.result.verification.actor)} · {fmtTs(sel.result.verification.verified_at)}</div>
                  <div>核验依据：{sel.result.verification.evidence}</div>
                  <div>原始提示：{sel.result.verification.original_error}</div>
                </div>}
              </div>

              <div className="lxt-d-foot">
                <div className="lxt-d-foot-start">
                  <Button size="sm" kind="ghost" icon="preview" onClick={() => report(sel.id, false)}>预览报告</Button>
                  <Button size="sm" kind="ghost" icon="download" onClick={() => report(sel.id, true)}>下载报告</Button>
                </div>
                <div className="lxt-d-foot-end">
                  {sel.status === "awaiting_human" && <>
                    {approvalOnly && active && !canSend && <span className="lxt-need">{needsReview ? "未能核实完整复核结果，请刷新工单" : blocked || "请核对店铺白名单与工单状态"}</span>}
                    {!active && <span className="lxt-need">可只读预览，执行需开启写操作</span>}
                    <Button onClick={() => act(sel.id, "reject", {}, "已驳回")} disabled={busy}>驳回</Button>
                    <Button onClick={() => act(sel.id, "confirm", { dry_run: true })} disabled={busy}>预览请求</Button>
                    <Button kind="primary" onClick={confirmTicket} disabled={busy || !canSend}>确认执行</Button>
                  </>}
                  {sel.can_rollback && <Button kind="danger" onClick={async () => { if (await confirm({ title: "回滚操作", message: "仅恢复本单修改的字段。若当前值已变化，系统会停止回滚。", confirmText: "回滚", danger: true, icon: "⚠" })) act(sel.id, "rollback", {}, "已回滚"); }} disabled={busy || !canSend}>回滚</Button>}
                </div>
              </div>
            </div>
          )}
        </section>
      </div>
    </div>
  );
}

function numField(o: any): [string, any] {
  if (o?.daily_budget != null) return ["预算", o.daily_budget];
  if (o?.bid != null) return ["竞价", o.bid];
  if (o?.defaultBid != null) return ["默认竞价", o.defaultBid];
  return ["", null];
}
function fmtChange(c: any, cur?: Cur) {
  if (!c) return "—";
  const a = []; const [lbl, v] = numField(c);
  if (v != null) a.push(`${lbl} → ${fmtBudget(v, cur)}`);
  if (c.state) a.push(`状态 → ${c.state === "paused" ? "暂停" : c.state === "enabled" ? "开启" : c.state}`);
  return a.join(" / ") || "—";
}
/** 改动拆成一行一个字段：标签 / 原值 / 新值 / 涨跌幅。 */
function changeRows(before: any, change: any, cur?: Cur): { label: string; from: string; to: string; pct: number | null }[] {
  if (!change) return [{ label: "改动", from: "—", to: "—", pct: null }];
  const rows: { label: string; from: string; to: string; pct: number | null }[] = [];
  const [lbl, v] = numField(change);
  if (v != null) {
    const [, old] = numField(before || {});
    const o = old != null ? Number(old) : NaN, n = Number(v);
    rows.push({ label: lbl, from: old != null ? fmtBudget(old, cur) : "—", to: fmtBudget(v, cur),
                pct: Number.isFinite(o) && o > 0 && Number.isFinite(n) ? (n - o) / o * 100 : null });
  }
  if (change.state) {
    const st = (x: any) => (x === "paused" ? "暂停" : x === "enabled" ? "开启" : x || "—");
    rows.push({ label: "状态", from: st(before?.state), to: st(change.state), pct: null });
  }
  return rows.length ? rows : [{ label: "改动", from: "—", to: "—", pct: null }];
}
