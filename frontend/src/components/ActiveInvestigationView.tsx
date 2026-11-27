import React, { useEffect, useMemo, useState } from 'react';
import type {
  StreamConnectionState,
  ThinkingTurn,
} from '../hooks/useInvestigationStream';
import {
  HYPOTHESIS_META,
  HYPOTHESIS_ORDER,
  type CitationItem,
  type DirectionPivotPayload,
  type HypothesisCheckpointSnapshot,
  type HypothesisEvaluation,
  type HypothesisId,
  type HypothesisScoresPayload,
  type InvestigationDossier,
  type OperatingMode,
  type ResearchStepPayload,
  type RunErrorPayload,
  type RunStartedPayload,
  type SeverityLevel,
  type StructuredThoughtStep,
} from '../types/api';
import { formatReadableIstDateTime } from './HistoryScrubberBar';

type InvestigationTab = 1 | 2 | 3 | 'thought';

function normalizeProbabilityPct(raw: number | undefined): number {
  if (raw === undefined || Number.isNaN(raw)) return 0;
  // Support both 0..1 calibrated probabilities and 0..100 percentages seamlessly
  const scaled = raw <= 1.01 ? raw * 100 : raw;
  return Math.max(0, Math.min(100, Math.round(scaled)));
}

function normalizeProbMap(
  probs: Partial<Record<HypothesisId, number>> | undefined,
): Record<HypothesisId, number> {
  const values = HYPOTHESIS_ORDER.map((id) => probs?.[id] ?? 0);
  const maxVal = Math.max(...values, 0);
  const isUnitScale = maxVal <= 1.01;
  const out = {} as Record<HypothesisId, number>;
  for (const id of HYPOTHESIS_ORDER) {
    const v = probs?.[id] ?? 0;
    out[id] = Math.max(0, Math.min(100, Math.round(isUnitScale ? v * 100 : v)));
  }
  return out;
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

function inferSeverityFromPm25(pm25: number | null | undefined): SeverityLevel {
  if (pm25 === null || pm25 === undefined) return 'normal';
  if (pm25 >= 180) return 'extreme';
  if (pm25 >= 110) return 'high';
  if (pm25 >= 60) return 'moderate';
  return 'normal';
}

function formatSourceTypeLabel(sourceType: CitationItem['source_type']): string {
  switch (sourceType) {
    case 'telemetry':
      return 'Station Telemetry';
    case 'weather':
      return 'Meteorology & Wind';
    case 'precedent':
      return 'Historical Casebook';
    case 'youtube_video':
      return 'YouTube Video';
    case 'civic_notice':
      return 'Civic Notice';
    case 'rss':
      return 'Regional Bulletin';
    case 'news':
      return 'Local News';
    case 'blog':
      return 'Local Report';
    case 'grounded_search':
    default:
      return 'Web Report';
  }
}

function formatIstClock(iso: string | null | undefined): string {
  if (!iso) return '';
  const ms = Date.parse(iso);
  if (Number.isNaN(ms)) return iso;
  const ist = new Date(ms + (5 * 60 + 30) * 60_000);
  const hh = String(ist.getUTCHours()).padStart(2, '0');
  const mm = String(ist.getUTCMinutes()).padStart(2, '0');
  return `${hh}:${mm} IST`;
}

interface ResolvedStepView {
  stepIndex: 1 | 2 | 3;
  label: string;
  available: boolean;
  pctByHyp: Record<HypothesisId, number>;
  deltaTextByHyp: Record<HypothesisId, string>;
  deltaNumByHyp: Record<HypothesisId, number>;
  pivotTriggered: boolean;
}

function deriveCheckpointViews(
  dossier: InvestigationDossier | null,
  scoreHistory: HypothesisScoresPayload[],
  latestScores: HypothesisScoresPayload | null,
  pivots: DirectionPivotPayload[],
): Record<1 | 2 | 3, ResolvedStepView> {
  const emptyPct = normalizeProbMap(undefined);
  const baseLabels: Record<1 | 2 | 3, string> = {
    1: '1. Initial',
    2: '2. Wind Check',
    3: '3. Final',
  };

  // 1. Prefer canonical backend `dossier.checkpoint_history` when available
  if (dossier?.checkpoint_history && dossier.checkpoint_history.length > 0) {
    const sorted = [...dossier.checkpoint_history].sort((a, b) => a.step_index - b.step_index);
    const byStep = new Map<number, HypothesisCheckpointSnapshot>();
    sorted.forEach((snap, idx) => {
      const slot = snap.step_index >= 1 && snap.step_index <= 3 ? snap.step_index : idx + 1;
      byStep.set(slot, snap);
    });

    const out = {} as Record<1 | 2 | 3, ResolvedStepView>;
    let prevPct: Record<HypothesisId, number> | null = null;

    for (const stepIdx of [1, 2, 3] as const) {
      const snap = byStep.get(stepIdx) ?? sorted[Math.min(stepIdx - 1, sorted.length - 1)];
      const pctByHyp = normalizeProbMap(snap?.probabilities);
      const deltaTextByHyp = {} as Record<HypothesisId, string>;
      const deltaNumByHyp = {} as Record<HypothesisId, number>;

      for (const id of HYPOTHESIS_ORDER) {
        if (stepIdx === 1) {
          deltaNumByHyp[id] = 0;
          deltaTextByHyp[id] = 'Base';
        } else {
          const explicitDelta = snap?.deltas_pct?.[id];
          const computedDelta =
            typeof explicitDelta === 'number'
              ? Math.round(explicitDelta)
              : pctByHyp[id] - (prevPct?.[id] ?? pctByHyp[id]);
          deltaNumByHyp[id] = computedDelta;
          deltaTextByHyp[id] =
            computedDelta > 0 ? `+${computedDelta}%` : `${computedDelta}%`;
        }
      }

      out[stepIdx] = {
        stepIndex: stepIdx,
        label: snap?.short_label || baseLabels[stepIdx],
        available: Boolean(snap),
        pctByHyp,
        deltaTextByHyp,
        deltaNumByHyp,
        pivotTriggered:
          Boolean(snap?.pivot_triggered) || (stepIdx >= 2 && pivots.length > 0),
      };
      prevPct = pctByHyp;
    }

    return out;
  }

  // 2. Live SSE `scoreHistory` / `latestScores` / `dossier.hypotheses` progression
  const findByCheckpoint = (names: string[]) =>
    scoreHistory.find((s) => names.some((n) => s.checkpoint.toLowerCase().includes(n)));

  const s1 = findByCheckpoint(['measurement', 'initial', 'step_1']) ?? scoreHistory[0] ?? null;
  const s2 =
    findByCheckpoint(['spatial', 'wind', 'step_2']) ??
    (scoreHistory.length >= 2 ? scoreHistory[1] : null);
  const s3 =
    findByCheckpoint(['final', 'synthesis', 'corroboration', 'step_3']) ??
    (scoreHistory.length >= 3 ? scoreHistory[scoreHistory.length - 1] : null);

  const dossierFinalMap: Partial<Record<HypothesisId, number>> | undefined = dossier?.hypotheses
    ? Object.fromEntries(
        dossier.hypotheses.map((h) => [h.hypothesis_id, h.probability]),
      )
    : undefined;

  const rawMaps: Record<1 | 2 | 3, Partial<Record<HypothesisId, number>> | undefined> = {
    1: s1?.probabilities ?? latestScores?.probabilities ?? dossierFinalMap,
    2: s2?.probabilities ?? s1?.probabilities ?? latestScores?.probabilities ?? dossierFinalMap,
    3:
      dossierFinalMap ??
      s3?.probabilities ??
      latestScores?.probabilities ??
      s2?.probabilities ??
      s1?.probabilities,
  };

  const availFlags: Record<1 | 2 | 3, boolean> = {
    1: Boolean(s1 || latestScores || dossierFinalMap),
    2: Boolean(s2 || dossierFinalMap),
    3: Boolean(dossierFinalMap || s3),
  };

  const out = {} as Record<1 | 2 | 3, ResolvedStepView>;
  let prevPct: Record<HypothesisId, number> = emptyPct;

  for (const stepIdx of [1, 2, 3] as const) {
    const pctByHyp = normalizeProbMap(rawMaps[stepIdx]);
    const deltaTextByHyp = {} as Record<HypothesisId, string>;
    const deltaNumByHyp = {} as Record<HypothesisId, number>;

    for (const id of HYPOTHESIS_ORDER) {
      if (stepIdx === 1) {
        deltaNumByHyp[id] = 0;
        deltaTextByHyp[id] = 'Base';
      } else {
        const diff = pctByHyp[id] - prevPct[id];
        deltaNumByHyp[id] = diff;
        deltaTextByHyp[id] = diff > 0 ? `+${diff}%` : `${diff}%`;
      }
    }

    out[stepIdx] = {
      stepIndex: stepIdx,
      label: baseLabels[stepIdx],
      available: availFlags[stepIdx],
      pctByHyp,
      deltaTextByHyp,
      deltaNumByHyp,
      pivotTriggered: stepIdx >= 2 && pivots.length > 0,
    };
    prevPct = pctByHyp;
  }

  return out;
}

export interface ActiveInvestigationViewProps {
  stationName: string;
  city: string;
  authority: string;
  pm25: number | null;
  severity?: SeverityLevel;
  operatingMode: OperatingMode;
  anchorTs: string;
  connectionState: StreamConnectionState;
  runInfo: RunStartedPayload | null;
  thinkingTurns: ThinkingTurn[];
  researchSteps: ResearchStepPayload[];
  latestScores: HypothesisScoresPayload | null;
  scoreHistory: HypothesisScoresPayload[];
  pivots: DirectionPivotPayload[];
  dossier: InvestigationDossier | null;
  error: RunErrorPayload | null;
  onBackToMap: () => void;
  onOpenFinalBrief: () => void;
  onRetryInvestigation?: () => void;
}

export const ActiveInvestigationView: React.FC<ActiveInvestigationViewProps> = ({
  stationName,
  city,
  authority,
  pm25,
  severity,
  operatingMode,
  anchorTs,
  connectionState,
  runInfo,
  thinkingTurns,
  researchSteps,
  latestScores,
  scoreHistory,
  pivots,
  dossier,
  error,
  onBackToMap,
  onOpenFinalBrief,
  onRetryInvestigation,
}) => {
  const [selectedTab, setSelectedTab] = useState<InvestigationTab>(3);
  const [userPinnedTab, setUserPinnedTab] = useState<boolean>(false);

  const checkpointViews = useMemo(
    () => deriveCheckpointViews(dossier, scoreHistory, latestScores, pivots),
    [dossier, scoreHistory, latestScores, pivots],
  );

  // Follow live progress automatically until user clicks a specific tab
  useEffect(() => {
    if (userPinnedTab) return;
    if (dossier || checkpointViews[3].available) {
      setSelectedTab(3);
    } else if (checkpointViews[2].available) {
      setSelectedTab(2);
    } else {
      setSelectedTab(1);
    }
  }, [dossier, checkpointViews, userPinnedTab]);

  const effectiveMode = runInfo?.operating_mode ?? operatingMode;
  const effectiveAnchorTs = runInfo?.anchor_ts ?? anchorTs;

  const resolvedPm25 =
    pm25 ??
    (typeof dossier?.measurement_summary?.pm25_at_anchor === 'number'
      ? dossier.measurement_summary.pm25_at_anchor
      : typeof dossier?.measurement_summary?.peak_pm25 === 'number'
        ? dossier.measurement_summary.peak_pm25
        : null);

  const resolvedSeverity = severity ?? inferSeverityFromPm25(resolvedPm25);
  const isStreaming = connectionState === 'connecting' || connectionState === 'streaming';
  const isDossierReady = Boolean(dossier);

  const completedStepCount = useMemo(() => {
    if (dossier) return Math.max(3, researchSteps.filter((s) => s.status === 'completed').length);
    return researchSteps.filter((s) => s.status === 'completed').length;
  }, [dossier, researchSteps]);

  const totalCheckTarget = Math.max(3, researchSteps.length || 3);

  const activeStepView =
    selectedTab === 'thought' ? checkpointViews[3] : checkpointViews[selectedTab];

  const hypothesisMap = useMemo(() => {
    const map = new Map<HypothesisId, HypothesisEvaluation>();
    for (const h of dossier?.hypotheses ?? []) {
      map.set(h.hypothesis_id, h);
    }
    return map;
  }, [dossier?.hypotheses]);

  const orderedCauses = useMemo<HypothesisId[]>(() => {
    return [...HYPOTHESIS_ORDER].sort(
      (a, b) => (activeStepView.pctByHyp[b] ?? 0) - (activeStepView.pctByHyp[a] ?? 0),
    );
  }, [activeStepView]);

  const structuredThoughts: StructuredThoughtStep[] = useMemo(() => {
    if (dossier?.thought_steps && dossier.thought_steps.length > 0) {
      return dossier.thought_steps;
    }
    // Synthesize live structured cards from completed/running researchSteps while streaming
    return researchSteps.map((rs, idx) => ({
      step_number: idx + 1,
      question: rs.title,
      checked_summary: rs.summary,
      probability_update:
        rs.status === 'started'
          ? 'Checking live evidence…'
          : rs.citations_found > 0
            ? `${rs.citations_found} corroborating source${rs.citations_found === 1 ? '' : 's'} logged`
            : 'Check completed',
      citation_ids: [],
      phase: rs.phase,
    }));
  }, [dossier?.thought_steps, researchSteps]);

  const citations = dossier?.citations ?? [];
  const totalTemporalDropped = useMemo(
    () => researchSteps.reduce((acc, s) => acc + (s.temporal_dropped_count || 0), 0),
    [researchSteps],
  );

  const primaryPivot = pivots[pivots.length - 1] ?? null;
  const showPivotCallout =
    selectedTab !== 'thought' && Boolean(primaryPivot) && activeStepView.pivotTriggered;

  const handleSelectTab = (tab: InvestigationTab) => {
    setUserPinnedTab(true);
    setSelectedTab(tab);
  };

  return (
    <main className="flex-1 bg-surface-container-low p-gutter-lg">
      <div className="mx-auto flex max-w-[1440px] flex-col gap-gutter-lg">
        {/* Contextual Header: Back to Sensor Map + Station + Badges + Open Final Brief CTA */}
        <section className="flex flex-wrap items-center justify-between gap-gutter-md rounded border border-outline-variant bg-surface-container-lowest p-gutter-lg">
          <div className="flex flex-col gap-gutter-xs">
            <button
              type="button"
              onClick={onBackToMap}
              className="inline-flex items-center gap-gutter-xs self-start text-primary hover:underline"
            >
              <span className="material-symbols-outlined text-[16px]" aria-hidden="true">
                arrow_back
              </span>
              <span className="font-label text-label-lg">Back to Sensor Map</span>
            </button>

            <div className="flex flex-wrap items-center gap-gutter-sm">
              <h1 className="font-headline text-headline-md text-on-surface">
                {stationName}
                {city && !stationName.toLowerCase().includes(city.toLowerCase())
                  ? `, ${city}`
                  : ''}
              </h1>

              {effectiveMode !== 'live' && (
                <span
                  data-testid="investigation-history-badge"
                  className="inline-flex items-center gap-1 rounded-sm bg-pivot-container px-gutter-sm py-0.5 text-on-pivot-container"
                >
                  <span className="material-symbols-outlined text-[14px]" aria-hidden="true">
                    {effectiveMode === 'strict_replay' ? 'lock' : 'history'}
                  </span>
                  <span className="font-label text-label-sm">
                    {effectiveMode === 'strict_replay' ? 'Strict Replay [≤ T]' : 'Past Date'} ·{' '}
                    {formatReadableIstDateTime(effectiveAnchorTs)}
                  </span>
                </span>
              )}

              {resolvedPm25 !== null && (
                <span
                  role="status"
                  className={`inline-flex items-center rounded-sm px-gutter-sm py-0.5 ${severityBadgeClasses(
                    resolvedSeverity,
                  )}`}
                >
                  <span className="font-label text-label-sm tabular-nums">
                    PM2.5 at {Math.round(resolvedPm25)} µg/m³
                  </span>
                </span>
              )}

              {isStreaming && (
                <span
                  data-testid="streaming-pulse-badge"
                  className="inline-flex items-center gap-1.5 rounded-sm border border-outline-variant bg-surface-container px-gutter-sm py-0.5 font-label text-label-sm text-primary"
                >
                  <span className="h-2 w-2 animate-pulse rounded-full bg-primary" />
                  <span>Investigating Live…</span>
                </span>
              )}
            </div>

            <p className="font-body text-body-md text-on-surface-variant tabular-nums">
              {authority || 'Government Monitor'} · Incident time{' '}
              {formatIstClock(effectiveAnchorTs) || formatReadableIstDateTime(effectiveAnchorTs)} ·{' '}
              {isDossierReady
                ? `${completedStepCount} of ${completedStepCount} checks complete`
                : `${completedStepCount} of ${totalCheckTarget} checks complete`}
            </p>
          </div>

          <button
            type="button"
            data-testid="open-final-brief-btn"
            disabled={!isDossierReady}
            onClick={onOpenFinalBrief}
            className="inline-flex items-center justify-center gap-gutter-sm rounded-sm bg-primary px-gutter-lg py-gutter-sm text-on-primary transition-colors duration-state-change hover:bg-primary-container disabled:cursor-not-allowed disabled:opacity-55"
          >
            <span
              className={`material-symbols-outlined text-[18px] ${
                !isDossierReady && isStreaming ? 'animate-spin' : ''
              }`}
              aria-hidden="true"
            >
              {!isDossierReady && isStreaming ? 'progress_activity' : 'description'}
            </span>
            <span className="font-label text-label-lg">
              {isDossierReady ? 'Open Final Brief' : 'Preparing Final Brief…'}
            </span>
          </button>
        </section>

        {/* Honest Error Banner if Stream / Run Failed */}
        {error && (
          <section
            role="alert"
            data-testid="investigation-error-banner"
            className="flex flex-wrap items-center justify-between gap-gutter-md rounded border border-outline-variant bg-error-container p-gutter-md text-on-error-container"
          >
            <div className="flex items-start gap-gutter-sm">
              <span className="material-symbols-outlined text-[20px]" aria-hidden="true">
                error
              </span>
              <div>
                <div className="font-label text-label-lg">
                  Investigation could not complete ({error.code})
                </div>
                <p className="font-body text-body-md">{error.message}</p>
              </div>
            </div>

            {onRetryInvestigation && (
              <button
                type="button"
                onClick={onRetryInvestigation}
                className="inline-flex items-center gap-1 rounded-sm bg-primary px-gutter-md py-gutter-xs font-label text-label-sm text-on-primary"
              >
                <span className="material-symbols-outlined text-[15px]" aria-hidden="true">
                  refresh
                </span>
                <span>Retry</span>
              </button>
            )}
          </section>
        )}

        {/* 2-Column Investigation Workspace (7 cols + 5 cols) */}
        <div className="grid grid-cols-1 items-start gap-gutter-xl lg:grid-cols-12">
          {/* LEFT (7 cols): Competing Causes, Probabilities & Thought Process */}
          <section className="flex flex-col gap-gutter-lg rounded border border-outline-variant bg-surface-container-lowest p-gutter-xl lg:col-span-7">
            <div className="flex flex-wrap items-center justify-between gap-gutter-md">
              <div>
                <h2 className="font-title text-title-md text-on-surface">
                  {selectedTab === 'thought'
                    ? 'Agent Thought Process'
                    : 'Competing Causes & Probabilities'}
                </h2>
                <p className="font-body text-body-md text-on-surface-variant">
                  {selectedTab === 'thought'
                    ? 'Step-by-step questions, checks, and probability updates leading to the conclusion.'
                    : 'Switch steps to replay probability shifts, or open Thought Process to inspect the reasoning.'}
                </p>
              </div>

              {/* Unified Checkpoint & Thought Process Switcher */}
              <div
                role="tablist"
                aria-label="Investigation view"
                className="inline-flex flex-wrap items-center gap-gutter-xs rounded-sm bg-surface-container p-gutter-xs"
              >
                {([1, 2, 3] as const).map((stepNum) => {
                  const active = selectedTab === stepNum;
                  const stepMeta = checkpointViews[stepNum];
                  return (
                    <button
                      key={stepNum}
                      type="button"
                      role="tab"
                      data-testid={`cp-tab-${stepNum}`}
                      aria-selected={active}
                      onClick={() => handleSelectTab(stepNum)}
                      className={`rounded-sm px-gutter-sm py-1 font-label text-label-sm transition-colors duration-state-change ${
                        active
                          ? 'bg-surface-container-lowest text-primary shadow-sm'
                          : 'text-on-surface-variant hover:text-on-surface'
                      }`}
                    >
                      {stepMeta.label}
                    </button>
                  );
                })}

                <button
                  type="button"
                  role="tab"
                  data-testid="cp-tab-thought"
                  aria-selected={selectedTab === 'thought'}
                  onClick={() => handleSelectTab('thought')}
                  className={`inline-flex items-center gap-1 rounded-sm px-gutter-sm py-1 font-label text-label-sm transition-colors duration-state-change ${
                    selectedTab === 'thought'
                      ? 'bg-surface-container-lowest text-primary shadow-sm'
                      : 'text-on-surface-variant hover:text-on-surface'
                  }`}
                >
                  <span className="material-symbols-outlined text-[15px]" aria-hidden="true">
                    psychology
                  </span>
                  <span>Thought Process</span>
                </button>
              </div>
            </div>

            {selectedTab !== 'thought' ? (
              <div data-testid="causes-view" className="flex flex-col gap-gutter-lg">
                {/* Signature Moment: Agent Changed Direction Callout */}
                {showPivotCallout && primaryPivot && (
                  <div
                    data-testid="direction-pivot-callout"
                    className="flex flex-col gap-gutter-xs rounded-sm bg-pivot-container p-gutter-md text-on-pivot-container"
                  >
                    <div className="flex flex-wrap items-center justify-between gap-gutter-xs">
                      <div className="flex items-center gap-gutter-xs">
                        <span className="material-symbols-outlined text-[18px]" aria-hidden="true">
                          alt_route
                        </span>
                        <span className="font-label text-label-lg">
                          Agent Changed Direction ({HYPOTHESIS_META[primaryPivot.from_hypothesis]?.shortLabel ?? primaryPivot.from_hypothesis}{' '}
                          → {HYPOTHESIS_META[primaryPivot.to_hypothesis]?.shortLabel ?? primaryPivot.to_hypothesis})
                        </span>
                      </div>
                      <span className="font-mono text-mono-sm opacity-80">
                        Step {selectedTab}
                      </span>
                    </div>
                    <p className="font-kannada-safe font-body text-body-md text-pretty">
                      {primaryPivot.rationale}
                    </p>
                  </div>
                )}

                {/* 5 Canonical Competing Causes with Probability Bars & Shift Badges */}
                {!activeStepView.available && isStreaming ? (
                  <div className="flex items-center gap-gutter-sm rounded-sm border border-outline-variant bg-surface-container-low p-gutter-lg font-body text-body-md text-on-surface-variant">
                    <span
                      className="material-symbols-outlined animate-spin text-[18px] text-primary"
                      aria-hidden="true"
                    >
                      progress_activity
                    </span>
                    <span>Calibrating initial sensor &amp; weather probabilities…</span>
                  </div>
                ) : (
                  <div className="flex flex-col gap-gutter-md">
                    {orderedCauses.map((hypId, idx) => {
                      const meta = HYPOTHESIS_META[hypId];
                      const evalRow = hypothesisMap.get(hypId);
                      const pct = activeStepView.pctByHyp[hypId] ?? 0;
                      const deltaText = activeStepView.deltaTextByHyp[hypId] ?? 'Base';
                      const deltaNum = activeStepView.deltaNumByHyp[hypId] ?? 0;
                      const isLeading = idx === 0 && pct > 0;
                      const isRuledOut =
                        selectedTab === 3 &&
                        (evalRow?.status === 'ruled_out' || (pct <= 4 && deltaNum < 0));

                      const deltaBadgeClass =
                        deltaText === 'Base' || deltaNum === 0
                          ? 'bg-surface-container text-on-surface-variant'
                          : deltaNum > 0
                            ? 'bg-severity-normal-container text-on-severity-normal-container'
                            : deltaNum <= -15
                              ? 'bg-severity-extreme-container text-on-severity-extreme-container'
                              : 'bg-surface-container text-on-surface-variant';

                      const barColorClass = isLeading
                        ? 'bg-primary'
                        : pct >= 15
                          ? 'bg-severity-high'
                          : 'bg-outline';

                      const evidenceLine =
                        selectedTab === 3
                          ? evalRow?.supporting_evidence?.[0] ||
                            evalRow?.contradicting_evidence?.[0] ||
                            (isLeading ? meta.signature : '')
                          : isLeading
                            ? meta.signature
                            : '';

                      return (
                        <div key={hypId} data-testid={`cause-row-${hypId}`}>
                          <div className="mb-1 flex items-center justify-between gap-gutter-sm">
                            <span
                              className={
                                isLeading
                                  ? 'font-title text-title-md text-on-surface'
                                  : isRuledOut
                                    ? 'font-label text-label-lg text-on-surface-variant'
                                    : 'font-label text-label-lg text-on-surface'
                              }
                            >
                              {idx + 1}. {meta.label}
                              {isRuledOut ? ' (Ruled Out)' : ''}
                            </span>

                            <div className="flex shrink-0 items-center gap-gutter-xs">
                              <span
                                className={`rounded-sm px-1.5 py-0.5 font-mono text-mono-sm tabular-nums ${deltaBadgeClass}`}
                              >
                                {deltaText}
                              </span>
                              <span
                                className={`w-10 text-right font-mono tabular-nums ${
                                  isLeading
                                    ? 'text-mono-md text-primary'
                                    : 'text-mono-sm text-on-surface-variant'
                                }`}
                              >
                                {pct}%
                              </span>
                            </div>
                          </div>

                          <div
                            className={`w-full overflow-hidden rounded-full bg-surface-container ${
                              isLeading ? 'h-2.5' : 'h-2'
                            }`}
                          >
                            <div
                              className={`h-full ${barColorClass} transition-[width] duration-300`}
                              style={{ width: `${pct}%` }}
                            />
                          </div>

                          {evidenceLine && (
                            <p className="font-kannada-safe mt-1 font-body text-body-md text-on-surface-variant">
                              {evidenceLine}
                            </p>
                          )}
                        </div>
                      );
                    })}
                  </div>
                )}
              </div>
            ) : (
              /* Thought Process Tab: Structured Question -> Checked -> Update Cards + Live Stream */
              <div data-testid="thought-process-view" className="flex flex-col gap-gutter-md">
                {structuredThoughts.length === 0 && thinkingTurns.length === 0 ? (
                  <div className="rounded-sm border border-outline-variant bg-surface-container-low p-gutter-md font-body text-body-md text-on-surface-variant">
                    Waiting for agent checks and reasoning trace…
                  </div>
                ) : (
                  <div className="flex flex-col gap-gutter-sm">
                    {structuredThoughts.map((step) => (
                      <div
                        key={`thought-step-${step.step_number}-${step.question}`}
                        className="flex flex-col gap-gutter-xs rounded-sm border border-outline-variant bg-surface-container-low p-gutter-md"
                      >
                        <div className="flex flex-wrap items-center justify-between gap-gutter-sm">
                          <span className="font-label text-label-lg text-on-surface">
                            Step {step.step_number} · {step.question}
                          </span>
                          {step.citation_ids.length > 0 && (
                            <span className="rounded-sm bg-surface-container px-gutter-sm py-0.5 font-mono text-mono-sm text-primary">
                              {step.citation_ids.map((cid) => `[${cid}]`).join(' ')}
                            </span>
                          )}
                        </div>
                        <p className="font-kannada-safe font-body text-body-md text-on-surface-variant">
                          <strong className="text-on-surface">Checked:</strong>{' '}
                          {step.checked_summary}
                        </p>
                        {step.probability_update && (
                          <p className="font-label text-label-sm text-primary">
                            Update: {step.probability_update}
                          </p>
                        )}
                      </div>
                    ))}
                  </div>
                )}

                {/* Live Streaming Gemini Reasoning Text */}
                {thinkingTurns.length > 0 && (
                  <div className="flex flex-col gap-gutter-xs border-t border-outline-variant pt-gutter-md">
                    <div className="flex items-center justify-between">
                      <span className="font-label text-label-sm uppercase tracking-wider text-on-surface-variant">
                        Live Agent Reasoning Stream ({thinkingTurns.length}{' '}
                        {thinkingTurns.length === 1 ? 'turn' : 'turns'})
                      </span>
                      {isStreaming && (
                        <span className="font-mono text-mono-sm text-primary">Streaming…</span>
                      )}
                    </div>
                    {thinkingTurns.map((turn) => (
                      <div
                        key={turn.turn_index}
                        data-testid={`thinking-turn-${turn.turn_index}`}
                        className="rounded-sm border border-outline-variant bg-surface-container-low p-gutter-md"
                      >
                        <div className="mb-1 flex items-center justify-between font-mono text-mono-sm text-primary">
                          <span>Turn #{turn.turn_index}</span>
                          <span>{turn.is_complete ? 'Complete' : 'Streaming…'}</span>
                        </div>
                        <p className="font-kannada-safe whitespace-pre-wrap font-body text-body-md text-on-surface">
                          {turn.text}
                        </p>
                      </div>
                    ))}
                  </div>
                )}
              </div>
            )}
          </section>

          {/* RIGHT (5 cols): Sources Consulted */}
          <aside className="flex flex-col gap-gutter-md rounded border border-outline-variant bg-surface-container-lowest p-gutter-xl lg:col-span-5">
            <div className="flex items-center justify-between gap-gutter-sm">
              <div>
                <h2 className="font-title text-title-md text-on-surface tabular-nums">
                  Sources Consulted ({citations.length > 0 ? citations.length : researchSteps.length})
                </h2>
                <p className="font-body text-body-md text-on-surface-variant">
                  {effectiveMode === 'live'
                    ? 'Data feeds and reports queried to reach this conclusion.'
                    : 'Historical feeds and reports queried for this date & hour.'}
                </p>
              </div>
              <span className="font-mono text-mono-sm text-on-surface-variant tabular-nums">
                {formatIstClock(effectiveAnchorTs)}
              </span>
            </div>

            {/* Temporal Fence Gate Notice when Post-Cutoff Items Were Filtered */}
            {totalTemporalDropped > 0 && (
              <div
                data-testid="temporal-gate-notice"
                className="flex items-center gap-gutter-xs rounded-sm bg-pivot-container px-gutter-md py-gutter-xs font-label text-label-sm text-on-pivot-container tabular-nums"
              >
                <span className="material-symbols-outlined text-[15px]" aria-hidden="true">
                  lock_clock
                </span>
                <span>
                  {totalTemporalDropped} post-cutoff source
                  {totalTemporalDropped === 1 ? '' : 's'} filtered out by temporal fence
                </span>
              </div>
            )}

            {/* Citation Cards (when dossier ready) OR Live Research Step Feed Cards (while streaming) */}
            {citations.length > 0 ? (
              <div className="flex max-h-[560px] flex-col gap-gutter-sm overflow-y-auto pr-0.5">
                {citations.map((cit) => {
                  const isExternal =
                    cit.url.startsWith('http://') || cit.url.startsWith('https://');
                  const isVideo = cit.source_type === 'youtube_video';

                  return (
                    <article
                      key={cit.citation_id}
                      data-testid={`source-card-${cit.citation_id}`}
                      className="flex flex-col gap-gutter-xs rounded-sm border border-outline-variant bg-surface-container-low p-gutter-md"
                    >
                      <div className="flex flex-wrap items-center justify-between gap-gutter-xs">
                        <div className="flex flex-wrap items-center gap-1.5">
                          <span className="font-mono text-mono-sm font-semibold text-primary">
                            [{cit.citation_id}] {formatSourceTypeLabel(cit.source_type)}
                          </span>

                          <span className="rounded-sm border border-outline-variant bg-surface-container-lowest px-1.5 py-0.5 font-label text-[11px] text-on-surface-variant">
                            {cit.language === 'kn' ? 'ಕನ್ನಡ' : cit.language.toUpperCase()}
                          </span>

                          {isVideo && (
                            <span className="inline-flex items-center gap-0.5 rounded-sm bg-severity-extreme-container px-1.5 py-0.5 font-label text-[11px] text-on-severity-extreme-container">
                              <span
                                className="material-symbols-outlined text-[13px]"
                                aria-hidden="true"
                              >
                                smart_display
                              </span>
                              <span>Video</span>
                            </span>
                          )}
                        </div>

                        <span className="font-mono text-mono-sm text-on-surface-variant tabular-nums">
                          {formatIstClock(cit.published_at) || cit.published_at.slice(0, 10)}
                        </span>
                      </div>

                      <div>
                        {isExternal ? (
                          <a
                            href={cit.url}
                            target="_blank"
                            rel="noopener noreferrer"
                            className="font-kannada-safe inline-flex items-center gap-1 font-label text-label-lg text-primary hover:underline"
                          >
                            <span>{cit.title}</span>
                            <span
                              className="material-symbols-outlined shrink-0 text-[14px]"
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
                      </div>

                      <p className="font-kannada-safe font-body text-body-md text-on-surface-variant">
                        {cit.snippet}
                      </p>

                      {cit.spatial_relevance && (
                        <span className="font-mono text-mono-sm text-on-surface-variant">
                          {cit.spatial_relevance}
                        </span>
                      )}
                    </article>
                  );
                })}
              </div>
            ) : researchSteps.length > 0 ? (
              <div className="flex flex-col gap-gutter-sm">
                {researchSteps.map((step) => (
                  <article
                    key={step.step_id}
                    data-testid={`live-step-card-${step.step_id}`}
                    className="flex flex-col gap-gutter-xs rounded-sm border border-outline-variant bg-surface-container-low p-gutter-md"
                  >
                    <div className="flex flex-wrap items-center justify-between gap-gutter-xs">
                      <div className="flex flex-wrap items-center gap-1.5">
                        <span className="font-label text-label-lg text-primary">{step.title}</span>
                        {(step.language_scope ?? []).map((lang) => (
                          <span
                            key={lang}
                            className="rounded-sm border border-outline-variant bg-surface-container-lowest px-1.5 py-0.5 font-label text-[11px] text-on-surface-variant"
                          >
                            {lang === 'kn' ? 'ಕನ್ನಡ' : lang.toUpperCase()}
                          </span>
                        ))}
                        {step.phase === 'corroboration_youtube' && (
                          <span className="inline-flex items-center gap-0.5 rounded-sm bg-severity-extreme-container px-1.5 py-0.5 font-label text-[11px] text-on-severity-extreme-container">
                            <span
                              className="material-symbols-outlined text-[13px]"
                              aria-hidden="true"
                            >
                              smart_display
                            </span>
                            <span>Video</span>
                          </span>
                        )}
                      </div>

                      <div className="flex items-center gap-1.5 font-mono text-mono-sm text-on-surface-variant tabular-nums">
                        {step.citations_found > 0 && <span>+{step.citations_found}</span>}
                        {step.temporal_dropped_count > 0 && (
                          <span>({step.temporal_dropped_count} gated)</span>
                        )}
                        <span
                          className={`material-symbols-outlined text-[16px] ${
                            step.status === 'started'
                              ? 'animate-spin text-primary'
                              : step.status === 'warning'
                                ? 'text-severity-moderate'
                                : 'text-severity-normal'
                          }`}
                          aria-hidden="true"
                        >
                          {step.status === 'started'
                            ? 'progress_activity'
                            : step.status === 'warning'
                              ? 'warning'
                              : 'check_circle'}
                        </span>
                      </div>
                    </div>
                    <p className="font-kannada-safe font-body text-body-md text-on-surface-variant">
                      {step.summary}
                    </p>
                  </article>
                ))}
              </div>
            ) : (
              <div className="rounded-sm border border-outline-variant bg-surface-container-low p-gutter-md font-body text-body-md text-on-surface-variant">
                Querying station telemetry, wind mixing layer, and local reports…
              </div>
            )}
          </aside>
        </div>

        {/* Ensure normalizeProbabilityPct is exercised cleanly if confidence badge is needed */}
        {latestScores && (
          <span className="sr-only">
            Dominant confidence {normalizeProbabilityPct(latestScores.dominant_confidence)}%
          </span>
        )}
      </div>
    </main>
  );
};

export default ActiveInvestigationView;
