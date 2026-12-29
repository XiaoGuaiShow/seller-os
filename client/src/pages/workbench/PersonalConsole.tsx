import { useEffect, useRef, useState } from "react";
import { useSearchParams } from "react-router-dom";
import { accountSession } from "../../lib/accountStorage";
import {
  answer, archiveThread, listThreads, openThread, startThread,
  type Message, type Mode, type Session,
} from "../../api/personalChat";
import type { ReadKind, StoreRequest } from "../../api/schedules";
import { StoreScope, reportOptions, windowLabel } from "./StoreScope";
import PersonalMemory from "./PersonalMemory";
import AppDialog from "../../components/AppDialog";
import { Button, Notice, PageHeader, Select } from "../../components/ds";
import { errText } from "../../lib/errText";
import "./personal-console.css";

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

export default function PersonalConsole() {
  const [sessions, setSessions] = useState<Session[]>([]);
  const [current, setCurrent] = useState<Session>();
  const [archived, setArchived] = useState(false);
  const [mode, setMode] = useState<Mode>("general");
  const [messages, setMessages] = useState<Message[]>([]);
  const [draft, setDraft] = useState("");
  const [pending, setPending] = useState("");
  const [report, setReport] = useState<StoreRequest>();
  const [choosing, setChoosing] = useState(false);
  const [semantic, setSemantic] = useState(false);
  const [busy, setBusy] = useState(true);
  const [error, setError] = useState("");
  const log = useRef<HTMLDivElement>(null);
  const [params, setParams] = useSearchParams();
  useEffect(() => {
    const id = params.get("report");
    if (!id || !/^[a-f0-9-]{36}$/.test(id)) return;
    const key = "report." + id;
    const text = accountSession.getItem(key);
    if (text) {
      setDraft(text);
      accountSession.removeItem(key);
    }
    setParams({}, { replace: true });
  }, [params, setParams]);

  useEffect(() => {
    let active = true;
    listThreads().then(items => { if (active) setSessions(items); })
      .catch(e => { if (active) setError(errText(e, "读取对话失败")); })
      .finally(() => { if (active) setBusy(false); });
    return () => { active = false; };
  }, []);

  useEffect(() => {
    if (log.current) log.current.scrollTop = log.current.scrollHeight;
  }, [messages, pending]);

  function clear(history = false) {
    setCurrent(undefined);
    setMessages([]);
    setArchived(history);
    setReport(undefined);
    setSemantic(false);
    setDraft("");
    setError("");
  }

  async function select(id: string) {
    setBusy(true);
    setError("");
    try {
      const thread = await openThread(id);
      setCurrent(thread.session);
      setMessages(thread.messages);
      setDraft("");
      setMode(thread.session.mode);
      setReport(undefined);
      setSemantic(false);
    } catch (e) {
      setError(errText(e, "读取对话失败"));
    } finally { setBusy(false); }
  }

  async function toggleArchive() {
    if (!current) return;
    setBusy(true);
    try {
      const { session } = await archiveThread(current.id, !archived);
      setSessions(items => items.map(item => item.id === session.id ? session : item));
      clear(archived);
    } catch (e) {
      setError(errText(e, "更新对话失败"));
    } finally { setBusy(false); }
  }

  async function send() {
    const question = draft.trim();
    if (busy || archived || !question) return;
    if (semantic && question.length > 500) {
      setError("语义检索每次最多 500 字，请缩短问题或取消语义检索。");
      return;
    }
    setBusy(true);
    setPending(question);
    setError("");
    let session = current;
    try {
      if (!session) {
        session = (await startThread(mode)).session;
        setCurrent(session);
      }
      const result = await answer(session.id, question, report, semantic);
      setReport(undefined);
      setSemantic(false);
      setMessages(items => [...items, result.user_message, result.assistant_message]);
      setDraft("");
    } catch (e) {
      setError(errText(e, "未收到完整答复，请先核对本轮对话，再决定是否重发。"));
      if (session) {
        const saved = await openThread(session.id).catch(() => null);
        if (saved) setMessages(saved.messages);
      }
    } finally {
      setPending("");
      setBusy(false);
      listThreads().then(setSessions).catch(() => setError("无法更新历史列表，请刷新后查看。"));
    }
  }

  const visible = sessions.filter(s => s.archived === archived);
  return (
    <div className="personal-chat dsx-enter">
      <PageHeader title="我的对话" actions={<>
        <PersonalMemory disabled={busy} />
        <Button disabled={busy} onClick={() => clear(!archived)}>{archived ? "返回对话" : "已归档"}</Button>
        <Button disabled={busy} icon="plus" onClick={() => clear()}>新对话</Button>
      </>} />
      <div className="pc-layout">
        <nav aria-label="对话记录" className="dsx-card pc-sessions">
          {visible.map(s => <button key={s.id} disabled={busy} aria-pressed={s.id === current?.id}
            onClick={() => void select(s.id)}>{s.title}</button>)}
          {!visible.length && <span>{busy ? "读取中…" : archived ? "暂无归档" : "暂无对话记录"}</span>}
        </nav>
        <section className="dsx-card pc-body">
          <div className="pc-row">
            {current ? <><strong>{current.title === "新对话" ? visible.find(s => s.id === current.id)?.title || current.title : current.title}</strong>
              <Button size="sm" disabled={busy} onClick={() => void toggleArchive()}>{archived ? "恢复" : "归档"}</Button></> :
              !archived && <Select<Mode> options={[...modes]} value={mode} onChange={v => { if (!busy) { setMode(v); setSemantic(false); } }} />}
          </div>
          {error && <Notice tone="bad">{error}</Notice>}
          <div ref={log} className="pc-log" role="log" aria-live="polite">
            {!messages.length && !pending && <p>{archived ? "选择归档对话查看记录" :
              mode === "general" ? "可以起草文案、分析资料，也可以选择一份店铺报表随问题发送。" :
              "默认按关键词查找本人资料，勾选语义检索后可用自然语言提问。"}</p>}
            {messages.map(m => <article key={m.id} className={m.role === "user" ? "pc-question" : ""}>
              <div>{m.content}</div>
              {m.citations?.map((c, i) => <details key={i + c.path}><summary>{c.path}</summary>{c.snippet}</details>)}
            </article>)}
            {pending && <><article className="pc-question">{pending}</article><p>生成中…</p></>}
          </div>
          {!archived && <div className="pc-tools">
            <Button size="sm" disabled={busy} onClick={() => setChoosing(true)}>{report
              ? [reportOptions.find(o => o.value === report.kind)?.label, "SID " + report.sid, windowLabel(report.kind, report.days)].join(" · ")
              : "引用店铺报表"}</Button>
            {report && <Button size="sm" kind="ghost" disabled={busy} onClick={() => setReport(undefined)}>移除</Button>}
            {mode !== "general" && <label>
              <input type="checkbox" checked={semantic} disabled={busy} onChange={e => setSemantic(e.target.checked)} />
              本轮语义检索（额外调用模型，最多 30 段原文）
            </label>}
          </div>}
          {choosing && <AttachReport onClose={() => setChoosing(false)} onSelect={v => { setReport(v); setChoosing(false); }} />}
          {!archived && <form onSubmit={e => { e.preventDefault(); void send(); }}>
            <textarea className="dsx-input" aria-label="输入消息" placeholder="输入消息，按 Ctrl 或 ⌘ + Enter 发送"
              rows={3} value={draft} disabled={busy} maxLength={8000} onChange={e => setDraft(e.target.value)}
              onKeyDown={e => {
                if (!e.nativeEvent.isComposing && (e.metaKey || e.ctrlKey) && e.key === "Enter") {
                  e.preventDefault(); void send();
                }
              }} />
            <Button kind="primary" disabled={busy || !draft.trim()} onClick={() => void send()}>发送</Button>
          </form>}
        </section>
      </div>
    </div>
  );
}
