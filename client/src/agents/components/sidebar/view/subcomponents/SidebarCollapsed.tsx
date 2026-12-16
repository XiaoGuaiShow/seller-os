import { Settings, PanelLeftOpen, Terminal } from 'lucide-react';
import type { TFunction } from 'i18next';

type SidebarCollapsedProps = {
  onExpand: () => void;
  onShowSettings: () => void;
  t: TFunction;
};

export default function SidebarCollapsed({
  onExpand,
  onShowSettings,
  t,
}: SidebarCollapsedProps) {
  return (
    <div className="flex h-full w-12 flex-col items-center bg-background/80 py-3 backdrop-blur-sm">
      {/* Brand icon */}
      <div className="mb-1 flex h-8 w-8 items-center justify-center">
        <Terminal className="h-4 w-4 text-primary/70" />
      </div>

      {/* Expand button */}
      <button
        onClick={onExpand}
        className="group flex h-8 w-8 items-center justify-center rounded-lg transition-colors hover:bg-accent/80"
        aria-label={t('common:sidebarActions.showSidebar')}
        title={t('common:sidebarActions.showSidebar')}
      >
        <PanelLeftOpen className="h-4 w-4 text-muted-foreground transition-colors group-hover:text-foreground" />
      </button>

      {/* Spacer */}
      <div className="flex-1" />

      {/* Divider */}
      <div className="my-1 w-6 nav-divider" />

      {/* Settings */}
      <button
        onClick={onShowSettings}
        className="group flex h-8 w-8 items-center justify-center rounded-lg transition-colors hover:bg-accent/80"
        aria-label={t('actions.settings')}
        title={t('actions.settings')}
      >
        <Settings className="h-4 w-4 text-muted-foreground transition-colors group-hover:text-foreground" />
      </button>
    </div>
  );
}
