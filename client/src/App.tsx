import { createContext, useContext, useEffect, useRef, useState } from "react";
import { lazyRetry } from "./lib/lazyRetry";
import { BrowserRouter, Navigate, Route, Routes, useLocation, useNavigate } from "react-router-dom";
import { canVisit, hostKnowledge } from "./lib/navRegistry";
import MainLayout from "./layouts/MainLayout";
import ErrorBoundary from "./components/ErrorBoundary";
import { ConfirmProvider } from "./components/ConfirmDialog";
import AutoFixProvider from "./components/AutoFixProvider";
import { errText } from "./lib/errText";
import NotFound from "./pages/NotFound";
import Home, { Store } from "./pages/workbench/Home";
import Setup from "./pages/Setup";
// Workbench boards are lazy-loaded (each becomes its own chunk fetched on first
// navigation), so the initial bundle no longer ships every board up front. The
// Suspense boundary lives in MainLayout (around <Outlet/> and the persistent /
// keep-alive boards). Home / NotFound / Setup stay eager (shell).
const Tools = lazyRetry(() => import("./pages/workbench/Tools"));
const AiUsage = lazyRetry(() => import("./pages/workbench/AiUsage"));
const Brain = lazyRetry(() => import("./pages/workbench/Brain"));
const ListingWorkbench = lazyRetry(() => import("./pages/workbench/listing/ListingWorkbench"));
const Agents = lazyRetry(() => import("./pages/workbench/Agents"));
const Market = lazyRetry(() => import("./pages/workbench/Market"));
const Playbook = lazyRetry(() => import("./pages/workbench/Playbook"));
const KeywordStrategy = lazyRetry(() => import("./pages/workbench/KeywordStrategy"));
const HubSettings = lazyRetry(() => import("./pages/workbench/HubSettings"));
const AccountPermissions = lazyRetry(() => import("./pages/workbench/AccountPermissions"));
const ImageTranslate = lazyRetry(() => import("./pages/workbench/ImageTranslate"));
const LingXingRedirect = lazyRetry(() => import("./pages/workbench/LingXingRedirect"));
const Console = lazyRetry(() => import("./pages/workbench/Console"));
const Capabilities = lazyRetry(() => import("./pages/workbench/Capabilities"));
const Approvals = lazyRetry(() => import("./pages/workbench/Approvals"));
const Employees = lazyRetry(() => import("./pages/workbench/employees/Employees"));
const Automation = lazyRetry(() => import("./pages/workbench/Automation"));
const AsinDetail = lazyRetry(() => import("./pages/workbench/AsinDetail"));
const Inbox = lazyRetry(() => import("./pages/workbench/Inbox"));
const BiPage = lazyRetry(() => import("./pages/workbench/bi/BiPage"));
import { completeTradeLogin, me, requestStatus, startTradeLogin } from "./api/client";
import { bindAccount, notifyAccountChange, watchAccountChanges } from "./lib/accountStorage";
import { getSetupStatus, type SetupChecks } from "./api/setup";

// ---------------------------------------------------------------------------
// Auth context — exposes the current user's role to all pages / the layout.
// ---------------------------------------------------------------------------

export type Role = "admin" | "user";
type AccountContext = { role: Role; username: string; permissions: string[] };
const AuthCtx = createContext<AccountContext>({ role: "user", username: "", permissions: [] });
export const useAuth = () => useContext(AuthCtx);

// ---------------------------------------------------------------------------
// Auth guard — also checks whether the first-run wizard is needed (admin only).
// ---------------------------------------------------------------------------

function AuthFailure({ message }: { message: string }) {
  return (
    <main style={{ display: "grid", placeItems: "center", height: "100%", padding: 24 }}>
      <div style={{ maxWidth: 400, textAlign: "center" }}>
        <p role="alert">{message}</p>
        <button className="tbtn" onClick={startTradeLogin}>重试统一登录</button>
      </div>
    </main>
  );
}

// TradeOS 固定回传到 /login。旧书签走普通会话校验，授权码只在这里消费一次。
function TradeOSCallback() {
  const navigate = useNavigate();
  const { hash, search } = useLocation();
  const exchange = useRef<Promise<void> | null>(null);
  const [error, setError] = useState("");
  useEffect(() => {
    if (!exchange.current) {
      const params = new URLSearchParams(hash.slice(1));
      const result = new URLSearchParams(search).get("tradeos");
      if (hash) window.history.replaceState(window.history.state, "", "/login");
      if (result !== null) {
        setError("TradeOS 统一登录暂不可用，请联系管理员检查登录配置。");
        return;
      }
      if (!hash) {
        navigate("/", { replace: true });
        return;
      }
      const code = params.get("tradeos");
      const state = params.get("state");
      if (!code || !state) {
        setError("统一登录信息不完整，请重新授权。");
        return;
      }
      exchange.current = completeTradeLogin(code, state);
    }
    let cancelled = false;
    exchange.current.then(() => {
      if (!cancelled) navigate("/", { replace: true, state: { tradeosReturn: true } });
    }).catch((err) => {
      if (cancelled) return;
      const status = requestStatus(err);
      setError(status && status >= 400 && status < 500
        ? errText(err, "统一授权未完成，请重试。")
        : "暂时无法核验 TradeOS 授权，请稍后重试。");
    });
    return () => { cancelled = true; };
  }, [hash, search, navigate]);
  return error ? <AuthFailure message={error} /> : null;
}

type AuthState = "loading" | "setup" | "ok" | "offline" | { error: string };

/**
 * 仅普通访问的 401 自动发起授权。停用、关联异常和回调后缺少会话时停止，避免循环。
 * 网络错误和 5xx 先按 1/2/3/4 秒间隔重试，仍失败就显示「暂时连不上服务器」并继续
 * 每 5 秒自动重试，恢复后直接进入，不需要重新登录。
 */
const AUTH_RETRY_DELAYS = [1000, 2000, 3000, 4000];

function isAuthRejection(err: unknown): boolean {
  const status = requestStatus(err);
  return status === 401 || status === 403;
}

function RequireAuth({ children }: { children: JSX.Element }) {
  const { pathname, search, state: entry } = useLocation();
  const [afterCallback] = useState(() => entry?.tradeosReturn === true);
  const [state, setState] = useState<AuthState>("loading");
  const [setupChecks, setSetupChecks] = useState<SetupChecks | null>(null);
  const [auth, setAuth] = useState<AccountContext>({ role: "user", username: "", permissions: [] });

  const [attempt, setAttempt] = useState(0);
  useEffect(watchAccountChanges, []);

  useEffect(() => {
    let cancelled = false;
    const meWithRetry = async () => {
      for (let i = 0; ; i += 1) {
        try {
          return await me(afterCallback);
        } catch (err) {
          if (isAuthRejection(err) || i >= AUTH_RETRY_DELAYS.length || cancelled) throw err;
          await new Promise((r) => setTimeout(r, AUTH_RETRY_DELAYS[i]));
        }
      }
    };
    meWithRetry()
      .then(async (u) => {
        if (cancelled) return;
        if (u.personal_workspace !== true || !/^[1-9][0-9]*$/.test(u.account_id)) {
          setState("offline");
          return;
        }
        if (afterCallback) notifyAccountChange("login");
        bindAccount(u);
        setAuth({ role: u.host_admin === true ? "admin" : "user", username: u.username, permissions: u.permissions || [] });
        // Only the host administrator can configure this installation.
        if (!u.host_admin) {
          setState("ok");
          return;
        }
        try {
          const s = await getSetupStatus();
          if (s.needs_setup) {
            setSetupChecks(s.checks);
            setState("setup");
          } else {
            setState("ok");
          }
        } catch {
          setState("ok");
        }
      })
      .catch((err) => {
        if (cancelled) return;
        if (!isAuthRejection(err)) {
          setState("offline");
        } else if (requestStatus(err) === 403) {
          setState({ error: "当前账号无法访问 SellerOS，请联系管理员检查账号状态和关联。" });
        } else if (afterCallback) {
          setState({ error: "未能建立 SellerOS 会话，请检查浏览器是否允许本站使用 Cookie。" });
        } else {
          startTradeLogin();
        }
      });
    return () => { cancelled = true; };
  }, [afterCallback, attempt]);

  // 连不上时每 5 秒自己再试一次，恢复后无感进入。
  useEffect(() => {
    if (state !== "offline") return;
    const t = setTimeout(() => setAttempt((n) => n + 1), 5000);
    return () => clearTimeout(t);
  }, [state, attempt]);

  if (state === "loading") {
    return (
      <div
        style={{
          display: "grid",
          placeItems: "center",
          height: "100%",
          background: "var(--bg)",
          color: "var(--t3)",
          fontSize: "var(--type-caption)",
          letterSpacing: ".1em",
        }}
      >
        <span>
          <span className="spin" style={{ marginRight: 8 }} />
          正在验证登录…
        </span>
      </div>
    );
  }
  if (typeof state === "object") return <AuthFailure message={state.error} />;
  if (state === "offline") {
    return (
      <div style={{ display: "grid", placeItems: "center", height: "100%", background: "var(--bg)", padding: 24 }}>
        <div style={{ textAlign: "center", maxWidth: 360 }}>
          <div style={{ fontSize: "var(--type-section)", fontWeight: 600, color: "var(--t)", marginBottom: 8 }}>暂时连不上服务器</div>
          <div style={{ fontSize: "var(--type-label)", color: "var(--t3)", lineHeight: 1.7, marginBottom: 16 }}>
            可能是网络波动，或服务正在重启。你的登录状态没有丢失，恢复后会自动进入。
          </div>
          <button className="tbtn" onClick={() => { setState("loading"); setAttempt((n) => n + 1); }}>立即重试</button>
        </div>
      </div>
    );
  }
  if (!canVisit(pathname, { isAdmin: auth.role === "admin", permissions: auth.permissions }, search)) {
    return <Navigate replace to={auth.role === "admin" || auth.permissions.includes("chat") ? "/console" : "/inbox"} />;
  }
  if (state === "setup" && setupChecks) return <Setup checks={setupChecks} />;
  return (
    <AuthCtx.Provider value={auth}>
      {auth.role === "admin" ? <AutoFixProvider>{children}</AutoFixProvider> : children}
    </AuthCtx.Provider>
  );
}


/**
 * `/skill-hub` → 能力市场的「技能」标签。
 *
 * 老的三个标签（tools / create / manage）平移成新的分段（run / create / manage），
 * `?tool=` 深链原样带过去 —— 那是「运行」里定位到某个具体工具用的。
 */
function SkillHubRedirect() {
  const { search } = useLocation();
  const from = new URLSearchParams(search);
  const seg = { tools: "run", create: "create", manage: "manage" }[from.get("tab") || ""] || "run";
  const to = new URLSearchParams({ tab: "skills", seg });
  const tool = from.get("tool");
  if (tool) to.set("tool", tool);
  return <Navigate to={`/capabilities?${to}`} replace />;
}

// 同一页面的两种数据归属不能共用已打开的文件、编辑内容或异步请求。
function KnowledgeRoute() {
  const { search } = useLocation();
  return <Brain key={hostKnowledge(search) ? "host" : "personal"} />;
}

function SchedulesRedirect() {
  const { search } = useLocation();
  const task = new URLSearchParams(search).get("task");
  return <Navigate to={task ? `/automation?step=${encodeURIComponent("task:" + task)}` : "/automation"} replace />;
}

function SkillStudioRedirect() {
  const { pathname, search } = useLocation();
  const from = new URLSearchParams(search);
  const sub = pathname.replace(/^\/skill\/?/, "").split("/")[0];
  if (sub === "market") return <Navigate to="/capabilities?tab=community" replace />;
  const to = new URLSearchParams({ tab: "skills", seg: "manage" });
  if (sub === "trash") to.set("sub", "trash");
  if (sub === "settings") to.set("sub", "settings");
  const name = from.get("name");
  if (name) to.set("name", name);
  return <Navigate to={`/capabilities?${to}`} replace />;
}

/** `/skill-tools?tool=x` → 能力市场「技能 → 运行」并定位到 x。 */
function SkillToolsRedirect() {
  const { search } = useLocation();
  const to = new URLSearchParams({ tab: "skills", seg: "run" });
  const tool = new URLSearchParams(search).get("tool");
  if (tool) to.set("tool", tool);
  return <Navigate to={`/capabilities?${to}`} replace />;
}

export default function App() {
  return (
    <BrowserRouter>
      <ConfirmProvider>
      <ErrorBoundary>
        <Routes>
          <Route path="/login" element={<TradeOSCallback />} />
          <Route
            path="/"
            element={
              <RequireAuth>
                <MainLayout />
              </RequireAuth>
            }
          >
            <Route index element={<Navigate to="/console" replace />} />
            <Route path="console" element={<Console />} />
            <Route path="capabilities" element={<Capabilities />} />
            <Route path="approvals" element={<Approvals />} />
            {/* 社区市场已并入「能力市场」的第一个 tab。这条老路径保留，
                指过去即可 —— 已经发出去的链接不该 404。 */}
            <Route path="community-market"
                   element={<Navigate to="/capabilities?tab=community" replace />} />
            <Route path="employees" element={<Employees />} />
            <Route path="automation" element={<Automation />} />
            {/* 「定时任务」升级成了「自动化」。老链接（收件箱里的、书签里的）带着 ?task= 过来，
                落到对应的环节上。 */}
            <Route path="schedules" element={<SchedulesRedirect />} />
            <Route path="dashboard" element={<Home />} />
            <Route path="store" element={<Store />} />
            <Route path="asin/:asin" element={<AsinDetail />} />
            <Route path="inbox" element={<Inbox />} />
            <Route path="bi" element={<BiPage />} />
            <Route path="tools" element={<Tools />} />
            {/* Skill Studio 已并入能力市场「技能 → 管理」：同一批技能在两处各列一遍，
                还各带一个「社区市场」。老深链按子路径落到对应位置。 */}
            <Route path="skill/*" element={<SkillStudioRedirect />} />
            <Route path="servmon" element={<AiUsage />} />
            {/* 资讯 / 头程比价已下线（90 天几乎无人使用，资讯 08-27 后再没更新）。
                老书签不 404，送回驾驶舱。 */}
            <Route path="news" element={<Navigate to="/dashboard" replace />} />
            <Route path="brain" element={<KnowledgeRoute />} />
            <Route path="agents" element={<Agents />} />
            <Route path="listing" element={<ListingWorkbench />} />
            <Route path="freight" element={<Navigate to="/dashboard" replace />} />
            <Route path="market" element={<Market />} />
            <Route path="playbook" element={<Playbook />} />
            <Route path="keywords" element={<KeywordStrategy />} />
            <Route path="permissions" element={<AccountPermissions />} />
            {/* AI 问答 / AI 生图已并入任务台：问答就是任务台不带工具的那一档，
                作图由任务台的 image_generate 工具直接调同一条链路。老书签和老会话
                链接不能 404，一律接回任务台。 */}
            <Route path="assistant" element={<Navigate to="/console" replace />} />
            <Route path="imagegen" element={<Navigate to="/console" replace />} />
            <Route path="image-translate" element={<ImageTranslate />} />
            {/* 想法工坊 = 能力市场「技能 → 创建」；运营商店 = 「技能 → 运行」。
                独立页面下线，?tool= 深链照样带过去。 */}
            <Route path="idea-skill" element={<Navigate to="/capabilities?tab=skills&seg=create" replace />} />
            <Route path="skill-tools" element={<SkillToolsRedirect />} />
            {/* Skill 中心已并入能力市场：同一批技能以前被列了三遍（这一页只读卡片、
                Skill 中心的运行列表、Skill 中心的文件管理），还分在两个板块里。
                老书签和老深链都不能 404 —— ?tab=create 要平移成 ?tab=skills&seg=create。 */}
            <Route path="skill-hub" element={<SkillHubRedirect />} />
            {/* 深度分析六张卡本来就是「分析工具」页下半截，单独一页是重复。 */}
            <Route path="deep-analysis" element={<Navigate to="/tools" replace />} />
            {/* 领星 ERP 已并入运营驾驶舱（市场侧 5 个 tab + 自家店铺 4 个 tab，
                数据浏览/审计/配置进了齿轮对话框）。老书签带着 ?tab= 进来，要按
                映射表落到对应的位置 —— 直接 Navigate 会把 query 丢掉。 */}
            <Route path="lingxing" element={<LingXingRedirect />} />
            <Route path="hub-settings" element={<HubSettings />} />
            <Route path="*" element={<NotFound />} />
          </Route>
        </Routes>
      </ErrorBoundary>
      </ConfirmProvider>
    </BrowserRouter>
  );
}
