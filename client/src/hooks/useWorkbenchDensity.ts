import { useLayoutEffect, useState } from "react";

const DENSITY_KEY = "seller-os.density";
export const DENSITIES = { standard: "标准", compact: "紧凑" } as const;
export type Density = keyof typeof DENSITIES;

/** 设置向导和主工作台分别挂载，读取同一份桌面偏好。 */
export function useWorkbenchDensity() {
  const [density, setDensity] = useState<Density>(() => {
    try { return localStorage.getItem(DENSITY_KEY) === "compact" ? "compact" : "standard"; }
    catch { return "standard"; }
  });

  // 跟侧栏宽度一样，仅记在本机。Portal 弹层也需要继承同一尺寸。
  useLayoutEffect(() => {
    const root = document.documentElement;
    root.dataset.density = density;
    return () => { delete root.dataset.density; };
  }, [density]);

  function selectDensity(next: Density) {
    setDensity(next);
    try { localStorage.setItem(DENSITY_KEY, next); } catch { /* 不阻止本次切换 */ }
  }

  return { density, selectDensity };
}
