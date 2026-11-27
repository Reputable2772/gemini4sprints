import { useCallback, useEffect, useRef, useState } from 'react';
import {
  fetchInvestigationDetail,
  getInvestigationStreamUrl,
} from '../api/client';
import {
  ALL_SSE_EVENT_TYPES,
  type DirectionPivotPayload,
  type HypothesisScoresPayload,
  type InvestigationDetailResponse,
  type InvestigationDossier,
  type ProvenanceTier,
  type ResearchStepPayload,
  type RunErrorPayload,
  type RunStartedPayload,
  type SSEEventEnvelope,
} from '../types/api';

export type StreamConnectionState =
  | 'idle'
  | 'connecting'
  | 'streaming'
  | 'completed'
  | 'error';

export interface ThinkingTurn {
  turn_index: number;
  text: string;
  is_complete: boolean;
  updated_at: string;
}

export interface InvestigationStreamState {
  investigationId: string | null;
  connectionState: StreamConnectionState;
  runInfo: RunStartedPayload | null;
  thinkingTurns: ThinkingTurn[];
  researchSteps: ResearchStepPayload[];
  latestScores: HypothesisScoresPayload | null;
  scoreHistory: HypothesisScoresPayload[];
  pivots: DirectionPivotPayload[];
  latestPivotAlert: DirectionPivotPayload | null;
  dossier: InvestigationDossier | null;
  provenanceTier: ProvenanceTier;
  pinnedPrecedentId: string | null;
  leadInteractionId: string | null;
  error: RunErrorPayload | null;
  events: SSEEventEnvelope[];
  seenSeqs: number[];
}

export function createInitialStreamState(
  investigationId: string | null = null,
): InvestigationStreamState {
  return {
    investigationId,
    connectionState: investigationId ? 'connecting' : 'idle',
    runInfo: null,
    thinkingTurns: [],
    researchSteps: [],
    latestScores: null,
    scoreHistory: [],
    pivots: [],
    latestPivotAlert: null,
    dossier: null,
    provenanceTier: 'agent_inferred',
    pinnedPrecedentId: null,
    leadInteractionId: null,
    error: null,
    events: [],
    seenSeqs: [],
  };
}

/**
 * Pure, deterministic state transition for SSE frames and reconnect replays.
 * Deduplicates strictly by `envelope.seq` so reconnecting to `/stream` never
 * double-appends `thinking_delta` chunks or duplicates pivot alerts.
 */
export function applySSEEvent(
  prev: InvestigationStreamState,
  envelope: SSEEventEnvelope,
): InvestigationStreamState {
  if (typeof envelope.seq === 'number' && prev.seenSeqs.includes(envelope.seq)) {
    return prev;
  }

  const nextSeenSeqs =
    typeof envelope.seq === 'number' ? [...prev.seenSeqs, envelope.seq] : prev.seenSeqs;
  const nextEvents = [...prev.events, envelope];

  switch (envelope.event_type) {
    case 'run_started': {
      return {
        ...prev,
        investigationId: envelope.investigation_id || prev.investigationId,
        connectionState: prev.connectionState === 'completed' ? 'completed' : 'streaming',
        runInfo: envelope.payload,
        events: nextEvents,
        seenSeqs: nextSeenSeqs,
      };
    }

    case 'thinking_delta': {
      const { turn_index, delta_text, is_complete } = envelope.payload;
      const existingIdx = prev.thinkingTurns.findIndex((t) => t.turn_index === turn_index);
      const nextTurns = [...prev.thinkingTurns];
      if (existingIdx >= 0) {
        const current = nextTurns[existingIdx];
        nextTurns[existingIdx] = {
          ...current,
          text: delta_text ? `${current.text}${delta_text}` : current.text,
          is_complete: is_complete || current.is_complete,
          updated_at: envelope.ts,
        };
      } else {
        nextTurns.push({
          turn_index,
          text: delta_text ?? '',
          is_complete: Boolean(is_complete),
          updated_at: envelope.ts,
        });
        nextTurns.sort((a, b) => a.turn_index - b.turn_index);
      }

      return {
        ...prev,
        connectionState: prev.connectionState === 'completed' ? 'completed' : 'streaming',
        thinkingTurns: nextTurns,
        events: nextEvents,
        seenSeqs: nextSeenSeqs,
      };
    }

    case 'research_step': {
      const step = envelope.payload;
      const existingIdx = prev.researchSteps.findIndex((s) => s.step_id === step.step_id);
      const nextSteps = [...prev.researchSteps];
      if (existingIdx >= 0) {
        nextSteps[existingIdx] = step;
      } else {
        nextSteps.push(step);
      }
      return {
        ...prev,
        connectionState: prev.connectionState === 'completed' ? 'completed' : 'streaming',
        researchSteps: nextSteps,
        events: nextEvents,
        seenSeqs: nextSeenSeqs,
      };
    }

    case 'hypothesis_scores': {
      const scores = envelope.payload;
      const nextHistory = [...prev.scoreHistory];
      const existingCheckpointIdx = nextHistory.findIndex(
        (h) => h.checkpoint === scores.checkpoint,
      );
      if (existingCheckpointIdx >= 0) {
        nextHistory[existingCheckpointIdx] = scores;
      } else {
        nextHistory.push(scores);
      }
      return {
        ...prev,
        connectionState: prev.connectionState === 'completed' ? 'completed' : 'streaming',
        latestScores: scores,
        scoreHistory: nextHistory,
        events: nextEvents,
        seenSeqs: nextSeenSeqs,
      };
    }

    case 'direction_pivot': {
      const pivot = envelope.payload;
      const alreadyRecorded = prev.pivots.some((p) => p.pivot_id === pivot.pivot_id);
      const nextPivots = alreadyRecorded ? prev.pivots : [...prev.pivots, pivot];
      return {
        ...prev,
        connectionState: prev.connectionState === 'completed' ? 'completed' : 'streaming',
        pivots: nextPivots,
        latestPivotAlert: pivot,
        events: nextEvents,
        seenSeqs: nextSeenSeqs,
      };
    }

    case 'dossier_ready': {
      const { dossier, provenance_tier, pinned_precedent_id, lead_interaction_id } =
        envelope.payload;
      // Merge any pivots inside dossier that weren't streamed separately
      const mergedPivots = [...prev.pivots];
      for (const dp of dossier.direction_pivots ?? []) {
        if (!mergedPivots.some((p) => p.pivot_id === dp.pivot_id)) {
          mergedPivots.push(dp);
        }
      }
      return {
        ...prev,
        connectionState: 'completed',
        dossier,
        provenanceTier: provenance_tier ?? prev.provenanceTier,
        pinnedPrecedentId: pinned_precedent_id ?? prev.pinnedPrecedentId,
        leadInteractionId: lead_interaction_id ?? prev.leadInteractionId,
        pivots: mergedPivots,
        error: null,
        events: nextEvents,
        seenSeqs: nextSeenSeqs,
      };
    }

    case 'run_error': {
      return {
        ...prev,
        connectionState: 'error',
        error: envelope.payload,
        events: nextEvents,
        seenSeqs: nextSeenSeqs,
      };
    }

    default:
      return prev;
  }
}

export function hydrateStateFromDetail(
  detail: InvestigationDetailResponse,
): InvestigationStreamState {
  let state = createInitialStreamState(detail.investigation_id);
  for (const ev of detail.trace_events ?? []) {
    state = applySSEEvent(state, ev);
  }
  if (detail.pivots?.length) {
    for (const p of detail.pivots) {
      if (!state.pivots.some((existing) => existing.pivot_id === p.pivot_id)) {
        state.pivots = [...state.pivots, p];
      }
    }
  }
  if (
    detail.hypothesis_scores &&
    detail.hypothesis_scores.probabilities &&
    detail.hypothesis_scores.dominant_hypothesis
  ) {
    state.latestScores = detail.hypothesis_scores as HypothesisScoresPayload;
  }
  if (detail.dossier) {
    state.dossier = detail.dossier;
  }
  state.provenanceTier = detail.provenance_tier;
  state.pinnedPrecedentId = detail.pinned_precedent_id;
  state.leadInteractionId = detail.lead_interaction_id;

  if (detail.status === 'completed') {
    state.connectionState = 'completed';
  } else if (detail.status === 'failed') {
    state.connectionState = 'error';
    state.error = state.error ?? {
      code: 'investigation_failed',
      message: detail.error_message || 'Investigation failed before completion.',
      recoverable: false,
    };
  }
  return state;
}

export interface UseInvestigationStreamOptions {
  streamUrl?: string | null;
}

export function useInvestigationStream(
  investigationId: string | null,
  options?: UseInvestigationStreamOptions,
) {
  const [state, setState] = useState<InvestigationStreamState>(() =>
    createInitialStreamState(investigationId),
  );
  const eventSourceRef = useRef<EventSource | null>(null);
  const reconnectTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const terminalReachedRef = useRef<boolean>(false);

  const closeStream = useCallback(() => {
    if (reconnectTimerRef.current) {
      clearTimeout(reconnectTimerRef.current);
      reconnectTimerRef.current = null;
    }
    if (eventSourceRef.current) {
      eventSourceRef.current.close();
      eventSourceRef.current = null;
    }
  }, []);

  const dismissPivotAlert = useCallback(() => {
    setState((prev) => ({ ...prev, latestPivotAlert: null }));
  }, []);

  const markPinned = useCallback((precedentId: string, tier: ProvenanceTier = 'curated') => {
    setState((prev) => ({
      ...prev,
      provenanceTier: tier,
      pinnedPrecedentId: precedentId,
    }));
  }, []);

  const hydrateFromDetail = useCallback((detail: InvestigationDetailResponse) => {
    terminalReachedRef.current = detail.status === 'completed' || detail.status === 'failed';
    setState(hydrateStateFromDetail(detail));
  }, []);

  useEffect(() => {
    closeStream();
    terminalReachedRef.current = false;

    if (!investigationId) {
      setState(createInitialStreamState(null));
      return undefined;
    }

    setState(createInitialStreamState(investigationId));

    if (typeof EventSource === 'undefined') {
      return undefined;
    }

    let cancelled = false;
    let reconnectAttempts = 0;
    const maxReconnectAttempts = 4;
    const resolvedUrl = getInvestigationStreamUrl(investigationId, options?.streamUrl);

    const connect = () => {
      if (cancelled || terminalReachedRef.current) return;

      const es = new EventSource(resolvedUrl);
      eventSourceRef.current = es;

      es.onopen = () => {
        if (cancelled || terminalReachedRef.current) return;
        reconnectAttempts = 0;
        setState((prev) =>
          prev.connectionState === 'completed' || prev.connectionState === 'error'
            ? prev
            : { ...prev, connectionState: 'streaming' },
        );
      };

      const handleRawMessage = (event: MessageEvent) => {
        if (cancelled || !event.data) return;
        try {
          const parsed = JSON.parse(String(event.data)) as SSEEventEnvelope;
          if (!parsed || typeof parsed !== 'object' || !parsed.event_type) return;

          setState((prev) => applySSEEvent(prev, parsed));

          if (parsed.event_type === 'dossier_ready' || parsed.event_type === 'run_error') {
            terminalReachedRef.current = true;
            closeStream();
          }
        } catch {
          // Ignore malformed keepalive comments or non-JSON frames
        }
      };

      for (const eventType of ALL_SSE_EVENT_TYPES) {
        es.addEventListener(eventType, handleRawMessage as EventListener);
      }
      es.onmessage = handleRawMessage;

      es.onerror = () => {
        if (cancelled || terminalReachedRef.current) {
          closeStream();
          return;
        }
        es.close();
        eventSourceRef.current = null;

        // Check persisted investigation status on backend; reconnect if still running
        fetchInvestigationDetail(investigationId)
          .then((detail) => {
            if (cancelled) return;
            if (detail.status === 'completed' || detail.status === 'failed') {
              terminalReachedRef.current = true;
              setState(hydrateStateFromDetail(detail));
              return;
            }
            if (reconnectAttempts < maxReconnectAttempts) {
              reconnectAttempts += 1;
              const backoffMs = Math.min(1000 * reconnectAttempts, 4000);
              setState((prev) => ({ ...prev, connectionState: 'connecting' }));
              reconnectTimerRef.current = setTimeout(connect, backoffMs);
            } else {
              setState(hydrateStateFromDetail(detail));
            }
          })
          .catch(() => {
            if (cancelled) return;
            if (reconnectAttempts < maxReconnectAttempts) {
              reconnectAttempts += 1;
              const backoffMs = Math.min(1000 * reconnectAttempts, 4000);
              reconnectTimerRef.current = setTimeout(connect, backoffMs);
            } else {
              setState((prev) => ({
                ...prev,
                connectionState: 'error',
                error: prev.error ?? {
                  code: 'stream_disconnected',
                  message: 'Lost connection to live SSE investigation stream.',
                  recoverable: true,
                },
              }));
            }
          });
      };
    };

    connect();

    return () => {
      cancelled = true;
      closeStream();
    };
  }, [investigationId, options?.streamUrl, closeStream]);

  return {
    ...state,
    dismissPivotAlert,
    markPinned,
    hydrateFromDetail,
    closeStream,
  };
}
