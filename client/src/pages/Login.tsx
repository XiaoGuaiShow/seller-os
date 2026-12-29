import { BRAND } from "../lib/brand";
import { FormEvent, useEffect, useRef, useState } from "react";
import { useNavigate } from "react-router-dom";
import { completeTradeLogin, login, me, register, tradeLoginStatus } from "../api/client";
import { errText } from "../lib/errText";
import Icon from "../components/Icon";
import BrandLogo from "../components/BrandLogo";
import "../styles/login.css";

// 点阵地球来自官网自制插画，陆地轮廓采用公有领域的 Natural Earth 1:110m land 4.1.0。
const loginWorld = new URL("../assets/login-world.webp", import.meta.url).href;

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

  const heading = isReg ? "注册本地账号" : local ? "本地账号登录" : "欢迎回来";
  const description = isReg ? "注册后需要管理员审批才能登录。"
    : showTrade ? "使用 TradeOS 账号进入 SellerOS。"
    : "使用本站的账号和密码登录 SellerOS。";

  return (
    <main className="login-wrap">
      <aside className="login-art" aria-hidden="true">
        <div className="login-brand">
          <BrandLogo className="login-logo" />
          <span>{BRAND.name}</span>
        </div>
        <div className="login-art-copy">
          <p className="login-art-title">跨境电商运营工作台</p>
          <p>对比店铺销售与广告表现，在任务台继续分析。</p>
        </div>
        <picture>
          <source media="(min-width: 900px)" srcSet={loginWorld} />
          <img className="login-world" src={BRAND.logo} width={1080} height={911}
               draggable={false} alt="" />
        </picture>
      </aside>

      <form className="login-box" onSubmit={onSubmit} aria-labelledby="login-title">
        <div className="login-brand">
          <BrandLogo className="login-logo" />
          <span>{BRAND.name}</span>
        </div>
        <h1 id="login-title">{heading}</h1>
        {!checking && !returning && <p className="login-sub">{description}</p>}

        {!checking && !showTrade && !returning && <>
          <div className="login-field">
            <label htmlFor="login-user">{isReg ? "邮箱" : "账号或邮箱"}</label>
            <input
              id="login-user"
              autoFocus
              value={username}
              onChange={(e) => setUsername(e.target.value)}
              placeholder={isReg ? "you@example.com" : "请输入账号或邮箱"}
              autoComplete={isReg ? "email" : "username"}
            />
          </div>
          <div className="login-field">
            <label htmlFor="login-pass">密码{isReg && "（至少 8 位）"}</label>
            <input
              id="login-pass"
              type="password"
              value={password}
              onChange={(e) => setPassword(e.target.value)}
              placeholder="请输入密码"
              autoComplete={isReg ? "new-password" : "current-password"}
            />
          </div>
        </>}

        {error && <div className="err" role="alert">{error}</div>}
        {notice && <div className="login-notice" role="status">{notice}</div>}

        {returning || checking ? <p className="login-progress" role="status">{returning ? "正在核验 TradeOS 登录…" : "正在加载登录方式…"}</p> : <>
          <button className="login-submit" type="submit" disabled={loading || (!showTrade && (!username.trim() || !password))}>
            {showTrade ? "使用 TradeOS 登录" : loading
              ? <><span className="spin" aria-hidden="true" />{isReg ? "提交中…" : "登录中…"}</>
              : (isReg ? "注册" : "登录")}
            {showTrade && <Icon name="arrow-right" size={18} />}
          </button>

          <div className="login-switch">
            {trade?.available ? (
              showTrade ? <>
                <a className="login-alternate" href="/login" onClick={(e) => { e.preventDefault(); setLocal(true); setError(null); }}>本地账号登录</a>
                <a href="/api/auth/tradeos/start?register=true">注册 TradeOS 账号</a>
              </> : <a href="/login" onClick={(e) => { e.preventDefault(); setLocal(false); setPassword(""); setError(null); }}>返回统一登录</a>
            ) : trade?.enabled !== false ? null : isReg ? (
              <>已有账号？<button type="button" onClick={() => { setMode("login"); setError(null); }}>去登录</button></>
            ) : (
              <>没有账号？<button type="button" onClick={() => { setMode("register"); setError(null); setNotice(null); }}>注册本地账号</button></>
            )}
            {error && callback.current && <div><a href="/">返回 SellerOS 工作台</a></div>}
          </div>
        </>}
        <p className="login-device-note">请在电脑上使用工作台。</p>
      </form>
    </main>
  );
}
