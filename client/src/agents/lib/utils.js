import { clsx } from "clsx"
import { extendTailwindMerge } from "tailwind-merge"

// 与 tailwind.config.js 的字号和间距同步，避免 text-label 覆盖按钮前景色。
const twMerge = extendTailwindMerge({
  extend: {
    classGroups: { "font-size": [{ text: ["label"] }] },
    theme: { spacing: ["control", "panel"] },
  },
})

export function cn(...inputs) {
  return twMerge(clsx(inputs))
}

export function safeJsonParse(value) {
  if (!value || typeof value !== 'string') return null;
  try {
    return JSON.parse(value);
  } catch {
    return null;
  }
}
