import { useEffect, useRef, useState } from "react";
import { useNavigate } from "react-router-dom";
import Icon from "./Icon";
import { openSettings } from "../lib/settingsNav";
import { THEMES, themeLabel } from "../lib/themes";
import BrandLogo from "./BrandLogo";

/**
 * 侧栏左下角的账户区 + 向上弹出的设置菜单。
 *
 * 侧栏收起时保留头像入口，主题、设置和退出登录仍可使用。
 */

export type AccountMenuProps = {
  collapsed: boolean;
  username: string;
  isAdmin: boolean;
  /** 当前主题 id + 切换回调（整块主题选择器从顶栏搬进这里） */
  theme: string;
  onSelectTheme: (id: string) => void;
  /** 外壳布局 */
  isConsoleShell: boolean;
  onToggleShell: () => void;
  /** 使用手册；本页引导（当前板块没有引导时传 null，菜单里就不出现这一项） */
  onManual: () => void;
  onTour: (() => void) | null;
  onLogout: () => void;
  /** 移动端点任意菜单项后要把抽屉收掉 */
  onNavigated?: () => void;
};

export default function AccountMenu(props: AccountMenuProps) {
  const {
    collapsed, username, isAdmin, theme, onSelectTheme,
    isConsoleShell, onToggleShell, onManual, onTour, onLogout, onNavigated,
  } = props;

  const navigate = useNavigate();
  const [open, setOpen] = useState(false);
  const [themesOpen, setThemesOpen] = useState(false);
  const wrapRef = useRef<HTMLDivElement>(null);

  // 点外面收起 + Esc 收起。和顶栏原来那个 themePicker 用的是同一种写法。
  useEffect(() => {
    if (!open) return;
    const onDown = (e: MouseEvent) => {
      if (wrapRef.current && !wrapRef.current.contains(e.target as Node)) setOpen(false);
    };
    const onKey = (e: KeyboardEvent) => { if (e.key === "Escape") setOpen(false); };
    document.addEventListener("mousedown", onDown);
    document.addEventListener("keydown", onKey);
    return () => {
      document.removeEventListener("mousedown", onDown);
      document.removeEventListener("keydown", onKey);
    };
  }, [open]);

  // 菜单收起时把二级面板也收掉，免得下次打开还停在主题列表上。
  useEffect(() => { if (!open) setThemesOpen(false); }, [open]);

  const run = (fn: () => void) => () => {
    setOpen(false);
    onNavigated?.();
    fn();
  };

  return (
    <div className="sb-acct-wrap" ref={wrapRef}>
      {open && (
        <div className="sb-menu" role="menu">
          {themesOpen ? (
            <>
              <button className="sb-menu-item sb-menu-back" onClick={() => setThemesOpen(false)}>
                <i className="sb-menu-ic"><Icon name="chev-left" size={15} /></i><span>主题</span>
              </button>
              <div className="sb-menu-sep" />
              <div className="sb-menu-themes scroll-thin">
                {THEMES.map((t) => (
                  <button
                    key={t.id}
                    className={"sb-menu-item" + (t.id === theme ? " active" : "")}
                    onClick={() => { onSelectTheme(t.id); setThemesOpen(false); }}
                  >
                    <span className="theme-picker-dot" style={{ background: t.accent }} />
                    <span className="theme-picker-icon">{t.icon}</span>
                    <span className="sb-menu-label">{t.name}</span>
                    {t.id === theme && <span className="sb-menu-tail"><Icon name="check" size={14} /></span>}
                  </button>
                ))}
              </div>
            </>
          ) : (
            <>
              <button className="sb-menu-item" onClick={() => setThemesOpen(true)}>
                <i className="sb-menu-ic"><Icon name="theme" size={15} /></i>
                <span className="sb-menu-label">主题</span>
                <span className="sb-menu-tail">{THEMES.find((t) => t.id === theme)?.name ?? themeLabel(theme)}<Icon name="chev-right" size={14} /></span>
              </button>
              {/* 直接落到外观区。**开对话框而不是跳页**：改字号是"顺手调一下"，
                  不该把人从当前工作里赶出去；而且只 navigate 到设置首页的话，
                  用户还得自己在二十来个分区里找 —— 那等于这一项没做。 */}
              <button className="sb-menu-item" onClick={run(() => openSettings("appearance"))}>
                <i className="sb-menu-ic"><Icon name="font" size={15} /></i>
                <span className="sb-menu-label">字体与字号</span>
              </button>
              <div className="sb-menu-sep" />
              <button className="sb-menu-item" onClick={run(onToggleShell)}>
                <i className="sb-menu-ic"><Icon name="layout" size={15} /></i>
                <span className="sb-menu-label">布局</span>
                <span className="sb-menu-tail">{isConsoleShell ? "任务台" : "经典"}<Icon name="swap" size={14} /></span>
              </button>
              {isAdmin && (
                <button className="sb-menu-item" onClick={run(() => openSettings())}>
                  <i className="sb-menu-ic"><Icon name="settings" size={15} /></i>
                  <span className="sb-menu-label">系统配置</span>
                </button>
              )}
              <button className="sb-menu-item" onClick={run(onManual)}>
                <i className="sb-menu-ic"><Icon name="manual" size={15} /></i>
                <span className="sb-menu-label">使用手册</span>
              </button>
              {onTour && (
                <button className="sb-menu-item" onClick={run(onTour)}>
                  <i className="sb-menu-ic"><Icon name="help" size={15} /></i>
                  <span className="sb-menu-label">本页引导</span>
                </button>
              )}
              <div className="sb-menu-sep" />
              <button className="sb-menu-item" onClick={run(onLogout)}>
                <i className="sb-menu-ic"><Icon name="logout" size={15} /></i>
                <span className="sb-menu-label">退出登录</span>
              </button>
            </>
          )}
        </div>
      )}

      <button
        className={"sb-acct" + (open ? " open" : "")}
        onClick={() => setOpen((v) => !v)}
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
