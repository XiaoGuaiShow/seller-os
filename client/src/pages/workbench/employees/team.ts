import type { AutoOverview, AutoStep } from "../../../api/automation";
import { accountLocal } from "../../../lib/accountStorage";

export const AD = "lx_advisory";
export const roles = [
  { id: AD, title: "商品盈利管理专员", short: "盈利专员", job: "跟踪父体毛利，结合库存、增长、退款和广告证据查明原因，复盘已执行的工单。" },
  { id: "stock_alert", title: "库存专员", short: "库存专员", job: "跟踪库存周转，排查断货、补货与积压风险。" },
  { id: "listing_watch", title: "Listing 专员", short: "Listing 专员", job: "监控自有商品的标题、主图、价格和评分变化。" },
  { id: "category_weekly", title: "竞品分析专员", short: "竞品专员", job: "复盘类目、关键词及竞品的每周变化。" },
  { id: "category_scan", title: "选品专员", short: "选品", job: "扫描类目增长信号，整理值得跟进的选品机会。" },
  { id: "restock", title: "补货专员", short: "补货", job: "根据销量与库存核算补货建议。" },
  { id: "ad_patrol", title: "广告巡检专员", short: "巡检", job: "巡检预算和花费异常，收集需要复核的搜索词。" },
];
export type Member = typeof roles[number] & { step: AutoStep; seat: number };
export const storageKey = "employees.extra.v1";
export function readRoster(): string[] {
  try {
    const ids: unknown = JSON.parse(accountLocal.getItem(storageKey) || "[]");
    return Array.isArray(ids) ? roles.slice(4).filter(r => ids.includes(r.id)).map(r => r.id) : [];
  } catch { return []; }
}

// 不按任务名匹配自建计划。页面可见性和任务启停互相独立。
export function members(data: AutoOverview): Member[] {
  return roles.flatMap((role, seat) => {
    const step = data.steps.find(s => s.id === role.id);
    return step ? [{ ...role, step, seat }] : [];
  });
}
export function enabled(s: AutoStep) {
  return s.state !== "off" && s.state !== "stopped";
}
export type Order = {
  id: string; created_at: string; status: string; source?: string; error?: string;
  intent?: {
    op_label?: string; target_name?: string; target_id?: string; sid?: number; rationale?: string;
    before?: { bid?: number; daily_budget?: number; state?: string };
    change?: { bid?: number; daily_budget?: number; state?: string };
    specialist?: {
      owner?: { currency: string }; start: string; end: string;
      family?: { parent: string; profit: number; currency: string };
      metric?: { spend: number; sales: number; clicks: number; orders: number };
    };
  };
};
export const pending = (o: Order) => o.status === "awaiting_human" || o.status === "pending_verification";
export const owned = (o: Order) => !!o.intent?.specialist && !!o.source?.startsWith("run:");
export const statusOf = (m: Member, orders: Order[]) => {
  if (m.id === AD && orders.some(o => owned(o) && o.status === "pending_verification")) return ["待核验", "bad"];
  if (m.id === AD && orders.some(o => owned(o) && o.status === "awaiting_human")) return ["待确认", "warn"];
  const s = m.step;
  if (s.running) return ["工作中", "good"];
  if (s.state === "error" || s.blocked) return [s.blocked ? "待配置" : "需处理", "bad"];
  if (!enabled(s)) return [s.state === "off" ? "未启用" : "已暂停", "idle"];
  if (s.last?.verdict === "act" && s.last.decision_count !== 0) return ["需关注", "warn"];
  if (s.last?.verdict === "nodata") return ["数据不足", "warn"];
  return [s.state_word || "在岗", "good"];
};
export const summary = (m: Member) => {
  const s = m.step;
  if (s.running) return s.progress || "正在执行" + s.name;
  return s.blocked || s.error || s.last?.headline || m.job;
};
export function money(value?: number, currency?: string) {
  if (typeof value !== "number" || !Number.isFinite(value) || !currency) return "待核实";
  const v = value.toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 4 });
  return currency === "USD" ? (v.startsWith("-") ? "−$" + v.slice(1) : "$" + v) : v + " " + currency;
}
export function adjustment(o: Order) {
  const i = o.intent;
  const c = i?.change;
  const currency = i?.specialist?.owner?.currency;
  const field = c?.bid != null ? "bid" : c?.daily_budget != null ? "daily_budget" : null;
  if (field) {
    const prev = i?.before?.[field], next = c?.[field];
    const name = field === "bid" ? "定向竞价" : "日预算";
    const diff = typeof prev === "number" && prev > 0 && typeof next === "number" ? (next / prev - 1) * 100 : null;
    return { name: diff == null || !diff ? name : (diff > 0 ? "提高" : "降低") + name,
      before: money(prev, currency), after: money(next, currency),
      change: diff != null ? (diff > 0 ? "+" : "") + Number(diff.toFixed(2)) + "%" : "" };
  }
  const label = (state?: string) => state === "enabled" ? "启用" : state === "paused" ? "暂停" : "待核实";
  if (c?.state) return { name: label(c.state) + "活动", before: label(i?.before?.state), after: label(c.state), change: "" };
  return { name: i?.op_label || "广告工单", before: "", after: "", change: "" };
}

export type Decision = { id: string; title: string; by: string; status: string; text: string; to: string;
  order?: Order; member?: Member };
export const profile = (m: Member, panel = "report") => "/employees?member=" + m.id + "&panel=" + panel;
export const tab = (name: string) => "/employees?tab=" + name;

export function queue(team: Member[], orders: Order[], header: AutoOverview["header"]): Decision[] {
  const ad = team.find(m => m.id === AD);
  const rows: Decision[] = orders.filter(pending).map(o => ({
    id: "ticket-" + o.id, title: owned(o) ? adjustment(o).name : o.intent?.op_label || "广告工单",
    by: owned(o) && ad ? ad.title : "主机广告审批", status: o.status === "pending_verification" ? "待核验" : "待确认",
    text: o.intent?.rationale || o.error || "请核对原始工单。", to: "/automation?step=ad_tickets&focus=" + encodeURIComponent(o.id),
    order: o, member: owned(o) ? ad : undefined,
  }));
  rows.sort((a, b) => Number(b.status === "待核验") - Number(a.status === "待核验"));
  for (const m of team) {
    const s = m.step;
    const decision = s.last?.verdict === "act" && s.last.decision_count !== 0;
    if (s.running || (!decision && !s.blocked && s.state !== "error")) continue;
    // 仅合并同一次运行的单项报告。旧工单或多项报告都不能遮住新的建议。
    const last = s.last;
    if (m.id === AD && !s.blocked && s.state !== "error" && last?.count === 1 && last.decision_count == null && last.id.startsWith("lx:") &&
      rows.some(r => r.member === ad && r.order?.source === "run:" + last.id.slice(3))) continue;
    rows.push({ id: m.id, title: s.name, member: m, by: m.title, status: s.blocked || s.state === "error" ? "需处理" : "待查看",
      text: summary(m), to: m.id === AD && last?.decision_count && !s.blocked && s.state !== "error" ? tab("desk") : profile(m, "runs") });
  }
  if (header.pending_by?.approvals) rows.push({ id: "approvals", title: "任务台操作请求", by: "待审批", status: "待处理",
    text: header.pending_by.approvals + " 项会话操作请求等待你确认。", to: "/approvals" });
  if (header.pending_by?.mail) rows.push({ id: "mail", title: "待处理来信", by: "收件箱", status: "待查看",
    text: header.pending_by.mail + " 封买家来信待处理。", to: "/inbox" });
  return rows;
}
