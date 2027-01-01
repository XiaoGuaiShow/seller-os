import { BRAND } from "../lib/brand";
import { Suspense, useCallback, useEffect, useMemo, useRef, useState, type CSSProperties, type ReactElement } from "react";
import { lazyRetry } from "../lib/lazyRetry";
import { NavLink, Outlet, useLocation, useNavigate } from "react-router-dom";
import { logout } from "../api/client";
import { useDialogs } from "../lib/dialogs";
import { useAuth } from "../App";
import { resetBodyScrollLock } from "../lib/scrollLock";
import {
  CONSOLE_NEW_EVENT,
  KEEP_ALIVE_PATHS,
  PERSISTENT_PATHS,
  SIDEBAR_COLLAPSED_KEY,
  TOOLS_OPEN_KEY,
  matchesBoard,
  isFullPage,
  primaryItems,
  toolSections,
  type BoardEntry,
} from "../lib/navRegistry";
// Lazy-loaded: these boards stay mounted (agents) or keep-alive
// (market/playbook/tools), but their code is split into its own chunk
// and only fetched on first visit — keeps the initial bundle small.
const Agents = lazyRetry(() => import("../pages/workbench/Agents"));
const Market = lazyRetry(() => import("../pages/workbench/Market"));
const Playbook = lazyRetry(() => import("../pages/workbench/Playbook"));
const KeywordStrategy = lazyRetry(() => import("../pages/workbench/KeywordStrategy"));
const Tools = lazyRetry(() => import("../pages/workbench/Tools"));

function BoardFallback() {
  return <div style={{ padding: 40, textAlign: "center", color: "var(--t3)", fontSize: "var(--type-body)" }}>加载中…</div>;
}
import ManualModal from "../components/ManualModal";
import SettingsDialog from "./SettingsDialog";
import { OPEN_SETTINGS_EVENT } from "../lib/settingsNav";
import Tour from "../components/Tour";
import IvyeaAgentDock from "./IvyeaAgentDock";
import { FabAccessoryHost } from "../lib/fabAccessories";
import AccountMenu from "../components/AccountMenu";
import Icon from "../components/Icon";
import ToolsOverlay from "../components/ToolsOverlay";
import SessionRail from "../components/console/SessionRail";
import { BOARD_PREFS_EVENT, getPinnedBoards, pushRecentBoard } from "../lib/boardPrefs";
import { pageTour } from "../lib/tours";
import { accountLocal } from "../lib/accountStorage";
import { INBOX_CHANGED_EVENT, fetchInbox } from "../api/insights";
import BrandLogo from "../components/BrandLogo";

// Boards with long-running tasks (research / generation / audit). These are kept
// mounted after first visit and merely hidden when inactive — so an in-progress
// task (its polling timer / streaming fetch + UI state) survives switching boards
// and is still there (and lands in history) when you come back. Same technique
// the Agents boards already use to preserve their WebSockets.
//
// Which paths belong here now comes from lib/navRegistry (`keepAlive` /
// `persistent` flags) — this map only says *how* to render each one.
const KEEP_ALIVE_BOARDS: Record<string, () => ReactElement> = {
  "/market": () => <Market />,
  "/playbook": () => <Playbook />,
  "/keywords": () => <KeywordStrategy />,
  "/tools": () => <Tools />,
};

// Boards mounted forever after their first visit (WebSocket / session state).
const PERSISTENT_BOARDS: Record<string, () => ReactElement> = {
  "/agents": () => <Agents />,
};

const HIDDEN_STYLE: CSSProperties = {
  position: "absolute", width: 0, height: 0, overflow: "hidden", opacity: 0, pointerEvents: "none",
};

export default function MainLayout() {
  const location = useLocation();
  const navigate = useNavigate();
  const { notify } = useDialogs();
  const { role, username, permissions } = useAuth();
  const isAdmin = role === "admin";
  const canOpenConsole = isAdmin || permissions.includes("chat");
  const visibility = useMemo(() => ({ isAdmin, permissions }), [isAdmin, permissions]);

  const primary = useMemo(() => primaryItems(visibility), [visibility]);
  const toolGroups = useMemo(() => toolSections(visibility), [visibility]);

  // 「全部工具」浮层 —— 18 个板块的目录从侧栏搬进了它，见 components/ToolsOverlay。
  const [toolsOverlay, setToolsOverlay] = useState(false);
  // 从收起的侧栏点开的：贴着那个图标；⌘K 开的：居中
  const [toolsFromRail, setToolsFromRail] = useState(false);
  const toolsBtn = useRef<HTMLButtonElement>(null);
  const closeTools = useCallback(() => setToolsOverlay(false), []);
  const [toolsExpanded, setToolsExpanded] = useState(
    // 没表过态就默认展开：工具收在一个折叠组里、又被两百条会话压在下面，等于找不到。
    () => localStorage.getItem(TOOLS_OPEN_KEY) !== "0");

  // 钉在侧栏的板块（本机偏好，lib/boardPrefs）。和下面的 pinnedTools 不是一回事：
  // 那个钉的是技能工具、有后端、跨设备。两者并排显示在「我的工具」下。
  const [pinnedBoards, setPinnedBoards] = useState<string[]>(() => getPinnedBoards());
  useEffect(() => {
    const sync = () => setPinnedBoards(getPinnedBoards());
    window.addEventListener(BOARD_PREFS_EVENT, sync);
    return () => window.removeEventListener(BOARD_PREFS_EVENT, sync);
  }, []);
  const pinnedBoardItems = useMemo(
    () => pinnedBoards
      .map((to) => toolGroups.flatMap((s) => s.items).find((b) => b.to === to))
      .filter((b): b is BoardEntry => !!b),
    [pinnedBoards, toolGroups],
  );

  // Pinned skill tools → dynamic sidebar entries. Refreshed on mount and when
  // a tool is pinned/unpinned (SkillTools dispatches 'seller-os:pinned-changed').
  const [pinnedTools, setPinnedTools] = useState<{ name: string; icon: string; label: string }[]>([]);
  useEffect(() => {
    if (!isAdmin) return;
    let alive = true;
    const load = async () => {
      try {
        const { listPinnedTools } = await import("../api/skillTools");
        const items = await listPinnedTools();
        if (alive) setPinnedTools(items.map((t) => ({
          name: t.name,
          icon: t.icon || "⊞",
          label: t.description_zh?.slice(0, 8) || t.name.split("/").pop() || t.name,
        })));
      } catch { /* ignore — sidebar still works without pinned tools */ }
    };
    load();
    const onChange = () => load();
    window.addEventListener("seller-os:pinned-changed", onChange);
    return () => { alive = false; window.removeEventListener("seller-os:pinned-changed", onChange); };
  }, [isAdmin]);

  const [savedCollapse, setCollapsed] = useState(
    () => localStorage.getItem(SIDEBAR_COLLAPSED_KEY) === "1",
  );

  // 小屏员工中心独立收起导航，不覆盖用户在其他页面的布局偏好。
  const [narrow, setNarrow] = useState(() => window.matchMedia("(max-width: 720px)").matches);
  const [railOpen, setRailOpen] = useState(false);
  const compactTeam = location.pathname === "/employees" && narrow;
  const collapsed = compactTeam ? !railOpen : savedCollapse;
  useEffect(() => {
    const media = window.matchMedia("(max-width: 720px)");
    const update = () => setNarrow(media.matches);
    media.addEventListener("change", update);
    return () => media.removeEventListener("change", update);
  }, []);
  useEffect(() => { setRailOpen(false); }, [compactTeam, location.search]);

  // ── 侧栏拖宽 ──────────────────────────────────────────────────────────
  const SB_MIN = 200;
  const SB_DEFAULT = 224;
  const SB_MAX = 420;
  const [sbWidth, setSbWidth] = useState(() => {
    const v = parseInt(localStorage.getItem("seller-os.sidebar.width") || "", 10);
    return Number.isFinite(v) && v >= SB_MIN && v <= SB_MAX ? v : SB_DEFAULT;
  });
  const commitWidth = (width: number) => {
    const next = Math.min(SB_MAX, Math.max(SB_MIN, width));
    setSbWidth(next);
    try { localStorage.setItem("seller-os.sidebar.width", String(next)); } catch { /* 本次仍可调整 */ }
  };
  const [dragging, setDragging] = useState(false);

  useEffect(() => {
    if (!dragging) return;
    // 监听挂在 window 上而不是把手上：鼠标拖快了会甩出把手，
    // 挂在把手上的话指针一离开元素就断，表现为"拖着拖着自己停了"。
    const onMove = (e: MouseEvent) => {
      const w = Math.min(SB_MAX, Math.max(SB_MIN, e.clientX));
      setSbWidth(w);
    };
    const onUp = () => {
      setDragging(false);
      // 结束时才落盘：拖动过程中每一帧都写 localStorage 是同步 I/O。
      setSbWidth((w) => {
        try { localStorage.setItem("seller-os.sidebar.width", String(w)); } catch { /* ignore */ }
        return w;
      });
    };
    // 拖动时全局禁选，否则会把整页文字刷成蓝色选区。
    const prevUserSelect = document.body.style.userSelect;
    document.body.style.userSelect = "none";
    document.body.style.cursor = "col-resize";
    window.addEventListener("mousemove", onMove);
    window.addEventListener("mouseup", onUp);
    return () => {
      window.removeEventListener("mousemove", onMove);
      window.removeEventListener("mouseup", onUp);
      document.body.style.userSelect = prevUserSelect;
      document.body.style.cursor = "";
    };
  }, [dragging]);
  // 板块总数 —— 「全部工具」按钮上带着它，是"板块一个都没丢"的凭据。
  const toolCount = useMemo(
    () => toolGroups.reduce((n, s) => n + s.items.length, 0),
    [toolGroups],
  );

  // 去过的板块记一笔，供「全部工具」浮层的「最近」用。
  useEffect(() => {
    const hit = toolGroups.flatMap((s) => s.items).find((b) => matchesBoard(b, location.pathname, location.search));
    if (hit) pushRecentBoard(hit.to);
  }, [location.pathname, location.search, toolGroups]);

  // ⌘K / Ctrl+K 唤起「全部工具」。**输入框里不抢** —— 用户正在打字时按下
  // ⌘K 的意图几乎不可能是"我要换个板块"。
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key !== "k" && e.key !== "K") return;
      if (!e.metaKey && !e.ctrlKey) return;
      const el = document.activeElement as HTMLElement | null;
      const tag = el?.tagName;
      if (tag === "INPUT" || tag === "TEXTAREA" || el?.isContentEditable) return;
      e.preventDefault();
      setToolsFromRail(false);
      setToolsOverlay((v) => !v);
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, []);

  // Persistent boards (agents): once visited, stay mounted forever.
  const [persistentVisited, setPersistentVisited] = useState<Set<string>>(() => new Set());
  useEffect(() => {
    if (PERSISTENT_PATHS.includes(location.pathname)) {
      setPersistentVisited((prev) => (prev.has(location.pathname) ? prev : new Set(prev).add(location.pathname)));
    }
  }, [location.pathname]);

  // Safety net for the "页面偶尔无法滚动、刷新才好" report. Modals/drawers now use
  // a ref-counted body scroll lock (lib/scrollLock) which is leak-safe even when
  // overlays overlap; this last-resort reset zeros the counter on every route
  // change, so a missed release can never leave the page permanently locked.
  // A no-op when nothing leaked.
  useEffect(() => {
    resetBodyScrollLock();
  }, [location.pathname]);

  // 长任务板块(市场调研 / 打法 / 分析工具):首次访问后常驻挂载,
  // 切走再回来时正在进行的任务(轮询/流式 + UI 状态)还在,完成后也能进历史。
  const [kaVisited, setKaVisited] = useState<Set<string>>(() => new Set());
  useEffect(() => {
    if (KEEP_ALIVE_PATHS.includes(location.pathname)) {
      setKaVisited((prev) => (prev.has(location.pathname) ? prev : new Set(prev).add(location.pathname)));
    }
  }, [location.pathname]);

  const [manualOpen, setManualOpen] = useState(false);
  // 系统配置改成对话框（见 components/AppDialog）。用全局事件而不是层层传回调：
  // 触发点散在账户菜单、花费芯片、任务台的模型行、能力市场的"去填密钥"里，
  // 一路 prop 传下去只会把中间那些组件变成传声筒。
  const [settingsSection, setSettingsSection] = useState<string | null>(null);
  useEffect(() => {
    const onOpen = (e: Event) => {
      const detail = (e as CustomEvent<{ section?: string }>).detail;
      setSettingsSection(detail?.section || "");
    };
    window.addEventListener(OPEN_SETTINGS_EVENT, onOpen);
    return () => window.removeEventListener(OPEN_SETTINGS_EVENT, onOpen);
  }, []);

  // 仅首次进入任务台时自动展示。共用浏览器的不同账号分别记录。
  const tourSteps = pageTour(location.pathname, location.search, visibility);
  const [tourOn, setTourOn] = useState(false);
  useEffect(() => {
    setTourOn(false);
    if (!canOpenConsole || location.pathname !== "/console") return;
    const key = "seller-os-tour:/console";
    let seen = false;
    try { seen = accountLocal.getItem(key) === "1"; } catch { /* ignore */ }
    if (seen) return;
    const t = window.setTimeout(() => {
      setTourOn(true);
      try { accountLocal.setItem(key, "1"); } catch { /* ignore */ }
    }, 700); // let the board render first
    return () => clearTimeout(t);
  }, [location.pathname, canOpenConsole, tourSteps]);

  const toggleSidebar = () => {
    if (compactTeam) { setRailOpen(open => !open); return; }
    const next = !collapsed;
    setCollapsed(next);
    localStorage.setItem(SIDEBAR_COLLAPSED_KEY, next ? "1" : "0");
  };

  const startNewTask = () => {
    navigate("/console");
    // Console listens for this and opens a fresh turn even when already there.
    window.dispatchEvent(new CustomEvent(CONSOLE_NEW_EVENT));
  };

  const handleLogout = async () => {
    try {
      await logout();
    } catch {
      notify("退出 SellerOS 未成功，请检查网络后重试。");
    }
  };

  // 左栏高亮当前打开的会话：地址栏 ?session= 是唯一真相（任务台打开一条会话时
  // 会把它写进 URL），这样刷新/分享链接后高亮也对得上。
  const activeSessionId = location.pathname === "/console"
    ? (new URLSearchParams(location.search).get("session") || "")
    : "";

  // 侧边栏「任务台」要记得刚才开着的那条会话。
  //
  // 死链接 /console 的毛病是：去别的板块转一圈再点回来，落地的是**空白新任务** ——
  // 会话数据一条没少，但用户看到的是自己刚发的指令不见了，于是又打一遍。任务台
  // 自己把会话写进了地址栏（Console 的 onStart），这里只是把它记住、原样带回去。
  //
  // 只在**停留在任务台时**同步，包含记成空串：「新建任务」和删除会话都会把地址栏
  // 清干净，那一刻这里也就跟着忘掉旧会话，不会再把它拽回来。
  // 收件箱未读数：60 秒一轮（页面不可见时不问），收件箱里读了 / 处理了会广播事件立刻刷新。
  const [inboxUnread, setInboxUnread] = useState(0);
  useEffect(() => {
    let alive = true;
    const pull = () => {
      if (document.visibilityState !== "visible") return;
      fetchInbox().then((d) => { if (alive) setInboxUnread(d.unread || 0); }).catch(() => { /* 徽标拿不到就不显示 */ });
    };
    pull();
    const t = window.setInterval(pull, 60000);
    window.addEventListener(INBOX_CHANGED_EVENT, pull);
    document.addEventListener("visibilitychange", pull);
    return () => {
      alive = false;
      window.clearInterval(t);
      window.removeEventListener(INBOX_CHANGED_EVENT, pull);
      document.removeEventListener("visibilitychange", pull);
    };
  }, []);

  const [lastConsoleSession, setLastConsoleSession] = useState("");
  useEffect(() => {
    if (location.pathname !== "/console") return;
    const thread = new URLSearchParams(location.search).get("thread");
    setLastConsoleSession(thread ? "?thread=" + encodeURIComponent(thread)
      : activeSessionId ? "?session=" + encodeURIComponent(activeSessionId) : "");
  }, [location.pathname, location.search, activeSessionId]);

  const renderNavItem = (b: BoardEntry) => (
    <NavLink
      key={b.to}
      to={b.to === "/console" && lastConsoleSession
        ? `/console${lastConsoleSession}`
        : b.to}
      end={b.to === "/"}
      aria-current={matchesBoard(b, location.pathname, location.search) ? "page" : false}
      className={({ isActive }) => "ni" + (isActive && matchesBoard(b, location.pathname, location.search) ? " active" : "")}
      title={collapsed ? b.label : undefined}
    >
      <i className="ic"><Icon name={b.icon} /></i>
      <span className="ni-label">{b.label}</span>
      {b.to === "/inbox" && inboxUnread > 0 && (
        <span className="ni-badge" aria-label={`${inboxUnread} 条未读`}>{inboxUnread > 99 ? "99+" : inboxUnread}</span>
      )}
    </NavLink>
  );

  const divider = <div style={{ height: 1, background: "var(--b)", margin: "4px 12px" }} />;

  // 「我的工具」= 钉住的板块（本机偏好）+ 钉住的技能工具（有后端）。两者来源
  // 不同但对用户是同一件事：我自己挑出来常用的那几个。
  const pinnedGroup = (pinnedTools.length > 0 || pinnedBoardItems.length > 0) && (
    <div>
      {divider}
      {!collapsed && <div style={{ fontSize: "var(--type-caption)", color: "var(--t3)", padding: "4px 16px 2px", letterSpacing: ".08em" }}>我的工具</div>}
      {pinnedBoardItems.map(renderNavItem)}
      {pinnedTools.map((pt) => {
        const to = `/skill-tools?tool=${encodeURIComponent(pt.name)}`;
        const active = location.pathname === "/skill-tools" &&
          new URLSearchParams(location.search).get("tool") === pt.name;
        return (
          <NavLink
            key={pt.name}
            to={to}
            className={"ni" + (active ? " active" : "")}
            title={collapsed ? pt.label : undefined}
          >
            <i className="ic">{pt.icon}</i>
            <span className="ni-label">{pt.label}</span>
          </NavLink>
        );
      })}
    </div>
  );

  return (
    <div className="app">
      {/* SIDEBAR */}
      <aside
        id="workbench-sidebar"
        aria-label="侧边栏"
        className={"sb" + (collapsed ? " collapsed" : "") + (dragging ? " sb-dragging" : "")}
        style={collapsed ? undefined : compactTeam ?
          { width: "min(276px, 85vw)", position: "fixed", inset: "0 auto 0 0", zIndex: 50, boxShadow: "var(--x-shadow-pop)" }
          : { width: sbWidth, minWidth: sbWidth }}
      >
        <div className="sb-logo">
          <div className="sb-logo-name" title={BRAND.name}>
            <BrandLogo className="sb-logo-img" />
            <span className="sb-logo-text">{BRAND.name}</span>
          </div>
          <button
            className="sb-toggle"
            onClick={toggleSidebar}
            title={collapsed ? "展开侧边栏" : "收起侧边栏"}
            aria-label={collapsed ? "展开侧边栏" : "收起侧边栏"}
          >
            <Icon name={collapsed ? "panel-open" : "panel-close"} size={15} />
          </button>
        </div>
        <nav data-tour="sidebar" className="sb-nav-console">
          {/*
           * 两段式：**只冻结「新建任务」这一栏，其余全在同一条滚动里**
           * （对标 DeepSeek Harness 的侧栏）。
           *
           * 上一版是三段式（固定区 / 会话弹性区 / 收纳区），两个毛病都被用户点名：
           * ① 「全部工具」一展开，固定区就长到 949px —— 比整条 nav（791px）还高，
           *    而 nav 是 overflow:hidden，于是会话区被压成 0 高、工具树自己也滚不动，
           *    整块目录只能看见前几行（实测值，见 harness 探针）。
           * ② 收起「全部工具」时，能滚的只有下半截（会话那块自己滚），
           *    上半截的一级项和工具入口跟着钉死 —— 一条侧栏两种滚动行为。
           * 现在固定区里只剩「新建任务」这一个按钮，它高度恒定，撑不爆任何东西。
           */}
          {/* ── 冻结区：只有「新建任务」──────────────────────────────── */}
          {canOpenConsole && <div className="sb-nav-top">
            <button
              className="ni ni-action"
              onClick={startNewTask}
              title={collapsed ? "新建任务" : undefined}
              data-tour="console-new"
            >
              <i className="ic"><Icon name="new-task" /></i>
              <span className="ni-label">新建任务</span>
            </button>
          </div>}

          {/* ── 滚动区：一级项 / 全部工具 / 会话 / 我的工具，一条滚到底 ── */}
          <div className="sb-nav-scroll scroll-thin">
            {primary.map(renderNavItem)}

            {/* 「全部工具」跟在定时任务后面，做成可展开的分组 —— 它是导航的一部分，
                不该沉到侧栏最底下和账户挤在一起。展开状态记在本机。 */}
            {toolGroups.length > 0 && (
              <>
                <button
                  ref={toolsBtn}
                  className={"ni ni-group" + (toolsExpanded ? " open" : "")}
                  onClick={() => {
                    if (collapsed) { setToolsFromRail(true); setToolsOverlay((v) => !v); return; }
                    setToolsExpanded((v) => { localStorage.setItem(TOOLS_OPEN_KEY, v ? "0" : "1"); return !v; });
                  }}
                  title={collapsed ? `全部工具（${toolCount}）` : "全部工具"}
                >
                  <i className="ic"><Icon name="all-tools" /></i>
                  <span className="ni-label">全部工具</span>
                  {!collapsed && (
                    <>
                      <span className="ni-count">{toolCount}</span>
                      <span className={"ni-caret" + (toolsExpanded ? " open" : "")}><Icon name="chev-right" size={14} /></span>
                    </>
                  )}
                </button>
                {toolsExpanded && !collapsed && (
                  <div className="sb-tools-tree">
                    {toolGroups.map((g) => (
                      <div key={g.title}>
                        <div className="sb-tools-group">{g.title}</div>
                        {g.items.map(renderNavItem)}
                      </div>
                    ))}
                  </div>
                )}
              </>
            )}

            {/* 主侧边栏始终展示任务台会话。 */}
            {canOpenConsole && <SessionRail
              collapsed={collapsed}
              activeSessionId={activeSessionId}
              compact={location.pathname !== "/console"}
            />}

            {/* 「我的工具」（钉住的板块和技能）跟着一起滚 —— 用户要的是
                "只冻结新建任务那一栏"，多钉一块在底下就又变成两种滚动行为了。 */}
            <div className="sb-nav-dock">{pinnedGroup}</div>
          </div>
        </nav>
        <AccountMenu
          collapsed={collapsed}
          username={username}
          isAdmin={isAdmin}
          onManual={() => setManualOpen(true)}
          onTour={tourSteps ? () => setTourOn(true) : null}
          onLogout={handleLogout}
        />
        {/* 拖宽把手。只在展开态出现 —— 收起态是固定的图标条，拖它没有意义。
            双击回默认宽度：拖歪了不用一点点试回去。 */}
        {!collapsed && !compactTeam && (
          <div
            className="sb-resizer"
            onMouseDown={(e) => { e.preventDefault(); setDragging(true); }}
            onDoubleClick={() => commitWidth(SB_DEFAULT)}
            tabIndex={0}
            aria-label="侧栏宽度"
            aria-controls="workbench-sidebar"
            aria-valuemin={SB_MIN}
            aria-valuemax={SB_MAX}
            aria-valuenow={sbWidth}
            onKeyDown={(event) => {
              if (event.key === "ArrowLeft") commitWidth(sbWidth - 8);
              else if (event.key === "ArrowRight") commitWidth(sbWidth + 8);
              else if (event.key === "Home") commitWidth(SB_MIN);
              else if (event.key === "End") commitWidth(SB_MAX);
              else if (event.key === "Enter") commitWidth(SB_DEFAULT);
              else return;
              event.preventDefault();
            }}
            title="拖动调整宽度，双击恢复默认"
            role="separator"
            aria-orientation="vertical"
          />
        )}
      </aside>

      {/* MAIN */}
      <div className="main">
        <div className={"content" + (isFullPage(location.pathname) ? " content-fullpage" : "")}>
          {/* Persistent boards (agents) are always mounted after their
              first visit but hidden when not active, so their WebSocket and
              session state survive board switches.
              Each lazy board gets its OWN Suspense so first-loading one never
              flips another (mounted, hidden) keep-alive board into a fallback. */}
          {PERSISTENT_PATHS.map((p) =>
            isAdmin && persistentVisited.has(p) ? (
              <div key={p} style={location.pathname === p ? { display: "contents" } : HIDDEN_STYLE}>
                <Suspense fallback={<BoardFallback />}>{PERSISTENT_BOARDS[p]()}</Suspense>
              </div>
            ) : null,
          )}
          {/* Long-task boards: mounted on first visit, hidden when inactive so
              in-progress tasks survive board switches. */}
          {KEEP_ALIVE_PATHS.map((p) =>
            kaVisited.has(p) ? (
              <div key={p} style={location.pathname === p ? { display: "contents" } : HIDDEN_STYLE}>
                <Suspense fallback={<BoardFallback />}>{KEEP_ALIVE_BOARDS[p]()}</Suspense>
              </div>
            ) : null,
          )}
          {!PERSISTENT_PATHS.includes(location.pathname)
            && !KEEP_ALIVE_PATHS.includes(location.pathname) && (
              <Suspense fallback={<BoardFallback />}><Outlet /></Suspense>
            )}
        </div>
      </div>
      <ToolsOverlay
        open={toolsOverlay}
        onClose={closeTools}
        anchor={toolsFromRail ? toolsBtn : null}
        visibility={visibility}
      />
      {manualOpen && <ManualModal onClose={() => setManualOpen(false)} />}
      {settingsSection !== null && (
        <SettingsDialog section={settingsSection || undefined} onClose={() => setSettingsSection(null)} />
      )}
      {tourOn && tourSteps && (
        <Tour key={location.pathname} steps={tourSteps} onClose={() => setTourOn(false)} />
      )}
      {/* 任务台和外部智能体本身就是对话页，不挂悬浮助手。 */}
      {isAdmin && !["/console", "/agents"].includes(location.pathname) && <IvyeaAgentDock />}
      <FabAccessoryHost ctx={visibility} />
    </div>
  );
}
