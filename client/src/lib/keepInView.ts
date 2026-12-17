/** 菜单随按钮进入顶层，说明气泡已挂到 body。两者共用视口边界和缩放换算。 */
export function keepInView(button: HTMLElement, pop: HTMLElement, dismiss: () => void, kind: "menu" | "tip" = "menu") {
  // 同步弹窗内的店铺列表跟随表单展开。
  if (getComputedStyle(pop).position === "static") return;
  const tip = kind === "tip";
  const floating = !tip && typeof pop.showPopover === "function";
  if (floating) {
    pop.popover = "manual";
    pop.showPopover();
  }
  const viewport = window.visualViewport;
  const place = () => {
    const anchor = button.getBoundingClientRect();
    const x = viewport?.offsetLeft ?? 0, y = viewport?.offsetTop ?? 0;
    const right = x + (viewport?.width ?? document.documentElement.clientWidth);
    const bottom = y + (viewport?.height ?? document.documentElement.clientHeight);
    if (anchor.bottom <= y || anchor.top >= bottom || anchor.right <= x || anchor.left >= right) {
      dismiss();
      return;
    }
    // 屏幕坐标只在写回 CSS 时换算。offsetWidth 不含进场动画的 scale。
    const zoom = button.currentCSSZoom || parseFloat(getComputedStyle(button.closest("#root") ?? button).zoom) || 1;
    if (tip) pop.style.zoom = String(zoom);
    const edge = 8, gap = 6 * zoom;
    const below = bottom - edge - anchor.bottom - gap;
    const above = anchor.top - gap - y - edge;
    pop.style.setProperty("--pop-width", Math.floor((right - x - 2 * edge) / zoom) + "px");
    // 先按较大一侧约束尺寸。算上菜单自身的限高后，能放在下面就不翻转。
    pop.style.setProperty("--pop-height", Math.floor(Math.max(0, above, below) / zoom) + "px");
    const width = pop.offsetWidth * zoom, height = pop.offsetHeight * zoom;
    const left = tip ? anchor.left + (anchor.width - width) / 2
      : anchor.left + width <= right - edge ? anchor.left : anchor.right - width;
    const up = (tip && above >= height) || (above > below && height > below);
    const preferred = up ? anchor.top - gap - height : anchor.bottom + gap;
    // 键盘收窄视口后，图标上下可能都不够高。说明气泡可略微覆盖图标，优先保留正文。
    const top = tip ? Math.max(y + edge, Math.min(preferred, bottom - edge - height)) : preferred;
    // 旧浏览器保留相对按钮的绝对定位。
    const clamped = Math.max(x + edge, Math.min(left, right - edge - width));
    const fixed = floating || tip;
    pop.style.left = (clamped - (fixed ? 0 : anchor.left)) / zoom + "px";
    pop.style.top = (top - (fixed ? 0 : anchor.top)) / zoom + "px";
  };
  place();
  const observer = new ResizeObserver(place);
  observer.observe(button);
  observer.observe(pop);
  const row = button.closest(".dsx-head-row");
  if (row) observer.observe(row);
  const onScroll = (e: Event) => { if (!pop.contains(e.target as Node)) place(); };
  document.addEventListener("scroll", onScroll, true);
  window.addEventListener("resize", place);
  viewport?.addEventListener("resize", place);
  viewport?.addEventListener("scroll", place);
  return () => {
    observer.disconnect();
    document.removeEventListener("scroll", onScroll, true);
    window.removeEventListener("resize", place);
    viewport?.removeEventListener("resize", place);
    viewport?.removeEventListener("scroll", place);
    if (floating) pop.popover = null;
  };
}
