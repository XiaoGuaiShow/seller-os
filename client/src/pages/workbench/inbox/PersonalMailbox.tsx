import { useEffect, useState } from "react";
import { getMailConnection, saveMailConnection, syncMail, type MailConnection } from "../../../api/mail";
import { Button, Card, Notice } from "../../../components/ds";
import { errText } from "../../../lib/errText";

export default function PersonalMailbox({ onSynced }: { onSynced: () => void }) {
  const [config, setConfig] = useState<MailConnection>();
  const [address, setAddress] = useState("");
  const [password, setPassword] = useState("");
  const [busy, setBusy] = useState<"save" | "sync" | "">("");
  const [error, setError] = useState("");
  const [message, setMessage] = useState("");

  useEffect(() => {
    let active = true;
    getMailConnection().then((data) => {
      if (active) {
        setConfig(data);
        setAddress(data.address);
      }
    }).catch((e) => { if (active) setError(errText(e, "邮箱配置读取失败")); });
    return () => { active = false; };
  }, []);

  const run = async (action: "save" | "sync") => {
    if (busy || !config) return;
    setBusy(action);
    setMessage("");
    setError("");
    try {
      if (action === "save") {
        const saved = await saveMailConnection(address.trim(), password);
        setPassword("");
        setConfig(saved);
        setAddress(saved.address);
        setMessage("已保存。点击「收取邮件」验证连接并获取来信。");
      } else {
        const result = await syncMail();
        setMessage(result.added == null ? "已收取邮件" : `新增 ${result.added} 封邮件`);
        setConfig(await getMailConnection());
        onSynced();
      }
    } catch (e) {
      setError(errText(e, action === "save" ? "保存失败" : "收信失败"));
    } finally {
      setBusy("");
    }
  };

  return <Card title="我的邮箱">
    <div className="dsx-stack">
      {config && <>
        <div className="hs-row2">
          <label>邮箱地址
            <input type="email" className="dsx-input" value={address} placeholder="支持 QQ、163、Gmail 等邮箱"
              disabled={!!busy || config.address_locked} onChange={(e) => setAddress(e.target.value)} />
          </label>
          <label>邮箱授权码
            <input type="password" className="dsx-input" value={password} autoComplete="new-password"
              placeholder={config.configured ? "已保存，填写新授权码可更新" : "请先在邮箱中启用 IMAP"}
              disabled={!!busy} onChange={(e) => setPassword(e.target.value)} />
          </label>
        </div>
        <div className="hs-hint">每个账号使用一个邮箱，手动收信。产生收信记录后只能更新授权码。</div>
        <div className="cnx-actions">
          <Button kind={config.configured ? "secondary" : "primary"} disabled={!!busy || !address.trim() || !password.trim()}
            onClick={() => void run("save")}>{busy === "save" ? "保存中…" : config.address_locked ? "更新授权码" : "保存邮箱"}</Button>
          {config.configured && <Button kind="primary" disabled={!!busy || !!password || address.trim() !== config.address}
            onClick={() => void run("sync")}>{busy === "sync" ? "收取中…" : "收取邮件"}</Button>}
        </div>
      </>}
      {error && <Notice tone="bad">{error}</Notice>}
      {message && <Notice tone="good">{message}</Notice>}
    </div>
  </Card>;
}
