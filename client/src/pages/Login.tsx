import { BRAND } from "../lib/brand";
import { CSSProperties, FormEvent, useEffect, useRef, useState } from "react";
import { useNavigate } from "react-router-dom";
import { completeTradeLogin, login, me, register, tradeLoginStatus } from "../api/client";
import { errText } from "../lib/errText";
import Icon from "../components/Icon";
import Flag from "../components/Flag";
import BrandLogo from "../components/BrandLogo";

const LOGIN_SLOGAN = <>看清生意，<em>找准下一步</em></>;

const ART_CHIPS = [
  { label: "经营分析", icon: "bi", tone: "var(--viz-sales)" },
  { label: "广告优化", icon: "store", tone: "var(--viz-ads)" },
  { label: "市场看板", icon: "home", tone: "var(--viz-traffic)" },
  { label: "Listing", icon: "listing", tone: "var(--viz-refund)" },
] as const;
const ART_BARS = [34, 42, 38, 50, 46, 58, 54, 62, 57, 70, 66, 78, 74, 88];

type Mode = "login" | "register";

export default function Login() {
  const [mode, setMode] = useState<Mode>("login");
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const navigate = useNavigate();
  const [trade, setTrade] = useState<{ enabled: boolean; available: boolean } | null>(null);
  const [checking, setChecking] = useState(true);
  const [local, setLocal] = useState(false);
  const callback = useRef<Promise<void> | null>(null);
  const [returning, setReturning] = useState(() => window.location.hash.startsWith("#tradeos="));
  const showTrade = trade?.available && !local;

  // 已经登录的人（书签、浏览器回退、别处的登出链接）打开 /login 时直接送回工作台，
  // 而不是再摆一个登录框让人以为自己被登出了。只认 me() 成功；失败一律留在这页。
  useEffect(() => {
    let cancelled = false;
    const params = new URLSearchParams(window.location.hash.slice(1));
    if (params.has("tradeos")) {
      window.history.replaceState(window.history.state, "", "/login");
      callback.current ??= completeTradeLogin(params.get("tradeos")!, params.get("state") ?? "");
    }
    tradeLoginStatus().then((result) => {
      if (cancelled) return;
      setTrade(result);
      if (result.enabled && !result.available) setNotice("统一登录暂不可用，可使用原有本地账号。");
    }).catch(() => {
      if (!cancelled) setNotice("暂时无法获取注册方式，请刷新后重试。");
    }).finally(() => { if (!cancelled) setChecking(false); });
    // Reuse the same redemption under React StrictMode. Never race it against /me.
    (callback.current ?? me()).then(() => {
      if (!cancelled) navigate("/", { replace: true });
    }).catch((e) => {
      if (!cancelled && callback.current) {
        setReturning(false);
        setError(errText(e, "统一登录未完成，请重试。"));
      }
    });
    return () => { cancelled = true; };
  }, [navigate]);

  const onSubmit = async (e: FormEvent) => {
    e.preventDefault();
    if (returning || checking) return;
    if (showTrade) {
      window.location.assign("/api/auth/tradeos/start");
      return;
    }
    setLoading(true);
    setError(null);
    setNotice(null);
    try {
      if (mode === "login") {
        await login(username.trim(), password);
        navigate("/");
      } else {
        const r = await register(username.trim(), password);
        setNotice(r.message || "注册成功，待管理员审批");
        setMode("login");
        setPassword("");
      }
    } catch (err: any) {
      setError(errText(err, mode === "login" ? "登录失败" : "注册失败"));
    } finally {
      setLoading(false);
    }
  };

  const isReg = mode === "register";

  return (
    <div className="login-wrap">
      {/* 品牌区：仅宽屏显示（refine.css §v4.1f）。纯装饰，读屏跳过。
          右下那组浮卡是「工作台长什么样」的示意图，数字是示意，不对应任何真实店铺。 */}
      <aside className="login-art" aria-hidden>
        <div className="login-art-brand"><BrandLogo />{BRAND.name}</div>
        <div className="login-art-copy">
          <div className="login-art-title">{LOGIN_SLOGAN}</div>
          <div className="login-art-sub">{BRAND.tagline}</div>
          <ul className="login-art-chips">
            {ART_CHIPS.map((c) => (
              <li key={c.label} style={{ "--tone": c.tone } as CSSProperties}><Icon name={c.icon} size={14} />{c.label}</li>
            ))}
          </ul>
        </div>
        <div className="login-art-stage">
          <div className="la-card la-main">
            <div className="la-hd"><span className="la-ic"><Icon name="bi" size={14} /></span>销售额<span className="la-sub">近 30 天</span></div>
            <div className="la-num">¥128,460<span className="la-pill"><Icon name="arrow-up" size={11} />12.4%</span></div>
            <div className="la-bars">{ART_BARS.map((h, i) => <i key={i} style={{ height: `${h}%` }} />)}</div>
          </div>
          <div className="la-card la-ads">
            <div className="la-hd"><span className="la-ic ads"><Icon name="gauge" size={14} />
            </span>ACOS</div>
            <div className="la-ring">
              <svg viewBox="0 0 64 64"><circle cx="32" cy="32" r="26" className="trk" /><circle cx="32" cy="32" r="26" className="val" pathLength={100} strokeDasharray="24.6 100" /></svg>
              <b>24.6%</b>
            </div>
          </div>
          <div className="la-card la-flags">
            {["us", "gb", "de", "jp", "ca", "fr"].map((c) => <Flag key={c} code={c} size={22} />)}
          </div>
          <div className="la-card la-task">
            <span className="la-check"><Icon name="check" size={14} /></span>
            <div><b>广告浪费诊断</b><span>已完成 · 3 条建议</span></div>
          </div>
        </div>
      </aside>
      <form className="login-box" onSubmit={onSubmit}>
        <div className="login-brand">
          <BrandLogo className="login-logo" />
          <span>{BRAND.name}</span>
        </div>
        <h1>{isReg ? "注册账号" : "欢迎回来"}</h1>
        <p className="login-sub">{isReg ? "注册后需要管理员审批才能登录。" : <>
          <span className="login-compact-slogan">{LOGIN_SLOGAN}</span>
          <span className="login-tagline">{BRAND.tagline}</span>
        </>}</p>

        {!checking && !showTrade && !returning && <>
          <label htmlFor="login-user">{isReg ? "邮箱" : "账号或邮箱"}</label>
          <input
            id="login-user"
            className="inp"
            autoFocus
            value={username}
            onChange={(e) => setUsername(e.target.value)}
            placeholder={isReg ? "you@company.com" : ""}
            autoComplete={isReg ? "email" : "username"}
          />

          <label htmlFor="login-pass">密码{isReg && "（至少 8 位）"}</label>
          <input
            id="login-pass"
            className="inp"
            type="password"
            value={password}
            onChange={(e) => setPassword(e.target.value)}
            autoComplete={isReg ? "new-password" : "current-password"}
          />
        </>}

        {error && <div className="err" role="alert">{error}</div>}
        {notice && <div className="login-notice" role="status">{notice}</div>}

        {returning || checking ? <p role="status">{returning ? "正在核验 TradeOS 登录…" : "正在加载登录方式…"}</p> : <>
          <button type="submit" disabled={loading || (!showTrade && (!username.trim() || !password))}>
            {showTrade ? "使用 TradeOS 登录" : loading
              ? <><span className="spin" style={{ marginRight: 8 }} />{isReg ? "提交中…" : "登录中…"}</>
              : (isReg ? "注册" : "登录")}
          </button>

          <div className="login-switch">
            {trade?.available ? (
              showTrade ? <>
                <a href="/api/auth/tradeos/start?register=true">注册 TradeOS 账号</a>
                {" · "}
                <a href="/login" onClick={(e) => { e.preventDefault(); setLocal(true); setError(null); }}>本地账号登录</a>
              </> : <a href="/login" onClick={(e) => { e.preventDefault(); setLocal(false); setPassword(""); setError(null); }}>返回统一登录</a>
            ) : trade?.enabled !== false ? null : isReg ? (
              <>已有账号？<a role="button" tabIndex={0} onClick={() => { setMode("login"); setError(null); }}>去登录</a></>
            ) : (
              <>没有账号？<a role="button" tabIndex={0} onClick={() => { setMode("register"); setError(null); setNotice(null); }}>注册一个</a></>
            )}
            {error && callback.current && <div><a href="/">返回 SellerOS 工作台</a></div>}
          </div>
        </>}
      </form>
    </div>
  );
}
