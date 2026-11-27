import React from 'react';
import type { OperatingMode, ThemeMode, VayuViewStage } from '../types/api';

export interface TopBarProps {
  activeView: VayuViewStage;
  operatingMode: OperatingMode;
  onSelectLiveMode: () => void;
  onSelectHistoryMode: () => void;
  theme: ThemeMode;
  onToggleTheme: () => void;
  onNavigateHome?: () => void;
}

function subtitleForStage(stage: VayuViewStage): string {
  switch (stage) {
    case 'investigation':
      return 'Comparing nearby monitors, wind, and local reports to find the cause';
    case 'brief':
      return 'Final summary and action brief for local agencies';
    case 'map':
    default:
      return 'Click any sensor on the map to inspect readings and find what is causing a spike';
  }
}

export const TopBar: React.FC<TopBarProps> = ({
  activeView,
  operatingMode,
  onSelectLiveMode,
  onSelectHistoryMode,
  theme,
  onToggleTheme,
  onNavigateHome,
}) => {
  const isLive = operatingMode === 'live';

  return (
    <header className="no-print sticky top-0 z-30 border-b border-outline-variant bg-surface-container-lowest px-gutter-xl py-gutter-md">
      <div className="mx-auto flex max-w-[1440px] flex-wrap items-center justify-between gap-gutter-md">
        <div className="flex items-center gap-gutter-md">
          <button
            type="button"
            onClick={onNavigateHome}
            aria-label="Return to VayuDrishti sensor map"
            className="flex h-9 w-9 shrink-0 items-center justify-center rounded-sm bg-primary text-on-primary transition-colors duration-state-change hover:bg-primary-container"
          >
            <span className="material-symbols-outlined text-[20px]" aria-hidden="true">
              air
            </span>
          </button>

          <div>
            <div className="flex flex-wrap items-center gap-gutter-sm">
              <span className="font-title text-title-md text-on-surface">VayuDrishti</span>
              <span className="font-body text-body-md text-on-surface-variant">
                · Air Pollution Cause Investigator
              </span>
            </div>
            <p className="font-label text-label-sm text-on-surface-variant">
              {subtitleForStage(activeView)}
            </p>
          </div>
        </div>

        <div className="flex items-center gap-gutter-sm">
          <div
            role="tablist"
            aria-label="Time mode"
            className="inline-flex items-center gap-gutter-xs rounded-sm border border-outline-variant bg-surface-container p-gutter-xs"
          >
            <button
              type="button"
              role="tab"
              id="mode-live"
              aria-selected={isLive}
              onClick={onSelectLiveMode}
              className={`inline-flex items-center gap-gutter-xs rounded-sm px-gutter-md py-gutter-xs transition-colors duration-state-change ${
                isLive
                  ? 'bg-surface-container-lowest text-primary shadow-sm'
                  : 'text-on-surface-variant hover:text-on-surface'
              }`}
            >
              <span className="h-2 w-2 rounded-full bg-severity-normal" aria-hidden="true" />
              <span className="font-label text-label-lg">Live Now</span>
            </button>

            <button
              type="button"
              role="tab"
              id="mode-past"
              aria-selected={!isLive}
              onClick={onSelectHistoryMode}
              className={`inline-flex items-center gap-gutter-xs rounded-sm px-gutter-md py-gutter-xs transition-colors duration-state-change ${
                !isLive
                  ? 'bg-surface-container-lowest text-primary shadow-sm'
                  : 'text-on-surface-variant hover:text-on-surface'
              }`}
            >
              <span className="material-symbols-outlined text-[16px]" aria-hidden="true">
                history
              </span>
              <span className="font-label text-label-lg">History</span>
            </button>
          </div>

          <button
            type="button"
            onClick={onToggleTheme}
            data-testid="theme-toggle-btn"
            aria-label={theme === 'dark' ? 'Switch to light theme' : 'Switch to dark theme'}
            title={theme === 'dark' ? 'Switch to Light Mode' : 'Switch to Dark Mode'}
            className="inline-flex h-9 w-9 items-center justify-center rounded-sm border border-outline-variant bg-surface-container text-on-surface-variant transition-colors duration-state-change hover:bg-surface-container-high hover:text-on-surface"
          >
            <span className="material-symbols-outlined text-[18px]" aria-hidden="true">
              {theme === 'dark' ? 'light_mode' : 'dark_mode'}
            </span>
          </button>
        </div>
      </div>
    </header>
  );
};

export default TopBar;
