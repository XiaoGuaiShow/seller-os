import { useEffect, useLayoutEffect, useRef, useState } from "react";

import type { TourStep } from "../lib/tours";

/**
 * Lightweight interactive product tour: dims everything except the target
 * element (via a big box-shadow "hole"), shows a themed tooltip with prev/next/
 * skip, scrolls the target into view, follows resize/scroll. Steps with no
 * `sel` render a centered intro card.
 */
export default function Tour({ steps, onClose }: { steps: TourStep[]; onClose: () => void }) {
  const [i, setI] = useState(0);
  const [rect, setRect] = useState<DOMRect | null>(null);
  const [tipPos, setTipPos] = useState({ left: 0, top: 0 });
  const tipRef = useRef<HTMLDivElement>(null);
  const step = steps[i];

  // Locate + track the target element.
  useLayoutEffect(() => {
    if (!step) return;
    const measure = () => {
      const el = step.sel ? (document.querySelector(step.sel) as HTMLElement | null) : null;
      const box = el?.getBoundingClientRect();
      setRect(box?.width && box.height ? box : null);
    };
    const el = step.sel ? (document.querySelector(step.sel) as HTMLElement | null) : null;
    if (el) el.scrollIntoView({ block: "center", inline: "nearest", behavior: "smooth" });
    measure();
    const t = window.setTimeout(measure, 300); // re-measure after smooth scroll settles
    const onMove = () => measure();
    window.addEventListener("resize", onMove, true);
    window.addEventListener("scroll", onMove, true);
    return () => { clearTimeout(t); window.removeEventListener("resize", onMove, true); window.removeEventListener("scroll", onMove, true); };
  }, [i, step]);

  // Centered steps also need to move when the viewport or text size changes.
  useLayoutEffect(() => {
    const tip = tipRef.current;
    if (!tip) return;
    const position = () => {
      const tw = tip.offsetWidth, th = tip.offsetHeight;
      const vw = window.innerWidth, vh = window.innerHeight, m = 12;
      const clamp = (value: number, limit: number) => Math.max(m, Math.min(value, limit - m));
      if (!rect || !rect.width || !rect.height) {
        setTipPos({ left: (vw - tw) / 2, top: (vh - th) / 2 });
        return;
      }
      const above = rect.top, below = vh - rect.bottom;
      const top = below >= th + m || below >= above ? rect.bottom + m : rect.top - m - th;
      setTipPos({ left: clamp(rect.left + (rect.width - tw) / 2, vw - tw), top: clamp(top, vh - th) });
    };
    position();
    const observer = new ResizeObserver(position);
    observer.observe(tip);
    window.addEventListener("resize", position);
    return () => { observer.disconnect(); window.removeEventListener("resize", position); };
  }, [rect, i]);

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.defaultPrevented || e.isComposing) return;
      if (e.key === "Enter" && e.target instanceof HTMLButtonElement) return;
      if (e.key === "Escape") onClose();
      else if (e.key === "ArrowRight" || e.key === "Enter") next();
      else if (e.key === "ArrowLeft") setI((p) => Math.max(0, p - 1));
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  });

  const next = () => { if (i >= steps.length - 1) onClose(); else setI((p) => p + 1); };
  if (!step) return null;

  const pad = step.pad ?? 6;
  return (
    <>
      {rect ? (
        <div className="tour-spot" style={{
          left: rect.left - pad, top: rect.top - pad,
          width: rect.width + pad * 2, height: rect.height + pad * 2,
        }} />
      ) : <div className="tour-backdrop" onClick={onClose} />}
      <div ref={tipRef} className="tour-card" style={tipPos} role="dialog"
        aria-labelledby="tour-title" aria-describedby="tour-body">
        <div className="tour-head">
          <div id="tour-title" className="tour-title">{step.title}</div>
          <span className="tour-count" aria-live="polite">{i + 1} / {steps.length}</span>
        </div>
        <div id="tour-body" className="tour-body" key={i}>{step.body}</div>
        <div className="tour-foot">
          <button className="dialog-btn tour-skip" onClick={onClose}>跳过</button>
          {i > 0 && <button className="dialog-btn" onClick={() => setI(p => p - 1)}>上一步</button>}
          <button className="dialog-btn primary" onClick={next}>{i >= steps.length - 1 ? "完成" : "下一步"}</button>
        </div>
      </div>
    </>
  );
}
