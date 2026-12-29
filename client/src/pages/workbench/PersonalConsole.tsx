import { useEffect, useRef, useState } from "react";
import {
  answer, archiveThread, listThreads, openThread, startThread,
  type Message, type Mode, type Session,
} from "../../api/personalChat";
import { Button, Notice, PageHeader, Select } from "../../components/ds";
import { errText } from "../../lib/errText";
import "./personal-console.css";

const modes = [
  { value: "general", label: "普通对话" },
  { value: "knowledge", label: "知识库问答" },
  { value: "amazon_operator", label: "运营问答" },
] as const;

export default function PersonalConsole() {
  const [sessions, setSessions] = useState<Session[]>([]);
  const [current, setCurrent] = useState<Session>();
  const [archived, setArchived] = useState(false);
  const [mode, setMode] = useState<Mode>("general");
  const [messages, setMessages] = useState<Message[]>([]);
  const [draft, setDraft] = useState("");
  const [pending, setPending] = useState("");
  const [busy, setBusy] = useState(true);
  const [error, setError] = useState("");
  const log = useRef<HTMLDivElement>(null);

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
    setBusy(true);
    setPending(question);
    setError("");
    let session = current;
    try {
      if (!session) {
        session = (await startThread(mode)).session;
        setCurrent(session);
      }
      const result = await answer(session.id, question);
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
              !archived && <Select<Mode> options={[...modes]} value={mode} onChange={setMode} />}
          </div>
          {error && <Notice tone="bad">{error}</Notice>}
          <div ref={log} className="pc-log" role="log" aria-live="polite">
            {!messages.length && !pending && <p>{archived ? "选择归档对话查看记录" :
              mode === "general" ? "可以起草文案、分析你提供的内容。只使用本次对话，不调用工具。" :
              "按问题原文在我的知识库中查找，建议输入具体关键词。只引用本账号的资料。"}</p>}
            {messages.map(m => <article key={m.id} className={m.role === "user" ? "pc-question" : ""}>
              <div>{m.content}</div>
              {m.citations?.map(c => <details key={c.path}><summary>{c.path}</summary>{c.snippet}</details>)}
            </article>)}
            {pending && <><article className="pc-question">{pending}</article><p>生成中…</p></>}
          </div>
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
