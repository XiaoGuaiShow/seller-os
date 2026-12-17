// 外观偏好（字体族 + 全局字号缩放）—— 纯前端显示偏好，存 localStorage，绑设备。

export type FontOption = { id: string; label: string; stack: string };

// stack 为空 = 不覆盖。每个栈都含中英文回退，兼顾清晰度。
//
// ── 拉丁字形单列一支 ────────────────────────────────────────────────────
// 中文 UI 里其实有一大半字符是拉丁的：数字、ASIN、SKU、型号、百分比、模型名。
// 而中文字体自带的拉丁字形（尤其微软雅黑的）是配角，字距和字重都不讲究。
// 所以下面的栈一律写成「拉丁字体 + 中文字体」两段：浏览器按**逐字**回退，
// 拉丁走前面那支、汉字走后面那支，两边各用各的强项。
// "Inter Web" / "Noto Sans SC Web" 是自带字库（见 workbench.css 顶部的
// @font-face），选中才下载；带 Web 后缀是为了不顶掉用户本机的同名字体。
export const FONT_OPTIONS: FontOption[] = [
  { id: "theme", label: "工作台默认", stack: "" },
  // 推荐档：拉丁用 Inter（自带），汉字用系统里最好的那支（苹方 / 雅黑）。
  // 只多下 48KB，是"性价比最高的那一档"。
  { id: "inter", label: "Inter + 系统中文 · 推荐", stack: '"Inter Web","PingFang SC","Microsoft YaHei",system-ui,-apple-system,sans-serif' },
  // 全自带档：汉字也不看用户机器脸色，2MB，观感最统一（Mac / Windows / 安卓一致）。
  { id: "noto", label: "思源黑体 · 内置字库", stack: '"Inter Web","Noto Sans SC Web","PingFang SC","Microsoft YaHei",sans-serif' },
  { id: "system", label: "系统默认 · 清晰", stack: 'system-ui,-apple-system,"Segoe UI","Microsoft YaHei","PingFang SC",sans-serif' },
  { id: "yahei", label: "微软雅黑", stack: '"Segoe UI","Microsoft YaHei","PingFang SC",system-ui,-apple-system,sans-serif' },
  { id: "pingfang", label: "苹方 PingFang", stack: '-apple-system,"PingFang SC","Microsoft YaHei",system-ui,sans-serif' },
  // 老 id 保留（换掉会让已经选过它的人被重置回默认），但栈换成自带字库 ——
  // 原来那一档只写了 local 名字，**原装 Windows 上一个都装不到**，选了等于没选。
  { id: "source", label: "思源黑体（同上，兼容旧选项）", stack: '"Inter Web","Noto Sans SC Web","Source Han Sans SC","Microsoft YaHei",sans-serif' },
  // 衬线/等宽在手机（安卓/iOS）上也有系统字体，能看出明显区别；黑体类在安卓只有一种系统字，
  // 各选项看起来一样。手机上想直观改变观感，选「衬线体」或「等宽」。
  { id: "serif", label: "衬线体（宋体）", stack: '"Songti SC","SimSun","Noto Serif CJK SC",Georgia,"Times New Roman",serif' },
  { id: "mono", label: "等宽 · 终端风", stack: '"JetBrains Mono","Fira Code","SF Mono",Consolas,monospace' },
];

export type ZoomOption = { id: string; label: string; value: number };

export const ZOOM_OPTIONS: ZoomOption[] = [
  { id: "s", label: "小", value: 0.9 },
  { id: "m", label: "标准", value: 1.0 },
  { id: "l", label: "大", value: 1.15 },
  { id: "xl", label: "特大", value: 1.3 },
];

// 字重：治"太细"。应用于 `#root{font-weight:var(--ui-weight)}`——只加粗**没有显式 font-weight
// 的正文**（继承 #root），已显式加粗的标题/按钮（600+）保持不变→治太细又不破坏层级。跨平台生效
// （含安卓，不依赖特定字体）。
export type WeightOption = { id: string; label: string; value: number };

// value 400 = **工作台默认**，不写 inline 覆盖（和字体族的 "theme" 档同一个约定）。
export const WEIGHT_OPTIONS: WeightOption[] = [
  { id: "normal", label: "工作台默认", value: 400 },
  { id: "medium", label: "中等", value: 500 },
  { id: "bold", label: "加粗", value: 600 },
];

const FONT_KEY = "seller-os.ui.font";
const ZOOM_KEY = "seller-os.ui.zoom";
const WEIGHT_KEY = "seller-os.ui.weight";
export const APPEARANCE_EVENT = "seller-os-appearance";

export function getFontId(): string {
  const id = localStorage.getItem(FONT_KEY) || "theme";
  return FONT_OPTIONS.some((o) => o.id === id) ? id : "theme";
}

export function getZoom(): number {
  const v = parseFloat(localStorage.getItem(ZOOM_KEY) || "1");
  return Number.isFinite(v) && v >= 0.5 && v <= 2 ? v : 1;
}

export function getWeight(): number {
  const v = parseInt(localStorage.getItem(WEIGHT_KEY) || "400", 10);
  return WEIGHT_OPTIONS.some((o) => o.value === v) ? v : 400;
}

function emit() {
  try { window.dispatchEvent(new Event(APPEARANCE_EVENT)); } catch { /* noop */ }
}

/** 应用字体族。id="theme" → 移除 inline 覆盖，恢复工作台字体。 */
export function applyFont(id: string, persist = true): void {
  const opt = FONT_OPTIONS.find((o) => o.id === id) || FONT_OPTIONS[0];
  const root = document.documentElement;
  if (!opt.stack) root.style.removeProperty("--font");
  else root.style.setProperty("--font", opt.stack);
  if (persist) { try { localStorage.setItem(FONT_KEY, opt.id); } catch { /* noop */ } }
  if (persist) emit();
}

/** 应用全局字号缩放（CSS zoom）。 */
export function applyZoom(value: number, persist = true): void {
  const v = Number.isFinite(value) && value >= 0.5 && value <= 2 ? value : 1;
  document.documentElement.style.setProperty("--ui-zoom", String(v));
  if (persist) { try { localStorage.setItem(ZOOM_KEY, String(v)); } catch { /* noop */ } }
  if (persist) emit();
}

/** 应用全局字重（治"太细"，见 workbench.css `#root{font-weight:var(--ui-weight)}`）。 */
export function applyWeight(value: number, persist = true): void {
  const v = WEIGHT_OPTIONS.some((o) => o.value === value) ? value : 400;
  if (v === 400) document.documentElement.style.removeProperty("--ui-weight");
  else document.documentElement.style.setProperty("--ui-weight", String(v));
  if (persist) { try { localStorage.setItem(WEIGHT_KEY, String(v)); } catch { /* noop */ } }
  if (persist) emit();
}

/** 在组件挂载前应用本机字体、字号和字重。 */
export function applyAppearance(): void {
  applyFont(getFontId(), false);
  applyZoom(getZoom(), false);
  applyWeight(getWeight(), false);
}
