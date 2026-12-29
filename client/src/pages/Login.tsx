import { BRAND } from "../lib/brand";
import { useEffect, useRef, useState } from "react";
import { useNavigate } from "react-router-dom";
import { completeTradeLogin, me, tradeLoginStatus } from "../api/client";
import { errText } from "../lib/errText";
import Icon from "../components/Icon";
import BrandLogo from "../components/BrandLogo";
import "../styles/login.css";

// 点阵地球来自官网自制插画，陆地轮廓采用公有领域的 Natural Earth 1:110m land 4.1.0。
const loginWorld = new URL("../assets/login-world.webp", import.meta.url).href;

export default function Login() {
  const navigate = useNavigate();
  const [available, setAvailable] = useState<boolean | null>(null);
  const [error, setError] = useState("");
  const returning = useRef<Promise<void> | null>(null);
  const [checking, setChecking] = useState(true);
  const hasCallback = new URLSearchParams(window.location.hash.slice(1)).has("tradeos");

  useEffect(() => {
    let cancelled = false;
    const params = new URLSearchParams(window.location.hash.slice(1));
    if (params.has("tradeos")) {
      // 授权码仅使用一次，React StrictMode 重新运行时复用原请求。
      window.history.replaceState(window.history.state, "", "/login");
      returning.current ??= completeTradeLogin(params.get("tradeos")!, params.get("state") ?? "");
    }
    void (async () => {
      try {
        await (returning.current ?? me());
        if (!cancelled) navigate("/", { replace: true });
        return;
      } catch (e) {
        if (cancelled) return;
        if (returning.current) setError(errText(e, "统一登录未完成，请重新登录。"));
      }
      try {
        const status = await tradeLoginStatus();
        if (!cancelled) setAvailable(status.enabled === true && status.available === true);
      } catch {
        if (!cancelled) setAvailable(false);
      } finally {
        if (!cancelled) setChecking(false);
      }
    })();
    return () => { cancelled = true; };
  }, [navigate]);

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

      <form className="login-box" action={available ? "/api/auth/tradeos/start" : "/login"} aria-labelledby="login-title">
        <div className="login-brand">
          <BrandLogo className="login-logo" />
          <span>{BRAND.name}</span>
        </div>
        <h1 id="login-title">欢迎回来</h1>
        {checking ? (
          <p className="login-progress" role="status">
            {hasCallback || returning.current ? "正在核验 TradeOS 登录…" : "正在检查登录状态…"}
          </p>
        ) : (
          <>
            <p className="login-sub" role="status">
              {available ? "使用 TradeOS 账号进入 SellerOS。" : "TradeOS 统一登录暂不可用，请重试或联系管理员检查登录配置。"}
            </p>
            {error && <div className="err" role="alert">{error}</div>}
            <button className="login-submit" type="submit">
              {available ? "使用 TradeOS 登录" : "重新检查"}
              {available && <Icon name="arrow-right" size={18} />}
            </button>
          </>
        )}
        <p className="login-device-note">请在电脑上使用工作台。</p>
      </form>
    </main>
  );
}
