import { useEffect, useMemo, useRef, useState } from "react";
import { useNavigate } from "react-router-dom";
import { openSettings } from "../../../lib/settingsNav";
import { accountSession } from "../../../lib/accountStorage";
import {
  answer, archiveThread, needsModelSettings, openThread, startThread,
  type Message, type Mode, type Session,
} from "../../../api/personalChat";
import type { ReadKind, StoreRequest } from "../../../api/schedules";
import { StoreScope, reportOptions, windowLabel } from "../StoreScope";
import PersonalMemory from "../PersonalMemory";
import AppDialog from "../../../components/AppDialog";
import { Button, Notice, Select } from "../../../components/ds";
import { errText } from "../../../lib/errText";
import { useAuth } from "../../../App";
import { sceneChips } from "../../../lib/navRegistry";
import { useStickToBottom } from "../../../lib/useStickToBottom";
import { notifyConsoleSessionsChanged } from "../../../api/consoleSessions";
import Composer from "../../../components/console/Composer";
import { ConsoleSurface } from "./ConsoleViews";
import type { Turn } from "../consoleModel";

const modes = [
  { value: "general", label: "普通对话" },
  { value: "knowledge", label: "知识库问答" },
  { value: "amazon_operator", label: "运营问答" },
] as const;

function AttachReport({ onSelect, onClose }: { onSelect: (v: StoreRequest) => void; onClose: () => void }) {
  const [plan, setPlan] = useState<StoreRequest>({ kind: "overview", sid: 0, days: 1 });
  return <AppDialog title="引用店铺报表" width={660} onClose={onClose}>
    <div className="schx-form" style={{ padding: 20 }}>
      <div className="schx-field">
        <span>本轮报表</span>
        <Select<ReadKind> options={reportOptions} value={plan.kind} onChange={kind =>
          setPlan({ ...plan, kind, days: kind === "inventory" ? 1 : plan.days })} />
      </div>
      <StoreScope plan={plan} onChange={v => { if (v.kind !== "sync") setPlan({ ...v, kind: v.kind }); }} />
      <small>发送时读取所选店铺的汇总，交给模型作答。报表会随本轮答复保存，不会改动领星数据。</small>
      <div className="schx-form-foot">
        <Button onClick={onClose}>取消</Button>
        <Button kind="primary" disabled={!plan.sid} onClick={() => onSelect(plan)}>本轮引用</Button>
      </div>
    </div>
  </AppDialog>;
}

/** 个人任务只读写当前统一账号的会话，复用任务台的输入、对话流和滚动。 */
export default function AccountTask({ query }: { query: URLSearchParams }) {
  const navigate = useNavigate();
  const { permissions } = useAuth();
  const knowledge = permissions.includes("brain");
  const id = query.get("thread") || "";
  const reportId = query.get("report") || "";
  const [current, setCurrent] = useState<Session>();
  const [mode, setMode] = useState<Mode>("general");
  const [messages, setMessages] = useState<Message[]>([]);
  const [draft, setDraft] = useState(query.get("q") || "");
  const [pending, setPending] = useState("");
  const [report, setReport] = useState<StoreRequest>();
  const [choosing, setChoosing] = useState(false);
  const [semantic, setSemantic] = useState(false);
  const [loading, setLoading] = useState(!!id && id !== "new");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<{ message: string; checkModel?: boolean }>();
  const active = useRef(false);
  const bodyRef = useRef<HTMLDivElement>(null);
  const turns = useMemo<Turn[]>(() => {
    const items: Turn[] = messages.map(({ id, role, content, citations }) =>
      ({ id, role, text: content, citations, restored: true }));
    if (pending) items.push({ id: "pending", role: "user", text: pending },
      { id: "answer", role: "assistant", text: "", running: true });
    return items;
  }, [messages, pending]);
  const { atBottom, scrollToBottom } = useStickToBottom(bodyRef, [turns]);

  useEffect(() => {
    active.current = true;
    if (id && id !== "new") {
      openThread(id).then(thread => {
        if (!active.current) return;
        setCurrent(thread.session);
        setMode(thread.session.mode);
        setMessages(thread.messages);
      }).catch(e => {
        if (active.current) setError({ message: errText(e, "读取会话失败") });
      }).finally(() => { if (active.current) setLoading(false); });
    } else if (/^[a-f0-9-]{36}$/.test(reportId)) {
      const key = "report." + reportId;
      const text = accountSession.getItem(key);
      if (text) {
        setDraft(text);
        accountSession.removeItem(key);
      }
    }
    return () => { active.current = false; };
  }, [id, reportId]);

  async function toggleArchive() {
    if (!current || busy) return;
    setBusy(true);
    try {
      const result = await archiveThread(current.id, !current.archived);
      notifyConsoleSessionsChanged();
      if (active.current) setCurrent(result.session);
    } catch (e) {
      setError({ message: errText(e, "更新会话失败") });
    } finally { setBusy(false); }
  }

  const unavailable = !!id && id !== "new" && !current;
  const denied = mode !== "general" && !knowledge;
  const readOnly = unavailable || denied || !!current?.archived;
  async function send(text: string) {
    const question = text.trim();
    if (busy || readOnly || !question) return;
    if (semantic && question.length > 500) {
      setError({ message: "语义检索每次最多 500 字，请缩短问题或取消语义检索。" });
      return;
    }
    setBusy(true);
    setPending(question);
    setError(undefined);
    let session = current;
    try {
      if (!session) {
        session = (await startThread(mode)).session;
        setCurrent(session);
      }
      const result = await answer(session.id, question, report, semantic);
      if (!active.current) return;
      setReport(undefined);
      setSemantic(false);
      setMessages(items => [...items, result.user_message, result.assistant_message]);
      if (draft.trim() === question) setDraft("");
      if (session.id !== id) navigate("/console?thread=" + encodeURIComponent(session.id), { replace: true });
    } catch (e) {
      setError({
        message: errText(e, "未收到完整答复，请先核对本轮对话，再决定是否重发。"),
        checkModel: needsModelSettings(e),
      });
      if (session && active.current) {
        const saved = await openThread(session.id).catch(() => null);
        if (saved) setMessages(saved.messages);
      }
    } finally {
      setPending("");
      setBusy(false);
      notifyConsoleSessionsChanged();
    }
  }

  const tools = <>
    {!current && knowledge
      ? <Select<Mode> options={[...modes]} value={mode} onChange={v => { if (!busy) { setMode(v); setSemantic(false); } }} />
      : <span className="cc-chip">{modes.find(item => item.value === mode)?.label}</span>}
    <PersonalMemory disabled={busy} />
    {current && <Button size="sm" disabled={busy} onClick={() => void toggleArchive()}>{current.archived ? "恢复" : "归档"}</Button>}
    {!readOnly && permissions.includes("store") && <>
      <Button size="sm" disabled={busy} onClick={() => setChoosing(true)}>{report
        ? [reportOptions.find(o => o.value === report.kind)?.label, "SID " + report.sid, windowLabel(report.kind, report.days)].join(" · ")
        : "引用店铺报表"}</Button>
      {report && <Button size="sm" kind="ghost" disabled={busy} onClick={() => setReport(undefined)}>移除</Button>}
    </>}
    {!readOnly && mode !== "general" && <label className="cc-semantic">
      <input type="checkbox" checked={semantic} disabled={busy} onChange={e => setSemantic(e.target.checked)} />
      本轮语义检索（额外调用模型，最多 30 段原文）
    </label>}
  </>;
  const composer = <>
    {error && <Notice tone="bad" action={error.checkModel &&
      <Button size="sm" onClick={() => openSettings("personal-text")}>检查文本模型</Button>}>
      {error.message}
    </Notice>}
    {denied && <Notice tone="warn">当前账号没有知识库权限，无法在此会话继续提问。</Notice>}
    {readOnly ? <div className="cc-bar-left">{tools}</div> :
      <Composer value={{ text: pending ? "" : draft, workspace: "", approval: "ask", skill: "" }}
        onChange={({ text }) => { if (text !== undefined) setDraft(text); }}
        onSubmit={() => void send(draft)} busy={busy} skills={[]} workspaces={[]}
        autoFocus={!turns.length} compact={!!turns.length} accountTools={tools}
        modelLabel="" onModelSettings={() => {}} />}
  </>;
  return (
    <ConsoleSurface account loading={loading} turns={turns} busy={busy} readOnly={readOnly}
      onScene={setDraft} scenes={current || unavailable ? [] : sceneChips({ isAdmin: false, permissions })}
      atBottom={atBottom} bodyRef={bodyRef} composer={composer}
      act={{ scrollToBottom, send: text => void send(text) }}>
      {choosing && <AttachReport onClose={() => setChoosing(false)} onSelect={v => { setReport(v); setChoosing(false); }} />}
    </ConsoleSurface>
  );
}
