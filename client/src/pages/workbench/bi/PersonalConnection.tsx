import { useState } from "react";
import { saveBiConnection, verifyBiCatalog, type BiStatus } from "../../../api/bi";
import AppDialog from "../../../components/AppDialog";
import { Button, Notice } from "../../../components/ds";
import { errText } from "../../../lib/errText";

type Props = {
  connection: NonNullable<BiStatus["personal"]>;
  enabled: boolean;
  embedded?: boolean;
  onClose: () => void;
};

export function PersonalConnection({ connection, enabled, onClose, embedded }: Props) {
  const [appid, setAppid] = useState(connection.appid);
  const [secret, setSecret] = useState("");
  const [saved, setSaved] = useState(connection);
  const [active, setActive] = useState(enabled);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [verified, setVerified] = useState(0);
  const needsSecret = !saved.has_secret || saved.appid !== appid.trim();
  const changed = !active || needsSecret || !!secret.trim();

  async function run(action: "verify" | "pause") {
    if (busy) return;
    setBusy(true);
    setError("");
    setVerified(0);
    let persisted = false;
    try {
      if (action === "pause") {
        await saveBiConnection({ enabled: false });
        window.dispatchEvent(new Event("seller-os:bi-connection"));
        onClose();
        return;
      }
      if (changed) {
        await saveBiConnection({ enabled: true, appid: appid.trim(), secret: secret.trim() });
        setSaved({ ...saved, appid: appid.trim(), has_secret: true });
        setSecret("");
        setActive(true);
        persisted = true;
      }
      setVerified(await verifyBiCatalog());
      window.dispatchEvent(new Event("seller-os:bi-connection"));
    } catch (e) {
      if (persisted) window.dispatchEvent(new Event("seller-os:bi-connection"));
      setError((persisted ? "连接已保存。" : "") + errText(e, "暂时无法确认连接状态，请刷新核对"));
    } finally {
      setBusy(false);
    }
  }

  const form = (
    <div className="bi-connection">
      <label>AppID
        <input className="dsx-input" value={appid} disabled={busy || saved.bound} autoComplete="off"
               onChange={e => { setAppid(e.target.value); setVerified(0); }} />
      </label>
      {saved.bound && <small>已有历史店铺，仅可更新同一 AppID 的密钥。</small>}
      <label>AppSecret
        <input className="dsx-input" type="password" autoComplete="new-password" value={secret} disabled={busy}
               placeholder={needsSecret ? "请输入密钥" : "已保存，留空沿用"}
               onChange={e => { setSecret(e.target.value); setVerified(0); }} />
      </label>
      <small>核验只读取本账号的店铺目录。经营数据需另行选择店铺和日期后同步。</small>
      {error && <Notice tone="bad">{error}</Notice>}
      {verified > 0 && <div role="status">已核验 {verified} 家店铺，可选择范围同步。</div>}
      <div className="bi-connection-actions">
        {active && <Button disabled={busy} onClick={() => run("pause")}>暂停连接</Button>}
        <Button kind="primary" disabled={busy || !appid.trim() || (needsSecret && !secret.trim())}
                onClick={verified ? onClose : () => run("verify")}>
          {busy ? "处理中…" : verified ? "完成" : changed ? "保存并核验" : "核验店铺目录"}
        </Button>
      </div>
    </div>
  );
  return embedded ? form : (
    <AppDialog title="领星只读连接" width={480} onClose={onClose} dismissible={!busy}>
      {form}
    </AppDialog>
  );
}
