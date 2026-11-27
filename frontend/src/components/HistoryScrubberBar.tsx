import React, { useMemo, useState } from 'react';
import type {
  AnomalyItem,
  DayRibbonHourSlot,
  OperatingMode,
  SeverityLevel,
  StationDayRibbonResponse,
} from '../types/api';

const IST_OFFSET_MS = (5 * 60 + 30) * 60_000;

export interface TemporalWindowOverride {
  hoursBefore: number;
  hoursAfter: number;
}

export const DEFAULT_PAST_DATE_WINDOW: TemporalWindowOverride = {
  hoursBefore: 48,
  hoursAfter: 168, // +7d
};

export function computeEffectiveWindowBounds(
  mode: OperatingMode,
  anchorTsIso: string,
  override: TemporalWindowOverride,
): { windowStartTs: string; windowEndTs: string } {
  const parsed = Date.parse(anchorTsIso);
  const anchorMs = Number.isNaN(parsed) ? Date.now() : parsed;

  if (mode === 'strict_replay') {
    return {
      windowStartTs: new Date(anchorMs - 72 * 3600_000).toISOString().replace(/\.\d{3}Z$/, 'Z'),
      windowEndTs: new Date(anchorMs).toISOString().replace(/\.\d{3}Z$/, 'Z'),
    };
  }

  if (mode === 'past_date') {
    const startMs = anchorMs - Math.max(1, override.hoursBefore) * 3600_000;
    const endMs = anchorMs + Math.max(0, override.hoursAfter) * 3600_000;
    return {
      windowStartTs: new Date(startMs).toISOString().replace(/\.\d{3}Z$/, 'Z'),
      windowEndTs: new Date(endMs).toISOString().replace(/\.\d{3}Z$/, 'Z'),
    };
  }

  const nowMs = Math.max(anchorMs, Date.now());
  return {
    windowStartTs: new Date(anchorMs - 72 * 3600_000).toISOString().replace(/\.\d{3}Z$/, 'Z'),
    windowEndTs: new Date(nowMs).toISOString().replace(/\.\d{3}Z$/, 'Z'),
  };
}

/** Converts an ISO-8601 UTC timestamp to `YYYY-MM-DD` in IST (`UTC+05:30`). */
export function formatIstDateInput(iso: string): string {
  const ms = Date.parse(iso);
  if (Number.isNaN(ms)) return '';
  const ist = new Date(ms + IST_OFFSET_MS);
  const y = ist.getUTCFullYear();
  const m = String(ist.getUTCMonth() + 1).padStart(2, '0');
  const d = String(ist.getUTCDate()).padStart(2, '0');
  return `${y}-${m}-${d}`;
}

/** Extracts integer IST hour (`0..23`) from an ISO-8601 UTC timestamp. */
export function extractIstHour(iso: string): number {
  const ms = Date.parse(iso);
  if (Number.isNaN(ms)) return 8;
  const ist = new Date(ms + IST_OFFSET_MS);
  return ist.getUTCHours();
}

/** Converts `YYYY-MM-DD` (IST) and `hourIst` (`0..23`) into canonical UTC ISO-8601 (`...Z`). */
export function buildUtcIsoFromIstDateHour(dateIst: string, hourIst: number): string {
  const match = /^(\d{4})-(\d{2})-(\d{2})$/.exec(dateIst.trim());
  const clampedHour = Math.max(0, Math.min(23, Math.round(hourIst)));
  if (!match) {
    return new Date().toISOString().replace(/\.\d{3}Z$/, 'Z');
  }
  const year = Number(match[1]);
  const monthIdx = Number(match[2]) - 1;
  const day = Number(match[3]);
  const istEpochMs = Date.UTC(year, monthIdx, day, clampedHour, 0, 0);
  const utcMs = istEpochMs - IST_OFFSET_MS;
  return new Date(utcMs).toISOString().replace(/\.\d{3}Z$/, 'Z');
}

export function formatReadableIstDateTime(iso: string): string {
  const ms = Date.parse(iso);
  if (Number.isNaN(ms)) return iso;
  const ist = new Date(ms + IST_OFFSET_MS);
  const months = [
    'Jan',
    'Feb',
    'Mar',
    'Apr',
    'May',
    'Jun',
    'Jul',
    'Aug',
    'Sep',
    'Oct',
    'Nov',
    'Dec',
  ];
  const day = String(ist.getUTCDate()).padStart(2, '0');
  const mon = months[ist.getUTCMonth()] ?? '';
  const yr = ist.getUTCFullYear();
  const hh = String(ist.getUTCHours()).padStart(2, '0');
  const mm = String(ist.getUTCMinutes()).padStart(2, '0');
  return `${day} ${mon} ${yr} · ${hh}:${mm} IST`;
}

function formatCompactSpan(hours: number): string {
  if (hours % 24 === 0 && hours >= 24) {
    return `${hours / 24}d`;
  }
  return `${hours}h`;
}

function dotColorClass(severity: SeverityLevel, isLockedFuture: boolean): string {
  if (isLockedFuture) {
    return 'border border-dashed border-outline bg-transparent';
  }
  switch (severity) {
    case 'extreme':
      return 'bg-severity-extreme';
    case 'high':
      return 'bg-severity-high';
    case 'moderate':
      return 'bg-severity-moderate';
    case 'normal':
    default:
      return 'bg-severity-normal/60';
  }
}

export interface HistoryScrubberBarProps {
  operatingMode: OperatingMode;
  onModeChange: (mode: OperatingMode) => void;
  anchorTs: string;
  onAnchorTsChange: (nextAnchorTs: string) => void;
  dayRibbon: StationDayRibbonResponse | null;
  notableAnomalies?: AnomalyItem[];
  selectedAnomalyId?: string | null;
  onSelectNotableSpike: (anomaly: AnomalyItem) => void;
  windowOverride: TemporalWindowOverride;
  onWindowOverrideChange: (next: TemporalWindowOverride) => void;
}

const KEY_TICK_HOURS = [0, 4, 8, 12, 16, 20, 23];

export const HistoryScrubberBar: React.FC<HistoryScrubberBarProps> = ({
  operatingMode,
  onModeChange,
  anchorTs,
  onAnchorTsChange,
  dayRibbon,
  notableAnomalies = [],
  selectedAnomalyId,
  onSelectNotableSpike,
  windowOverride,
  onWindowOverrideChange,
}) => {
  const [showWindowAdjuster, setShowWindowAdjuster] = useState<boolean>(false);

  const selectedDateIst = dayRibbon?.date || formatIstDateInput(anchorTs);
  const selectedHourIst = extractIstHour(anchorTs);
  const isStrictReplay = operatingMode === 'strict_replay';

  const hoursSlots = useMemo<DayRibbonHourSlot[]>(() => {
    if (dayRibbon?.hours && dayRibbon.hours.length > 0) {
      return dayRibbon.hours;
    }
    return Array.from({ length: 24 }, (_, hr) => ({
      hour_ist: hr,
      label_ist: `${String(hr).padStart(2, '0')}:00`,
      anchor_ts: selectedDateIst
        ? buildUtcIsoFromIstDateHour(selectedDateIst, hr)
        : anchorTs,
      pm25: null,
      baseline_pm25: null,
      severity: 'normal',
      has_spike: false,
      is_locked_future: false,
    }));
  }, [dayRibbon, selectedDateIst, anchorTs]);

  const combinedSpikes = useMemo<AnomalyItem[]>(() => {
    if (dayRibbon?.notable_anomalies && dayRibbon.notable_anomalies.length > 0) {
      return dayRibbon.notable_anomalies;
    }
    return notableAnomalies;
  }, [dayRibbon?.notable_anomalies, notableAnomalies]);

  const effectiveBounds = useMemo(
    () => computeEffectiveWindowBounds(operatingMode, anchorTs, windowOverride),
    [operatingMode, anchorTs, windowOverride],
  );

  if (operatingMode === 'live') {
    return null;
  }

  const selectHourSlot = (targetHour: number) => {
    const clamped = Math.max(0, Math.min(23, targetHour));
    const slot = hoursSlots.find((h) => h.hour_ist === clamped);
    if (slot?.anchor_ts) {
      onAnchorTsChange(slot.anchor_ts);
      return;
    }
    if (selectedDateIst) {
      onAnchorTsChange(buildUtcIsoFromIstDateHour(selectedDateIst, clamped));
    }
  };

  const stepByHours = (deltaHours: number) => {
    const nextHr = selectedHourIst + deltaHours;
    if (nextHr >= 0 && nextHr <= 23) {
      selectHourSlot(nextHr);
      return;
    }
    const baseMs = Date.parse(anchorTs);
    if (!Number.isNaN(baseMs)) {
      const shifted = new Date(baseMs + deltaHours * 3600_000)
        .toISOString()
        .replace(/\.\d{3}Z$/, 'Z');
      onAnchorTsChange(shifted);
    }
  };

  const handleDateChange = (nextDateStr: string) => {
    if (!nextDateStr) return;
    onAnchorTsChange(buildUtcIsoFromIstDateHour(nextDateStr, selectedHourIst));
  };

  const activeSlot = hoursSlots.find((h) => h.hour_ist === selectedHourIst);

  return (
    <div
      data-testid="history-scrubber-bar"
      className="no-print border-b border-outline-variant bg-surface-container-lowest px-gutter-xl py-gutter-sm"
    >
      <div className="mx-auto flex max-w-[1440px] flex-col gap-gutter-sm">
        {/* Primary Row: Step Buttons + 24h IST Scrubber + Date Picker + Notable Spikes + Replay Lock */}
        <div className="flex flex-wrap items-center gap-gutter-md">
          {/* Hour Stepper (< >) */}
          <div className="flex items-center gap-gutter-xs">
            <button
              type="button"
              onClick={() => stepByHours(-1)}
              aria-label="Previous hour"
              className="flex h-8 w-8 items-center justify-center rounded-sm border border-outline-variant bg-surface-container text-on-surface transition-colors duration-state-change hover:bg-surface-container-high"
            >
              <span className="material-symbols-outlined text-[18px]" aria-hidden="true">
                chevron_left
              </span>
            </button>
            <button
              type="button"
              onClick={() => stepByHours(1)}
              aria-label="Next hour"
              className="flex h-8 w-8 items-center justify-center rounded-sm border border-outline-variant bg-surface-container text-on-surface transition-colors duration-state-change hover:bg-surface-container-high"
            >
              <span className="material-symbols-outlined text-[18px]" aria-hidden="true">
                chevron_right
              </span>
            </button>
          </div>

          {/* 24-Hour IST Timeline Slider + Severity Spike Dots */}
          <div className="min-w-[260px] flex-1 overflow-x-auto">
            <div className="flex min-w-[460px] flex-col gap-1">
              <div className="flex items-center justify-between gap-gutter-sm">
                <span className="font-mono text-mono-sm text-primary tabular-nums">
                  {formatReadableIstDateTime(anchorTs)}
                  {activeSlot?.pm25 !== null && activeSlot?.pm25 !== undefined
                    ? ` · ${Math.round(activeSlot.pm25)} µg/m³`
                    : ''}
                </span>

                {isStrictReplay && (
                  <span
                    data-testid="strict-replay-badge"
                    className="inline-flex items-center gap-1 rounded-sm bg-pivot-container px-gutter-sm py-0.5 font-label text-label-sm text-on-pivot-container"
                  >
                    <span className="material-symbols-outlined text-[14px]" aria-hidden="true">
                      lock
                    </span>
                    <span>Strict Replay [≤ T]: Future data &amp; news blocked</span>
                  </span>
                )}
              </div>

              <input
                id="hour-slider"
                type="range"
                min={0}
                max={23}
                step={1}
                value={selectedHourIst}
                aria-label="Scroll 24 hours of the selected date in IST"
                onChange={(e) => selectHourSlot(Number(e.target.value))}
                className="h-1.5 w-full cursor-pointer appearance-none rounded-full bg-surface-container-high accent-primary"
              />

              {/* 24-Hour Spike Dot Track */}
              <div className="grid grid-cols-24 items-center gap-0.5 pt-0.5">
                {hoursSlots.map((slot) => {
                  const isCurrent = slot.hour_ist === selectedHourIst;
                  const showDot = slot.has_spike || slot.severity !== 'normal' || isCurrent;
                  return (
                    <button
                      key={slot.hour_ist}
                      type="button"
                      onClick={() => selectHourSlot(slot.hour_ist)}
                      title={
                        slot.is_locked_future
                          ? `${slot.label_ist} IST · Locked (> T)`
                          : slot.pm25 !== null
                            ? `${slot.label_ist} IST · PM2.5 ${Math.round(slot.pm25)} µg/m³`
                            : `${slot.label_ist} IST`
                      }
                      aria-label={`Jump to ${slot.label_ist} IST`}
                      className="group flex flex-col items-center justify-center py-0.5"
                    >
                      <span
                        className={`rounded-full transition-transform duration-state-change ${
                          isCurrent
                            ? 'h-2.5 w-2.5 ring-2 ring-primary'
                            : showDot
                              ? 'h-2 w-2 group-hover:scale-125'
                              : 'h-1.5 w-1.5 opacity-45 group-hover:opacity-100'
                        } ${dotColorClass(slot.severity, slot.is_locked_future)}`}
                      />
                    </button>
                  );
                })}
              </div>

              <div className="flex items-center justify-between font-mono text-mono-sm text-on-surface-variant tabular-nums">
                {KEY_TICK_HOURS.map((hr) => {
                  const slot = hoursSlots.find((s) => s.hour_ist === hr);
                  const active = hr === selectedHourIst;
                  return (
                    <button
                      key={hr}
                      type="button"
                      onClick={() => selectHourSlot(hr)}
                      className={`inline-flex items-center gap-1 transition-colors duration-state-change hover:text-primary ${
                        active ? 'font-semibold text-primary' : ''
                      }`}
                    >
                      {slot?.has_spike && !slot.is_locked_future && (
                        <span
                          className={`h-1.5 w-1.5 rounded-full ${dotColorClass(slot.severity, false)}`}
                          aria-hidden="true"
                        />
                      )}
                      <span>{`${String(hr).padStart(2, '0')}:00`}</span>
                    </button>
                  );
                })}
              </div>
            </div>
          </div>

          {/* Calendar Date Picker (IST) */}
          <label
            htmlFor="exact-date-picker"
            className="inline-flex cursor-pointer items-center gap-gutter-xs rounded-sm border border-outline-variant bg-surface-container px-gutter-md py-1.5 text-on-surface transition-colors duration-state-change hover:bg-surface-container-high"
          >
            <span className="material-symbols-outlined text-[18px] text-primary" aria-hidden="true">
              calendar_month
            </span>
            <input
              id="exact-date-picker"
              type="date"
              aria-label="Incident date (IST)"
              value={selectedDateIst}
              min={dayRibbon?.min_date ?? undefined}
              max={dayRibbon?.max_date ?? undefined}
              onChange={(e) => handleDateChange(e.target.value)}
              className="cursor-pointer border-0 bg-transparent p-0 font-mono text-mono-sm text-on-surface tabular-nums focus:outline-none focus:ring-0"
            />
          </label>

          {/* Notable Past Spikes Selector (Backend-Driven Only) */}
          <div className="inline-flex items-center gap-gutter-xs rounded-sm border border-outline-variant bg-surface-container px-gutter-sm py-1.5">
            <span
              className="material-symbols-outlined text-[16px] text-severity-high"
              aria-hidden="true"
            >
              bolt
            </span>
            <select
              aria-label="Notable Past Spikes"
              data-testid="notable-spikes-select"
              value={selectedAnomalyId ?? ''}
              onChange={(e) => {
                const chosen = combinedSpikes.find((a) => a.anomaly_id === e.target.value);
                if (chosen) {
                  onSelectNotableSpike(chosen);
                }
              }}
              className="max-w-[230px] cursor-pointer bg-transparent font-label text-label-sm text-on-surface focus:outline-none"
            >
              <option value="">
                {combinedSpikes.length > 0
                  ? `Notable Past Spikes (${combinedSpikes.length})`
                  : 'No past spikes in range'}
              </option>
              {combinedSpikes.map((anom) => (
                <option key={anom.anomaly_id} value={anom.anomaly_id}>
                  {anom.station_name || anom.station_id}
                  {anom.city ? `, ${anom.city}` : ''} · {Math.round(anom.peak_value)} µg/m³ ·{' '}
                  {formatIstDateInput(anom.peak_ts)}
                </option>
              ))}
            </select>
          </div>

          {/* Research Window [+7d] vs Strict Replay [<= T] Lock Toggle */}
          <div className="flex items-center gap-gutter-xs">
            <div
              role="group"
              aria-label="Evidence cutoff mode"
              className="inline-flex items-center gap-gutter-xs rounded-sm border border-outline-variant bg-surface-container p-0.5"
            >
              <button
                type="button"
                data-testid="research-window-toggle"
                aria-pressed={operatingMode === 'past_date'}
                onClick={() => onModeChange('past_date')}
                className={`inline-flex items-center gap-1 rounded-sm px-gutter-sm py-1 font-label text-label-sm transition-colors duration-state-change ${
                  operatingMode === 'past_date'
                    ? 'bg-surface-container-lowest text-primary shadow-sm'
                    : 'text-on-surface-variant hover:text-on-surface'
                }`}
              >
                <span>Research Window [+{formatCompactSpan(windowOverride.hoursAfter)}]</span>
              </button>

              <button
                type="button"
                data-testid="strict-replay-toggle"
                aria-pressed={isStrictReplay}
                onClick={() => onModeChange('strict_replay')}
                className={`inline-flex items-center gap-1 rounded-sm px-gutter-sm py-1 font-label text-label-sm transition-colors duration-state-change ${
                  isStrictReplay
                    ? 'bg-pivot-container text-on-pivot-container shadow-sm'
                    : 'text-on-surface-variant hover:text-on-surface'
                }`}
              >
                <span className="material-symbols-outlined text-[14px]" aria-hidden="true">
                  lock
                </span>
                <span>Strict Replay [≤ T]</span>
              </button>
            </div>

            {operatingMode === 'past_date' && (
              <button
                type="button"
                aria-expanded={showWindowAdjuster}
                aria-label="Adjust research window hours"
                title="Adjust research window hours before and after T"
                onClick={() => setShowWindowAdjuster((v) => !v)}
                className={`inline-flex h-8 w-8 items-center justify-center rounded-sm border transition-colors duration-state-change ${
                  showWindowAdjuster
                    ? 'border-primary bg-pivot-container text-on-pivot-container'
                    : 'border-outline-variant bg-surface-container text-on-surface-variant hover:text-on-surface'
                }`}
              >
                <span className="material-symbols-outlined text-[17px]" aria-hidden="true">
                  tune
                </span>
              </button>
            )}
          </div>
        </div>

        {/* Expandable Research Window Hours Adjuster (Research Window Mode Only) */}
        {operatingMode === 'past_date' && showWindowAdjuster && (
          <div
            data-testid="past-date-window-panel"
            className="flex flex-wrap items-center justify-between gap-gutter-md border-t border-outline-variant pt-gutter-sm"
          >
            <div className="flex flex-wrap items-center gap-gutter-lg">
              <label className="inline-flex items-center gap-gutter-xs font-label text-label-sm text-on-surface-variant">
                <span>Lookback before incident:</span>
                <select
                  aria-label="Hours before incident time"
                  value={windowOverride.hoursBefore}
                  onChange={(e) =>
                    onWindowOverrideChange({
                      ...windowOverride,
                      hoursBefore: Number(e.target.value),
                    })
                  }
                  className="rounded-sm border border-outline-variant bg-surface-container-low px-gutter-sm py-1 font-mono text-mono-sm text-on-surface tabular-nums"
                >
                  <option value={12}>12 hours</option>
                  <option value={24}>24 hours</option>
                  <option value={48}>48 hours (Default)</option>
                  <option value={72}>72 hours</option>
                  <option value={168}>7 days</option>
                </select>
              </label>

              <label className="inline-flex items-center gap-gutter-xs font-label text-label-sm text-on-surface-variant">
                <span>Follow-up reports after incident:</span>
                <select
                  aria-label="Hours after incident time"
                  value={windowOverride.hoursAfter}
                  onChange={(e) =>
                    onWindowOverrideChange({
                      ...windowOverride,
                      hoursAfter: Number(e.target.value),
                    })
                  }
                  className="rounded-sm border border-outline-variant bg-surface-container-low px-gutter-sm py-1 font-mono text-mono-sm text-on-surface tabular-nums"
                >
                  <option value={0}>0 hours (Exact time)</option>
                  <option value={24}>+24 hours</option>
                  <option value={72}>+3 days</option>
                  <option value={168}>+7 days (Default)</option>
                  <option value={336}>+14 days</option>
                </select>
              </label>

              <span className="font-mono text-mono-sm text-on-surface-variant tabular-nums">
                Window: {effectiveBounds.windowStartTs} → {effectiveBounds.windowEndTs}
              </span>
            </div>

            <button
              type="button"
              onClick={() => onWindowOverrideChange(DEFAULT_PAST_DATE_WINDOW)}
              className="inline-flex items-center gap-1 rounded-sm border border-outline-variant bg-surface-container px-gutter-sm py-1 font-label text-label-sm text-on-surface hover:bg-surface-container-high"
            >
              <span className="material-symbols-outlined text-[15px]" aria-hidden="true">
                restart_alt
              </span>
              <span>Reset [-48h, +7d]</span>
            </button>
          </div>
        )}
      </div>
    </div>
  );
};

export default HistoryScrubberBar;
