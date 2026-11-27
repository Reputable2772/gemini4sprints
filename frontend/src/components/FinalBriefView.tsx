import React, { useEffect, useMemo, useState } from 'react';
import ReactMarkdown from 'react-markdown';
import remarkGfm from 'remark-gfm';
import { getExportMarkdownUrl, saveHandoffNote } from '../api/client';
import {
  AUTHORITY_META,
  HYPOTHESIS_META,
  type BaselineCurvePoint,
  type InvestigationDossier,
  type NeighborComparisonItem,
  type OperatingMode,
  type PrecedentEpisodeItem,
  type ProvenanceTier,
  type SeverityLevel,
  type TimeseriesPoint,
} from '../types/api';
import { formatReadableIstDateTime } from './HistoryScrubberBar';
import { degToCardinal } from './SituationalMapView';

/**
 * Converts standalone inline `[C1]`, `[C2]` citation markers inside markdown text
 * into clickable internal links `[[C1]](#citation-C1)` without breaking existing links.
 */
export function linkifyInlineCitations(markdown: string): string {
  if (!markdown) return '';
  return markdown.replace(/(?<!\[)\[(C\d+)\](?!\()/g, '[[$1]](#citation-$1)');
}

function toConfidencePct(raw: number | undefined): number {
  if (raw === undefined || Number.isNaN(raw)) return 0;
  const scaled = raw <= 1.01 ? raw * 100 : raw;
  return Math.max(0, Math.min(100, Math.round(scaled)));
}

function inferSeverity(pm25: number | null): SeverityLevel {
  if (pm25 === null) return 'normal';
  if (pm25 >= 180) return 'extreme';
  if (pm25 >= 110) return 'high';
  if (pm25 >= 60) return 'moderate';
  return 'normal';
}

function severityBadgeClasses(severity: SeverityLevel): string {
  switch (severity) {
    case 'extreme':
      return 'bg-severity-extreme-container text-on-severity-extreme-container';
    case 'high':
      return 'bg-severity-high-container text-on-severity-high-container';
    case 'moderate':
      return 'bg-severity-moderate-container text-on-severity-moderate-container';
    case 'normal':
    default:
      return 'bg-severity-normal-container text-on-severity-normal-container';
  }
}

function formatIstShortClock(iso: string | null | undefined): string {
  if (!iso) return '';
  const ms = Date.parse(iso);
  if (Number.isNaN(ms)) return iso.slice(0, 16);
  const ist = new Date(ms + (5 * 60 + 30) * 60_000);
  const hh = String(ist.getUTCHours()).padStart(2, '0');
  const mm = String(ist.getUTCMinutes()).padStart(2, '0');
  return `${hh}:${mm} IST`;
}

function buildDefaultHandoffDraft(
  stationName: string,
  city: string,
  anchorTs: string,
  pm25Peak: number | null,
  confidencePct: number,
  dossier: InvestigationDossier,
): string {
  const loc = city && !stationName.toLowerCase().includes(city.toLowerCase())
    ? `${stationName}, ${city}`
    : stationName;
  const citeRefs = dossier.citations
    .slice(0, 4)
    .map((c) => `[${c.citation_id}]`)
    .join(' ');
  const pmClause =
    pm25Peak !== null ? `PM2.5 reached ${Math.round(pm25Peak)} µg/m³` : 'Anomaly recorded';
  const actionClause = dossier.authority_recommendation.recommended_actions[0]
    ? ` Next step: ${dossier.authority_recommendation.recommended_actions[0]}`
    : '';
  return `${loc}: ${pmClause} (${formatReadableIstDateTime(anchorTs)}) ${citeRefs}. Primary finding: ${dossier.headline_conclusion} (${confidencePct}% confidence).${actionClause}`.trim();
}

/** Deterministic, print-safe & SSR-testable Spike vs. Normal Baseline SVG chart */
const SpikeVsBaselineChart: React.FC<{
  points: BaselineCurvePoint[];
}> = ({ points }) => {
  const validPoints = useMemo(
    () => points.filter((p) => p.actual_pm25 !== null || p.baseline_pm25 !== null),
    [points],
  );

  if (validPoints.length < 2) {
    return (
      <div
        data-testid="spike-vs-baseline-empty"
        className="rounded-sm border border-outline-variant bg-surface-container-low p-gutter-md font-body text-body-md text-on-surface-variant"
      >
        Hourly baseline trajectory is not available for this window.
      </div>
    );
  }

  const width = 660;
  const height = 168;
  const leftX = 48;
  const rightX = 636;
  const topY = 22;
  const bottomY = 136;

  const allValues = validPoints.flatMap((p) => [
    p.actual_pm25 ?? 0,
    p.baseline_pm25 ?? 0,
    60,
  ]);
  const maxVal = Math.max(120, Math.ceil(Math.max(...allValues) / 40) * 40);

  const xAt = (idx: number) =>
    validPoints.length === 1
      ? (leftX + rightX) / 2
      : leftX + (idx / (validPoints.length - 1)) * (rightX - leftX);
  const yAt = (val: number) =>
    bottomY - (Math.max(0, Math.min(maxVal, val)) / maxVal) * (bottomY - topY);

  const actualCoords = validPoints
    .map((p, idx) =>
      p.actual_pm25 !== null ? { x: xAt(idx), y: yAt(p.actual_pm25), val: p.actual_pm25, p } : null,
    )
    .filter((item): item is NonNullable<typeof item> => item !== null);

  const baselineCoords = validPoints
    .map((p, idx) =>
      p.baseline_pm25 !== null
        ? { x: xAt(idx), y: yAt(p.baseline_pm25), val: p.baseline_pm25 }
        : null,
    )
    .filter((item): item is NonNullable<typeof item> => item !== null);

  const actualPath = actualCoords
    .map((c, i) => `${i === 0 ? 'M' : 'L'}${c.x.toFixed(1)} ${c.y.toFixed(1)}`)
    .join(' ');

  const baselinePath = baselineCoords
    .map((c, i) => `${i === 0 ? 'M' : 'L'}${c.x.toFixed(1)} ${c.y.toFixed(1)}`)
    .join(' ');

  // Build shaded excess polygon across points that have both actual & baseline
  const paired = validPoints
    .map((p, idx) =>
      p.actual_pm25 !== null && p.baseline_pm25 !== null
        ? {
            x: xAt(idx),
            yActual: yAt(Math.max(p.actual_pm25, p.baseline_pm25)),
            yBase: yAt(p.baseline_pm25),
          }
        : null,
    )
    .filter((item): item is NonNullable<typeof item> => item !== null);

  const excessAreaPath =
    paired.length >= 2
      ? [
          ...paired.map((pt, i) => `${i === 0 ? 'M' : 'L'}${pt.x.toFixed(1)} ${pt.yActual.toFixed(1)}`),
          ...[...paired]
            .reverse()
            .map((pt) => `L${pt.x.toFixed(1)} ${pt.yBase.toFixed(1)}`),
          'Z',
        ].join(' ')
      : '';

  // Peak point annotation
  const peakPoint = actualCoords.reduce(
    (best, cur) => (!best || cur.val >= best.val ? cur : best),
    actualCoords[0] ?? null,
  );
  const peakBaseline = peakPoint?.p.baseline_pm25 ?? null;
  const peakExcess =
    peakPoint && peakBaseline !== null ? Math.round(peakPoint.val - peakBaseline) : null;

  // Choose up to 5 evenly spaced X-axis tick indices
  const tickIndices = Array.from(
    new Set([
      0,
      Math.floor((validPoints.length - 1) * 0.25),
      Math.floor((validPoints.length - 1) * 0.5),
      Math.floor((validPoints.length - 1) * 0.75),
      validPoints.length - 1,
    ]),
  ).sort((a, b) => a - b);

  const yGridTicks = [maxVal, Math.round((maxVal * 2) / 3), Math.round(maxVal / 3)];

  return (
    <div
      data-testid="spike-vs-baseline-chart"
      className="print-surface rounded-sm border border-outline-variant bg-surface-container-low p-gutter-sm"
    >
      <svg
        viewBox={`0 0 ${width} ${height}`}
        className="h-auto w-full"
        role="img"
        aria-label="PM2.5 spike trajectory compared against seasonal normal baseline"
      >
        {yGridTicks.map((val) => {
          const y = yAt(val);
          return (
            <g key={`grid-${val}`}>
              <line
                x1={leftX}
                y1={y}
                x2={rightX}
                y2={y}
                stroke="var(--vd-outline-variant)"
                strokeOpacity={0.55}
                strokeWidth="1"
              />
              <text
                x={leftX - 6}
                y={y + 3}
                textAnchor="end"
                fill="var(--vd-on-surface-variant)"
                fontFamily="Reddit Mono, monospace"
                fontSize="10"
              >
                {val}
              </text>
            </g>
          );
        })}

        <line
          x1={leftX}
          y1={bottomY}
          x2={rightX}
          y2={bottomY}
          stroke="var(--vd-outline-variant)"
          strokeWidth="1"
        />

        {tickIndices.map((idx) => {
          const pt = validPoints[idx];
          if (!pt) return null;
          return (
            <text
              key={`xtick-${idx}`}
              x={xAt(idx)}
              y={bottomY + 18}
              textAnchor="middle"
              fill="var(--vd-on-surface-variant)"
              fontFamily="Reddit Mono, monospace"
              fontSize="10"
            >
              {pt.label_ist || formatIstShortClock(pt.ts).replace(' IST', '')}
            </text>
          );
        })}

        {/* Shaded Excess Pollution Area */}
        {excessAreaPath && (
          <path
            d={excessAreaPath}
            fill="var(--vd-severity-extreme-container)"
            fillOpacity="0.72"
          />
        )}

        {/* Seasonal / 30-Day Normal Baseline */}
        {baselinePath && (
          <path
            d={baselinePath}
            fill="none"
            stroke="var(--vd-outline)"
            strokeWidth="2"
            strokeDasharray="5 4"
          />
        )}

        {/* Observed PM2.5 Spike Trajectory */}
        {actualPath && (
          <path
            d={actualPath}
            fill="none"
            stroke="var(--vd-severity-extreme)"
            strokeWidth="2.5"
            strokeLinecap="round"
            strokeLinejoin="round"
          />
        )}

        {peakPoint && (
          <g>
            <circle
              cx={peakPoint.x}
              cy={peakPoint.y}
              r="4.5"
              fill="var(--vd-severity-extreme)"
              stroke="#FFFFFF"
              strokeWidth="1.5"
            />
            <text
              x={Math.min(rightX - 4, Math.max(leftX + 70, peakPoint.x - 6))}
              y={Math.max(14, peakPoint.y - 8)}
              textAnchor="end"
              fill="var(--vd-severity-extreme)"
              fontFamily="Reddit Mono, monospace"
              fontSize="10"
              fontWeight="600"
            >
              {Math.round(peakPoint.val)} µg/m³
              {peakExcess !== null && peakExcess > 0 ? ` (+${peakExcess})` : ''}
            </text>
          </g>
        )}
      </svg>
    </div>
  );
};

export interface FinalBriefViewProps {
  investigationId: string;
  stationName: string;
  city: string;
  anchorTs: string;
  operatingMode: OperatingMode;
  pm25: number | null;
  dossier: InvestigationDossier;
  provenanceTier: ProvenanceTier;
  pinnedPrecedentId?: string | null;
  initialHandoffNote?: string | null;
  initialHandoffDispatchedAt?: string | null;
  timeseriesPoints?: TimeseriesPoint[];
  onBackToInvestigation: () => void;
  onPinToCasebook: () => Promise<void> | void;
  isPinning?: boolean;
  onInspectPrecedentDate?: (stationId: string, episodeTs: string) => void;
}

export const FinalBriefView: React.FC<FinalBriefViewProps> = ({
  investigationId,
  stationName,
  city,
  anchorTs,
  operatingMode,
  pm25,
  dossier,
  provenanceTier,
  pinnedPrecedentId,
  initialHandoffNote,
  initialHandoffDispatchedAt,
  timeseriesPoints = [],
  onBackToInvestigation,
  onPinToCasebook,
  isPinning = false,
  onInspectPrecedentDate,
}) => {
  const [highlightedCitationId, setHighlightedCitationId] = useState<string | null>(null);
  const [copiedFeedback, setCopiedFeedback] = useState<boolean>(false);

  const dominantHypEval = useMemo(
    () =>
      dossier.hypotheses.find((h) => h.hypothesis_id === dossier.dominant_hypothesis) ??
      dossier.hypotheses[0],
    [dossier],
  );

  const confidencePct = toConfidencePct(
    dominantHypEval?.probability ?? dossier.authority_recommendation.confidence,
  );

  const peakPm25 = useMemo(() => {
    const mPeak = dossier.measurement_summary?.peak_pm25;
    const mAnchor = dossier.measurement_summary?.pm25_at_anchor;
    if (typeof mPeak === 'number') return mPeak;
    if (typeof mAnchor === 'number') return mAnchor;
    if (pm25 !== null) return pm25;
    const curveMax = Math.max(
      ...(dossier.baseline_curve ?? []).map((p) => p.actual_pm25 ?? -1),
      -1,
    );
    return curveMax >= 0 ? curveMax : null;
  }, [dossier, pm25]);

  const defaultNote = useMemo(
    () =>
      buildDefaultHandoffDraft(
        stationName,
        city,
        anchorTs,
        peakPm25,
        confidencePct,
        dossier,
      ),
    [stationName, city, anchorTs, peakPm25, confidencePct, dossier],
  );

  const [handoffNote, setHandoffNote] = useState<string>(initialHandoffNote || defaultNote);
  const [dispatchedAt, setDispatchedAt] = useState<string | null>(
    initialHandoffDispatchedAt ?? null,
  );
  const [isSavingHandoff, setIsSavingHandoff] = useState<boolean>(false);
  const [handoffError, setHandoffError] = useState<string | null>(null);

  useEffect(() => {
    setHandoffNote(initialHandoffNote || defaultNote);
    setDispatchedAt(initialHandoffDispatchedAt ?? null);
  }, [investigationId, initialHandoffNote, initialHandoffDispatchedAt, defaultNote]);

  const enrichedMarkdown = useMemo(
    () => linkifyInlineCitations(dossier.executive_summary_markdown ?? ''),
    [dossier.executive_summary_markdown],
  );

  // Derive baseline curve from `dossier.baseline_curve` or fallback to real `/timeseries` points
  const baselineCurve: BaselineCurvePoint[] = useMemo(() => {
    if (dossier.baseline_curve && dossier.baseline_curve.length > 0) {
      return dossier.baseline_curve;
    }
    if (timeseriesPoints.length > 0) {
      return timeseriesPoints.slice(-18).map((pt) => ({
        ts: pt.ts,
        label_ist: formatIstShortClock(pt.ts).replace(' IST', ''),
        actual_pm25: pt.pm25,
        baseline_pm25: pt.baseline_pm25_median,
      }));
    }
    return [];
  }, [dossier.baseline_curve, timeseriesPoints]);

  // 4 Key Measurements Strip values
  const naaqsMultiple = peakPm25 !== null ? (peakPm25 / 60.0).toFixed(1) : null;
  const rawRatio = dossier.measurement_summary?.pm25_pm10_ratio;
  const fineSharePct =
    typeof rawRatio === 'number' && !Number.isNaN(rawRatio)
      ? Math.round(rawRatio <= 1.5 ? rawRatio * 100 : rawRatio)
      : null;

  const windSpeed =
    typeof dossier.spatial_summary?.wind_speed_ms === 'number'
      ? dossier.spatial_summary.wind_speed_ms
      : null;
  const windDirDeg =
    typeof dossier.spatial_summary?.wind_dir_deg === 'number'
      ? dossier.spatial_summary.wind_dir_deg
      : null;
  const blhMeters =
    typeof dossier.spatial_summary?.blh_m === 'number'
      ? dossier.spatial_summary.blh_m
      : typeof dossier.measurement_summary?.blh_m === 'number'
        ? dossier.measurement_summary.blh_m
        : null;

  const neighbors = (dossier.spatial_summary?.neighbors ?? []) as NeighborComparisonItem[];
  const spikingNeighbors = neighbors.filter(
    (n) => n.spike_relationship === 'synchronous_spike' || n.spike_relationship === 'lagged_spike',
  );
  const nearestKm =
    typeof dossier.spatial_summary?.nearest_active_km === 'number'
      ? dossier.spatial_summary.nearest_active_km
      : null;

  const matchedPrecedents: Array<Partial<PrecedentEpisodeItem>> =
    dossier.matched_precedents ?? [];

  const isCurated = provenanceTier === 'curated';
  const severity = inferSeverity(peakPm25);
  const mdExportHref = getExportMarkdownUrl(investigationId);

  const authorityTitle =
    dossier.authority_recommendation.authority_title ||
    AUTHORITY_META[dossier.authority_recommendation.authority_id]?.title ||
    'Karnataka Pollution Control & Municipal Enforcement';
  const authorityShort =
    AUTHORITY_META[dossier.authority_recommendation.authority_id]?.shortTitle ||
    authorityTitle;

  const handleCopySummary = async () => {
    const summaryText = [
      `${stationName} (${city}) — VayuDrishti Final Brief`,
      `Incident Time: ${formatReadableIstDateTime(anchorTs)}`,
      `Primary Finding: ${dossier.headline_conclusion} (${confidencePct}% confidence)`,
      '',
      dossier.executive_summary_markdown,
      '',
      `Routed Authority: ${authorityTitle}`,
      `Handoff Note: ${handoffNote}`,
    ].join('\n');

    try {
      if (typeof navigator !== 'undefined' && navigator.clipboard?.writeText) {
        await navigator.clipboard.writeText(summaryText);
      }
      setCopiedFeedback(true);
      setTimeout(() => setCopiedFeedback(false), 2200);
    } catch {
      setCopiedFeedback(false);
    }
  };

  const handleDispatchHandoff = async () => {
    const trimmed = handoffNote.trim();
    if (!trimmed || isSavingHandoff) return;
    setIsSavingHandoff(true);
    setHandoffError(null);
    try {
      const saved = await saveHandoffNote(investigationId, { handoff_note: trimmed });
      setHandoffNote(saved.handoff_note);
      setDispatchedAt(saved.dispatched_at);
    } catch (err) {
      setHandoffError(
        err instanceof Error ? err.message : 'Could not save handoff note.',
      );
    } finally {
      setIsSavingHandoff(false);
    }
  };

  const citationSpanLabel =
    dossier.citations.length > 0
      ? dossier.citations.length === 1
        ? `[${dossier.citations[0].citation_id}] Attached`
        : `[${dossier.citations[0].citation_id}]–[${dossier.citations[dossier.citations.length - 1].citation_id}] Attached`
      : 'Telemetry Attached';

  return (
    <main className="print-dossier-layout flex-1 bg-surface-container-low p-gutter-lg">
      <div className="print-dossier font-kannada-safe mx-auto flex max-w-[1440px] flex-col gap-gutter-lg">
        {/* Print-Only Formal Regulatory Header for A4 PDF */}
        <div className="print-only mb-4 border-b-2 border-slate-800 pb-3">
          <div className="text-xs font-bold uppercase tracking-wider text-slate-600">
            VayuDrishti · Air Pollution Cause Investigator · Local Agency Action Brief
          </div>
          <h1 className="mt-1 text-xl font-bold text-slate-900">
            {stationName}, {city} — Final Brief
          </h1>
          <div className="mt-1 font-mono text-xs text-slate-700">
            Investigation ID: {investigationId} | Incident Time: {formatReadableIstDateTime(anchorTs)}{' '}
            | Mode: {operatingMode} | Provenance: {provenanceTier}
          </div>
        </div>

        {/* Contextual Header: Back to Active Investigation + Badges + Export & Pin Controls */}
        <section className="no-print flex flex-wrap items-center justify-between gap-gutter-md rounded border border-outline-variant bg-surface-container-lowest p-gutter-lg">
          <div className="flex flex-col gap-gutter-xs">
            <button
              type="button"
              onClick={onBackToInvestigation}
              className="inline-flex items-center gap-gutter-xs self-start text-primary hover:underline"
            >
              <span className="material-symbols-outlined text-[16px]" aria-hidden="true">
                arrow_back
              </span>
              <span className="font-label text-label-lg">Back to Active Investigation</span>
            </button>

            <div className="flex flex-wrap items-center gap-gutter-sm">
              <h1 className="font-headline text-headline-md text-on-surface">
                {stationName}
                {city && !stationName.toLowerCase().includes(city.toLowerCase())
                  ? `, ${city}`
                  : ''}{' '}
                — Final Brief
              </h1>

              {peakPm25 !== null && (
                <span
                  role="status"
                  className={`inline-flex items-center rounded-sm px-gutter-sm py-0.5 ${severityBadgeClasses(
                    severity,
                  )}`}
                >
                  <span className="font-label text-label-sm tabular-nums">
                    PM2.5 at {Math.round(peakPm25)} µg/m³
                  </span>
                </span>
              )}

              <span className="inline-flex items-center rounded-sm bg-pivot-container px-gutter-sm py-0.5 text-on-pivot-container">
                <span className="font-label text-label-sm tabular-nums">
                  {confidencePct}% Confidence
                </span>
              </span>

              <span
                data-testid="brief-provenance-badge"
                className={`inline-flex items-center gap-1 rounded-sm px-gutter-sm py-0.5 font-label text-label-sm ${
                  isCurated
                    ? 'bg-severity-normal-container text-on-severity-normal-container'
                    : 'border border-outline-variant bg-surface-container text-on-surface-variant'
                }`}
              >
                <span className="material-symbols-outlined text-[14px]" aria-hidden="true">
                  {isCurated ? 'verified' : 'auto_awesome'}
                </span>
                <span>{isCurated ? 'Curated' : 'Agent-Inferred'}</span>
              </span>
            </div>

            <p className="font-body text-body-md text-on-surface-variant tabular-nums">
              {formatReadableIstDateTime(anchorTs)} · {dossier.citations.length} source
              {dossier.citations.length === 1 ? '' : 's'} verified · Ready for local agency handoff
            </p>
          </div>

          {/* Action Buttons: Pin to Casebook | Copy Summary | Download .md | Print / PDF */}
          <div className="flex flex-wrap items-center gap-gutter-sm">
            <button
              type="button"
              data-testid="pin-casebook-btn"
              disabled={isCurated || isPinning}
              onClick={() => {
                void onPinToCasebook();
              }}
              className={`inline-flex items-center gap-1.5 rounded-sm border px-gutter-md py-gutter-xs font-label text-label-lg transition-colors duration-state-change ${
                isCurated
                  ? 'cursor-default border-outline-variant bg-severity-normal-container text-on-severity-normal-container'
                  : 'border-outline-variant bg-surface-container text-on-surface hover:bg-surface-container-high disabled:opacity-60'
              }`}
            >
              <span className="material-symbols-outlined text-[17px]" aria-hidden="true">
                {isCurated ? 'bookmark_added' : 'bookmark_add'}
              </span>
              <span>
                {isCurated
                  ? `Pinned${pinnedPrecedentId ? ` (${pinnedPrecedentId.slice(0, 10)})` : ''}`
                  : isPinning
                    ? 'Pinning…'
                    : 'Pin to Casebook'}
              </span>
            </button>

            <button
              type="button"
              data-testid="copy-summary-btn"
              onClick={() => {
                void handleCopySummary();
              }}
              className="inline-flex items-center gap-1.5 rounded-sm border border-outline-variant bg-surface-container px-gutter-md py-gutter-xs font-label text-label-lg text-on-surface transition-colors duration-state-change hover:bg-surface-container-high"
            >
              <span className="material-symbols-outlined text-[17px]" aria-hidden="true">
                {copiedFeedback ? 'check' : 'content_copy'}
              </span>
              <span>{copiedFeedback ? 'Copied to Clipboard' : 'Copy Summary'}</span>
            </button>

            <a
              href={mdExportHref}
              download={`vayudrishti_brief_${investigationId}.md`}
              data-testid="export-md-link"
              className="inline-flex items-center gap-1.5 rounded-sm border border-outline-variant bg-surface-container px-gutter-md py-gutter-xs font-label text-label-lg text-on-surface no-underline transition-colors duration-state-change hover:bg-surface-container-high"
            >
              <span className="material-symbols-outlined text-[17px]" aria-hidden="true">
                download
              </span>
              <span>Download .md</span>
            </a>

            <button
              type="button"
              data-testid="export-pdf-btn"
              onClick={() => {
                if (typeof window !== 'undefined' && typeof window.print === 'function') {
                  window.print();
                }
              }}
              className="inline-flex items-center gap-1.5 rounded-sm bg-primary px-gutter-md py-gutter-xs font-label text-label-lg text-on-primary transition-colors duration-state-change hover:bg-primary-container"
            >
              <span className="material-symbols-outlined text-[17px]" aria-hidden="true">
                print
              </span>
              <span>Print / PDF</span>
            </button>
          </div>
        </section>

        {/* 2-Column Final Brief & Agency Handoff (7 cols + 5 cols) */}
        <div className="grid grid-cols-1 items-start gap-gutter-xl lg:grid-cols-12">
          {/* LEFT (7 cols): Primary Finding, 4 Key Measurements, Baseline Chart, Sources, Precedents, Open Questions */}
          <section className="flex flex-col gap-gutter-lg rounded border border-outline-variant bg-surface-container-lowest p-gutter-xl lg:col-span-7">
            {/* 1. Primary Finding Headline & Plain-Language Summary */}
            <div className="print-avoid-break flex flex-col gap-gutter-xs">
              <span className="font-label text-label-sm uppercase tracking-wider text-primary">
                PRIMARY FINDING · {HYPOTHESIS_META[dossier.dominant_hypothesis]?.shortLabel}
              </span>
              <h2 className="font-kannada-safe font-headline text-headline-md text-on-surface">
                {dossier.headline_conclusion}
              </h2>

              <div className="font-kannada-safe mt-1 font-body text-body-lg text-pretty text-on-surface">
                <ReactMarkdown
                  remarkPlugins={[remarkGfm]}
                  components={{
                    p: ({ children }) => <p className="mb-2.5 last:mb-0">{children}</p>,
                    ul: ({ children }) => (
                      <ul className="mb-2.5 list-disc space-y-1 pl-5">{children}</ul>
                    ),
                    ol: ({ children }) => (
                      <ol className="mb-2.5 list-decimal space-y-1 pl-5">{children}</ol>
                    ),
                    a: ({ href, children }) => {
                      if (href?.startsWith('#citation-')) {
                        const cid = href.replace('#citation-', '');
                        return (
                          <a
                            href={href}
                            onClick={() => setHighlightedCitationId(cid)}
                            className="mx-0.5 inline-flex items-center rounded-sm bg-pivot-container px-1.5 py-0.2 font-mono text-mono-sm font-semibold text-on-pivot-container no-underline hover:underline"
                          >
                            {children}
                          </a>
                        );
                      }
                      return (
                        <a
                          href={href}
                          target="_blank"
                          rel="noopener noreferrer"
                          className="print-citation-link text-primary underline"
                        >
                          {children}
                        </a>
                      );
                    },
                  }}
                >
                  {enrichedMarkdown}
                </ReactMarkdown>
              </div>
            </div>

            {/* 2. 4 Key Measurements Strip */}
            <div className="print-avoid-break grid grid-cols-2 gap-gutter-md sm:grid-cols-4">
              <div className="print-surface flex flex-col gap-gutter-xs rounded-sm border border-outline-variant bg-surface-container-low p-gutter-md">
                <span className="font-label text-label-sm text-on-surface-variant">PM2.5 Peak</span>
                <span className="font-mono text-title-md text-severity-extreme tabular-nums">
                  {peakPm25 !== null ? `${Math.round(peakPm25)} µg/m³` : 'No Data'}
                </span>
                <span className="font-label text-label-sm text-on-surface-variant tabular-nums">
                  {naaqsMultiple !== null
                    ? `${naaqsMultiple}× NAAQS 60 µg/m³ limit`
                    : 'NAAQS 60 µg/m³ limit'}
                </span>
              </div>

              <div className="print-surface flex flex-col gap-gutter-xs rounded-sm border border-outline-variant bg-surface-container-low p-gutter-md">
                <span className="font-label text-label-sm text-on-surface-variant">
                  Fine Smoke Share
                </span>
                <span className="font-mono text-title-md text-on-surface tabular-nums">
                  {fineSharePct !== null ? `${fineSharePct}%` : '—'}
                </span>
                <span className="font-label text-label-sm text-on-surface-variant">
                  PM2.5 / PM10
                </span>
              </div>

              <div className="print-surface flex flex-col gap-gutter-xs rounded-sm border border-outline-variant bg-surface-container-low p-gutter-md">
                <span className="font-label text-label-sm text-on-surface-variant">
                  Wind &amp; Lid
                </span>
                <span className="font-mono text-title-md text-on-surface tabular-nums">
                  {windSpeed !== null ? `${windSpeed.toFixed(1)} m/s` : '—'}
                </span>
                <span className="font-label text-label-sm text-on-surface-variant tabular-nums">
                  {windSpeed !== null && windSpeed < 1.0
                    ? 'Calm'
                    : degToCardinal(windDirDeg) || 'Var'}{' '}
                  · {blhMeters !== null ? `${Math.round(blhMeters)} m BLH` : 'BLH N/A'}
                </span>
              </div>

              <div className="print-surface flex flex-col gap-gutter-xs rounded-sm border border-outline-variant bg-surface-container-low p-gutter-md">
                <span className="font-label text-label-sm text-on-surface-variant">
                  Nearby Monitors
                </span>
                <span className="font-mono text-title-md text-on-surface tabular-nums">
                  {neighbors.length > 0
                    ? `${spikingNeighbors.length} / ${neighbors.length}`
                    : nearestKm !== null
                      ? `${Math.round(nearestKm)} km`
                      : 'Isolated'}
                </span>
                <span className="font-label text-label-sm text-on-surface-variant tabular-nums">
                  {neighbors.length > 0
                    ? spikingNeighbors.length > 0
                      ? 'Spiking nearby'
                      : 'Clean nearby'
                    : 'Nearest active monitor'}
                </span>
              </div>
            </div>

            {/* 3. Spike vs. Normal Baseline Trajectory */}
            <div className="print-avoid-break flex flex-col gap-gutter-xs">
              <div className="flex flex-wrap items-center justify-between gap-gutter-sm">
                <h3 className="font-title text-title-md text-on-surface">
                  Spike vs. Normal Baseline
                </h3>
                <div className="flex items-center gap-gutter-md font-label text-label-sm">
                  <span className="inline-flex items-center gap-1.5 text-severity-extreme">
                    <span className="inline-block h-0.5 w-3 bg-severity-extreme" aria-hidden="true" />
                    <span>Observed PM2.5</span>
                  </span>
                  <span className="inline-flex items-center gap-1.5 text-on-surface-variant">
                    <span
                      className="inline-block h-0.5 w-3 border-t-2 border-dashed border-outline"
                      aria-hidden="true"
                    />
                    <span>Seasonal Normal</span>
                  </span>
                </div>
              </div>

              <SpikeVsBaselineChart points={baselineCurve} />
            </div>

            {/* 4. Verified Evidence & Sources (2-col Clickable Bilingual Grid) */}
            <div className="flex flex-col gap-gutter-sm">
              <h3 className="font-title text-title-md text-on-surface tabular-nums">
                Verified Evidence &amp; Sources ({dossier.citations.length})
              </h3>
              {dossier.citations.length === 0 ? (
                <p className="rounded-sm border border-outline-variant bg-surface-container-low p-gutter-md font-body text-body-md text-on-surface-variant">
                  Assessment derived from direct station physics; no external reports matched this
                  window.
                </p>
              ) : (
                <div className="grid grid-cols-1 gap-gutter-sm sm:grid-cols-2">
                  {dossier.citations.map((cit) => {
                    const isExternal =
                      cit.url.startsWith('http://') || cit.url.startsWith('https://');
                    const isHighlighted = highlightedCitationId === cit.citation_id;

                    return (
                      <article
                        key={cit.citation_id}
                        id={`citation-${cit.citation_id}`}
                        data-testid={`citation-item-${cit.citation_id}`}
                        className={`print-avoid-break print-surface flex flex-col gap-gutter-xs rounded-sm border p-gutter-md transition-colors duration-state-change ${
                          isHighlighted
                            ? 'border-primary bg-pivot-container/50'
                            : 'border-outline-variant bg-surface-container-low'
                        }`}
                      >
                        <div className="flex items-center justify-between gap-gutter-xs">
                          <div className="flex items-center gap-1.5">
                            <span className="font-mono text-mono-sm font-semibold text-primary">
                              [{cit.citation_id}]
                            </span>
                            <span className="rounded-sm border border-outline-variant bg-surface-container-lowest px-1.5 py-0.5 font-label text-[11px] text-on-surface-variant">
                              {cit.language === 'kn' ? 'ಕನ್ನಡ' : cit.language.toUpperCase()}
                            </span>
                            {cit.source_type === 'youtube_video' && (
                              <span className="inline-flex items-center gap-0.5 rounded-sm bg-severity-extreme-container px-1.5 py-0.5 font-label text-[11px] text-on-severity-extreme-container">
                                <span
                                  className="material-symbols-outlined text-[12px]"
                                  aria-hidden="true"
                                >
                                  smart_display
                                </span>
                                <span>Video</span>
                              </span>
                            )}
                          </div>
                          <span className="font-mono text-mono-sm text-on-surface-variant tabular-nums">
                            {formatIstShortClock(cit.published_at)}
                          </span>
                        </div>

                        {isExternal ? (
                          <a
                            href={cit.url}
                            target="_blank"
                            rel="noopener noreferrer"
                            className="print-citation-link font-kannada-safe inline-flex items-center gap-1 font-label text-label-lg text-primary hover:underline"
                          >
                            <span>{cit.title}</span>
                            <span
                              className="material-symbols-outlined no-print shrink-0 text-[14px]"
                              aria-hidden="true"
                            >
                              open_in_new
                            </span>
                          </a>
                        ) : (
                          <div className="font-kannada-safe font-label text-label-lg text-on-surface">
                            {cit.title}
                          </div>
                        )}

                        <p className="font-kannada-safe font-body text-body-md text-on-surface-variant">
                          {cit.snippet}
                        </p>
                      </article>
                    );
                  })}
                </div>
              )}
            </div>

            {/* 5. Similar Past Episodes */}
            {matchedPrecedents.length > 0 && (
              <div className="print-avoid-break flex flex-col gap-gutter-sm">
                <h3 className="font-title text-title-md text-on-surface">
                  Similar Past Episodes ({matchedPrecedents.length})
                </h3>
                <div className="grid grid-cols-1 gap-gutter-sm sm:grid-cols-2">
                  {matchedPrecedents.map((prec, idx) => {
                    const precTier =
                      prec.provenance_tier === 'curated' ? 'Curated' : 'Agent-Inferred';
                    const precStation = typeof prec.station_id === 'string' ? prec.station_id : '';
                    const precTs = typeof prec.episode_ts === 'string' ? prec.episode_ts : '';
                    return (
                      <div
                        key={String(prec.precedent_id ?? idx)}
                        className="print-surface flex flex-col justify-between gap-gutter-xs rounded-sm border border-outline-variant bg-surface-container-low p-gutter-md"
                      >
                        <div>
                          <div className="flex items-center justify-between gap-gutter-xs">
                            <span
                              className={`rounded-sm px-1.5 py-0.5 font-label text-[11px] ${
                                precTier === 'Curated'
                                  ? 'bg-severity-normal-container text-on-severity-normal-container'
                                  : 'bg-pivot-container text-on-pivot-container'
                              }`}
                            >
                              {precTier}
                            </span>
                            {typeof prec.peak_value === 'number' && (
                              <span className="font-mono text-mono-sm text-on-surface-variant tabular-nums">
                                {Math.round(prec.peak_value)} µg/m³
                              </span>
                            )}
                          </div>
                          <div className="font-kannada-safe mt-1 font-label text-label-lg text-on-surface">
                            {String(prec.approximate_cause_title ?? 'Past Episode')}
                          </div>
                          {typeof prec.approximate_cause_summary === 'string' && (
                            <p className="font-kannada-safe mt-0.5 font-body text-body-md text-on-surface-variant">
                              {prec.approximate_cause_summary}
                            </p>
                          )}
                        </div>

                        {onInspectPrecedentDate && precStation && precTs && (
                          <div className="no-print flex justify-end pt-1">
                            <button
                              type="button"
                              onClick={() => onInspectPrecedentDate(precStation, precTs)}
                              className="inline-flex items-center gap-1 rounded-sm border border-outline-variant bg-surface-container px-gutter-sm py-0.5 font-label text-label-sm text-primary hover:bg-surface-container-high"
                            >
                              <span
                                className="material-symbols-outlined text-[14px]"
                                aria-hidden="true"
                              >
                                history
                              </span>
                              <span>Inspect Date</span>
                            </button>
                          </div>
                        )}
                      </div>
                    );
                  })}
                </div>
              </div>
            )}

            {/* 6. Open Questions & Field Checks Needed */}
            <div
              data-testid="open-questions-panel"
              className="print-avoid-break print-surface flex flex-col gap-gutter-xs rounded-sm border border-outline-variant bg-surface-container-low p-gutter-md"
            >
              <div className="flex items-center gap-gutter-xs">
                <span
                  className="material-symbols-outlined text-[18px] text-severity-moderate"
                  aria-hidden="true"
                >
                  help
                </span>
                <h3 className="font-title text-title-md text-on-surface">
                  Open Questions &amp; Field Checks Needed
                </h3>
              </div>

              {dossier.unresolved_questions.length === 0 ? (
                <p className="font-body text-body-md text-on-surface-variant">
                  No open telemetry gaps flagged; verify source corridor on routine patrol.
                </p>
              ) : (
                <ul className="list-disc space-y-1 pl-5 font-body text-body-md text-on-surface">
                  {dossier.unresolved_questions.map((q, idx) => (
                    <li key={idx} className="font-kannada-safe">
                      {q}
                    </li>
                  ))}
                </ul>
              )}

              {dossier.tool_warnings && dossier.tool_warnings.length > 0 && (
                <div className="mt-gutter-xs border-t border-outline-variant pt-gutter-xs">
                  <span className="font-label text-label-sm text-severity-moderate">
                    Feed &amp; Source Notes:
                  </span>
                  <ul className="mt-0.5 list-disc space-y-0.5 pl-5 font-body text-body-md text-on-surface-variant">
                    {dossier.tool_warnings.map((w, idx) => (
                      <li key={idx}>{w}</li>
                    ))}
                  </ul>
                </div>
              )}
            </div>
          </section>

          {/* RIGHT (5 cols): Verified Authorities, Action Cards & Cited Handoff Note */}
          <aside
            data-testid="authority-handoff-card"
            className="print-avoid-break print-surface flex flex-col gap-gutter-lg rounded border border-outline-variant bg-surface-container-lowest p-gutter-xl lg:col-span-5"
          >
            <div>
              <div className="flex items-center justify-between gap-gutter-sm">
                <span className="font-label text-label-sm uppercase tracking-wider text-on-surface-variant">
                  VERIFIED AUTHORITIES
                </span>
                <span className="rounded-sm bg-severity-normal-container px-gutter-sm py-0.5 font-label text-label-sm text-on-severity-normal-container">
                  Jurisdiction Verified
                </span>
              </div>
              <h2 className="mt-1 font-title text-title-md text-on-surface">{authorityTitle}</h2>
              <p className="mt-1 font-body text-body-md text-on-surface-variant">
                {dossier.authority_recommendation.rationale}
              </p>
            </div>

            {/* Recommended Action Cards: Immediate / Verify / Monitor */}
            <div className="flex flex-col gap-gutter-sm">
              {dossier.authority_recommendation.recommended_actions.map((actionText, idx) => {
                const priorityLabel = idx === 0 ? 'Immediate' : idx === 1 ? 'Verify' : 'Monitor';
                const priorityClass =
                  idx === 0
                    ? 'bg-severity-extreme-container text-on-severity-extreme-container'
                    : idx === 1
                      ? 'bg-severity-high-container text-on-severity-high-container'
                      : 'bg-surface-container text-on-surface-variant';

                return (
                  <div
                    key={idx}
                    className="print-surface flex flex-col gap-gutter-xs rounded-sm border border-outline-variant bg-surface-container-low p-gutter-md"
                  >
                    <div className="flex items-center justify-between gap-gutter-sm">
                      <span className="font-label text-label-lg text-on-surface">
                        {idx + 1}. {authorityShort}
                      </span>
                      <span className={`rounded-sm px-gutter-sm py-0.5 font-label text-label-sm ${priorityClass}`}>
                        {priorityLabel}
                      </span>
                    </div>
                    <p className="font-kannada-safe font-body text-body-md text-on-surface-variant">
                      {actionText}
                    </p>
                  </div>
                );
              })}
            </div>

            {/* Editable Cited Handoff Note Form wired to POST /api/investigations/{id}/handoff */}
            <div className="flex flex-col gap-gutter-sm border-t border-outline-variant pt-gutter-sm">
              <div className="flex items-center justify-between gap-gutter-sm">
                <label
                  htmlFor="dispatch-note"
                  className="font-label text-label-lg text-on-surface"
                >
                  Handoff Note (Citations Included)
                </label>
                <span className="font-mono text-mono-sm text-primary">{citationSpanLabel}</span>
              </div>

              <textarea
                id="dispatch-note"
                data-testid="handoff-note-textarea"
                rows={4}
                value={handoffNote}
                onChange={(e) => setHandoffNote(e.target.value)}
                className="font-kannada-safe w-full rounded-sm border border-outline-variant bg-surface-container-low px-gutter-md py-gutter-sm font-body text-body-md text-on-surface focus:border-primary focus:outline-none"
              />

              {handoffError && (
                <p role="alert" className="font-body text-body-md text-error">
                  {handoffError}
                </p>
              )}

              <div className="no-print flex flex-wrap items-center justify-between gap-gutter-sm">
                <span
                  data-testid="handoff-dispatch-status"
                  className={`font-label text-label-sm ${
                    dispatchedAt ? 'text-severity-normal' : 'text-on-surface-variant'
                  }`}
                >
                  {dispatchedAt
                    ? `Logged for ${authorityShort} · ${formatIstShortClock(dispatchedAt)}`
                    : 'Not yet logged'}
                </span>

                <button
                  type="button"
                  data-testid="handoff-submit-btn"
                  disabled={isSavingHandoff || !handoffNote.trim()}
                  onClick={() => {
                    void handleDispatchHandoff();
                  }}
                  className={`inline-flex items-center justify-center gap-gutter-sm rounded-sm px-gutter-lg py-gutter-sm font-label text-label-lg transition-colors duration-state-change disabled:opacity-60 ${
                    dispatchedAt
                      ? 'bg-severity-normal text-white hover:opacity-95'
                      : 'bg-primary text-on-primary hover:bg-primary-container'
                  }`}
                >
                  <span className="material-symbols-outlined text-[18px]" aria-hidden="true">
                    {dispatchedAt ? 'check_circle' : 'send'}
                  </span>
                  <span>
                    {isSavingHandoff
                      ? 'Saving…'
                      : dispatchedAt
                        ? 'Update Handoff Note'
                        : `Send to ${authorityShort}`}
                  </span>
                </button>
              </div>
            </div>
          </aside>
        </div>
      </div>
    </main>
  );
};

export default FinalBriefView;
