import { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { biStatus, type BiStatus } from "../../../api/bi";
import { INBOX_CHANGED_EVENT } from "../../../api/insights";
import { readImageConnection } from "../../../api/imageTranslate";
import Icon from "../../../components/Icon";
import { Button, Notice } from "../../../components/ds";
import { errText } from "../../../lib/errText";
import { PersonalConnection } from "../bi/PersonalConnection";
import "../bi/header.css";
import PersonalMailbox from "../inbox/PersonalMailbox";
import PersonalSource from "../PersonalSource";
import PersonalImageSettings, { type Connection } from "./PersonalImageSettings";
import PersonalModel from "./PersonalModel";
import "./personal-settings.css";

// Only mount the selected form. Opening settings must never probe a provider or read host settings.
const sections = [
  { key: "bi", label: "领星 ERP", icon: "lingxing", grants: ["bi"] },
  { key: "market", label: "市场数据", icon: "market", grants: ["analysis"] },
  { key: "text", label: "AI 文本模型", icon: "agents", grants: ["chat", "brain", "schedules", "analysis", "listing", "mail"] },
  { key: "image", label: "AI 生图", icon: "imagegen", grants: ["listing", "image-translate"] },
  { key: "mail", label: "我的邮箱", icon: "mail", grants: ["mail"] },
] as const;

function Lingxing({ onClose }: { onClose: () => void }) {
  const [status, setStatus] = useState<BiStatus>();
  const [error, setError] = useState("");
  const [revision, setRevision] = useState(0);
  useEffect(() => {
    const controller = new AbortController();
    setError("");
    setStatus(undefined);
    biStatus(controller.signal).then(data => {
      if (!controller.signal.aborted) {
        if (!data.personal) setError("无法确认个人领星连接，请重新登录后再试。");
        else setStatus(data);
      }
    }).catch(e => {
      if (!controller.signal.aborted) setError(errText(e, "读取领星连接失败"));
    });
    return () => controller.abort();
  }, [revision]);

  if (error) return <Notice tone="bad" action={<Button onClick={() => setRevision(v => v + 1)}>重试</Button>}>{error}</Notice>;
  if (!status?.personal) return <span role="status">正在读取领星连接…</span>;
  return <>
    <div className="ps-row">
      <strong>领星只读连接</strong>
      <Link to="/bi" onClick={onClose}>前往经营分析</Link>
    </div>
    {status.progress.running
      ? <Notice tone="neutral">正在同步，完成后再修改连接。<Button onClick={() => setRevision(v => v + 1)}>刷新</Button></Notice>
      : <PersonalConnection embedded connection={status.personal} enabled={status.lingxing_enabled}
          onClose={() => setRevision(v => v + 1)} />}
  </>;
}

function ImageSettings() {
  const [connection, setConnection] = useState<Connection>();
  const [error, setError] = useState("");
  useEffect(() => {
    let current = true;
    readImageConnection().then((data: Connection) => {
      if (current) setConnection(data);
    }).catch((e: unknown) => { if (current) setError(errText(e, "读取生图接口失败")); });
    return () => { current = false; };
  }, []);
  if (error) return <Notice tone="bad">{error}</Notice>;
  return connection
    ? <PersonalImageSettings connection={connection} busy={false} embedded saved={setConnection} />
    : <span role="status">正在读取生图接口…</span>;
}

export default function PersonalSettings({ permissions, initialSection, onClose }: {
  permissions: string[];
  initialSection?: typeof sections[number]["key"];
  onClose: () => void;
}) {
  const available = sections.filter(section => section.grants.some(key => permissions.includes(key)));
  const [selected, select] = useState(initialSection);
  const active = available.find(row => row.key === selected) ?? available[0];
  if (!active) return <div className="app-dialog-loading">当前账号没有可配置的个人功能，请联系管理员开通。</div>;
  return (
    <div className="ps-layout">
      <nav aria-label="个人配置分类" className="ps-nav">
        {available.map(item => (
          <button type="button" key={item.key} className={"app-dialog-nav-item" + (active === item ? " active" : "")}
                  aria-pressed={active === item} onClick={() => select(item.key)}>
            <Icon name={item.icon} size={16} />{item.label}
          </button>
        ))}
      </nav>
      <section className="ps-panel" aria-label={active.label} key={active.key}>
        {active.key === "bi" && <Lingxing onClose={onClose} />}
        {active.key === "market" && <PersonalSource embedded />}
        {active.key === "text" && <PersonalModel />}
        {active.key === "image" && <ImageSettings />}
        {active.key === "mail" && <PersonalMailbox onSynced={() => window.dispatchEvent(new CustomEvent(INBOX_CHANGED_EVENT))} />}
      </section>
    </div>
  );
}
