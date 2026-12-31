import { hostKnowledge, type Visibility } from "./navRegistry";

export type TourStep = {
  /** CSS selector of the element to highlight. Omit for a centered intro step. */
  sel?: string;
  title: string;
  body: string;
  /** Extra padding around the highlight box, px. */
  pad?: number;
};

// 只有任务台首次进入时自动展示。其它页面可从左下角账户菜单重看。
const DASHBOARD_TOUR: TourStep[] = [
  { sel: '[data-tour="home-source"]', title: "先选数据源和站点", body: "切换到已接入的数据源，再看大盘、关键词和竞品。连接不可用时，到左下角「个人配置」检查对应的市场数据密钥。" },
  { title: "查看单个商品", body: "点 ASIN 查看详情。比较不同商品前，先确认站点、数据源和统计时间一致。" },
];

const TOURS: Record<string, TourStep[]> = {
  "/": DASHBOARD_TOUR,
  "/dashboard": DASHBOARD_TOUR,
  "/console": [
    { title: "从一个具体问题开始", body: "例如「帮我列一份新品上架前的检查清单」。需要设置模型时，点左下角账号，打开「个人配置」里的「AI 文本模型」。" },
    { sel: ".cc-bar", title: "检查对话模式和个人记忆", body: "普通对话可以直接提问。点「个人记忆」查看可供对话参考的内容。发送前确认资料适合交给模型。" },
    { sel: '[data-tour="console-new"]', title: "换话题时新建任务", body: "旧对话可在个人会话中找回。以后想再看操作说明，点左下角账号，选择「本页引导」。" },
  ],
  "/inbox": [
    { title: "从「要处理」开始", body: "这里汇总已开通功能的消息。打开一条消息查看来源和处理要求。列表为空时，可先使用侧栏里的功能。" },
  ],
  "/automation": [
    { title: "建立第一条个人计划", body: "点「新建任务」选择任务类型，核对数据范围、执行时间和服务器时区。生成文本会使用模型额度，确认后再启用。" },
  ],
  "/bi": [
    { title: "先核验自己的店铺", body: "从「领星连接」检查本账号的配置，核验店铺后再选日期和币种。没看到数据时，检查同步状态与日期范围。" },
  ],
  "/store": [
    { title: "查看自己的店铺", body: "先检查个人领星连接并核验店铺，再按店铺查看广告、利润、库存和促销。核对店铺及时间范围后再比较数据。" },
  ],
  "/asin": [
    { title: "核对站点和 ASIN", body: "先确认商品及行情更新时间。没有行情时检查个人数据源。估算销量可用于比较趋势，实际销量请以店铺报表为准。" },
  ],
  "/market": [
    { sel: ".market-query-input", title: "用关键词或 ASIN 调研", body: "选输入类型，填一个关键词或 ASIN，再核对数据源和站点。缺少连接时，先到「个人配置」检查相应密钥。" },
    { title: "先查看历史记录", body: "同一对象已有报告时可先打开核对日期。生成新报告前请确认本次的用量提示。" },
  ],
  "/playbook": [
    { title: "按同一件商品估算", body: "输入类目词或竞品 ASIN，选好站点，按相同币种和单件口径填写目标售价、采购和头程成本。生成后先检查利润假设。" },
  ],
  "/keywords": [
    { title: "从 ASIN 或种子词开始", body: "选好站点，填写售价和目标 ACoS。补充产品规格有助于区分相似商品，投放前逐项复核分组、出价和否定词。" },
  ],
  "/listing": [
    { title: "一次处理一个商品", body: "从左侧选择或新建项目，采集资料或手工填写产品信息。先核对型号、规格和原图，再进行 AI 分析。" },
    { sel: '[data-tour="listing-tabs"]', title: "按步骤检查成品", body: "确认素材和文案后再制作视觉套图。交付前对照实物核对图片、文字和站点语言。" },
  ],
  "/image-translate": [
    { title: "先试一张图和一种语言", body: "可先上传并选中源图。翻译前配置本人的生图接口，核对源图数和语言数，生成后检查型号、数字和单位。" },
  ],
  "/tools": [
    { title: "按问题选择分析工具", body: "查单品可从 ASIN 深度审计开始，查广告可选择对应的搜索词报告。先看分析历史，避免重复取数。" },
    { sel: '[data-tour="tools-asin"]', title: "开始单品审计前", body: "填写商品 ASIN，核对站点和分析深度。确认数据源已接入，并检查用量提示。" },
  ],
  "/brain": [
    { title: "检索自己的资料", body: "先用文件名或正文关键词搜索。没有资料时，从「上传」添加允许使用的文件，处理完成后再搜索并核对原文。" },
  ],
  "/capabilities": [
    { title: "先查看能力详情", body: "按任务查找技能，核对来源、所需授权和输入参数。安装或运行前，请确认对主机文件及外部服务的影响。" },
  ],
  "/approvals": [
    { title: "先看待审批内容", body: "打开请求，核对发起来源、操作对象和实际内容。发送前逐项确认收件人和草稿，信息不全时保留待审批状态。" },
  ],
  "/agents": [
    { title: "检查外部智能体", body: "先确认运行和登录状态。添加文件夹时只选择本次允许访问的目录，执行命令或改动文件前检查操作范围。" },
  ],
  "/servmon": [
    { title: "按账号核对用量", body: "先确认当前账号、用量窗口和重置时间，再看 Token 明细。核对费用时以服务商实际账单为准。" },
  ],
  "/permissions": [
    { title: "给新账号开通功能", body: "先核对账号和启用状态，点「编辑权限」选择需要的个人功能。保存后让用户刷新工作台，确认菜单是否出现。" },
  ],
  "/hub-settings": [
    { title: "核对主机的共享配置", body: "按需要检查模型、数据源和服务状态。连接测试可能向外部服务发送请求，请先确认使用的是主机获准使用的凭据。" },
  ],
};

const HOST_CONSOLE: TourStep[] = [
  { title: "从主机任务开始", body: "先描述目标、可用资料和允许的操作范围。可以先让智能体列出计划，核对后再继续。" },
  { sel: ".cc-bar", title: "提交前检查工作区和审批方式", body: "初次排查可选择只读。涉及文件改动或外部操作时，请先确认授权和审批范围。" },
  { sel: '[data-tour="console-new"]', title: "新建独立任务", body: "切换工作内容时新建任务。左下角账号菜单中的「本页引导」可随时重看。" },
];
const HOST_KNOWLEDGE: TourStep[] = [
  { title: "核对共享知识的来源", body: "这里管理主机知识。先查看来源和变更内容，确认共享范围后再发布。个人资料请留在个人空间。" },
];
const HOST_AUTOMATION: TourStep[] = [
  { title: "检查主机自动化", body: "先看每个环节的最近结果，再打开报告检查数据来源和异常。启用或立即运行前先确认影响范围和上次执行结果。" },
];
const REQUEST_ACCESS: TourStep[] = [
  { title: "先开通需要的功能", body: "请将登录账号和所需功能告知主机管理员。管理员在「账号权限」中开通后，刷新页面即可查看入口。" },
];
const MAIL_INBOX: TourStep[] = [
  { title: "查看买家来信", body: "点「我的邮箱」检查个人邮箱连接。打开来信后先核对订单和买家原话，发送前再确认收件人和回复内容。" },
];

export function pageTour(path: string, search: string, { isAdmin, permissions }: Visibility): TourStep[] | undefined {
  const params = new URLSearchParams(search);
  if (path === "/inbox" && !isAdmin && !permissions.length) return REQUEST_ACCESS;
  if (path === "/inbox" && !isAdmin && permissions.length === 1 && permissions.includes("mail")) return MAIL_INBOX;
  if (isAdmin && path === "/console" && !params.has("thread") && !params.has("report")) return HOST_CONSOLE;
  if (isAdmin && path === "/brain" && hostKnowledge(search)) return HOST_KNOWLEDGE;
  if (isAdmin && path === "/automation") {
    const step = params.get("step") || "";
    const personal = permissions.includes("schedules") && params.get("new") !== "1"
      && (step === "account" || /^task:(text|biz)-/.test(step));
    if (!personal) return HOST_AUTOMATION;
  }
  return TOURS[path.startsWith("/asin/") ? "/asin" : path];
}
