import { useEffect, type RefObject } from "react";
import { lockBodyScroll } from "./scrollLock";

/** 只在最上层面板循环 Tab。面板内的菜单先处理自己的 Esc。 */
const panels: HTMLElement[] = [];

export function usePanelFocus(ref: RefObject<HTMLElement>, active: boolean, close?: () => void) {
  // 等 React 完成 DOM 焦点恢复，且收起的移动侧栏已 inert，再把焦点交回触发按钮。
  useEffect(() => {
    if (!active || !ref.current) return;
    const panel = ref.current;
    const opener = document.activeElement;
    const unlock = lockBodyScroll();
    panels.push(panel);
    panel.focus({ preventScroll: true });
    return () => {
      unlock();
      const top = panels.at(-1) === panel;
      panels.splice(panels.indexOf(panel), 1);
      if (top && opener instanceof HTMLElement && opener.isConnected) opener.focus({ preventScroll: true });
    };
  }, [active, ref]);

  useEffect(() => {
    if (!active) return;
    const key = (e: KeyboardEvent) => {
      const panel = ref.current;
      if (!panel || panels.at(-1) !== panel || e.defaultPrevented) return;
      // 从面板打开的独立浮层自行管理键盘事件。
      if (e.target !== document.body && !panel.contains(e.target as Node)) return;
      if (e.key === "Escape" && close) {
        e.preventDefault();
        e.stopPropagation();
        close();
      }
      if (e.key !== "Tab") return;
      const items = Array.from(panel.querySelectorAll<HTMLElement>(
        'a[href],button,input,select,textarea,summary,[tabindex],[contenteditable="true"]',
      )).filter(el => el.tabIndex >= 0 && !el.matches(":disabled") && !el.closest("[inert]") &&
        el.getClientRects().length && getComputedStyle(el).visibility === "visible");
      const first = items[0], last = items.at(-1);
      if (!first || e.target === panel || e.target === document.body || e.target === (e.shiftKey ? first : last)) {
        e.preventDefault();
        ((e.shiftKey ? last : first) ?? panel).focus();
      }
    };
    document.addEventListener("keydown", key);
    return () => document.removeEventListener("keydown", key);
  }, [active, close, ref]);
}
