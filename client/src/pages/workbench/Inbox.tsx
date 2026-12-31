import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useNavigate, useSearchParams } from "react-router-dom";
import { useAuth } from "../../App";
import { primaryItems, toolSections } from "../../lib/navRegistry";
import PersonalMailbox from "./inbox/PersonalMailbox";
import MailView from "./inbox/MailView";
import {
  INBOX_CHANGED_EVENT, fetchInbox, markInboxAllRead, markInboxRead,
  type InboxItem, type InboxKind, type InboxResult,
} from "../../api/insights";
import { errText } from "../../lib/errText";
import { fmtWhen } from "../../components/insights/ui";
import Icon from "../../components/Icon";
import { Button, Card, EmptyState, MetaItem, Notice, PageHeader, Pill, Segmented, Skeleton } from "../../components/ds";

/**
 * 收件箱：需要你看一眼的事都在这儿。
 *
 * 审批、工单、连接失败是「必须处理」的 —— 处理掉才会消失，标已读不算；
 * 异动和定时任务结果是「看过就行」的 —— 点开或「全部已读」即可。
 */

type Filter = "all" | "todo" | InboxKind;

const KIND_ZH: Record<InboxKind, string> = {
  approval: "审批", ticket: "工单", connection: "连接", alert: "异动", schedule: "定时任务", mail: "买家来信", quota: "AI 额度",
};
const SOURCE_NAMES: Record<string, string> = {
  approvals: "待审批", tickets: "领星工单", connections: "连接状态", alerts: "商品异动",
  source_health: "数据源状态", quota: "AI 额度", schedules: "定时任务", mail: "买家来信和平台通知",
};
const KIND_ICON: Record<InboxKind, string> = {
  approval: "approval", ticket: "todo", connection: "lingxing", alert: "bell", schedule: "schedule", mail: "mail", quota: "gauge",
};

/** 看起来像机器原文的报错：HTTP 状态行、JSON、Python 异常。 */
const RAW_ERR = /^(HTTP \d{3}\b|\{|\[|Traceback|[A-Z][A-Za-z]+Error\b)/;

function announce() {
  window.dispatchEvent(new CustomEvent(INBOX_CHANGED_EVENT));
}

/**
 * 摘要是后端用「 · 」拼好的一串。时限和进度那几段单独上色：
 * 「已超过 24 小时」「不到 1 小时」红，6 小时以内橙；「草稿已写好」绿。整句一样灰时看不出哪封急。
 */
function bodyParts(body: string) {
  const parts = body.split(" · ");
  if (parts.length < 2 && !/还剩|已超过|不到 1 小时|草稿已写好/.test(body)) return body;
  const tone = (p: string) => {
    if (/已超过|不到 1 小时/.test(p)) return "bad";
    const h = /还剩 (\d+) 小时/.exec(p);
    if (h) return Number(h[1]) <= 6 ? "warn" : "";
    if (/草稿已写好/.test(p)) return "good";
    return "";
  };
  return parts.map((p, i) => (
    <span key={i}>{i > 0 && " · "}{tone(p) ? <b className={"ibx-tone " + tone(p)}>{p}</b> : p}</span>
  ));
}

export default function Inbox() {
  const { role, permissions } = useAuth();
  const visibility = { isAdmin: role === "admin", permissions };
  const firstBoard = primaryItems(visibility).find(item => item.to !== "/inbox")
    ?? toolSections(visibility)[0]?.items[0];
  const canUseMail = permissions.includes("mail");
  const canSchedule = permissions.includes("schedules");
  const canAnalyze = permissions.includes("analysis");
  const [showMailbox, setShowMailbox] = useState(false);
  const [data, setData] = useState<InboxResult | null>(null);
  const [loading, setLoading] = useState(true);
  const [err, setErr] = useState("");
  const navigate = useNavigate();
  const seq = useRef(0);
  // ?mail=<id>：买家来信在收件箱里就地打开（看原话、改草稿、发送），不另开一个板块。
  const [params, setParams] = useSearchParams();
  // ?filter=mail：自动化页「买家来信」环节的「去看」直接落到这一类
  const [filter, setFilter] = useState<Filter>(() => (params.get("filter") as Filter) || "all");
  const mailId = canUseMail ? params.get("mail") : null;

  const load = useCallback(async () => {
    const my = ++seq.current;
    try {
      const d = await fetchInbox();
      if (my === seq.current) {
        setData(d);
        setErr("");
      }
    } catch {
      if (my === seq.current) setErr("收件箱读取失败。");
    } finally {
      if (my === seq.current) setLoading(false);
    }
  }, []);

  useEffect(() => {
    void load();
    const t = window.setInterval(() => { if (document.visibilityState === "visible") void load(); }, 60000);
    const onChange = () => { void load(); };
    window.addEventListener(INBOX_CHANGED_EVENT, onChange);
    return () => {
      window.clearInterval(t);
      window.removeEventListener(INBOX_CHANGED_EVENT, onChange);
    };
  }, [load]);

  const items = useMemo(() => (data?.items || []).filter((it) =>
    filter === "all" ? true : filter === "todo" ? !!it.sticky : it.kind === filter), [data, filter]);

  const counts = useMemo(() => {
    const c: Record<string, number> = {};
    for (const it of data?.items || []) if (!it.read) c[it.kind] = (c[it.kind] || 0) + 1;
    return c;
  }, [data]);
  const todo = (data?.items || []).filter((it) => it.sticky).length;

  const open = async (it: InboxItem) => {
    if (!it.read && !it.sticky) {
      // 乐观更新：先在界面上标已读，请求失败也不回滚 —— 最坏是下次刷新再出现一次。
      setData((d) => d && { ...d, unread: Math.max(0, d.unread - 1),
        items: d.items.map((x) => (x.id === it.id ? { ...x, read: true } : x)) });
      markInboxRead([it.id]).then(announce).catch(() => undefined);
    }
    navigate(it.link);
  };

  const readAll = async () => {
    try {
      await markInboxAllRead();
      announce();
    } catch (e) {
      setErr(errText(e, "操作失败"));
    }
  };

  const missing = Object.keys(data?.errors ?? {}).map((key) => SOURCE_NAMES[key] ?? "其他消息");
  const incomplete = !!err || missing.length > 0;
  const hasReadable = (data?.items || []).some((it) => !it.read && !it.sticky);

  const sticky = items.filter((it) => it.sticky);
  const rest = items.filter((it) => !it.sticky);
  const row = (it: InboxItem) => (
    <li key={it.id}>
      <button className={"ibx-item " + it.level + (it.read ? " read" : "") + (it.sticky ? " sticky" : "")} onClick={() => void open(it)}>
        <span className={"ibx-ic " + it.kind}><Icon name={KIND_ICON[it.kind]} size={16} /></span>
        <span className="ibx-main">
          <span className="ibx-top">
            {!it.read && !it.sticky && <i className="ibx-unread" aria-label="未读" />}
            <span className="ibx-title">{it.title}</span>
            {it.level === "crit" && <Pill tone="bad">紧急</Pill>}
          </span>
          {it.body && (RAW_ERR.test(it.body)
            // 原始报错（HTTP 400: {"error":…}）：一行等宽浅色，悬停看全文 —— 不让一串 JSON 抢标题的戏
            ? <span className="ibx-body rf-err-line" title={it.body}>{it.body}</span>
            : <span className="ibx-body">{bodyParts(it.body)}</span>)}
        </span>
        <span className="ibx-side">
          <span className="ibx-when dsx-num">{fmtWhen(it.ts)}</span>
          <span className="ibx-kind">{KIND_ZH[it.kind]}</span>
        </span>
        <Icon name="chev-down" size={14} className="ibx-chev" />
      </button>
    </li>
  );

  if (mailId) {
    return (
      <MailView id={mailId}
        onBack={() => { params.delete("mail"); setParams(params, { replace: true }); void load(); }}
        onChanged={announce} />
    );
  }

  return (
    <div className="ib-page dsx-enter">
      <PageHeader<Filter>
        title="收件箱"
        meta={data && <>
          {todo > 0 ? <MetaItem tone="warn">{todo} 件要处理</MetaItem>
            : !incomplete && (firstBoard || canUseMail) && <MetaItem tone="good">没有要处理的</MetaItem>}
          {data.unread > 0 && <MetaItem>{data.unread} 条未读</MetaItem>}
        </>}
        actions={<>
          {canUseMail && <Button icon="mail" onClick={() => setShowMailbox(!showMailbox)}>我的邮箱</Button>}
          {!incomplete && hasReadable && <Button icon="step-ok" onClick={() => void readAll()}>全部已读</Button>}
        </>}
        toolbar={
          <Segmented<Filter> value={filter} onChange={setFilter} options={[
            { value: "all", label: "全部" },
            { value: "todo", label: "要处理", count: todo || undefined },
            ...(canUseMail && (counts.mail || (data?.items || []).some((it) => it.kind === "mail"))
              ? [{ value: "mail" as Filter, label: "买家来信", count: counts.mail }] : []),
            ...(canAnalyze ? [{ value: "alert" as Filter, label: "异动", count: counts.alert }] : []),
            ...(canSchedule ? [{ value: "schedule" as Filter, label: "定时任务", count: counts.schedule }] : []),
            ...((data?.items || []).some((it) => it.kind === "quota")
              ? [{ value: "quota" as Filter, label: "AI 额度", count: counts.quota }] : []),
          ]} />
        }
      />

      {canUseMail && showMailbox && <PersonalMailbox onSynced={announce} />}
      {incomplete && (
        <Notice tone={err ? "bad" : "warn"} action={<Button size="sm" onClick={() => void load()}>重新读取</Button>}>
          {err ? <>{err}{data && "当前显示上次读取的结果。"}</>
            : <>{missing.join("、")}未能读取。消息和数量可能不完整。</>}
        </Notice>
      )}

      {loading && !data ? <Card><Skeleton rows={4} height={20} /></Card> : items.length === 0 ? !incomplete && (
        <Card>
          {filter !== "all" ? (
            <EmptyState icon="bell" title="这一类没有消息"
              action={<Button onClick={() => setFilter("all")}>查看全部消息</Button>} />
          ) : firstBoard ? (
            <EmptyState icon="bell" title="收件箱是空的"
              desc="已开通功能的消息会显示在这里。点左下角账号，选择「本页引导」可查看当前页面的用法。"
              action={<Button onClick={() => navigate(firstBoard.to)}>打开{firstBoard.label}</Button>} />
          ) : canUseMail ? (
            <EmptyState icon="mail" title="暂无来信" desc="在「我的邮箱」里检查邮箱连接和同步状态。"
              action={!showMailbox && <Button onClick={() => setShowMailbox(true)}>打开我的邮箱</Button>} />
          ) : (
            <EmptyState icon="bell" title="当前账号尚未开通业务功能"
              desc="请将登录账号和需要的功能告知主机管理员。在「账号权限」中开通后，刷新页面即可查看入口。"
              action={<Button onClick={() => window.location.reload()}>刷新权限</Button>} />
          )}
        </Card>
      ) : (
        <div className="dsx-stack">
          {sticky.length > 0 && (
            <Card flush title="需要你处理" desc="处理掉才会消失，标已读不算">
              <ul className="ibx-list">{sticky.map(row)}</ul>
            </Card>
          )}
          {rest.length > 0 && (
            <Card flush title={sticky.length > 0 ? "其他消息" : "消息"} desc="看过就行，点开即标为已读">
              <ul className="ibx-list">{rest.map(row)}</ul>
            </Card>
          )}
        </div>
      )}

    </div>
  );
}
