import { renderToStaticMarkup } from 'react-dom/server';
import { describe, expect, it, vi } from 'vitest';
import {
  createInvestigation,
  fetchPublicConfig,
  fetchStations,
  getExportMarkdownUrl,
  pinInvestigation,
} from '../api/client';
import App, { resolveRuntimeMapsApiKey } from '../App';
import DossierView, { linkifyInlineCitations } from '../components/DossierView';
import InvestigationTimeline from '../components/InvestigationTimeline';
import KarnatakaMap, {
  bearingDegrees,
  buildUpwindSectorPolygon,
  haversineDistanceKm,
} from '../components/KarnatakaMap';
import ModeToolbar, {
  computeEffectiveWindowBounds,
  DEFAULT_PAST_DATE_WINDOW,
} from '../components/ModeToolbar';
import TelemetryCharts from '../components/TelemetryCharts';
import {
  applySSEEvent,
  createInitialStreamState,
  hydrateStateFromDetail,
} from '../hooks/useInvestigationStream';
import type {
  InvestigationDetailResponse,
  InvestigationDossier,
  PrecedentEpisodeItem,
  PublicConfigResponse,
  SSEEventEnvelope,
  StationListItem,
} from '../types/api';

const SAMPLE_DOSSIER: InvestigationDossier = {
  headline_conclusion:
    'Corroborated Localized Upwind Industrial / Waste-Burn Emission Event in Peenya Industrial Area',
  executive_summary_markdown:
    'Peenya recorded an abrupt nocturnal PM2.5 surge to **248.4 µg/m³** (`PM2.5/PM10 = 0.78`) [C1] while nearby upwind Bengaluru stations remained normal (`36–41 µg/m³`), disconfirming a city-wide plume. Regional Kannada media corroborated localized industrial smoke [C2].',
  certainty_level: 'high',
  dominant_hypothesis: 'localized_upwind_source',
  hypotheses: [
    {
      hypothesis_id: 'localized_upwind_source',
      label: 'Localized Upwind Emission Event',
      probability: 0.81,
      independent_support: 0.93,
      status: 'leading',
      supporting_evidence: [
        'High PM2.5/PM10 ratio (0.78) with elevated SO2 and CO',
        'Clean upwind Bengaluru stations within 9 km (Sanegurava Halli, Hebbal)',
      ],
      contradicting_evidence: [],
      citation_ids: ['C1', 'C2'],
    },
    {
      hypothesis_id: 'regional_or_festival_plume',
      label: 'City-Wide / Regional or Festival Plume',
      probability: 0.05,
      independent_support: 0.08,
      status: 'downgraded',
      supporting_evidence: [],
      contradicting_evidence: ['Sanegurava Halli (5.4 km) and Hebbal (8.9 km) stayed at 36-41 µg/m³'],
      citation_ids: ['C1'],
    },
  ],
  direction_pivots: [
    {
      pivot_id: 'piv_1',
      seq_ts: '2025-11-14T02:00:09Z',
      checkpoint: 'post_spatial',
      from_hypothesis: 'regional_or_festival_plume',
      to_hypothesis: 'localized_upwind_source',
      trigger_source: 'analyze_spatial_neighbors_and_wind',
      rationale:
        'Nearby Bengaluru stations within 10 km remain clean under steady WNW wind, ruling out regional smog.',
    },
  ],
  spatial_summary: {
    wind_speed_ms: 2.9,
    wind_dir_deg: 292.0,
    nearest_active_km: 5.4,
    is_sparse_district: false,
  },
  measurement_summary: {
    sensor_status: 'ok',
    pm25_pm10_ratio: 0.78,
    flatline_hours: 0,
  },
  matched_precedents: [],
  citations: [
    {
      citation_id: 'C1',
      source_type: 'telemetry',
      title: 'Peenya CAAQMS Hourly Telemetry Observation',
      url: '#telemetry-peenya-20251114T0200Z',
      published_at: '2025-11-14T02:00:00Z',
      language: 'en',
      snippet: 'PM2.5=248.4 µg/m³, PM10=318.0 µg/m³, SO2=31.4 µg/m³, CO=2.15 mg/m³.',
      spatial_relevance: 'Target station (0.0 km)',
    },
    {
      citation_id: 'C2',
      source_type: 'news',
      title: 'ಪೀಣ್ಯ ಕೈಗಾರಿಕಾ ಪ್ರದೇಶದಲ್ಲಿ ರಾತ್ರಿ ದಟ್ಟ ಹೊಗೆ: ಸ್ಥಳೀಯರ ದೂರು (Prajavani)',
      url: 'https://www.prajavani.net/bengaluru/peenya-smoke-report',
      published_at: '2025-11-14T07:30:00Z',
      language: 'kn',
      snippet: 'Residents in Peenya Phase-2 reported dense acrid black smoke from an upwind corridor.',
      spatial_relevance: '1.8 km WNW (upwind) of Peenya station',
    },
  ],
  unresolved_questions: [
    'Inspect upwind Phase-2 boiler stacks and ward solid-waste transfer plots to isolate exact emitter.',
  ],
  tool_warnings: ['YouTube Data API key unset; used yt-dlp metadata fallback cleanly.'],
  authority_recommendation: {
    authority_id: 'kspcb_industrial_inspectorate',
    authority_title: 'KSPCB Regional Office - Peenya & Industrial Environmental Inspectorate',
    confidence: 0.91,
    rationale: 'High fine-particulate combustion signature with SO2 surge in Peenya industrial zone.',
    recommended_actions: [
      'Cross-check nocturnal stack/DG logs in WNW sector (292° ± 45°).',
      'Coordinate with BBMP Dasarahalli marshals for open industrial waste burning.',
    ],
  },
};

describe('Temporal Fencing & Spatial Geometry Contracts', () => {
  it('computes default [T - 48h, T + 7d] in past_date mode and hard locks <= T in strict_replay (AC-05)', () => {
    const anchor = '2025-11-14T02:00:00Z';
    const pastBounds = computeEffectiveWindowBounds('past_date', anchor, DEFAULT_PAST_DATE_WINDOW);
    expect(pastBounds.windowStartTs).toBe('2025-11-12T02:00:00Z');
    expect(pastBounds.windowEndTs).toBe('2025-11-21T02:00:00Z');

    const replayBounds = computeEffectiveWindowBounds('strict_replay', anchor, {
      hoursBefore: 12,
      hoursAfter: 168,
    });
    expect(replayBounds.windowEndTs).toBe(anchor);
    expect(replayBounds.windowStartTs).toBe('2025-11-11T02:00:00Z');
  });

  it('computes accurate Karnataka inter-station Haversine distances and upwind cone polygon', () => {
    // Peenya (13.027, 77.494) -> Sanegurava Halli (12.991, 77.534) ~ 5.9 km
    const distKm = haversineDistanceKm(13.027, 77.494, 12.991, 77.534);
    expect(distKm).toBeGreaterThan(4.5);
    expect(distKm).toBeLessThan(7.0);

    const brng = bearingDegrees(13.027, 77.494, 12.991, 77.534);
    expect(brng).toBeGreaterThan(110);
    expect(brng).toBeLessThan(160);

    const cone = buildUpwindSectorPolygon(13.027, 77.494, 292, 15, 10);
    expect(cone.length).toBe(13);
    expect(cone[0]).toEqual({ lat: 13.027, lng: 77.494 });
  });
});

describe('SSE Investigation Stream Reducer & Reconnect Deduplication', () => {
  it('processes all SSE event types, accumulates thinking deltas, records pivots, and deduplicates reconnect replays', () => {
    let state = createInitialStreamState('inv_test_1');

    const frames: SSEEventEnvelope[] = [
      {
        seq: 1,
        event_type: 'run_started',
        investigation_id: 'inv_test_1',
        ts: '2025-11-14T02:00:01Z',
        payload: {
          station_id: 'ka_blr_peenya',
          station_name: 'Peenya',
          city: 'Bengaluru',
          pollutant: 'pm25',
          operating_mode: 'strict_replay',
          anchor_ts: '2025-11-14T02:00:00Z',
          window_start_ts: '2025-11-11T02:00:00Z',
          window_end_ts: '2025-11-14T02:00:00Z',
          lead_model: 'gemini-4-neon',
        },
      },
      {
        seq: 2,
        event_type: 'thinking_delta',
        investigation_id: 'inv_test_1',
        ts: '2025-11-14T02:00:02Z',
        payload: {
          turn_index: 1,
          delta_text: 'Inspecting Peenya sensor physics first ',
          is_complete: false,
        },
      },
      {
        seq: 3,
        event_type: 'thinking_delta',
        investigation_id: 'inv_test_1',
        ts: '2025-11-14T02:00:03Z',
        payload: {
          turn_index: 1,
          delta_text: 'before checking spatial neighbors.',
          is_complete: true,
        },
      },
      {
        seq: 4,
        event_type: 'research_step',
        investigation_id: 'inv_test_1',
        ts: '2025-11-14T02:00:04Z',
        payload: {
          step_id: 'step_1',
          phase: 'measurement',
          tool_name: 'inspect_measurement_integrity',
          status: 'completed',
          title: 'Measurement Sanity Gate',
          summary: 'Valid combustion physics (PM2.5/PM10 = 0.78).',
          language_scope: ['en'],
          citations_found: 1,
          temporal_dropped_count: 0,
          metrics: { pm25_pm10_ratio: 0.78 },
        },
      },
      {
        seq: 5,
        event_type: 'hypothesis_scores',
        investigation_id: 'inv_test_1',
        ts: '2025-11-14T02:00:05Z',
        payload: {
          checkpoint: 'post_spatial',
          dominant_hypothesis: 'localized_upwind_source',
          dominant_confidence: 0.91,
          recommended_authority: 'kspcb_industrial_inspectorate',
          probabilities: {
            sensor_fault: 0.03,
            humidity_inversion_artifact: 0.08,
            localized_upwind_source: 0.79,
            regional_or_festival_plume: 0.06,
            routine_diurnal_traffic: 0.04,
          },
          independent_support: {
            sensor_fault: 0.04,
            humidity_inversion_artifact: 0.22,
            localized_upwind_source: 0.93,
            regional_or_festival_plume: 0.08,
            routine_diurnal_traffic: 0.11,
          },
        },
      },
      {
        seq: 6,
        event_type: 'direction_pivot',
        investigation_id: 'inv_test_1',
        ts: '2025-11-14T02:00:06Z',
        payload: SAMPLE_DOSSIER.direction_pivots[0],
      },
      {
        seq: 7,
        event_type: 'dossier_ready',
        investigation_id: 'inv_test_1',
        ts: '2025-11-14T02:00:12Z',
        payload: {
          investigation_id: 'inv_test_1',
          provenance_tier: 'agent_inferred',
          pinned_precedent_id: 'prec_inv_test_1',
          lead_interaction_id: 'v1_int_abc123',
          dossier: SAMPLE_DOSSIER,
        },
      },
    ];

    for (const frame of frames) {
      state = applySSEEvent(state, frame);
    }

    // Replaying frame #2 and #6 on SSE reconnect must be strictly idempotent
    state = applySSEEvent(state, frames[1]);
    state = applySSEEvent(state, frames[5]);

    expect(state.connectionState).toBe('completed');
    expect(state.thinkingTurns).toHaveLength(1);
    expect(state.thinkingTurns[0].text).toBe(
      'Inspecting Peenya sensor physics first before checking spatial neighbors.',
    );
    expect(state.researchSteps).toHaveLength(1);
    expect(state.latestScores?.dominant_hypothesis).toBe('localized_upwind_source');
    expect(state.pivots).toHaveLength(1);
    expect(state.dossier?.citations).toHaveLength(2);
    expect(state.leadInteractionId).toBe('v1_int_abc123');

    const detailSnapshot: InvestigationDetailResponse = {
      investigation_id: 'inv_test_1',
      region_id: 'karnataka',
      station_id: 'ka_blr_peenya',
      anomaly_id: null,
      pollutant: 'pm25',
      operating_mode: 'strict_replay',
      anchor_ts: '2025-11-14T02:00:00Z',
      window_start_ts: '2025-11-11T02:00:00Z',
      window_end_ts: '2025-11-14T02:00:00Z',
      status: 'completed',
      lead_model_used: 'gemini-4-neon',
      lead_interaction_id: 'v1_int_abc123',
      provenance_tier: 'curated',
      pinned_precedent_id: 'prec_inv_test_1',
      hypothesis_scores: {},
      pivots: SAMPLE_DOSSIER.direction_pivots,
      trace_events: frames,
      dossier: SAMPLE_DOSSIER,
      error_message: null,
      created_at: '2025-11-14T02:00:00Z',
      completed_at: '2025-11-14T02:00:12Z',
    };
    const hydrated = hydrateStateFromDetail(detailSnapshot);
    expect(hydrated.provenanceTier).toBe('curated');
    expect(hydrated.dossier?.dominant_hypothesis).toBe('localized_upwind_source');
  });
});

describe('Typed REST API Client Wrappers', () => {
  it('constructs exact /api/* URLs and JSON payloads matching backend routes', async () => {
    const fetchMock = vi.fn().mockResolvedValue({
      ok: true,
      json: async () => ({
        investigation_id: 'inv_99',
        precedent_id: 'prec_inv_99',
        provenance_tier: 'curated',
        updated_at: '2025-11-27T09:00:00Z',
      }),
    });
    vi.stubGlobal('fetch', fetchMock);

    await fetchStations({
      region_id: 'karnataka',
      mode: 'strict_replay',
      as_of_ts: '2025-11-14T02:00:00Z',
    });
    expect(fetchMock.mock.calls[0][0]).toBe(
      '/api/stations?region_id=karnataka&mode=strict_replay&as_of_ts=2025-11-14T02%3A00%3A00Z',
    );

    await createInvestigation({
      station_id: 'ka_blr_peenya',
      operating_mode: 'strict_replay',
      anchor_ts: '2025-11-14T02:00:00Z',
      window_end_ts: '2025-11-14T02:00:00Z',
    });
    expect(fetchMock.mock.calls[1][0]).toBe('/api/investigations');
    expect(fetchMock.mock.calls[1][1].method).toBe('POST');

    const pinRes = await pinInvestigation('inv_99', { curator_note: 'Verified' });
    expect(fetchMock.mock.calls[2][0]).toBe('/api/investigations/inv_99/pin');
    expect(pinRes.provenance_tier).toBe('curated');

    fetchMock.mockResolvedValueOnce({
      ok: true,
      json: async () =>
        ({
          region_id: 'karnataka',
          google_maps_api_key: 'AIzaSyRuntimePublicMapsKey',
        }) satisfies PublicConfigResponse,
    });
    const pubCfg = await fetchPublicConfig();
    expect(fetchMock.mock.calls[3][0]).toBe('/api/public-config');
    expect(pubCfg.region_id).toBe('karnataka');
    expect(pubCfg.google_maps_api_key).toBe('AIzaSyRuntimePublicMapsKey');

    expect(getExportMarkdownUrl('inv_99')).toBe('/api/investigations/inv_99/export.md');
    vi.unstubAllGlobals();
  });
});

describe('UI Component Rendering & Bilingual Forensics Contracts (FR-UI-01..07, AC-07)', () => {
  const sampleStations: StationListItem[] = [
    {
      station_id: 'ka_klb_lbs_nagar',
      name: 'LBS Nagar',
      city: 'Kalaburagi',
      district: 'Kalaburagi',
      lat: 17.3297,
      lon: 76.8343,
      zone_type: 'residential',
      tier: 'core',
      authority: 'KSPCB Kalaburagi',
      monitored_pollutants: ['pm25', 'pm10'],
      latest_ts: '2025-12-09T01:00:00Z',
      latest_pm25: 162.0,
      latest_pm10: 190.0,
      latest_wind_speed_ms: 1.5,
      latest_wind_dir_deg: 80.0,
      latest_rh_pct: 95.0,
      sensor_status: 'ok',
      severity: 'high',
      active_anomaly_id: 'anom_ka_klb_dawn_mist_silent',
    },
    {
      station_id: 'ka_blr_peenya',
      name: 'Peenya',
      city: 'Bengaluru',
      district: 'Bengaluru Urban',
      lat: 13.027,
      lon: 77.494,
      zone_type: 'industrial',
      tier: 'core',
      authority: 'KSPCB Peenya',
      monitored_pollutants: ['pm25', 'pm10'],
      latest_ts: '2025-12-09T01:00:00Z',
      latest_pm25: 42.0,
      latest_pm10: 84.0,
      latest_wind_speed_ms: 2.2,
      latest_wind_dir_deg: 280.0,
      latest_rh_pct: 64.0,
      sensor_status: 'ok',
      severity: 'normal',
      active_anomaly_id: null,
    },
  ];

  it('renders ModeToolbar with Strict Replay <= T lock badge and Golden Scenarios', () => {
    const html = renderToStaticMarkup(
      <ModeToolbar
        operatingMode="strict_replay"
        onModeChange={() => {}}
        stations={sampleStations}
        selectedStationId="ka_blr_peenya"
        onSelectStation={() => {}}
        anchorTs="2025-11-14T02:00:00Z"
        onAnchorTsChange={() => {}}
        windowOverride={DEFAULT_PAST_DATE_WINDOW}
        onWindowOverrideChange={() => {}}
        onSelectScenario={() => {}}
        onRunInvestigation={() => {}}
        isInvestigating={false}
      />,
    );

    expect(html).toContain('Hard Cutoff Locked &lt;= T');
    expect(html).toContain('Golden 1: Sensor Fault Gate');
    expect(html).toContain('Golden 2: Peenya Plume Pivot');
    expect(html).toContain('Run Autonomous Investigation');
  });

  it('renders keyless SVG KarnatakaMap fallback with upwind cone and >50 km Sparse District badge (EX-02)', () => {
    const html = renderToStaticMarkup(
      <KarnatakaMap
        stations={sampleStations}
        selectedStationId="ka_klb_lbs_nagar"
        onSelectStation={() => {}}
        googleMapsApiKey=""
      />,
    );

    expect(html).toContain('data-testid="karnataka-svg-map"');
    expect(html).toContain('data-testid="sparse-district-badge"');
    expect(html).toContain('data-testid="upwind-sector-cone"');
    expect(html).toContain('Deck.gl Plume Pulse');
  });

  it('hydrates Google Maps key at runtime from PublicConfigResponse and falls back cleanly when empty', () => {
    const runtimeCfg: PublicConfigResponse = {
      region_id: 'karnataka',
      google_maps_api_key: 'AIzaSyRuntimeReferrerRestrictedMapsKey',
    };
    const emptyCfg: PublicConfigResponse = {
      region_id: 'karnataka',
      google_maps_api_key: '',
    };

    // Runtime /api/public-config takes precedence over any standalone Vite env fallback
    expect(resolveRuntimeMapsApiKey(runtimeCfg, true, 'AIzaSyViteDevFallback')).toBe(
      'AIzaSyRuntimeReferrerRestrictedMapsKey',
    );
    // Before /api/public-config settles, stays empty (renders keyless SVG cleanly)
    expect(resolveRuntimeMapsApiKey(null, false, 'AIzaSyViteDevFallback')).toBe('');
    // Zero-key container mode: empty /api/public-config + unset Vite env -> ''
    expect(resolveRuntimeMapsApiKey(emptyCfg, true, undefined)).toBe('');
    // Standalone Vite dev: empty /api/public-config falls back to VITE_GOOGLE_MAPS_API_KEY
    expect(resolveRuntimeMapsApiKey(emptyCfg, true, 'AIzaSyViteDevFallback')).toBe(
      'AIzaSyViteDevFallback',
    );

    const hydratedHtml = renderToStaticMarkup(
      <KarnatakaMap
        stations={sampleStations}
        selectedStationId="ka_klb_lbs_nagar"
        onSelectStation={() => {}}
        googleMapsApiKey={resolveRuntimeMapsApiKey(runtimeCfg, true, '')}
      />,
    );
    expect(hydratedHtml).toContain('data-testid="karnataka-google-map"');
    expect(hydratedHtml).not.toContain('data-testid="karnataka-svg-map"');
    expect(hydratedHtml).toContain('Geo-Grid View');
  });

  it('renders InvestigationTimeline with thinking turns, EN+KN steps, and Direction Pivot banner', () => {
    const html = renderToStaticMarkup(
      <InvestigationTimeline
        connectionState="streaming"
        operatingMode="past_date"
        runInfo={null}
        thinkingTurns={[
          {
            turn_index: 1,
            text: 'Screening telemetry flatlines and PM2.5/PM10 ratio first.',
            is_complete: true,
            updated_at: '2025-11-14T02:00:02Z',
          },
        ]}
        researchSteps={[
          {
            step_id: 'step_web',
            phase: 'corroboration_web',
            tool_name: 'corroborate_external_sources',
            status: 'completed',
            title: 'Bilingual News & Blog Search',
            summary: 'Found Kannada Prajavani report on Peenya smoke.',
            language_scope: ['en', 'kn'],
            citations_found: 2,
            temporal_dropped_count: 1,
            metrics: {},
          },
        ]}
        latestScores={{
          checkpoint: 'post_spatial',
          dominant_hypothesis: 'localized_upwind_source',
          dominant_confidence: 0.91,
          recommended_authority: 'kspcb_industrial_inspectorate',
          probabilities: {
            sensor_fault: 0.03,
            humidity_inversion_artifact: 0.08,
            localized_upwind_source: 0.79,
            regional_or_festival_plume: 0.06,
            routine_diurnal_traffic: 0.04,
          },
          independent_support: {
            sensor_fault: 0.04,
            humidity_inversion_artifact: 0.22,
            localized_upwind_source: 0.93,
            regional_or_festival_plume: 0.08,
            routine_diurnal_traffic: 0.11,
          },
        }}
        pivots={SAMPLE_DOSSIER.direction_pivots}
        error={null}
      />,
    );

    expect(html).toContain('data-testid="direction-pivot-banner"');
    expect(html).toContain('Change Direction (Investigative Pivot)');
    expect(html).toContain('ಕನ್ನಡ KN');
    expect(html).toContain('1 gated &gt; fence');
  });

  it('renders DossierView preserving Kannada citations, Unresolved Questions, Authority card, Pin & Export controls', () => {
    expect(linkifyInlineCitations('Spike [C1] and news [C2].')).toBe(
      'Spike [[C1]](#citation-C1) and news [[C2]](#citation-C2).',
    );

    const html = renderToStaticMarkup(
      <DossierView
        investigationId="inv_peenya_01"
        stationName="Peenya"
        city="Bengaluru"
        anchorTs="2025-11-14T02:00:00Z"
        operatingMode="past_date"
        dossier={SAMPLE_DOSSIER}
        provenanceTier="agent_inferred"
        onPinToCasebook={() => {}}
      />,
    );

    expect(html).toContain('ಪೀಣ್ಯ ಕೈಗಾರಿಕಾ ಪ್ರದೇಶದಲ್ಲಿ ರಾತ್ರಿ ದಟ್ಟ ಹೊಗೆ');
    expect(html).toContain('Pin to Precedent Casebook');
    expect(html).toContain('/api/investigations/inv_peenya_01/export.md');
    expect(html).toContain('Export .pdf');
    expect(html).toContain('Unresolved Questions &amp; Required Field Verification');
    expect(html).toContain('KSPCB Regional Office - Peenya');
  });

  it('renders TelemetryCharts and full zero-login App cockpit cleanly', () => {
    const samplePrecedents: PrecedentEpisodeItem[] = [
      {
        precedent_id: 'prec_1',
        region_id: 'karnataka',
        station_id: 'ka_blr_btm',
        station_name: 'BTM Layout',
        city: 'Bengaluru',
        zone_type: 'residential',
        episode_ts: '2024-11-01T16:00:00Z',
        pollutant: 'pm25',
        peak_value: 312.0,
        pm25_pm10_ratio: 0.81,
        rh_pct: 72.0,
        wind_speed_ms: 1.4,
        wind_dir_deg: 85.0,
        blh_m: 210.0,
        season: 'postmonsoon_festive',
        hour_of_day: 21,
        signature_tags: ['city_wide_synchronous'],
        approximate_cause_title: 'Approximate Cause: Deepavali Nocturnal Plume',
        approximate_cause_summary: 'Corroborated city-wide firecracker surge.',
        dominant_hypothesis: 'regional_or_festival_plume',
        citations: [],
        provenance_tier: 'curated',
        source_investigation_id: null,
        updated_at: '2025-01-01T00:00:00Z',
      },
    ];

    const chartsHtml = renderToStaticMarkup(
      <TelemetryCharts
        stationName="Peenya (Bengaluru)"
        timeseries={null}
        precedents={samplePrecedents}
        anchorTs="2025-11-14T02:00:00Z"
        operatingMode="strict_replay"
      />,
    );
    expect(chartsHtml).toContain('Clamped &lt;= T');
    expect(chartsHtml).toContain('Precedent Casebook');

    const appHtml = renderToStaticMarkup(<App />);
    expect(appHtml).toContain('Karnataka Air-Quality Anomaly Investigator');
    expect(appHtml).toContain('Autonomous Investigation Trace');
  });
});
