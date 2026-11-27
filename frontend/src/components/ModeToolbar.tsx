import React, { useMemo, useState } from 'react';
import {
  Activity,
  CalendarClock,
  Clock,
  Compass,
  FlaskConical,
  History,
  Lock,
  Play,
  Radio,
  RotateCcw,
  ShieldAlert,
  SlidersHorizontal,
  Sparkles,
  Sun,
} from 'lucide-react';
import type {
  AnomalyItem,
  GoldenScenarioPreset,
  HealthResponse,
  OperatingMode,
  StationListItem,
} from '../types/api';

/**
 * Canonical Golden Demo Scenarios from docs/ARCHITECTURE.md Section 11.1 & EX-07.
 * Evaluators can launch these with 1 click; if matching anomalies exist in
 * `/api/anomalies`, exact server timestamps & IDs are dynamically bound.
 */
export const DEFAULT_GOLDEN_SCENARIOS: GoldenScenarioPreset[] = [
  {
    id: 'golden_1_sensor_fault',
    shortTitle: 'Golden 1: Sensor Fault Gate',
    subtitle: 'Hebbal 8h flatline + 999 µg/m³ PM2.5 > PM10 -> Maintenance Pivot (AC-01)',
    badge: 'AC-01',
    station_id: 'ka_blr_hebbal',
    anomaly_id: 'anom_ka_blr_hebbal_sensor_fault',
    anchor_ts: '2025-11-18T04:00:00Z',
    operating_mode: 'past_date',
    accent: 'amber',
  },
  {
    id: 'golden_2_peenya_plume',
    shortTitle: 'Golden 2: Peenya Plume Pivot',
    subtitle: 'Peenya PM2.5 248 µg/m³ + WNW wind + clean upwind neighbors -> Local Pivot (AC-02)',
    badge: 'AC-02',
    station_id: 'ka_blr_peenya',
    anomaly_id: 'anom_ka_blr_peenya_20251114T0200Z',
    anchor_ts: '2025-11-14T02:00:00Z',
    operating_mode: 'past_date',
    accent: 'cyan',
  },
  {
    id: 'golden_3_diwali_replay',
    shortTitle: 'Golden 3: Deepavali Strict Replay <= T',
    subtitle: 'BTM multi-station festival plume locking out T+12h media lookahead (AC-05)',
    badge: 'AC-05',
    station_id: 'ka_blr_btm',
    anomaly_id: 'anom_ka_blr_btm_diwali_plume',
    anchor_ts: '2024-11-01T16:00:00Z',
    operating_mode: 'strict_replay',
    accent: 'violet',
  },
  {
    id: 'golden_4_kalaburagi_mist',
    shortTitle: 'Golden 4: Kalaburagi Mist / Sparse',
    subtitle: '95% RH dawn fog + >110 km sparse district + zero media humility (EX-02/AC-06)',
    badge: 'AC-06',
    station_id: 'ka_klb_lbs_nagar',
    anomaly_id: 'anom_ka_klb_dawn_mist_silent',
    anchor_ts: '2025-12-09T01:00:00Z',
    operating_mode: 'past_date',
    accent: 'emerald',
  },
  {
    id: 'quiet_air_day',
    shortTitle: 'Quiet Air Day',
    subtitle: 'Healthy ambient network state & manual baseline inspection (EX-07)',
    badge: 'EX-07',
    station_id: 'ka_blr_hombegowda',
    anomaly_id: null,
    anchor_ts: '2025-08-19T09:00:00Z',
    operating_mode: 'live',
    accent: 'slate',
  },
];

export interface TemporalWindowOverride {
  hoursBefore: number;
  hoursAfter: number;
}

export const DEFAULT_PAST_DATE_WINDOW: TemporalWindowOverride = {
  hoursBefore: 48, // T - 48h
  hoursAfter: 168, // T + 7d (168h)
};

export function computeEffectiveWindowBounds(
  mode: OperatingMode,
  anchorTsIso: string,
  override: TemporalWindowOverride,
): { windowStartTs: string; windowEndTs: string } {
  const parsed = Date.parse(anchorTsIso);
  const anchorMs = Number.isNaN(parsed) ? Date.now() : parsed;

  if (mode === 'strict_replay') {
    // Hard locked <= T per FR-MODE-03 & AC-05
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

  // Live mode: [T - 72h, now]
  const nowMs = Math.max(anchorMs, Date.now());
  return {
    windowStartTs: new Date(anchorMs - 72 * 3600_000).toISOString().replace(/\.\d{3}Z$/, 'Z'),
    windowEndTs: new Date(nowMs).toISOString().replace(/\.\d{3}Z$/, 'Z'),
  };
}

function isoToDatetimeLocalValue(iso: string): string {
  const ms = Date.parse(iso);
  if (Number.isNaN(ms)) return '2025-11-14T02:00';
  return new Date(ms).toISOString().slice(0, 16);
}

function datetimeLocalToUtcIso(value: string): string {
  if (!value) return new Date().toISOString().replace(/\.\d{3}Z$/, 'Z');
  const normalized = value.endsWith('Z') ? value : `${value}:00Z`;
  const ms = Date.parse(normalized);
  if (Number.isNaN(ms)) return new Date().toISOString().replace(/\.\d{3}Z$/, 'Z');
  return new Date(ms).toISOString().replace(/\.\d{3}Z$/, 'Z');
}

function formatIstPreview(iso: string): string {
  const ms = Date.parse(iso);
  if (Number.isNaN(ms)) return 'Invalid UTC';
  try {
    return new Intl.DateTimeFormat('en-IN', {
      timeZone: 'Asia/Kolkata',
      day: '2-digit',
      month: 'short',
      year: 'numeric',
      hour: '2-digit',
      minute: '2-digit',
      hour12: false,
    }).format(new Date(ms));
  } catch {
    return iso;
  }
}

export interface ModeToolbarProps {
  operatingMode: OperatingMode;
  onModeChange: (mode: OperatingMode) => void;
  stations: StationListItem[];
  selectedStationId: string;
  onSelectStation: (stationId: string) => void;
  anchorTs: string;
  onAnchorTsChange: (nextAnchorTs: string) => void;
  windowOverride: TemporalWindowOverride;
  onWindowOverrideChange: (nextOverride: TemporalWindowOverride) => void;
  anomalies?: AnomalyItem[];
  selectedAnomalyId?: string | null;
  onSelectScenario: (preset: GoldenScenarioPreset) => void;
  onRunInvestigation: () => void;
  isInvestigating: boolean;
  health?: HealthResponse | null;
}

export const ModeToolbar: React.FC<ModeToolbarProps> = ({
  operatingMode,
  onModeChange,
  stations,
  selectedStationId,
  onSelectStation,
  anchorTs,
  onAnchorTsChange,
  windowOverride,
  onWindowOverrideChange,
  anomalies = [],
  selectedAnomalyId,
  onSelectScenario,
  onRunInvestigation,
  isInvestigating,
  health,
}) => {
  const [showWindowControls, setShowWindowControls] = useState<boolean>(false);

  const coreStations = useMemo(
    () => stations.filter((s) => s.tier === 'core'),
    [stations],
  );
  const sparseStations = useMemo(
    () => stations.filter((s) => s.tier !== 'core'),
    [stations],
  );

  // Hydrate Golden Scenarios with exact peak_ts / station_id if matching anomalies arrived from backend
  const resolvedScenarios = useMemo<GoldenScenarioPreset[]>(() => {
    return DEFAULT_GOLDEN_SCENARIOS.map((preset) => {
      if (!preset.anomaly_id) return preset;
      const matched = anomalies.find(
        (a) =>
          a.anomaly_id === preset.anomaly_id ||
          (preset.badge && a.demo_scenario_label?.includes(preset.badge)),
      );
      if (!matched) return preset;
      return {
        ...preset,
        anomaly_id: matched.anomaly_id,
        station_id: matched.station_id,
        anchor_ts: matched.peak_ts || preset.anchor_ts,
      };
    });
  }, [anomalies]);

  const effectiveBounds = useMemo(
    () => computeEffectiveWindowBounds(operatingMode, anchorTs, windowOverride),
    [operatingMode, anchorTs, windowOverride],
  );

  const shiftAnchorHours = (deltaHours: number) => {
    const ms = Date.parse(anchorTs);
    const base = Number.isNaN(ms) ? Date.now() : ms;
    const shifted = new Date(base + deltaHours * 3600_000)
      .toISOString()
      .replace(/\.\d{3}Z$/, 'Z');
    onAnchorTsChange(shifted);
  };

  const isCustomPastWindow =
    windowOverride.hoursBefore !== DEFAULT_PAST_DATE_WINDOW.hoursBefore ||
    windowOverride.hoursAfter !== DEFAULT_PAST_DATE_WINDOW.hoursAfter;

  return (
    <header className="no-print sticky top-0 z-30 border-b border-slate-800/90 bg-slate-950/95 backdrop-blur-md">
      {/* Row 1: Brand Identity + Operating Mode Segmented Switcher + System Telemetry Status */}
      <div className="mx-auto flex max-w-[1720px] flex-wrap items-center justify-between gap-3 px-4 py-2.5 lg:px-6">
        <div className="flex items-center gap-3">
          <div className="flex h-9 w-9 items-center justify-center rounded-lg border border-cyan-500/40 bg-cyan-500/10 text-cyan-300 shadow-inner shadow-cyan-500/15">
            <Compass className="h-5 w-5" />
          </div>
          <div>
            <div className="flex items-center gap-2">
              <h1 className="text-sm font-semibold tracking-tight text-slate-100 sm:text-base">
                Karnataka Air-Quality Anomaly Investigator
              </h1>
              <span className="hidden rounded border border-slate-700/80 bg-slate-900 px-1.5 py-0.5 font-mono text-[10px] font-medium uppercase tracking-wider text-slate-400 sm:inline-block">
                KSPCB · CPCB Forensics
              </span>
            </div>
            <p className="text-[11px] text-slate-400">
              Autonomous Multi-Source Corroboration · Measurement-First Gate ·{' '}
              <span className="font-kannada-safe text-slate-300">ಕನ್ನಡ + English</span>
            </p>
          </div>
        </div>

        {/* Operating Mode Segmented Pill Switcher (FR-UI-02) */}
        <div
          role="tablist"
          aria-label="Operating Mode Selector"
          className="flex flex-wrap items-center rounded-xl border border-slate-800 bg-slate-900/90 p-1 shadow-inner"
        >
          <button
            type="button"
            role="tab"
            aria-selected={operatingMode === 'live'}
            onClick={() => onModeChange('live')}
            className={`flex items-center gap-1.5 rounded-lg px-3 py-1.5 text-xs font-medium transition ${
              operatingMode === 'live'
                ? 'bg-emerald-500/20 text-emerald-200 ring-1 ring-emerald-500/50'
                : 'text-slate-400 hover:text-slate-200'
            }`}
          >
            <Radio className="h-3.5 w-3.5 text-emerald-400" />
            <span>Live Mode</span>
          </button>

          <button
            type="button"
            role="tab"
            aria-selected={operatingMode === 'past_date'}
            onClick={() => onModeChange('past_date')}
            className={`flex items-center gap-1.5 rounded-lg px-3 py-1.5 text-xs font-medium transition ${
              operatingMode === 'past_date'
                ? 'bg-cyan-500/20 text-cyan-200 ring-1 ring-cyan-500/50'
                : 'text-slate-400 hover:text-slate-200'
            }`}
          >
            <History className="h-3.5 w-3.5 text-cyan-400" />
            <span>Past-Date Research</span>
            <span className="hidden rounded bg-slate-950/70 px-1.5 py-0.5 font-mono text-[10px] text-cyan-300/90 xl:inline">
              [T-{windowOverride.hoursBefore}h, T+
              {windowOverride.hoursAfter % 24 === 0
                ? `${windowOverride.hoursAfter / 24}d`
                : `${windowOverride.hoursAfter}h`}
              ]
            </span>
          </button>

          <button
            type="button"
            role="tab"
            aria-selected={operatingMode === 'strict_replay'}
            onClick={() => onModeChange('strict_replay')}
            className={`flex items-center gap-1.5 rounded-lg px-3 py-1.5 text-xs font-medium transition ${
              operatingMode === 'strict_replay'
                ? 'bg-amber-500/20 text-amber-200 ring-1 ring-amber-500/50'
                : 'text-slate-400 hover:text-slate-200'
            }`}
          >
            <Lock className="h-3.5 w-3.5 text-amber-400" />
            <span>Strict Replay</span>
            <span className="rounded bg-amber-500/20 px-1.5 py-0.5 font-mono text-[10px] font-semibold text-amber-300">
              &lt;= T
            </span>
          </button>
        </div>

        {/* Network & Gemini 4 Readiness Telemetry Pill */}
        <div className="hidden items-center gap-2 text-[11px] text-slate-400 2xl:flex">
          <span className="inline-flex items-center gap-1.5 rounded-full border border-slate-800 bg-slate-900/80 px-2.5 py-1 font-mono">
            <Activity className="h-3 w-3 text-cyan-400" />
            {health ? `${health.station_count} Stations (${health.core_station_count} Core)` : '36+ KA Stations'}
          </span>
          <span
            className={`inline-flex items-center gap-1.5 rounded-full border px-2.5 py-1 font-mono ${
              health?.gemini_configured
                ? 'border-emerald-500/30 bg-emerald-500/10 text-emerald-300'
                : 'border-slate-800 bg-slate-900/80 text-slate-300'
            }`}
          >
            <Sparkles className="h-3 w-3 text-cyan-400" />
            gemini-4-neon · decision-1
          </span>
        </div>
      </div>

      {/* Row 2: Station Selector + Anchor Timestamp T + Temporal Fence Badge + Primary CTA */}
      <div className="border-t border-slate-800/70 bg-slate-900/55">
        <div className="mx-auto flex max-w-[1720px] flex-wrap items-center justify-between gap-2.5 px-4 py-2 lg:px-6">
          <div className="flex flex-wrap items-center gap-2.5">
            {/* Station Dropdown grouped by Core (2-3yr) vs Live/Sparse */}
            <label className="flex items-center gap-2 rounded-lg border border-slate-700/80 bg-slate-950/90 px-2.5 py-1.5 text-xs">
              <span className="font-medium text-slate-400">Station</span>
              <select
                aria-label="Monitoring Station Selector"
                value={selectedStationId}
                onChange={(e) => onSelectStation(e.target.value)}
                className="max-w-[260px] bg-transparent font-medium text-slate-100 focus:outline-none"
              >
                {coreStations.length > 0 && (
                  <optgroup
                    label={`Core 2–3 Yr History (${coreStations.length})`}
                    className="bg-slate-900 text-slate-200"
                  >
                    {coreStations.map((st) => (
                      <option key={st.station_id} value={st.station_id}>
                        {st.name} ({st.city})
                        {st.latest_pm25 !== null ? ` · ${st.latest_pm25.toFixed(0)} µg/m³` : ''}
                      </option>
                    ))}
                  </optgroup>
                )}
                {sparseStations.length > 0 && (
                  <optgroup
                    label={`District / Sparse Network (${sparseStations.length})`}
                    className="bg-slate-900 text-slate-200"
                  >
                    {sparseStations.map((st) => (
                      <option key={st.station_id} value={st.station_id}>
                        {st.name} ({st.city})
                        {st.latest_pm25 !== null ? ` · ${st.latest_pm25.toFixed(0)} µg/m³` : ' · sparse'}
                      </option>
                    ))}
                  </optgroup>
                )}
                {stations.length === 0 && (
                  <option value={selectedStationId}>{selectedStationId}</option>
                )}
              </select>
            </label>

            {/* Anchor Timestamp T Picker (UTC + IST Reference) */}
            <div className="flex items-center gap-1.5 rounded-lg border border-slate-700/80 bg-slate-950/90 px-2.5 py-1 text-xs">
              <CalendarClock className="h-3.5 w-3.5 text-cyan-400" />
              <span className="font-mono text-[11px] text-slate-400">T (UTC):</span>
              <input
                type="datetime-local"
                aria-label="Anchor Timestamp UTC"
                value={isoToDatetimeLocalValue(anchorTs)}
                onChange={(e) => onAnchorTsChange(datetimeLocalToUtcIso(e.target.value))}
                className="bg-transparent font-mono text-xs text-slate-100 focus:outline-none"
              />
              <span className="hidden border-l border-slate-800 pl-2 font-mono text-[10px] text-slate-400 md:inline">
                IST {formatIstPreview(anchorTs)}
              </span>
              <div className="ml-1 hidden items-center gap-0.5 sm:flex">
                <button
                  type="button"
                  title="Step T back 6 hours"
                  onClick={() => shiftAnchorHours(-6)}
                  className="rounded border border-slate-800 bg-slate-900 px-1.5 py-0.5 font-mono text-[10px] text-slate-300 hover:border-slate-700 hover:bg-slate-800"
                >
                  -6h
                </button>
                <button
                  type="button"
                  title="Step T back 1 hour"
                  onClick={() => shiftAnchorHours(-1)}
                  className="rounded border border-slate-800 bg-slate-900 px-1.5 py-0.5 font-mono text-[10px] text-slate-300 hover:border-slate-700 hover:bg-slate-800"
                >
                  -1h
                </button>
                <button
                  type="button"
                  title="Step T forward 1 hour"
                  onClick={() => shiftAnchorHours(1)}
                  className="rounded border border-slate-800 bg-slate-900 px-1.5 py-0.5 font-mono text-[10px] text-slate-300 hover:border-slate-700 hover:bg-slate-800"
                >
                  +1h
                </button>
              </div>
            </div>

            {/* Active Temporal Fence Status Badge & Window Adjuster */}
            {operatingMode === 'strict_replay' && (
              <div
                data-testid="strict-replay-badge"
                className="flex items-center gap-1.5 rounded-lg border border-amber-500/40 bg-amber-500/10 px-2.5 py-1.5 text-[11px] font-medium text-amber-200"
              >
                <ShieldAlert className="h-3.5 w-3.5 text-amber-400" />
                <span>Hard Cutoff Locked &lt;= T</span>
                <span className="hidden font-mono text-[10px] text-amber-300/90 lg:inline">
                  ({effectiveBounds.windowEndTs} · Live Search/RSS Disabled)
                </span>
              </div>
            )}

            {operatingMode === 'past_date' && (
              <button
                type="button"
                onClick={() => setShowWindowControls((v) => !v)}
                aria-expanded={showWindowControls}
                className={`flex items-center gap-1.5 rounded-lg border px-2.5 py-1.5 text-[11px] font-medium transition ${
                  showWindowControls || isCustomPastWindow
                    ? 'border-cyan-500/50 bg-cyan-500/15 text-cyan-200'
                    : 'border-slate-700/80 bg-slate-950/90 text-slate-300 hover:border-slate-600'
                }`}
              >
                <SlidersHorizontal className="h-3.5 w-3.5 text-cyan-400" />
                <span>
                  Search Window:{' '}
                  <strong className="font-mono">
                    [T - {windowOverride.hoursBefore}h, T +{' '}
                    {windowOverride.hoursAfter % 24 === 0
                      ? `${windowOverride.hoursAfter / 24}d`
                      : `${windowOverride.hoursAfter}h`}
                    ]
                  </strong>
                </span>
              </button>
            )}

            {operatingMode === 'live' && (
              <div className="flex items-center gap-1.5 rounded-lg border border-emerald-500/30 bg-emerald-500/10 px-2.5 py-1.5 text-[11px] font-medium text-emerald-200">
                <Clock className="h-3.5 w-3.5 text-emerald-400" />
                <span>Live Unbounded Window (&lt;= Now · RSS + Grounded Search Active)</span>
              </div>
            )}
          </div>

          {/* Primary Autonomous Investigation CTA */}
          <button
            type="button"
            onClick={onRunInvestigation}
            disabled={isInvestigating || !selectedStationId}
            className="inline-flex items-center gap-2 rounded-lg bg-gradient-to-r from-cyan-500 to-blue-600 px-4 py-2 text-xs font-semibold text-slate-950 shadow-lg shadow-cyan-500/20 transition hover:from-cyan-400 hover:to-blue-500 disabled:cursor-not-allowed disabled:opacity-60"
          >
            {isInvestigating ? (
              <>
                <span className="h-3.5 w-3.5 animate-spin rounded-full border-2 border-slate-950 border-t-transparent" />
                <span>Investigating Stream…</span>
              </>
            ) : (
              <>
                <Play className="h-3.5 w-3.5 fill-current" />
                <span>Run Autonomous Investigation</span>
              </>
            )}
          </button>
        </div>

        {/* Expandable Past-Date Search Window Controls ([T - 48h, T + 7d] Override per FR-UI-02) */}
        {operatingMode === 'past_date' && showWindowControls && (
          <div
            data-testid="past-date-window-panel"
            className="border-t border-slate-800/80 bg-slate-950/90 px-4 py-2.5 lg:px-6"
          >
            <div className="mx-auto flex max-w-[1720px] flex-wrap items-center justify-between gap-3 text-xs">
              <div className="flex flex-wrap items-center gap-4">
                <div className="flex items-center gap-2">
                  <span className="text-slate-400">Lookback before T:</span>
                  <select
                    aria-label="Hours before anchor T"
                    value={windowOverride.hoursBefore}
                    onChange={(e) =>
                      onWindowOverrideChange({
                        ...windowOverride,
                        hoursBefore: Number(e.target.value),
                      })
                    }
                    className="rounded border border-slate-700 bg-slate-900 px-2 py-1 font-mono text-xs text-cyan-200"
                  >
                    <option value={12}>T - 12 hours</option>
                    <option value={24}>T - 24 hours</option>
                    <option value={48}>T - 48 hours (Default)</option>
                    <option value={72}>T - 72 hours</option>
                    <option value={168}>T - 7 days</option>
                  </select>
                </div>

                <div className="flex items-center gap-2">
                  <span className="text-slate-400">Follow-up reporting after T:</span>
                  <select
                    aria-label="Hours after anchor T"
                    value={windowOverride.hoursAfter}
                    onChange={(e) =>
                      onWindowOverrideChange({
                        ...windowOverride,
                        hoursAfter: Number(e.target.value),
                      })
                    }
                    className="rounded border border-slate-700 bg-slate-900 px-2 py-1 font-mono text-xs text-cyan-200"
                  >
                    <option value={0}>T + 0h (As-of T)</option>
                    <option value={24}>T + 24 hours</option>
                    <option value={72}>T + 3 days</option>
                    <option value={168}>T + 7 days (Default)</option>
                    <option value={336}>T + 14 days</option>
                  </select>
                </div>

                <span className="font-mono text-[11px] text-slate-400">
                  Effective UTC Fence: {effectiveBounds.windowStartTs} &rarr;{' '}
                  {effectiveBounds.windowEndTs}
                </span>
              </div>

              <button
                type="button"
                onClick={() => onWindowOverrideChange(DEFAULT_PAST_DATE_WINDOW)}
                className="inline-flex items-center gap-1 rounded border border-slate-700 bg-slate-900 px-2.5 py-1 text-[11px] text-slate-300 hover:bg-slate-800"
              >
                <RotateCcw className="h-3 w-3" />
                <span>Reset [T - 48h, T + 7d]</span>
              </button>
            </div>
          </div>
        )}
      </div>

      {/* Row 3: Quick-Launch Evaluator Golden Scenario Selector Pills */}
      <div className="border-t border-slate-800/60 bg-slate-950/80">
        <div className="mx-auto flex max-w-[1720px] items-center gap-2 overflow-x-auto px-4 py-1.5 lg:px-6">
          <span className="flex shrink-0 items-center gap-1 text-[11px] font-medium uppercase tracking-wider text-slate-400">
            <FlaskConical className="h-3.5 w-3.5 text-cyan-400" />
            <span>Golden Scenarios:</span>
          </span>

          {resolvedScenarios.map((scenario) => {
            const isSelected =
              (scenario.anomaly_id && selectedAnomalyId === scenario.anomaly_id) ||
              (!scenario.anomaly_id &&
                selectedStationId === scenario.station_id &&
                operatingMode === scenario.operating_mode);

            const accentRing =
              scenario.accent === 'amber'
                ? 'border-amber-500/40 bg-amber-500/10 text-amber-200'
                : scenario.accent === 'cyan'
                  ? 'border-cyan-500/40 bg-cyan-500/10 text-cyan-200'
                  : scenario.accent === 'violet'
                    ? 'border-violet-500/40 bg-violet-500/10 text-violet-200'
                    : scenario.accent === 'emerald'
                      ? 'border-emerald-500/40 bg-emerald-500/10 text-emerald-200'
                      : 'border-slate-600/60 bg-slate-800/70 text-slate-200';

            return (
              <button
                key={scenario.id}
                type="button"
                title={scenario.subtitle}
                onClick={() => onSelectScenario(scenario)}
                className={`group flex shrink-0 items-center gap-1.5 rounded-full border px-2.5 py-1 text-[11px] transition ${
                  isSelected
                    ? accentRing
                    : 'border-slate-800 bg-slate-900/70 text-slate-300 hover:border-slate-700 hover:bg-slate-900'
                }`}
              >
                {scenario.id === 'quiet_air_day' && (
                  <Sun className="h-3 w-3 text-emerald-400" />
                )}
                <span className="rounded bg-slate-950/80 px-1.5 py-0.2 font-mono text-[10px] font-semibold text-cyan-300">
                  {scenario.badge}
                </span>
                <span className="font-medium">{scenario.shortTitle}</span>
              </button>
            );
          })}
        </div>
      </div>
    </header>
  );
};

export default ModeToolbar;
