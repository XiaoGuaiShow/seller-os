/**
 * AI 用量与账号 → AI 额度：各家 AI 命令行（Claude Code / Codex / Antigravity / Grok）的订阅额度。
 *
 * 左侧仪表优先看本机当前账号，右边每张卡列出各个窗口（5 小时 / 本周…）。
 * 数据全由后端经各家官方命令行的本地接口读取，这里只读缓存 + 手动刷新 + 两个设置。
 * 下面接着是多账号（AccountsSection）：存几个订阅账号，额度用完一键切换（只给管理员）。
 */
import { useEffect, useMemo, useState } from "react";
import Icon from "../Icon";
import AccountsSection from "./AccountsSection";
import ProviderCard from "./ProviderCard";
import ProviderMark from "./ProviderMark";
import QuotaGauge from "./QuotaGauge";
import QuotaReadNotice from "./QuotaReadNotice";
import { ago, clock, levelOf, resetIn, tightest } from "./format";
import { useAccounts } from "./useAccounts";
import { useQuota } from "./useQuota";
import "../../styles/quota.css";

export default function QuotaPanel() {
  const quota = useQuota();
  const { view, busy, err, refresh, save: saveRaw, reload, live } = quota;
  const acc = useAccounts();
  // 切换账号后：后端在重读当前账号的额度（几秒），先后拉两次缓存
  const afterSwitch = (host = false) => {
    if (host) setPick("");
    window.setTimeout(reload, 4000);
    window.setTimeout(reload, 12000);
  };
  const [pick, setPick] = useState<string>("");
  const [editing, setEditing] = useState(false);
  const [draft, setDraft] = useState("");
  const save = async (body: { auto?: boolean; alert_pct?: number[] }) => { if (await saveRaw(body)) setEditing(false); };

  // 从收件箱点过来（/servmon#quota）：读到数据后滚到这一块
  const arrived = !!view;
  useEffect(() => {
    if (arrived && window.location.hash === "#quota") document.getElementById("quota")?.scrollIntoView({ block: "start" });
  }, [arrived]);

  const providers = view?.providers || [];
  const synced = useMemo(() => providers.filter((p) => p.id.startsWith("orca:")), [providers]);
  // 当前账号即使暂时读不到也保留位置，避免把其他账号的数字当作当前读数。
  const current = synced.find((p) => p.id.endsWith(":current"));
  const focus = live.find((p) => p.id === pick) ?? current ?? live[0];
  const fw = focus?.status === "ok" ? tightest(focus.windows) : null;
  const thr = view?.thresholds || [20, 10, 5];
  const hasSynced = synced.length > 0;
  const neverRead = !!view && !view.refreshed_at && !hasSynced;

  return (
    <section className="qp" id="quota">
      <div className="smx-section-hd qp-hd">
        <div>
          <h2>AI 额度</h2>
          <p>{hasSynced ? "本机额度自动同步。点击卡片查看详情，刷新设置和提醒仅适用于服务端。" : "经各家官方命令行读取订阅额度，不花额度"}</p>
        </div>
        <div className="qp-actions">
          <span className="qp-meta">
            {hasSynced && "服务端 "}{view?.refreshed_at ? `${ago(view.refreshed_at)}更新` : "还没读过"}
            {view?.auto && view.next_at ? ` · 下次约 ${clock(view.next_at).slice(6)}` : ""}
          </span>
          <button type="button" className={"qp-chip" + (view?.auto ? " on" : "")} disabled={!view}
                  title={`开着时后台随机 ${view?.interval_min?.[0] ?? 20}–${view?.interval_min?.[1] ?? 40} 分钟读一次`}
                  onClick={() => view && save({ auto: !view.auto })}>
            自动刷新 {view?.auto ? "开" : "关"}
          </button>
          <button type="button" className="qp-btn" onClick={refresh} disabled={busy}>
            <Icon name="regenerate" size={14} className={busy ? "qp-spin" : ""} />{busy ? "正在读…" : "刷新"}
          </button>
        </div>
      </div>

      <QuotaReadNotice quota={quota} accounts={acc} />
      {err && <div className="qp-alert">{err}</div>}

      {!view ? <div className="qp-skel" /> : neverRead && !busy ? (
        <div className="qp-empty">
          <p>还没读过额度。服务启动后几分钟内会自动读一次，也可以现在就读。</p>
          <button type="button" className="qp-btn primary" onClick={refresh}>现在读一次</button>
        </div>
      ) : (
        <div className="qp-grid">
          <div className="qp-focus">
            <div className="qp-focus-hd">
              <b>{focus && <ProviderMark id={focus.id} label={focus.label} size={24} />}{focus ? focus.label : "暂无可读的额度"}</b>
              {fw && <span>{fw.label}</span>}
            </div>
            <QuotaGauge used={fw ? fw.used_pct : null} level={levelOf(fw?.left_pct, thr)}
                        caption={fw ? `已用 · 剩 ${Math.round(fw.left_pct)}%` : focus ? "等待更新" : "—"} sub={fw ? resetIn(fw.resets_at) : undefined} />
            <div className="qp-thr">
              <span>提醒阈值</span>
              {editing ? (
                <>
                  <input className="qp-thr-in" value={draft} onChange={(e) => setDraft(e.target.value)} placeholder="20,10,5" autoFocus />
                  <button type="button" className="qp-link" onClick={() => save({ alert_pct: draft.split(/[,，\s]+/).map(Number).filter((n) => n > 0 && n < 100) })}>保存</button>
                  <button type="button" className="qp-link muted" onClick={() => setEditing(false)}>取消</button>
                </>
              ) : (
                <>
                  {thr.map((t) => <i key={t}>{t}%</i>)}
                  <button type="button" className="qp-link" onClick={() => { setDraft(thr.join(",")); setEditing(true); }}>改</button>
                </>
              )}
            </div>
            <p className="qp-hint">剩余额度跌到这几档时进收件箱；想同时推到飞书等渠道，在「系统配置 → 通知与 AI 预算」里勾上「AI 命令行的订阅额度快用完了」。</p>
          </div>
          <div className="qp-list">
            {providers.map((p) => (
              <ProviderCard key={p.id} p={p} thresholds={thr} selected={focus?.id === p.id}
                            onSelect={() => { if (p.status === "ok" || p === current) setPick(p.id); }} />
            ))}
          </div>
        </div>
      )}

      {view && <AccountsSection acc={acc} synced={synced} thresholds={thr} onSwitched={afterSwitch} />}
    </section>
  );
}
