import React, { useState } from 'react';
import {
  Activity,
  AlertTriangle,
  ArrowRight,
  BrainCircuit,
  CheckCircle2,
  ChevronDown,
  ChevronRight,
  Compass,
  Database,
  FileSearch,
  GitBranch,
  Globe,
  Loader2,
  Lock,
  Newspaper,
  Radio,
  Scale,
  Sparkles,
  Video,
} from 'lucide-react';
import {
  AUTHORITY_META,
  HYPOTHESIS_META,
  HYPOTHESIS_ORDER,
  type DirectionPivotPayload,
  type HypothesisId,
  type HypothesisScoresPayload,
  type OperatingMode,
  type ResearchPhase,
  type ResearchStepPayload,
  type RunErrorPayload,
  type RunStartedPayload,
} from '../types/api';
import type {
  StreamConnectionState,
  ThinkingTurn,
} from '../hooks/useInvestigationStream';

function phaseIconAndColor(phase: ResearchPhase): {
  Icon: React.ComponentType<{ className?: string }>;
  badgeClass: string;
  label: string;
} {
  switch (phase) {
    case 'measurement':
      return {
        Icon: Activity,
        badgeClass: 'border-cyan-500/40 bg-cyan-500/15 text-cyan-300',
        label: 'Stage 1 · Measurement Gate',
      };
    case 'spatial':
      return {
        Icon: Compass,
        badgeClass: 'border-sky-500/40 bg-sky-500/15 text-sky-300',
        label: 'Stage 2 · Spatial & Wind',
      };
    case 'precedent':
      return {
        Icon: Database,
        badgeClass: 'border-emerald-500/40 bg-emerald-500/15 text-emerald-300',
        label: 'Casebook Precedents',
      };
    case 'corroboration_web':
      return {
        Icon: Newspaper,
        badgeClass: 'border-indigo-500/40 bg-indigo-500/15 text-indigo-300',
        label: 'EN + ಕನ್ನಡ News & Blogs',
      };
    case 'corroboration_notice_rss':
      return {
        Icon: Globe,
        badgeClass: 'border-violet-500/40 bg-violet-500/15 text-violet-300',
        label: 'Civic Notices & RSS',
      };
    case 'corroboration_youtube':
      return {
        Icon: Video,
        badgeClass: 'border-rose-500/40 bg-rose-500/15 text-rose-300',
        label: 'YouTube Multimodal Video',
      };
    case 'synthesis':
    default:
      return {
        Icon: FileSearch,
        badgeClass: 'border-amber-500/40 bg-amber-500/15 text-amber-300',
        label: 'Dossier Synthesis',
      };
  }
}

export interface InvestigationTimelineProps {
  connectionState: StreamConnectionState;
  operatingMode: OperatingMode;
  runInfo: RunStartedPayload | null;
  thinkingTurns: ThinkingTurn[];
  researchSteps: ResearchStepPayload[];
  latestScores: HypothesisScoresPayload | null;
  pivots: DirectionPivotPayload[];
  leadInteractionId?: string | null;
  error: RunErrorPayload | null;
}

export const InvestigationTimeline: React.FC<InvestigationTimelineProps> = ({
  connectionState,
  operatingMode,
  runInfo,
  thinkingTurns,
  researchSteps,
  latestScores,
  pivots,
  leadInteractionId,
  error,
}) => {
  const [thinkingExpanded, setThinkingExpanded] = useState<boolean>(true);

  const orderedHypotheses = React.useMemo<HypothesisId[]>(() => {
    if (!latestScores?.probabilities) return HYPOTHESIS_ORDER;
    return [...HYPOTHESIS_ORDER].sort(
      (a, b) =>
        (latestScores.probabilities[b] ?? 0) - (latestScores.probabilities[a] ?? 0),
    );
  }, [latestScores]);

  const activeMode = runInfo?.operating_mode ?? operatingMode;

  return (
    <section
      aria-label="Live Agent Thinking, Research Steps, Hypothesis Calibration, and Pivots"
      className="no-print rounded-xl border border-slate-800/90 bg-slate-900/75 shadow-xl"
    >
      {/* Header Bar: Stream State + Model Telemetry */}
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-slate-800/80 bg-slate-950/80 px-4 py-3">
        <div className="flex items-center gap-2.5">
          <div className="flex h-7 w-7 items-center justify-center rounded-md border border-cyan-500/40 bg-cyan-500/10 text-cyan-300">
            <BrainCircuit className="h-4 w-4" />
          </div>
          <div>
            <div className="flex items-center gap-2">
              <h2 className="text-xs font-semibold uppercase tracking-wider text-slate-100">
                Autonomous Investigation Trace
              </h2>
              {connectionState === 'streaming' || connectionState === 'connecting' ? (
                <span className="inline-flex items-center gap-1 rounded-full border border-cyan-500/40 bg-cyan-500/15 px-2 py-0.5 font-mono text-[10px] font-medium text-cyan-200">
                  <Radio className="h-3 w-3 animate-pulse text-cyan-400" />
                  LIVE SSE
                </span>
              ) : connectionState === 'completed' ? (
                <span className="inline-flex items-center gap-1 rounded-full border border-emerald-500/40 bg-emerald-500/15 px-2 py-0.5 font-mono text-[10px] font-medium text-emerald-200">
                  <CheckCircle2 className="h-3 w-3 text-emerald-400" />
                  COMPLETE
                </span>
              ) : connectionState === 'error' ? (
                <span className="inline-flex items-center gap-1 rounded-full border border-rose-500/40 bg-rose-500/15 px-2 py-0.5 font-mono text-[10px] font-medium text-rose-200">
                  <AlertTriangle className="h-3 w-3 text-rose-400" />
                  ERROR
                </span>
              ) : (
                <span className="rounded-full border border-slate-700 bg-slate-900 px-2 py-0.5 font-mono text-[10px] text-slate-400">
                  STANDBY
                </span>
              )}
            </div>

            <p className="mt-0.5 font-mono text-[10px] text-slate-400">
              Lead: {runInfo?.lead_model ?? 'gemini-4-neon'} · Calibrator: gemini-decision-1
              {leadInteractionId ? ` · Int: ${leadInteractionId.slice(0, 14)}…` : ''}
            </p>
          </div>
        </div>

        {activeMode === 'strict_replay' && (
          <span className="inline-flex items-center gap-1 rounded-md border border-amber-500/40 bg-amber-500/10 px-2 py-1 font-mono text-[10px] font-semibold text-amber-200">
            <Lock className="h-3 w-3 text-amber-400" />
            Fence &lt;= {runInfo?.window_end_ts ?? 'T'}
          </span>
        )}
      </div>

      <div className="space-y-4 p-4">
        {/* Error Banner if Run Failed */}
        {error && (
          <div
            role="alert"
            className="rounded-lg border border-rose-500/40 bg-rose-500/10 p-3 text-xs text-rose-200"
          >
            <div className="flex items-center gap-1.5 font-semibold text-rose-100">
              <AlertTriangle className="h-4 w-4 text-rose-400" />
              <span>Investigation Stream Error ({error.code})</span>
            </div>
            <p className="mt-1 text-[11px] text-rose-200/90">{error.message}</p>
          </div>
        )}

        {/* 1. Calibrated 5-Hypothesis Probability Meter (gemini-decision-1 v1beta) */}
        <div className="rounded-lg border border-slate-800/90 bg-slate-950/75 p-3">
          <div className="mb-2.5 flex flex-wrap items-center justify-between gap-2">
            <div className="flex items-center gap-1.5 text-xs font-semibold text-slate-200">
              <Scale className="h-3.5 w-3.5 text-cyan-400" />
              <span>Competing Hypothesis Calibration</span>
              <span className="rounded bg-slate-900 px-1.5 py-0.5 font-mono text-[10px] font-normal text-cyan-300">
                gemini-decision-1
              </span>
            </div>

            {latestScores ? (
              <span className="font-mono text-[10px] text-slate-400">
                Checkpoint: <strong className="text-slate-200">{latestScores.checkpoint}</strong> ·
                Conf: {(latestScores.dominant_confidence * 100).toFixed(0)}%
              </span>
            ) : (
              <span className="font-mono text-[10px] text-slate-500">
                Awaiting Stage 1 Measurement Gate…
              </span>
            )}
          </div>

          <div className="space-y-2">
            {orderedHypotheses.map((hypId) => {
              const meta = HYPOTHESIS_META[hypId];
              const prob = latestScores?.probabilities?.[hypId] ?? 0;
              const noulSupport = latestScores?.independent_support?.[hypId] ?? null;
              const isDominant = latestScores?.dominant_hypothesis === hypId;
              const pct = Math.max(0, Math.min(100, prob * 100));

              return (
                <div key={hypId} data-testid={`hypothesis-bar-${hypId}`} className="space-y-1">
                  <div className="flex items-center justify-between gap-2 text-[11px]">
                    <span
                      className={`font-medium ${
                        isDominant ? 'text-cyan-200' : 'text-slate-300'
                      }`}
                    >
                      {meta.label}
                      {isDominant && (
                        <span className="ml-1.5 rounded bg-cyan-500/20 px-1.5 py-0.2 font-mono text-[9.5px] font-semibold text-cyan-300">
                          LEADING
                        </span>
                      )}
                    </span>

                    <div className="flex items-center gap-2 font-mono text-[10.5px]">
                      {noulSupport !== null && (
                        <span
                          title="Independent noul plausibility support (0.01..0.99)"
                          className="text-slate-400"
                        >
                          support {(noulSupport * 100).toFixed(0)}%
                        </span>
                      )}
                      <span
                        className={`w-10 text-right font-semibold ${
                          isDominant ? 'text-cyan-300' : 'text-slate-300'
                        }`}
                      >
                        {latestScores ? `${pct.toFixed(0)}%` : '—'}
                      </span>
                    </div>
                  </div>

                  <div className="h-2 w-full overflow-hidden rounded-full bg-slate-900">
                    <div
                      className={`h-full rounded-full transition-all duration-500 ${
                        isDominant
                          ? 'bg-gradient-to-r from-cyan-400 to-blue-500'
                          : pct >= 20
                            ? 'bg-slate-500'
                            : 'bg-slate-700'
                      }`}
                      style={{ width: latestScores ? `${Math.max(pct, 2)}%` : '0%' }}
                    />
                  </div>
                </div>
              );
            })}
          </div>

          {latestScores?.recommended_authority && (
            <div className="mt-2.5 flex items-center justify-between border-t border-slate-800/80 pt-2 text-[11px] text-slate-400">
              <span>Provisional Authority Routing:</span>
              <span className="font-medium text-emerald-300">
                {AUTHORITY_META[latestScores.recommended_authority]?.shortTitle ??
                  latestScores.recommended_authority}
              </span>
            </div>
          )}
        </div>

        {/* 2. High-Visibility Change Direction (Pivot) Banners (FR-AGNT-03, FR-UI-04) */}
        {pivots.length > 0 && (
          <div className="space-y-2">
            {pivots.map((pivot) => {
              const fromLabel =
                HYPOTHESIS_META[pivot.from_hypothesis]?.shortLabel ?? pivot.from_hypothesis;
              const toLabel =
                HYPOTHESIS_META[pivot.to_hypothesis]?.shortLabel ?? pivot.to_hypothesis;

              return (
                <div
                  key={pivot.pivot_id}
                  data-testid="direction-pivot-banner"
                  className="rounded-lg border border-amber-500/50 bg-gradient-to-r from-amber-500/15 via-orange-500/10 to-slate-950 p-3 shadow-md"
                >
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <span className="inline-flex items-center gap-1.5 font-mono text-[11px] font-bold uppercase tracking-wider text-amber-300">
                      <GitBranch className="h-4 w-4 text-amber-400" />
                      Change Direction (Investigative Pivot)
                    </span>
                    <span className="rounded border border-amber-500/30 bg-slate-950/70 px-1.5 py-0.5 font-mono text-[10px] text-amber-200">
                      {pivot.checkpoint} · {pivot.trigger_source}
                    </span>
                  </div>

                  <div className="mt-1.5 flex flex-wrap items-center gap-2 text-xs font-semibold">
                    <span className="rounded bg-slate-900/90 px-2 py-0.5 text-slate-400 line-through">
                      {fromLabel}
                    </span>
                    <ArrowRight className="h-3.5 w-3.5 text-amber-400" />
                    <span className="rounded border border-amber-400/40 bg-amber-500/20 px-2 py-0.5 text-amber-100">
                      {toLabel}
                    </span>
                  </div>

                  <p className="font-kannada-safe mt-1.5 text-xs leading-relaxed text-amber-100/90">
                    {pivot.rationale}
                  </p>
                </div>
              );
            })}
          </div>
        )}

        {/* 3. Expandable Live Gemini 4 Thinking Summaries Stream */}
        <div className="rounded-lg border border-slate-800/90 bg-slate-950/75">
          <button
            type="button"
            onClick={() => setThinkingExpanded((v) => !v)}
            aria-expanded={thinkingExpanded}
            className="flex w-full items-center justify-between px-3 py-2 text-left text-xs font-semibold text-slate-200 hover:bg-slate-900/60"
          >
            <span className="inline-flex items-center gap-1.5">
              <Sparkles className="h-3.5 w-3.5 text-cyan-400" />
              <span>Gemini 4 Live Thinking Summaries</span>
              <span className="rounded bg-slate-900 px-1.5 py-0.5 font-mono text-[10px] font-normal text-slate-400">
                {thinkingTurns.length} {thinkingTurns.length === 1 ? 'turn' : 'turns'}
              </span>
            </span>
            {thinkingExpanded ? (
              <ChevronDown className="h-4 w-4 text-slate-400" />
            ) : (
              <ChevronRight className="h-4 w-4 text-slate-400" />
            )}
          </button>

          {thinkingExpanded && (
            <div className="max-h-48 space-y-2 overflow-y-auto border-t border-slate-800/80 p-3 font-mono text-[11px] leading-relaxed text-slate-300">
              {thinkingTurns.length === 0 ? (
                <p className="text-slate-500">
                  {connectionState === 'idle'
                    ? 'Select a station or Golden Scenario and click "Run Autonomous Investigation" to stream live Gemini 4 reasoning.'
                    : 'Waiting for first thought_summary delta…'}
                </p>
              ) : (
                thinkingTurns.map((turn) => (
                  <div
                    key={turn.turn_index}
                    data-testid={`thinking-turn-${turn.turn_index}`}
                    className="rounded border border-slate-800/70 bg-slate-900/60 p-2"
                  >
                    <div className="mb-1 flex items-center justify-between text-[10px] text-cyan-400">
                      <span>Reasoning Turn #{turn.turn_index}</span>
                      <span>{turn.is_complete ? '✓ complete' : 'streaming…'}</span>
                    </div>
                    <p className="font-kannada-safe whitespace-pre-wrap text-[11.5px] text-slate-200">
                      {turn.text}
                      {!turn.is_complete && (
                        <span className="ml-1 inline-block h-3 w-1.5 animate-pulse bg-cyan-400 align-middle" />
                      )}
                    </p>
                  </div>
                ))
              )}
            </div>
          )}
        </div>

        {/* 4. Multi-Source Research Step Cards */}
        <div className="space-y-2">
          <div className="flex items-center justify-between text-xs font-semibold text-slate-300">
            <span>Multi-Source Forensic Tool Steps</span>
            <span className="font-mono text-[10px] font-normal text-slate-400">
              {researchSteps.length} executed
            </span>
          </div>

          {researchSteps.length === 0 ? (
            <div className="rounded-lg border border-dashed border-slate-800 p-4 text-center text-xs text-slate-500">
              No tool steps executed yet. Measurement sanity checks always run first (BR-02).
            </div>
          ) : (
            <div className="max-h-[340px] space-y-2 overflow-y-auto pr-1">
              {researchSteps.map((step) => {
                const { Icon, badgeClass, label } = phaseIconAndColor(step.phase);
                return (
                  <article
                    key={step.step_id}
                    data-testid={`research-step-${step.step_id}`}
                    className="rounded-lg border border-slate-800 bg-slate-950/85 p-3 text-xs"
                  >
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <span
                        className={`inline-flex items-center gap-1.5 rounded-md border px-2 py-0.5 text-[10.5px] font-semibold ${badgeClass}`}
                      >
                        <Icon className="h-3 w-3" />
                        <span>{label}</span>
                      </span>

                      <div className="flex items-center gap-1.5 font-mono text-[10px]">
                        {(step.language_scope ?? []).map((lang) => (
                          <span
                            key={lang}
                            className="rounded border border-slate-700 bg-slate-900 px-1.5 py-0.5 uppercase text-slate-300"
                          >
                            {lang === 'kn' ? 'ಕನ್ನಡ KN' : lang.toUpperCase()}
                          </span>
                        ))}

                        {step.citations_found > 0 && (
                          <span className="rounded border border-emerald-500/30 bg-emerald-500/10 px-1.5 py-0.5 text-emerald-300">
                            +{step.citations_found} cited
                          </span>
                        )}

                        {step.temporal_dropped_count > 0 && (
                          <span
                            title="Items deterministically blocked by TemporalFence"
                            className="rounded border border-amber-500/30 bg-amber-500/10 px-1.5 py-0.5 text-amber-300"
                          >
                            {step.temporal_dropped_count} gated &gt; fence
                          </span>
                        )}

                        {step.status === 'started' ? (
                          <Loader2 className="h-3.5 w-3.5 animate-spin text-cyan-400" />
                        ) : step.status === 'warning' ? (
                          <AlertTriangle className="h-3.5 w-3.5 text-amber-400" />
                        ) : (
                          <CheckCircle2 className="h-3.5 w-3.5 text-emerald-400" />
                        )}
                      </div>
                    </div>

                    <h3 className="font-kannada-safe mt-1.5 font-semibold text-slate-100">
                      {step.title}
                    </h3>
                    <p className="font-kannada-safe mt-1 text-[11.5px] leading-relaxed text-slate-300">
                      {step.summary}
                    </p>
                  </article>
                );
              })}
            </div>
          )}
        </div>
      </div>
    </section>
  );
};

export default InvestigationTimeline;
