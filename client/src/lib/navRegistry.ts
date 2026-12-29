/**
 * 板块注册表 —— 全站唯一的板块真相源。
 *
 * 侧边栏和全部工具共用板块定义与权限判断。
 */

/** 侧边栏分区。console/capability/automation 是一级项；tools/admin 收进「更多工具」。 */
export type NavGroup = "console" | "capability" | "automation" | "tools" | "admin";

/** 全部工具的分组。 */
export type ToolSection = "运营" | "知识" | "系统";

/** 任务台首页的场景芯片：点一下把 prompt 填进输入框。 */
export type SceneChip = {
  icon: string;
  label: string;
  prompt: string;
};

export type BoardEntry = {
  /** 链接目标，可带 query（如 /brain?tab=governance）。 */
  to: string;
  /** 用于路由匹配的纯 pathname；省略时取 `to` 的 ? 之前部分。 */
  path?: string;
  /**
   * 图标名，对应 components/Icon.tsx 里那张表（不是字符字形）。
   * 这里存名字而不是组件：注册表是纯数据，不该 import React。
   */
  icon: string;
  label: string;
  /** 一句话说它是干什么的，板块目录里显示。 */
  desc?: string;
  group: NavGroup;
  /** true = 仅管理员可见（非管理员需在 permissions 里拿到 `key`）。语义与改造前的 canSee 完全一致。 */
  admin?: boolean;
  /** 可授权的模块 key，对应后端 MODULE_CATALOG。 */
  key?: string;
  /** 长任务板块：首次访问后常驻挂载、切走仅隐藏，保住进行中的轮询/流式任务。 */
  keepAlive?: boolean;
  /** 外部智能体：常驻挂载以保住 WebSocket 与会话状态。 */
  persistent?: boolean;
  /** 需要整页布局（.content-fullpage）。 */
  fullPage?: boolean;
  /** false = 该板块属于后续阶段，尚未建成，暂不渲染。 */
  ready?: boolean;
  /** 工具在侧栏和全部工具中的分组。 */
  toolSection?: ToolSection;
  /** 出现在任务台 hero 的场景芯片。 */
  scene?: SceneChip;
};

/** 板块的登记顺序也是同一分组内的显示顺序。 */
export const BOARDS: BoardEntry[] = [
  // ── 一级项 ────────────────────────────────────────────────────────────
  {
    to: "/console", icon: "console", label: "任务台", group: "console",
    fullPage: true, ready: true,
  },
  {
    to: "/capabilities", icon: "capability", label: "能力市场", group: "capability",
    ready: true,
  },
  {
    // 收件箱：审批 / 工单 / 连接失败 / 异动 / 定时任务结果收到一处，侧栏带未读数。
    to: "/inbox", icon: "bell", label: "收件箱", group: "automation",
    ready: true,
  },
  {
    to: "/approvals", icon: "approval", label: "待审批", group: "automation",
    admin: false, key: "agents", ready: true,
  },
  {
    // 原「定时任务」：按业务线看各个自动化环节（定时任务模板、后台同步、买家来信……）。
    // 旧路由 /schedules 跳到这里。
    to: "/automation", icon: "schedule", label: "自动化", group: "automation",
    admin: false, key: "agents", ready: true,
  },

  // ── 工具───────────────────────────────────────
  // 市场看板保留独立地址，根路径进入任务台。
  {
    // 经营分析：生意整体怎么样、为什么（领星产品表现按天入本地仓）。只有管理员 ——
    // 统一登录账号自动取得个人经营分析入口，后端独立核对工作区。
    to: "/bi", icon: "bi", label: "经营分析", desc: "销售、广告、利润看板", group: "tools", toolSection: "运营",
    admin: true, key: "bi", ready: true,
  },
  {
    to: "/dashboard", icon: "home", label: "市场看板", desc: "大盘、关键词、竞品", group: "tools", toolSection: "运营",
    ready: true,
    // 原「领星 ERP」板块的场景芯片。板块并进来了，芯片就得跟过来 ——
    // sceneChips() 是从这张表派生的，跟着板块一起删掉的话，任务台首页会
    // 静默少一个入口，而且没有任何地方会报错。
    scene: {
      icon: "ad-waste", label: "广告浪费诊断",
      prompt: "拉一下最近 7 天的领星广告大盘，找出高花费零转化的低效项并给出可执行的调整方案。",
    },
  },
  {
    // 个人工作区使用独立只读入口，调整投放与工单仍只对本地管理员开放。
    to: "/store", icon: "store", label: "我的店铺", desc: "广告、利润、库存、工单", group: "tools", toolSection: "运营",
    admin: true, ready: true,
  },
  {
    to: "/market", icon: "market", label: "市场调研", desc: "词和 ASIN 的调研", group: "tools", toolSection: "运营",
    keepAlive: true, ready: true,
    scene: {
      icon: "market", label: "市场调研",
      prompt: "帮我对「」这个关键词做一份美国站市场调研报告，用市场调研板块的真实数据。",
    },
  },
  {
    to: "/playbook", icon: "playbook", label: "打法推荐", desc: "打法和投放节奏", group: "tools", toolSection: "运营",
    keepAlive: true, ready: true,
    scene: {
      icon: "playbook", label: "打法推荐",
      prompt: "帮我给「」这个产品出一份美国站的站内打法方案，售价按 USD 计。",
    },
  },
  {
    to: "/keywords", icon: "hash", label: "关键词策略", desc: "广告分组、出价和否定词", group: "tools", toolSection: "运营",
    keepAlive: true, ready: true,
    scene: {
      icon: "hash", label: "关键词策略",
      prompt: "帮我给 ASIN  出一套美国站的广告关键词策略：分组、出价和否定词。",
    },
  },
  {
    to: "/listing", icon: "listing", label: "Listing 工作台", desc: "采集、文案、整套主图", group: "tools", toolSection: "运营",
    admin: true, key: "listing", ready: true,
    scene: {
      icon: "listing", label: "Listing 诊断",
      prompt: "ASIN  这条 Listing 为什么不转化？帮我拉真实数据做质量诊断。",
    },
  },
  {
    to: "/image-translate", icon: "translate", label: "图片翻译", desc: "图里的字换成别的语言", group: "tools", toolSection: "运营",
    admin: true, key: "image-translate", ready: true,
  },
  {
    to: "/tools", icon: "analysis", label: "分析工具", desc: "审计、流量、评论分析", group: "tools", toolSection: "运营",
    admin: true, key: "tools", keepAlive: true, ready: true,
    scene: {
      icon: "analysis", label: "关键词竞争",
      prompt: "帮我分析「」这个关键词在美国站的竞争格局，并给出切入建议。",
    },
  },
  // 「领星 ERP」板块已并入运营驾驶舱（2026-08-29）—— 它和驾驶舱本来就是同一件事的
  // 两半：驾驶舱负责"看"，领星负责"数据从哪来 + 怎么落地"。最刺眼的是工单：在广告
  // 看板点「调预算」生成的工单，此前得切到另一个板块才能确认，两边连跳转都没有。
  // /lingxing 保留为重定向（见 App.tsx），带 ?tab= 的老书签会落到对应位置。
  // Skill 中心并入能力市场的「技能」标签（2026-08-17）—— 同一批技能此前被列了三遍，
  // 还分在两个板块里。/skill-hub 重定向过去，老书签不会 404。

  // ── AI & 系统────────────────────────────────────────────────
  // AI 问答 / AI 生图不再是独立板块 —— 问答就是任务台不带工具的那一档，作图由
  // 任务台的 image_generate 工具调同一条链路（两条路由重定向到 /console）。
  {
    to: "/brain?tab=governance", path: "/brain", icon: "brain", label: "知识库", desc: "资料、问答、记忆",
    group: "tools", toolSection: "知识",
    admin: true, key: "brain", ready: true,
  },
  {
    to: "/servmon", icon: "monitor", label: "AI 用量与账号", desc: "订阅额度、账号和 Token 用量", group: "tools", toolSection: "系统",
    admin: true, key: "servmon", ready: true,
  },
  {
    to: "/agents", icon: "agents", label: "外部智能体", desc: "Claude Code、Codex 等", group: "tools", toolSection: "系统",
    admin: true, key: "agents",
    persistent: true, fullPage: true, ready: true,
  },


  // ── 管理─────────────────────────────────────────────────────
  // 「用户管理」收进了系统配置（左下角账户 → 系统配置 → 用户与权限）。
  // /users 路由保留给老链接，只是不再占侧栏一格。
  /*
   * 「系统配置」曾经在这里，**已撤掉**。
   *
   * 左下角账户菜单里本来就有一个入口，而且那个入口开的是对话框 ——
   * SettingsDialog 懒加载的就是 pages/workbench/HubSettings 本身，同一个组件、
   * 同一套内容，改个配置不必把人从当前工作里赶出去。侧栏再放一个，就是同一件事
   * 两个入口，而两个入口迟早各自演化。
   *
   * 路由 /hub-settings 保留着（深链、引导、别处的「前往系统配置」都还指着它），
   * 只是不再出现在导航里。
   */
];

/** `to` 去掉 query 后的 pathname。 */
export function boardPath(b: BoardEntry): string {
  return b.path ?? b.to.split("?")[0];
}

const READY = BOARDS.filter((b) => b.ready !== false);

/** 长任务板块：首次访问后常驻挂载、切走仅隐藏。 */
export const KEEP_ALIVE_PATHS: string[] = READY.filter((b) => b.keepAlive).map(boardPath);

/** 常驻挂载以保住 WebSocket / 会话状态的板块（外部智能体）。 */
export const PERSISTENT_PATHS: string[] = READY.filter((b) => b.persistent).map(boardPath);

const FULL_PAGE = new Set(READY.filter((b) => b.fullPage).map(boardPath));

/** 该路径是否需要整页布局（.content-fullpage）。 */
export function isFullPage(pathname: string): boolean {
  return FULL_PAGE.has(pathname);
}

/** 可见性判定 —— 语义与改造前 MainLayout 的 canSee 逐字一致。 */
export type Visibility = { isAdmin: boolean; permissions: string[]; personal?: boolean };

// 未提供账号范围的主机操作不在统一登录工作区挂载，保留本地账号原有入口。
const sharedBoards = new Set(["/capabilities", "/approvals", "/agents", "/servmon", "/users", "/hub-settings"]);

export function isSharedBoard(path: string): boolean {
  return sharedBoards.has("/" + path.split("/")[1].toLowerCase());
}

export function canSee(b: BoardEntry, v: Visibility): boolean {
  if (v.personal && (b.to === "/store" || b.to === "/tools")) return true;
  if (v.personal && isSharedBoard(b.to)) return false;
  return v.isAdmin || !b.admin || (!!b.key && v.permissions.includes(b.key));
}

export type NavSection = { title: string; items: BoardEntry[] };

/** 侧边栏的一级项（任务台 / 能力市场 / 收件箱 / 待审批 / 自动化）。 */
export function primaryItems(v: Visibility): BoardEntry[] {
  const groups: NavGroup[] = ["console", "capability", "automation"];
  const items = READY.filter((b) => groups.includes(b.group) && canSee(b, v));
  if (!v.personal) return items;
  return items.map((b) => {
    if (b.to === "/console") return { ...b, label: "我的对话" };
    if (b.to === "/automation") return { ...b, label: "定时任务" };
    return b;
  });
}

export function toolSections(v: Visibility): NavSection[] {
  const order: ToolSection[] = ["运营", "知识", "系统"];
  return order
    .map((title) => ({
      title,
      items: READY.filter(
        (b) => (b.group === "tools" || b.group === "admin") && b.toolSection === title && canSee(b, v),
      ).map((b) => v.personal && b.to === "/store" ? { ...b, desc: "广告、利润、库存、促销" } : b),
    }))
    .filter((s) => s.items.length > 0);
}

/** 任务台 hero 的场景芯片。 */
export function sceneChips(v: Visibility): (SceneChip & { to: string })[] {
  return READY.filter((b) => b.scene && canSee(b, v)).map((b) => ({ ...b.scene!, to: b.to }));
}

/** 「新建任务」按钮广播的事件名 —— 任务台监听它来开一轮新会话。 */
export const CONSOLE_NEW_EVENT = "seller-os:console-new";

export const SIDEBAR_COLLAPSED_KEY = "seller-os.sidebar.collapsed";
export const TOOLS_OPEN_KEY = "seller-os.sidebar.tools-open";
