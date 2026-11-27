import React, { useMemo, useState } from 'react';
import {
  Area,
  CartesianGrid,
  ComposedChart,
  Legend,
  Line,
  ReferenceLine,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from 'recharts';
import {
  Activity,
  AlertOctagon,
  BookOpenCheck,
  CloudFog,
  ExternalLink,
  ShieldCheck,
  Sparkles,
  TrendingUp,
} from 'lucide-react';
import {
  HYPOTHESIS_META,
  type OperatingMode,
  type PrecedentEpisodeItem,
  type StationTimeseriesResponse,
} from '../types/api';

type ChartTab = 'pm_baseline' | 'gases_weather' | 'precedents';

interface EnrichedChartRow {
  ts: string;
  shortLabel: string;
  pm25: number | null;
  pm10: number | null;
  no2: number | null;
  so2: number | null;
  co_scaled: number | null;
  co_raw: number | null;
  o3: number | null;
  rh_pct: number | null;
  wind_speed_ms: number | null;
  blh_m: number | null;
  baseline_median: number | null;
  baseline_low: number | null;
  baseline_band: [number, number] | null;
  sensor_status: string;
}

function formatAxisTime(iso: string): string {
  const ms = Date.parse(iso);
  if (Number.isNaN(ms)) return iso.slice(11, 16);
  const d = new Date(ms);
  const month = d.toLocaleString('en-US', { month: 'short', timeZone: 'UTC' });
  const day = String(d.getUTCDate()).padStart(2, '0');
  const hh = String(d.getUTCHours()).padStart(2, '0');
  return `${month} ${day} ${hh}:00`;
}

export interface TelemetryChartsProps {
  stationName: string;
  timeseries: StationTimeseriesResponse | null;
  precedents: PrecedentEpisodeItem[];
  anchorTs: string;
  operatingMode: OperatingMode;
  isLoading?: boolean;
  onInspectPrecedentDate?: (stationId: string, episodeTs: string) => void;
}

export const TelemetryCharts: React.FC<TelemetryChartsProps> = ({
  stationName,
  timeseries,
  precedents,
  anchorTs,
  operatingMode,
  isLoading = false,
  onInspectPrecedentDate,
}) => {
  const [activeTab, setActiveTab] = useState<ChartTab>('pm_baseline');
  const [tierFilter, setTierFilter] = useState<'all' | 'curated' | 'agent_inferred'>('all');

  const chartData = useMemo<EnrichedChartRow[]>(() => {
    if (!timeseries?.points?.length) return [];
    return timeseries.points.map((pt) => {
      const med = pt.baseline_pm25_median;
      const iqr = pt.baseline_pm25_iqr;
      const low =
        med !== null && iqr !== null ? Math.max(0, Number((med - iqr * 0.5).toFixed(1))) : null;
      const high =
        med !== null && iqr !== null ? Number((med + iqr * 0.5).toFixed(1)) : null;

      return {
        ts: pt.ts,
        shortLabel: formatAxisTime(pt.ts),
        pm25: pt.pm25,
        pm10: pt.pm10,
        no2: pt.no2,
        so2: pt.so2,
        co_raw: pt.co,
        co_scaled: pt.co !== null ? Number((pt.co * 25).toFixed(1)) : null,
        o3: pt.o3,
        rh_pct: pt.rh_pct,
        wind_speed_ms: pt.wind_speed_ms,
        blh_m: pt.blh_m,
        baseline_median: med,
        baseline_low: low,
        baseline_band: low !== null && high !== null ? [low, high] : null,
        sensor_status: pt.sensor_status,
      };
    });
  }, [timeseries]);

  const anchorLabel = useMemo(() => {
    if (!chartData.length) return undefined;
    const anchorMs = Date.parse(anchorTs);
    if (Number.isNaN(anchorMs)) return undefined;
    let closest = chartData[0];
    let minDiff = Math.abs(Date.parse(closest.ts) - anchorMs);
    for (const row of chartData) {
      const diff = Math.abs(Date.parse(row.ts) - anchorMs);
      if (diff < minDiff) {
        minDiff = diff;
        closest = row;
      }
    }
    return closest.shortLabel;
  }, [chartData, anchorTs]);

  const sanityObservations = useMemo(() => {
    if (!timeseries?.points?.length) return [];
    const alerts: string[] = [];
    const impossibleCount = timeseries.points.filter(
      (p) => p.pm25 !== null && p.pm10 !== null && p.pm25 > p.pm10 * 1.05,
    ).length;
    if (impossibleCount > 0) {
      alerts.push(`Physical inconsistency: PM2.5 > PM10 observed (${impossibleCount} hr)`);
    }
    const suspectStatuses = new Set(
      timeseries.points
        .map((p) => p.sensor_status)
        .filter((st) => st && st !== 'ok'),
    );
    if (suspectStatuses.size > 0) {
      alerts.push(`Telemetry status flags: ${Array.from(suspectStatuses).join(', ')}`);
    }
    const highRhCount = timeseries.points.filter(
      (p) => p.rh_pct !== null && p.rh_pct >= 90,
    ).length;
    if (highRhCount > 0) {
      alerts.push(`High RH >= 90% mist window (${highRhCount} hr — screen optical scatter EX-03)`);
    }
    return alerts;
  }, [timeseries]);

  const filteredPrecedents = useMemo(() => {
    if (tierFilter === 'all') return precedents;
    return precedents.filter((p) => p.provenance_tier === tierFilter);
  }, [precedents, tierFilter]);

  const span = timeseries?.history_span_summary;

  return (
    <section
      aria-label="Multi-Pollutant Telemetry, Seasonal Baseline, and Historical Precedents"
      className="no-print rounded-xl border border-slate-800/90 bg-slate-900/75 shadow-xl"
    >
      {/* Header + 2-3 Year Baseline Span Metrics + Tab Switcher */}
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-slate-800/80 bg-slate-950/75 px-3.5 py-2.5">
        <div>
          <div className="flex items-center gap-2">
            <TrendingUp className="h-4 w-4 text-cyan-400" />
            <h2 className="text-xs font-semibold uppercase tracking-wider text-slate-200">
              {stationName} · Telemetry, 2–3 Yr Baseline &amp; Precedents
            </h2>
            {operatingMode === 'strict_replay' && (
              <span className="rounded border border-amber-500/40 bg-amber-500/10 px-1.5 py-0.5 font-mono text-[10px] text-amber-300">
                Clamped &lt;= T
              </span>
            )}
          </div>
          {span && (
            <p className="mt-0.5 font-mono text-[10px] text-slate-400">
              Archive: {span.total_hours_available.toLocaleString()} hrs ({span.completeness_pct.toFixed(1)}
              % complete) · P50 PM2.5: {span.annual_p50_pm25?.toFixed(1) ?? '—'} · P95:{' '}
              {span.annual_p95_pm25?.toFixed(1) ?? '—'} · Prior-Yr Season Median:{' '}
              {span.same_season_prior_year_median_pm25?.toFixed(1) ?? '—'} µg/m³
            </p>
          )}
        </div>

        {/* 3-Tab Switcher (Section 10.1, FR-UI-03) */}
        <div
          role="tablist"
          aria-label="Telemetry Comparison Tabs"
          className="flex items-center rounded-lg border border-slate-800 bg-slate-900 p-0.5 text-xs"
        >
          <button
            type="button"
            role="tab"
            aria-selected={activeTab === 'pm_baseline'}
            onClick={() => setActiveTab('pm_baseline')}
            className={`rounded-md px-2.5 py-1 text-[11px] font-medium transition ${
              activeTab === 'pm_baseline'
                ? 'bg-cyan-500/20 text-cyan-200 ring-1 ring-cyan-500/40'
                : 'text-slate-400 hover:text-slate-200'
            }`}
          >
            PM2.5 / PM10 &amp; Baseline
          </button>
          <button
            type="button"
            role="tab"
            aria-selected={activeTab === 'gases_weather'}
            onClick={() => setActiveTab('gases_weather')}
            className={`rounded-md px-2.5 py-1 text-[11px] font-medium transition ${
              activeTab === 'gases_weather'
                ? 'bg-cyan-500/20 text-cyan-200 ring-1 ring-cyan-500/40'
                : 'text-slate-400 hover:text-slate-200'
            }`}
          >
            Gases &amp; Weather / BLH
          </button>
          <button
            type="button"
            role="tab"
            aria-selected={activeTab === 'precedents'}
            onClick={() => setActiveTab('precedents')}
            className={`flex items-center gap-1 rounded-md px-2.5 py-1 text-[11px] font-medium transition ${
              activeTab === 'precedents'
                ? 'bg-cyan-500/20 text-cyan-200 ring-1 ring-cyan-500/40'
                : 'text-slate-400 hover:text-slate-200'
            }`}
          >
            <span>Precedent Casebook</span>
            <span className="rounded bg-slate-950 px-1 font-mono text-[10px] text-cyan-300">
              {precedents.length}
            </span>
          </button>
        </div>
      </div>

      {/* Pre-Sanity Physics / Telemetry Alert Strip */}
      {sanityObservations.length > 0 && (
        <div className="flex flex-wrap items-center gap-2 border-b border-amber-500/25 bg-amber-500/10 px-3.5 py-1.5 text-[11px] text-amber-200">
          <AlertOctagon className="h-3.5 w-3.5 shrink-0 text-amber-400" />
          <span className="font-medium">Telemetry Screening Signals:</span>
          {sanityObservations.map((obs) => (
            <span
              key={obs}
              className="rounded border border-amber-500/30 bg-slate-950/60 px-2 py-0.5 font-mono text-[10px]"
            >
              {obs}
            </span>
          ))}
        </div>
      )}

      {/* Body Content */}
      <div className="p-3.5">
        {isLoading && chartData.length === 0 ? (
          <div className="flex h-60 items-center justify-center text-xs text-slate-400">
            <Activity className="mr-2 h-4 w-4 animate-pulse text-cyan-400" />
            Loading multi-pollutant series &amp; 2–3 year seasonal baseline…
          </div>
        ) : activeTab === 'pm_baseline' ? (
          <div>
            {chartData.length === 0 ? (
              <div className="flex h-56 items-center justify-center rounded-lg border border-dashed border-slate-800 text-xs text-slate-400">
                No telemetry points available in the selected window.
              </div>
            ) : (
              <div className="h-[260px] w-full">
                <ResponsiveContainer width="100%" height={255} minWidth={260}>
                  <ComposedChart
                    data={chartData}
                    margin={{ top: 10, right: 16, left: 0, bottom: 4 }}
                  >
                    <CartesianGrid stroke="rgba(148,163,184,0.1)" strokeDasharray="3 3" />
                    <XAxis
                      dataKey="shortLabel"
                      tick={{ fill: '#94a3b8', fontSize: 10 }}
                      minTickGap={28}
                    />
                    <YAxis
                      tick={{ fill: '#94a3b8', fontSize: 10 }}
                      unit=" µg"
                      width={52}
                    />
                    <Tooltip
                      contentStyle={{
                        backgroundColor: '#020617',
                        borderColor: '#334155',
                        borderRadius: '8px',
                        fontSize: '11px',
                        color: '#f1f5f9',
                      }}
                    />
                    <Legend wrapperStyle={{ fontSize: '11px' }} />

                    {/* 2-3 Year Seasonal Baseline Median +- 0.5 IQR Shaded Band */}
                    <Area
                      type="monotone"
                      dataKey="baseline_band"
                      name="2-3 Yr Seasonal IQR Band"
                      fill="#0ea5e9"
                      fillOpacity={0.14}
                      stroke="#38bdf8"
                      strokeOpacity={0.25}
                      isAnimationActive={false}
                    />
                    <Line
                      type="monotone"
                      dataKey="baseline_median"
                      name="Seasonal Hour Median"
                      stroke="#64748b"
                      strokeWidth={1.5}
                      strokeDasharray="4 4"
                      dot={false}
                      isAnimationActive={false}
                    />
                    <Line
                      type="monotone"
                      dataKey="pm10"
                      name="PM10 (µg/m³)"
                      stroke="#a78bfa"
                      strokeWidth={1.8}
                      dot={false}
                      isAnimationActive={false}
                    />
                    <Line
                      type="monotone"
                      dataKey="pm25"
                      name="PM2.5 (µg/m³)"
                      stroke="#22d3ee"
                      strokeWidth={2.4}
                      dot={false}
                      isAnimationActive={false}
                    />

                    {span?.same_season_prior_year_median_pm25 !== null &&
                      span?.same_season_prior_year_median_pm25 !== undefined && (
                        <ReferenceLine
                          y={span.same_season_prior_year_median_pm25}
                          stroke="#10b981"
                          strokeDasharray="3 3"
                          label={{
                            value: `Prior-Yr Season (${span.same_season_prior_year_median_pm25.toFixed(0)})`,
                            fill: '#34d399',
                            fontSize: 10,
                            position: 'insideBottomRight',
                          }}
                        />
                      )}

                    {anchorLabel && (
                      <ReferenceLine
                        x={anchorLabel}
                        stroke="#f43f5e"
                        strokeWidth={1.8}
                        label={{
                          value: 'Anchor T',
                          fill: '#fda4af',
                          fontSize: 10,
                          position: 'insideTopRight',
                        }}
                      />
                    )}
                  </ComposedChart>
                </ResponsiveContainer>
              </div>
            )}
          </div>
        ) : activeTab === 'gases_weather' ? (
          <div className="space-y-3">
            {chartData.length === 0 ? (
              <div className="flex h-56 items-center justify-center rounded-lg border border-dashed border-slate-800 text-xs text-slate-400">
                No co-pollutant or weather observations in the selected window.
              </div>
            ) : (
              <>
                {/* Sub-panel A: Combustion & Co-located Gases (BR-04) */}
                <div>
                  <div className="mb-1 flex items-center justify-between text-[11px] text-slate-400">
                    <span className="font-medium text-slate-300">
                      Co-Located Combustion &amp; Photochemical Gases (NO2, SO2, O3 µg/m³ · CO ×25 mg/m³)
                    </span>
                    <span className="font-mono text-[10px]">BR-04 Source Physics</span>
                  </div>
                  <div className="h-[145px] w-full">
                    <ResponsiveContainer width="100%" height={140} minWidth={260}>
                      <ComposedChart
                        data={chartData}
                        margin={{ top: 6, right: 16, left: 0, bottom: 0 }}
                      >
                        <CartesianGrid stroke="rgba(148,163,184,0.08)" strokeDasharray="3 3" />
                        <XAxis
                          dataKey="shortLabel"
                          tick={{ fill: '#94a3b8', fontSize: 9 }}
                          minTickGap={32}
                        />
                        <YAxis tick={{ fill: '#94a3b8', fontSize: 9 }} width={44} />
                        <Tooltip
                          contentStyle={{
                            backgroundColor: '#020617',
                            borderColor: '#334155',
                            borderRadius: '8px',
                            fontSize: '11px',
                          }}
                        />
                        <Legend wrapperStyle={{ fontSize: '10px' }} />
                        <Line
                          type="monotone"
                          dataKey="no2"
                          name="NO2 (µg/m³)"
                          stroke="#fb923c"
                          strokeWidth={1.8}
                          dot={false}
                          isAnimationActive={false}
                        />
                        <Line
                          type="monotone"
                          dataKey="so2"
                          name="SO2 (µg/m³)"
                          stroke="#f43f5e"
                          strokeWidth={1.8}
                          dot={false}
                          isAnimationActive={false}
                        />
                        <Line
                          type="monotone"
                          dataKey="co_scaled"
                          name="CO (×25 mg/m³)"
                          stroke="#facc15"
                          strokeWidth={1.6}
                          dot={false}
                          isAnimationActive={false}
                        />
                        <Line
                          type="monotone"
                          dataKey="o3"
                          name="O3 (µg/m³)"
                          stroke="#38bdf8"
                          strokeWidth={1.3}
                          dot={false}
                          isAnimationActive={false}
                        />
                      </ComposedChart>
                    </ResponsiveContainer>
                  </div>
                </div>

                {/* Sub-panel B: Meteorology, RH% Fog Screen & Boundary Layer Height (BLH m) */}
                <div className="border-t border-slate-800/70 pt-2">
                  <div className="mb-1 flex items-center justify-between text-[11px] text-slate-400">
                    <span className="inline-flex items-center gap-1.5 font-medium text-slate-300">
                      <CloudFog className="h-3.5 w-3.5 text-cyan-400" />
                      Weather &amp; Inversion Strip: RH (%) · Wind (m/s) · Boundary Layer Height (m)
                    </span>
                    <span className="font-mono text-[10px]">RH &gt;= 90% Mist · BLH &lt; 250m Inversion</span>
                  </div>
                  <div className="h-[145px] w-full">
                    <ResponsiveContainer width="100%" height={140} minWidth={260}>
                      <ComposedChart
                        data={chartData}
                        margin={{ top: 6, right: 16, left: 0, bottom: 0 }}
                      >
                        <CartesianGrid stroke="rgba(148,163,184,0.08)" strokeDasharray="3 3" />
                        <XAxis
                          dataKey="shortLabel"
                          tick={{ fill: '#94a3b8', fontSize: 9 }}
                          minTickGap={32}
                        />
                        <YAxis
                          yAxisId="left"
                          domain={[0, 100]}
                          tick={{ fill: '#94a3b8', fontSize: 9 }}
                          width={44}
                        />
                        <YAxis
                          yAxisId="right"
                          orientation="right"
                          tick={{ fill: '#94a3b8', fontSize: 9 }}
                          width={48}
                        />
                        <Tooltip
                          contentStyle={{
                            backgroundColor: '#020617',
                            borderColor: '#334155',
                            borderRadius: '8px',
                            fontSize: '11px',
                          }}
                        />
                        <Legend wrapperStyle={{ fontSize: '10px' }} />
                        <Area
                          yAxisId="right"
                          type="monotone"
                          dataKey="blh_m"
                          name="BLH (m)"
                          fill="#6366f1"
                          fillOpacity={0.14}
                          stroke="#818cf8"
                          strokeWidth={1.4}
                          isAnimationActive={false}
                        />
                        <Line
                          yAxisId="left"
                          type="monotone"
                          dataKey="rh_pct"
                          name="RH (%)"
                          stroke="#2dd4bf"
                          strokeWidth={1.8}
                          dot={false}
                          isAnimationActive={false}
                        />
                        <Line
                          yAxisId="left"
                          type="monotone"
                          dataKey="wind_speed_ms"
                          name="Wind (m/s)"
                          stroke="#e2e8f0"
                          strokeWidth={1.4}
                          dot={false}
                          isAnimationActive={false}
                        />
                        <ReferenceLine
                          yAxisId="left"
                          y={90}
                          stroke="#f59e0b"
                          strokeDasharray="3 3"
                        />
                      </ComposedChart>
                    </ResponsiveContainer>
                  </div>
                </div>
              </>
            )}
          </div>
        ) : (
          /* Tab 3: Matched Historical Precedent Casebook Cards (FR-UI-03, FR-HIST-04, BR-06) */
          <div>
            <div className="mb-2.5 flex flex-wrap items-center justify-between gap-2">
              <div className="flex items-center gap-1.5 text-xs text-slate-300">
                <BookOpenCheck className="h-4 w-4 text-emerald-400" />
                <span className="font-medium">
                  Two-Tier Historical Precedent Casebook (Approximate / Corroborated Causes)
                </span>
              </div>

              <div className="flex items-center gap-1 text-[11px]">
                {(['all', 'curated', 'agent_inferred'] as const).map((tier) => (
                  <button
                    key={tier}
                    type="button"
                    onClick={() => setTierFilter(tier)}
                    className={`rounded-full border px-2.5 py-0.5 transition ${
                      tierFilter === tier
                        ? 'border-cyan-500/50 bg-cyan-500/15 text-cyan-200'
                        : 'border-slate-800 bg-slate-950 text-slate-400 hover:text-slate-200'
                    }`}
                  >
                    {tier === 'all'
                      ? `All (${precedents.length})`
                      : tier === 'curated'
                        ? 'Curated'
                        : 'Agent-Inferred'}
                  </button>
                ))}
              </div>
            </div>

            {filteredPrecedents.length === 0 ? (
              <div className="rounded-lg border border-dashed border-slate-800 p-6 text-center text-xs text-slate-400">
                No historical precedents match this filter within the active temporal scope.
              </div>
            ) : (
              <div className="grid max-h-[290px] grid-cols-1 gap-2.5 overflow-y-auto pr-1 md:grid-cols-2">
                {filteredPrecedents.map((prec) => {
                  const isCurated = prec.provenance_tier === 'curated';
                  const hypLabel =
                    HYPOTHESIS_META[prec.dominant_hypothesis]?.shortLabel ??
                    prec.dominant_hypothesis;

                  return (
                    <article
                      key={prec.precedent_id}
                      data-testid={`precedent-card-${prec.precedent_id}`}
                      className="flex flex-col justify-between rounded-lg border border-slate-800 bg-slate-950/85 p-3 text-xs transition hover:border-slate-700"
                    >
                      <div>
                        <div className="flex items-start justify-between gap-2">
                          <span
                            className={`inline-flex items-center gap-1 rounded-full border px-2 py-0.5 text-[10px] font-semibold ${
                              isCurated
                                ? 'border-emerald-500/40 bg-emerald-500/15 text-emerald-300'
                                : 'border-sky-500/40 bg-sky-500/15 text-sky-300'
                            }`}
                          >
                            {isCurated ? (
                              <>
                                <ShieldCheck className="h-3 w-3" />
                                <span>Curated</span>
                              </>
                            ) : (
                              <>
                                <Sparkles className="h-3 w-3" />
                                <span>Agent-Inferred</span>
                              </>
                            )}
                          </span>

                          <span className="font-mono text-[10px] text-slate-400">
                            {prec.episode_ts.slice(0, 16).replace('T', ' ')}Z
                          </span>
                        </div>

                        <h3 className="font-kannada-safe mt-1.5 font-semibold text-slate-100">
                          {prec.approximate_cause_title}
                        </h3>
                        <p className="font-kannada-safe mt-1 line-clamp-2 text-[11px] text-slate-400">
                          {prec.approximate_cause_summary}
                        </p>
                      </div>

                      <div className="mt-2.5 border-t border-slate-800/80 pt-2">
                        <div className="flex flex-wrap items-center justify-between gap-1 font-mono text-[10px] text-slate-300">
                          <span>
                            {prec.station_name ?? prec.station_id} · Peak {prec.peak_value.toFixed(0)}{' '}
                            µg/m³
                          </span>
                          <span className="text-cyan-300">{hypLabel}</span>
                        </div>

                        <div className="mt-1.5 flex flex-wrap items-center justify-between gap-1.5">
                          <div className="flex flex-wrap gap-1">
                            {(prec.signature_tags ?? []).slice(0, 3).map((tag) => (
                              <span
                                key={tag}
                                className="rounded bg-slate-900 px-1.5 py-0.5 font-mono text-[9.5px] text-slate-400"
                              >
                                {tag}
                              </span>
                            ))}
                          </div>

                          <div className="flex items-center gap-2">
                            {prec.citations?.[0]?.url && (
                              <a
                                href={prec.citations[0].url}
                                target="_blank"
                                rel="noreferrer"
                                className="inline-flex items-center gap-0.5 text-[10px] text-cyan-400 hover:underline"
                              >
                                <span>Source</span>
                                <ExternalLink className="h-2.5 w-2.5" />
                              </a>
                            )}
                            {onInspectPrecedentDate && (
                              <button
                                type="button"
                                onClick={() =>
                                  onInspectPrecedentDate(prec.station_id, prec.episode_ts)
                                }
                                className="rounded border border-slate-700 bg-slate-900 px-1.5 py-0.5 text-[10px] text-slate-200 hover:bg-slate-800"
                              >
                                Inspect Date
                              </button>
                            )}
                          </div>
                        </div>
                      </div>
                    </article>
                  );
                })}
              </div>
            )}
          </div>
        )}
      </div>
    </section>
  );
};

export default TelemetryCharts;
