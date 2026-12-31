import { useEffect, useRef, useState } from "react";
import Icon from "./Icon";
import { openSettings } from "../lib/settingsNav";
import { DENSITIES, useWorkbenchDensity, type Density } from "../hooks/useWorkbenchDensity";
import BrandLogo from "./BrandLogo";

/**
 * 侧栏左下角的账户区 + 向上弹出的设置菜单。
 *
 * 侧栏收起时仍可通过头像进入设置和退出登录。
 */

export type AccountMenuProps = {
  collapsed: boolean;
  username: string;
  isAdmin: boolean;
  /** 使用手册；本页引导（当前板块没有引导时传 null，菜单里就不出现这一项） */
  onManual: () => void;
  onTour: (() => void) | null;
  onLogout: () => void;
};

export default function AccountMenu(props: AccountMenuProps) {
  const {
    collapsed, username, isAdmin, onManual, onTour, onLogout,
  } = props;

  const [open, setOpen] = useState(false);
  const wrapRef = useRef<HTMLDivElement>(null);
  const trigger = useRef<HTMLButtonElement>(null);
  const focusSelection = () => wrapRef.current?.querySelector<HTMLButtonElement>('[aria-checked="true"]')?.focus();
  const { density, selectDensity } = useWorkbenchDensity();

  // 点击外部或按 Esc 收起。
  useEffect(() => {
    if (!open) return;
    const onDown = (e: MouseEvent) => {
      if (wrapRef.current && !wrapRef.current.contains(e.target as Node)) setOpen(false);
    };
    const onKey = (e: KeyboardEvent) => {
      if (e.key !== "Escape") return;
      setOpen(false);
      trigger.current?.focus({ preventScroll: true });
    };
    document.addEventListener("mousedown", onDown);
    document.addEventListener("keydown", onKey);
    return () => {
      document.removeEventListener("mousedown", onDown);
      document.removeEventListener("keydown", onKey);
    };
  }, [open]);

  const run = (fn: () => void) => () => {
    setOpen(false);
    fn();
  };

  return (
    <div className="sb-acct-wrap" ref={wrapRef}>
      {open && (
        <div className="sb-menu" role="menu" aria-label="账户设置">
          <div className="sb-density" role="group" aria-label="显示密度">
            <span>显示密度</span>
            <div onKeyDown={(event) => {
              if (event.key !== "ArrowLeft" && event.key !== "ArrowRight") return;
              event.preventDefault();
              event.stopPropagation();
              selectDensity(event.key === "ArrowLeft" ? "standard" : "compact");
              requestAnimationFrame(focusSelection);
            }}>
              {(Object.keys(DENSITIES) as Density[]).map((value) => (
                <button key={value} type="button" role="menuitemradio" aria-checked={density === value}
                        onClick={() => selectDensity(value)}>
                  {DENSITIES[value]}
                </button>
              ))}
            </div>
          </div>
          <div className="sb-menu-sep" />
          <button role="menuitem" className="sb-menu-item" onClick={run(() => openSettings("personal"))}>
            <i className="sb-menu-ic"><Icon name="settings" size={15} /></i>
            <span className="sb-menu-label">个人配置</span>
          </button>
          {isAdmin && (
            <button role="menuitem" className="sb-menu-item" data-settings="host" onClick={run(() => openSettings("host"))}>
              <i className="sb-menu-ic"><Icon name="agents" size={15} /></i>
              <span className="sb-menu-label">主机管理</span>
            </button>
          )}
          <button role="menuitem" className="sb-menu-item" onClick={run(onManual)}>
            <i className="sb-menu-ic"><Icon name="manual" size={15} /></i>
            <span className="sb-menu-label">使用手册</span>
          </button>
          {onTour && (
            <button role="menuitem" className="sb-menu-item" onClick={run(onTour)}>
              <i className="sb-menu-ic"><Icon name="help" size={15} /></i>
              <span className="sb-menu-label">本页引导</span>
            </button>
          )}
          <div className="sb-menu-sep" />
          <button
            role="menuitem"
            className="sb-menu-item"
            onClick={run(() => {
              window.open("/api/auth/tradeos/home", "_blank", "noopener,noreferrer");
            })}
          >
            <i className="sb-menu-ic"><Icon name="external" size={15} /></i>
            <span className="sb-menu-label">前往 TradeOS</span>
          </button>
          <div className="sb-menu-sep" />
          <button role="menuitem" className="sb-menu-item" onClick={run(onLogout)}>
            <i className="sb-menu-ic"><Icon name="logout" size={15} /></i>
            <span className="sb-menu-label">退出登录</span>
          </button>
        </div>
      )}

      <button
        ref={trigger}
        className={"sb-acct" + (open ? " open" : "")}
        onClick={(event) => {
          setOpen((v) => !v);
          if (!open && event.detail === 0) {
            requestAnimationFrame(focusSelection);
          }
        }}
        title={collapsed ? username || "账户" : "设置"}
        aria-haspopup="menu"
        aria-expanded={open}
      >
        {/* 头像位放 SellerOS logo 而不是姓名首字母：这个位置**点不出上传头像**，
            那就不该摆一个看起来可以换、其实换不了的占位符。 */}
        <span className="sb-acct-avatar">
          <BrandLogo alt="SellerOS" />
        </span>
        <span className="sb-acct-text">
          <span className="sb-acct-name">{username || "账户"}</span>
        </span>
        <i className="sb-acct-gear"><Icon name="settings" size={15} /></i>
      </button>
    </div>
  );
}
