import { renderToStaticMarkup } from 'react-dom/server';
import { describe, expect, it, vi } from 'vitest';
import {
  createInvestigation,
  fetchPublicConfig,
  fetchStationDayRibbon,
  fetchStationInspector,
  fetchStations,
  getExportMarkdownUrl,
  pinInvestigation,
  saveHandoffNote,
} from '../api/client';
import App, { resolveRuntimeMapsApiKey } from '../App';
import ActiveInvestigationView, {
  humanizeCitation,
  humanizeResearchStep,
} from '../components/ActiveInvestigationView';
import FinalBriefView, { linkifyInlineCitations } from '../components/FinalBriefView';
import HistoryScrubberBar, {
  buildUtcIsoFromIstDateHour,
  computeEffectiveWindowBounds,
  DEFAULT_PAST_DATE_WINDOW,
  extractIstHour,
  formatIstDateInput,
} from '../components/HistoryScrubberBar';
import SituationalMapView, {
  bearingDegrees,
  buildUpwindSectorPolygon,
  formatWindDisplay,
  GoogleMapsErrorBoundary,
  haversineDistanceKm,
} from '../components/SituationalMapView';
import TopBar from '../components/TopBar';
import {
  applySSEEvent,
  createInitialStreamState,
  hydrateStateFromDetail,
} from '../hooks/useInvestigationStream';
import {
  HYPOTHESIS_META,
  HYPOTHESIS_ORDER,
  type InvestigationDetailResponse,
  type InvestigationDossier,
  type PublicConfigResponse,
  type SSEEventEnvelope,
  type StationDayRibbonResponse,
  type StationInspectorResponse,
  type StationListItem,
} from '../types/api';

const SAMPLE_STATIONS: StationListItem[] = [
  {
    station_id: 'ka_blr_peenya',
    name: 'Peenya',
    city: 'Bengaluru',
    district: 'Bengaluru Urban',
    lat: 13.027,
    lon: 77.494,
    zone_type: 'industrial',
    tier: 'core',
    authority: 'KSPCB Regional Office - Peenya & BBMP Dasarahalli Zone',
    monitored_pollutants: ['pm25', 'pm10', 'no2', 'so2', 'co', 'o3'],
    latest_ts: '2025-11-14T02:00:00Z',
    latest_pm25: 248.4,
    latest_pm10: 318.0,
    latest_wind_speed_ms: 2.8,
    latest_wind_dir_deg: 292.0,
    latest_rh_pct: 64.0,
    sensor_status: 'ok',
    severity: 'extreme',
    active_anomaly_id: 'anom_ka_blr_peenya_20251114T0200Z',
  },
  {
    station_id: 'ka_blr_sanegurava',
    name: 'Sanegurava Halli',
    city: 'Bengaluru',
    district: 'Bengaluru Urban',
    lat: 12.991,
    lon: 77.534,
    zone_type: 'residential',
    tier: 'core',
    authority: 'KSPCB Bengaluru West',
    monitored_pollutants: ['pm25', 'pm10', 'no2', 'so2', 'co', 'o3'],
    latest_ts: '2025-11-14T02:00:00Z',
    latest_pm25: 36.2,
    latest_pm10: 74.0,
    latest_wind_speed_ms: 2.7,
    latest_wind_dir_deg: 290.0,
    latest_rh_pct: 65.0,
    sensor_status: 'ok',
    severity: 'normal',
    active_anomaly_id: null,
  },
];

const SAMPLE_INSPECTOR: StationInspectorResponse = {
  station_id: 'ka_blr_peenya',
  name: 'Peenya',
  city: 'Bengaluru',
  district: 'Bengaluru Urban',
  zone_type: 'industrial',
  tier: 'core',
  authority: 'KSPCB Regional Office - Peenya & BBMP Dasarahalli Zone',
  latest_ts: '2025-11-14T02:00:00Z',
  pm25: 248.4,
  pm10: 318.0,
  no2: 68.0,
  so2: 31.4,
  co: 2.15,
  o3: 18.0,
  wind_speed_ms: 2.8,
  wind_dir_deg: 292.0,
  wind_cardinal: 'WNW',
  wind_display: '2.8 m/s from WNW',
  rh_pct: 64.0,
  blh_m: 220.0,
  sensor_status: 'ok',
  severity: 'extreme',
  active_anomaly_id: 'anom_ka_blr_peenya_20251114T0200Z',
  is_no_recent_data: false,
  precedents: [
    {
      precedent_id: 'prec_peenya_01',
      region_id: 'karnataka',
      station_id: 'ka_blr_peenya',
      station_name: 'Peenya',
      city: 'Bengaluru',
      zone_type: 'industrial',
      episode_ts: '2025-01-19T01:00:00Z',
      pollutant: 'pm25',
      peak_value: 226.0,
      pm25_pm10_ratio: 0.77,
      rh_pct: 62.0,
      wind_speed_ms: 2.5,
      wind_dir_deg: 288.0,
      blh_m: 240.0,
      season: 'winter_dry',
      hour_of_day: 6,
      signature_tags: ['upwind_industrial_corridor'],
      approximate_cause_title: 'Overnight Phase-2 Boiler & Waste Smoke Plume',
      approximate_cause_summary: 'Isolated WNW industrial corridor spike while neighboring stations stayed clean.',
      dominant_hypothesis: 'localized_upwind_source',
      citations: [],
      provenance_tier: 'curated',
      source_investigation_id: null,
      updated_at: '2025-02-01T00:00:00Z',
    },
  ],
};

const SAMPLE_DOSSIER: InvestigationDossier = {
  headline_conclusion:
    'Local Industrial & Open-Burning Smoke Blowing From Peenya WNW Corridor',
  executive_summary_markdown:
    'Peenya climbed to **248 µg/m³** (`PM2.5/PM10 = 78%`) [C1] while nearby Bengaluru monitors stayed normal (`36–41 µg/m³`), ruling out city-wide smoke. Local Kannada reporting corroborated thick nocturnal smoke in Peenya Phase-2 [C2].',
  certainty_level: 'high',
  dominant_hypothesis: 'localized_upwind_source',
  hypotheses: [
    {
      hypothesis_id: 'localized_upwind_source',
      label: HYPOTHESIS_META.localized_upwind_source.label,
      probability: 0.81,
      independent_support: 0.93,
      status: 'leading',
      supporting_evidence: [
        'High fine-smoke ratio (78%) with elevated SO2 and CO while upwind neighbors stayed at 36 µg/m³.',
      ],
      contradicting_evidence: [],
      citation_ids: ['C1', 'C2'],
    },
    {
      hypothesis_id: 'regional_or_festival_plume',
      label: HYPOTHESIS_META.regional_or_festival_plume.label,
      probability: 0.08,
      independent_support: 0.11,
      status: 'downgraded',
      supporting_evidence: [],
      contradicting_evidence: ['Sanegurava Halli (5.9 km) remained clean at 36 µg/m³.'],
      citation_ids: ['C1'],
    },
    {
      hypothesis_id: 'routine_diurnal_traffic',
      label: HYPOTHESIS_META.routine_diurnal_traffic.label,
      probability: 0.06,
      independent_support: 0.14,
      status: 'downgraded',
      supporting_evidence: [],
      contradicting_evidence: ['4.1x above NAAQS limit before morning rush hour.'],
      citation_ids: ['C1'],
    },
    {
      hypothesis_id: 'humidity_inversion_artifact',
      label: HYPOTHESIS_META.humidity_inversion_artifact.label,
      probability: 0.03,
      independent_support: 0.09,
      status: 'ruled_out',
      supporting_evidence: [],
      contradicting_evidence: ['Moderate 64% humidity with strong SO2/CO combustion surge.'],
      citation_ids: ['C1'],
    },
    {
      hypothesis_id: 'sensor_fault',
      label: HYPOTHESIS_META.sensor_fault.label,
      probability: 0.02,
      independent_support: 0.04,
      status: 'ruled_out',
      supporting_evidence: [],
      contradicting_evidence: ['Smooth multi-hour rise and physically valid PM2.5 < PM10.'],
      citation_ids: ['C1'],
    },
  ],
  direction_pivots: [
    {
      pivot_id: 'piv_peenya_1',
      seq_ts: '2025-11-14T02:00:09Z',
      checkpoint: 'post_spatial',
      from_hypothesis: 'regional_or_festival_plume',
      to_hypothesis: 'localized_upwind_source',
      trigger_source: 'spatial_neighbor_check',
      rationale:
        'Neighboring Bengaluru monitors within 10 km stayed normal (36–41 µg/m³) under steady 2.8 m/s WNW winds, ruling out city-wide smoke and pointing to a local upwind emitter.',
    },
  ],
  spatial_summary: {
    wind_speed_ms: 2.9,
    wind_dir_deg: 292.0,
    blh_m: 215.0,
    nearest_active_km: 5.9,
    is_sparse_district: false,
    neighbors: [
      {
        station_id: 'ka_blr_sanegurava',
        name: 'Sanegurava Halli',
        city: 'Bengaluru',
        lat: 12.991,
        lon: 77.534,
        tier: 'core',
        distance_km: 5.9,
        bearing_deg: 132,
        sector_alignment: 'downwind',
        pm25_at_anchor: 36.2,
        baseline_pm25: 34.0,
        z_score_at_anchor: 0.2,
        spike_relationship: 'clean_normal',
      },
    ],
  },
  measurement_summary: {
    sensor_status: 'ok',
    pm25_pm10_ratio: 0.78,
    peak_pm25: 248.4,
    flatline_hours: 0,
  },
  matched_precedents: [SAMPLE_INSPECTOR.precedents[0]],
  citations: [
    {
      citation_id: 'C1',
      source_type: 'telemetry',
      title: 'KSPCB Peenya CAAQMS Hourly Observation',
      url: '#telemetry-peenya-20251114T0200Z',
      published_at: '2025-11-14T02:00:00Z',
      language: 'en',
      snippet: 'PM2.5=248.4 µg/m³, PM10=318.0 µg/m³, SO2=31.4 µg/m³, CO=2.15 mg/m³.',
      spatial_relevance: 'Target monitor (0.0 km)',
    },
    {
      citation_id: 'C2',
      source_type: 'news',
      title: 'ಪೀಣ್ಯ ಕೈಗಾರಿಕಾ ಪ್ರದೇಶದಲ್ಲಿ ರಾತ್ರಿ ದಟ್ಟ ಹೊಗೆ: ಸ್ಥಳೀಯರ ದೂರು (Prajavani)',
      url: 'https://www.prajavani.net/bengaluru/peenya-smoke-report',
      published_at: '2025-11-14T03:00:00Z',
      language: 'kn',
      snippet: 'Residents in Peenya Phase-2 reported dense black smoke upwind of the monitor.',
      spatial_relevance: '1.8 km WNW (upwind) of Peenya',
    },
    {
      citation_id: 'C3',
      source_type: 'youtube_video',
      title: 'Bengaluru Peenya Industrial Corridor Morning Smoke Visuals',
      url: 'https://www.youtube.com/watch?v=dQw4w9WgXcQ',
      published_at: '2025-11-14T03:15:00Z',
      language: 'en',
      snippet: 'Local broadcast clip showing dark plume over Peenya Phase-2.',
      spatial_relevance: 'Peenya Industrial Estate',
    },
  ],
  unresolved_questions: [
    'Inspect Phase-2 boiler stacks and ward waste transfer plots along the 292° WNW corridor to confirm the exact emitter.',
  ],
  tool_warnings: ['Civic notice feed returned 0 active roadwork advisories for Dasarahalli ward.'],
  authority_recommendation: {
    authority_id: 'kspcb_industrial_inspectorate',
    authority_title: 'KSPCB Regional Office - Peenya & Industrial Environmental Inspectorate',
    confidence: 0.91,
    rationale: 'Combustion gas surge (SO2 + CO) isolated to Peenya industrial estate under WNW winds.',
    recommended_actions: [
      'Dispatch KSPCB Peenya inspectorate to audit overnight boiler and DG-set logs in Phase-2 WNW sector.',
      'Coordinate with BBMP Dasarahalli marshals to check open industrial waste burning.',
      'Re-check Peenya PM2.5 dispersion once daytime mixing layer lifts after 11:00 IST.',
    ],
  },
  checkpoint_history: [
    {
      step_index: 1,
      checkpoint_id: 'post_measurement',
      short_label: '1. Initial',
      probabilities: {
        localized_upwind_source: 0.34,
        regional_or_festival_plume: 0.42,
        humidity_inversion_artifact: 0.12,
        routine_diurnal_traffic: 0.08,
        sensor_fault: 0.04,
      },
      deltas_pct: {
        localized_upwind_source: 0,
        regional_or_festival_plume: 0,
        humidity_inversion_artifact: 0,
        routine_diurnal_traffic: 0,
        sensor_fault: 0,
      },
      pivot_triggered: false,
    },
    {
      step_index: 2,
      checkpoint_id: 'post_spatial',
      short_label: '2. Wind Check',
      probabilities: {
        localized_upwind_source: 0.72,
        regional_or_festival_plume: 0.11,
        humidity_inversion_artifact: 0.07,
        routine_diurnal_traffic: 0.07,
        sensor_fault: 0.03,
      },
      deltas_pct: {
        localized_upwind_source: 38,
        regional_or_festival_plume: -31,
        humidity_inversion_artifact: -5,
        routine_diurnal_traffic: -1,
        sensor_fault: -1,
      },
      pivot_triggered: true,
    },
    {
      step_index: 3,
      checkpoint_id: 'final',
      short_label: '3. Final',
      probabilities: {
        localized_upwind_source: 0.81,
        regional_or_festival_plume: 0.08,
        humidity_inversion_artifact: 0.03,
        routine_diurnal_traffic: 0.06,
        sensor_fault: 0.02,
      },
      deltas_pct: {
        localized_upwind_source: 9,
        regional_or_festival_plume: -3,
        humidity_inversion_artifact: -4,
        routine_diurnal_traffic: -1,
        sensor_fault: -1,
      },
      pivot_triggered: true,
    },
  ],
  thought_steps: [
    {
      step_number: 1,
      question: 'Is the Peenya sensor faulty or stuck?',
      checked_summary:
        'Hourly PM2.5 rose smoothly to 248 µg/m³ alongside PM10 (318 µg/m³), SO2, and CO.',
      probability_update: 'Broken or Drifting Sensor 4% → 2%',
      citation_ids: ['C1'],
      phase: 'measurement',
    },
    {
      step_number: 2,
      question: 'Is this happening across Bengaluru or isolated to Peenya?',
      checked_summary:
        'Sanegurava Halli (5.9 km away) stayed at 36 µg/m³ under 2.8 m/s WNW winds.',
      probability_update: 'Local Source Upwind 34% → 72%',
      citation_ids: ['C1'],
      phase: 'spatial',
    },
  ],
  baseline_curve: [
    { ts: '2025-11-13T20:30:00Z', label_ist: '02:00', actual_pm25: 62, baseline_pm25: 48 },
    { ts: '2025-11-13T22:30:00Z', label_ist: '04:00', actual_pm25: 118, baseline_pm25: 52 },
    { ts: '2025-11-14T00:30:00Z', label_ist: '06:00', actual_pm25: 194, baseline_pm25: 58 },
    { ts: '2025-11-14T02:00:00Z', label_ist: '07:30', actual_pm25: 248, baseline_pm25: 61 },
  ],
};

describe('Temporal Fencing, IST Scrubber Math & Spatial Geometry', () => {
  it('computes default [-48h, +7d] in past_date mode and locks <= T in strict_replay', () => {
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

  it('converts UTC timestamps to IST date & hour slots and back deterministically', () => {
    // 2025-11-14T02:30:00Z == 2025-11-14 08:00 IST
    const utcIso = '2025-11-14T02:30:00Z';
    expect(formatIstDateInput(utcIso)).toBe('2025-11-14');
    expect(extractIstHour(utcIso)).toBe(8);
    expect(buildUtcIsoFromIstDateHour('2025-11-14', 8)).toBe('2025-11-14T02:30:00Z');
  });

  it('computes Haversine distances, wind cardinal formatting, and upwind sector polygons', () => {
    expect(HYPOTHESIS_ORDER).toHaveLength(5);
    const distKm = haversineDistanceKm(13.027, 77.494, 12.991, 77.534);
    expect(distKm).toBeGreaterThan(4.5);
    expect(distKm).toBeLessThan(7.0);

    const brng = bearingDegrees(13.027, 77.494, 12.991, 77.534);
    expect(brng).toBeGreaterThan(110);
    expect(brng).toBeLessThan(160);

    expect(formatWindDisplay(2.8, 292)).toBe('2.8 m/s from WNW');
    expect(formatWindDisplay(0.6, 180)).toBe('0.6 m/s Calm');
    expect(formatWindDisplay(null, null)).toBe('No Data');

    const cone = buildUpwindSectorPolygon(13.027, 77.494, 292, 15, 10);
    expect(cone).toHaveLength(13);
    expect(cone[0]).toEqual({ lat: 13.027, lng: 77.494 });
  });
});

describe('SSE Investigation Stream Reducer & Reconnect Deduplication', () => {
  it('accumulates thinking deltas, checkpoint scoreHistory, pivots, and deduplicates reconnects', () => {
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
          delta_text: 'Checking Peenya sensor readings ',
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
          delta_text: 'and nearby monitors.',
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
          title: 'Sensor Sanity Check',
          summary: 'Valid combustion physics (PM2.5/PM10 = 0.78).',
          language_scope: ['en'],
          citations_found: 1,
          temporal_dropped_count: 2,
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
            humidity_inversion_artifact: 0.07,
            localized_upwind_source: 0.76,
            regional_or_festival_plume: 0.08,
            routine_diurnal_traffic: 0.06,
          },
          independent_support: {
            sensor_fault: 0.04,
            humidity_inversion_artifact: 0.18,
            localized_upwind_source: 0.93,
            regional_or_festival_plume: 0.1,
            routine_diurnal_traffic: 0.12,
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
          pinned_precedent_id: null,
          lead_interaction_id: 'v1_int_abc123',
          dossier: SAMPLE_DOSSIER,
        },
      },
    ];

    for (const frame of frames) {
      state = applySSEEvent(state, frame);
    }

    // Replaying frames on reconnect is strictly idempotent
    state = applySSEEvent(state, frames[1]);
    state = applySSEEvent(state, frames[5]);

    expect(state.connectionState).toBe('completed');
    expect(state.thinkingTurns).toHaveLength(1);
    expect(state.thinkingTurns[0].text).toBe(
      'Checking Peenya sensor readings and nearby monitors.',
    );
    expect(state.scoreHistory).toHaveLength(1);
    expect(state.pivots).toHaveLength(1);
    expect(state.dossier?.checkpoint_history).toHaveLength(3);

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
      handoff_note: 'Logged for KSPCB Peenya inspectorate',
      handoff_dispatched_at: '2025-11-14T02:05:00Z',
    };
    const hydrated = hydrateStateFromDetail(detailSnapshot);
    expect(hydrated.provenanceTier).toBe('curated');
    expect(hydrated.dossier?.dominant_hypothesis).toBe('localized_upwind_source');
  });
});

describe('Typed VayuDrishti REST API Client Wrappers', () => {
  it('constructs exact /api/* URLs for inspector, day-ribbon, investigations, pin, and handoff', async () => {
    const fetchMock = vi.fn().mockResolvedValue({
      ok: true,
      json: async () => ({
        investigation_id: 'inv_99',
        handoff_note: 'Patrol WNW sector [C1]',
        dispatched_at: '2025-11-14T02:10:00Z',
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

    await fetchStationInspector('ka_blr_peenya', {
      mode: 'past_date',
      as_of_ts: '2025-11-14T02:00:00Z',
    });
    expect(fetchMock.mock.calls[1][0]).toBe(
      '/api/stations/ka_blr_peenya/inspector?mode=past_date&as_of_ts=2025-11-14T02%3A00%3A00Z',
    );

    await fetchStationDayRibbon('ka_blr_peenya', {
      date: '2025-11-14',
      mode: 'strict_replay',
      as_of_ts: '2025-11-14T02:00:00Z',
    });
    expect(fetchMock.mock.calls[2][0]).toBe(
      '/api/stations/ka_blr_peenya/day-ribbon?date=2025-11-14&mode=strict_replay&as_of_ts=2025-11-14T02%3A00%3A00Z',
    );

    await createInvestigation({
      station_id: 'ka_blr_peenya',
      operating_mode: 'strict_replay',
      anchor_ts: '2025-11-14T02:00:00Z',
      window_end_ts: '2025-11-14T02:00:00Z',
    });
    expect(fetchMock.mock.calls[3][0]).toBe('/api/investigations');
    expect(fetchMock.mock.calls[3][1].method).toBe('POST');

    await pinInvestigation('inv_99', { curator_note: 'Verified' });
    expect(fetchMock.mock.calls[4][0]).toBe('/api/investigations/inv_99/pin');

    const handoffRes = await saveHandoffNote('inv_99', {
      handoff_note: 'Patrol WNW sector [C1]',
    });
    expect(fetchMock.mock.calls[5][0]).toBe('/api/investigations/inv_99/handoff');
    expect(fetchMock.mock.calls[5][1].method).toBe('POST');
    expect(handoffRes.handoff_note).toBe('Patrol WNW sector [C1]');

    fetchMock.mockResolvedValueOnce({
      ok: true,
      json: async () =>
        ({
          region_id: 'karnataka',
          google_maps_api_key: 'AIzaSyRuntimePublicMapsKey',
        }) satisfies PublicConfigResponse,
    });
    const pubCfg = await fetchPublicConfig();
    expect(pubCfg.google_maps_api_key).toBe('AIzaSyRuntimePublicMapsKey');
    expect(getExportMarkdownUrl('inv_99')).toBe('/api/investigations/inv_99/export.md');

    vi.unstubAllGlobals();
  });
});

describe('VayuDrishti 3-Stage Progressive UI & Zero-Fallback Contracts', () => {
  it('renders TopBar and HistoryScrubberBar with 24h IST ribbon and Strict Replay [<= T] lock', () => {
    const sampleRibbon: StationDayRibbonResponse = {
      station_id: 'ka_blr_peenya',
      date: '2025-11-14',
      min_date: '2023-01-01',
      max_date: '2025-12-31',
      hours: Array.from({ length: 24 }, (_, hr) => ({
        hour_ist: hr,
        label_ist: `${String(hr).padStart(2, '0')}:00`,
        anchor_ts: buildUtcIsoFromIstDateHour('2025-11-14', hr),
        pm25: hr > 8 ? null : hr === 7 ? 248.4 : 52.0,
        baseline_pm25: 48.0,
        severity: hr === 7 ? 'extreme' : 'normal',
        has_spike: hr === 7,
        is_locked_future: hr > 8,
      })),
      notable_anomalies: [
        {
          anomaly_id: 'anom_peenya_1',
          station_id: 'ka_blr_peenya',
          station_name: 'Peenya',
          city: 'Bengaluru',
          pollutant: 'pm25',
          onset_ts: '2025-11-14T00:00:00Z',
          peak_ts: '2025-11-14T02:00:00Z',
          end_ts: '2025-11-14T05:00:00Z',
          duration_hours: 5,
          peak_value: 248.4,
          baseline_value: 54.0,
          z_score: 5.8,
          anomaly_probability: 0.99,
          severity: 'extreme',
          detector_source: 'timesfm',
          pm25_pm10_ratio: 0.78,
          rh_at_peak: 64.0,
          wind_speed_at_peak: 2.8,
          wind_dir_at_peak: 292.0,
          blh_at_peak: 220.0,
          pre_sanity_flags: [],
        },
      ],
    };

    const topHtml = renderToStaticMarkup(
      <TopBar
        activeView="map"
        operatingMode="strict_replay"
        onSelectLiveMode={() => {}}
        onSelectHistoryMode={() => {}}
        activeRegionId="delhi"
        onSelectRegion={() => {}}
        theme="light"
        onToggleTheme={() => {}}
      />,
    );
    expect(topHtml).toContain('VayuDrishti');
    expect(topHtml).toContain('Air Pollution Cause Investigator');
    expect(topHtml).toContain('Karnataka');
    expect(topHtml).toContain('Delhi NCR');
    expect(topHtml).toContain('data-testid="region-switch-delhi"');
    expect(topHtml).toContain('Live Now');
    expect(topHtml).toContain('History');

    const ribbonHtml = renderToStaticMarkup(
      <HistoryScrubberBar
        operatingMode="strict_replay"
        onModeChange={() => {}}
        anchorTs="2025-11-14T02:00:00Z"
        onAnchorTsChange={() => {}}
        dayRibbon={sampleRibbon}
        onSelectNotableSpike={() => {}}
        windowOverride={DEFAULT_PAST_DATE_WINDOW}
        onWindowOverrideChange={() => {}}
      />,
    );
    expect(ribbonHtml).toContain('data-testid="strict-replay-badge"');
    expect(ribbonHtml).toContain('Strict Replay [≤ T]');
    expect(ribbonHtml).toContain('Peenya, Bengaluru · 248 µg/m³');
  });

  it('renders honest error state without any SVG fallback map when Maps key is missing, and renders Google Maps + Sensor Inspector when configured', () => {
    const runtimeCfg: PublicConfigResponse = {
      region_id: 'karnataka',
      google_maps_api_key: 'AIzaSyRuntimeReferrerRestrictedMapsKey',
    };
    const emptyCfg: PublicConfigResponse = {
      region_id: 'karnataka',
      google_maps_api_key: '',
    };

    expect(resolveRuntimeMapsApiKey(runtimeCfg, true, '')).toBe(
      'AIzaSyRuntimeReferrerRestrictedMapsKey',
    );
    expect(resolveRuntimeMapsApiKey(null, false, 'AIzaSyDevFallback')).toBe('');
    expect(resolveRuntimeMapsApiKey(emptyCfg, true, undefined)).toBe('');

    const missingKeyHtml = renderToStaticMarkup(
      <SituationalMapView
        stations={SAMPLE_STATIONS}
        googleMapsApiKey=""
        publicConfigSettled
        isLoadingNetwork={false}
        networkError={null}
        onRetryNetwork={() => {}}
        selectedStationId={null}
        onSelectStation={() => {}}
        onClearSelection={() => {}}
        inspector={null}
        isLoadingInspector={false}
        inspectorError={null}
        onInspectPrecedentDate={() => {}}
        onInvestigateCause={() => {}}
        isLaunchingInvestigation={false}
        theme="light"
      />,
    );
    expect(missingKeyHtml).toContain('data-testid="map-honest-error-state"');
    expect(missingKeyHtml).toContain('data-testid="map-retry-btn"');
    expect(missingKeyHtml).not.toContain('<svg');
    expect(missingKeyHtml).toContain('Why is the air bad right here?');

    const inspectorOpenHtml = renderToStaticMarkup(
      <SituationalMapView
        stations={SAMPLE_STATIONS}
        googleMapsApiKey="AIzaSyRuntimeReferrerRestrictedMapsKey"
        publicConfigSettled
        isLoadingNetwork={false}
        networkError={null}
        onRetryNetwork={() => {}}
        selectedStationId="ka_blr_peenya"
        onSelectStation={() => {}}
        onClearSelection={() => {}}
        inspector={SAMPLE_INSPECTOR}
        isLoadingInspector={false}
        inspectorError={null}
        onInspectPrecedentDate={() => {}}
        onInvestigateCause={() => {}}
        isLaunchingInvestigation={false}
        theme="light"
      />,
    );
    expect(inspectorOpenHtml).toContain('data-testid="vayudrishti-google-map"');
    expect(inspectorOpenHtml).toContain('data-testid="sensor-inspector-drawer"');
    expect(inspectorOpenHtml).toContain('Peenya, Bengaluru');
    expect(inspectorOpenHtml).toContain('2.8 m/s from WNW');
    expect(inspectorOpenHtml).toContain('Similar Past Episodes (1)');
    expect(inspectorOpenHtml).toContain('Curated');
    expect(inspectorOpenHtml).toContain('Inspect Date');
    expect(inspectorOpenHtml).toContain('Investigate Cause');
  });

  it('renders ActiveInvestigationView with checkpoint tabs, Direction Pivot callout, and bilingual Sources Consulted', () => {
    const html = renderToStaticMarkup(
      <ActiveInvestigationView
        stationName="Peenya"
        city="Bengaluru"
        authority="KSPCB Regional Office - Peenya"
        pm25={248.4}
        severity="extreme"
        operatingMode="strict_replay"
        anchorTs="2025-11-14T02:00:00Z"
        connectionState="completed"
        runInfo={null}
        thinkingTurns={[
          {
            turn_index: 1,
            text: 'Checked Peenya PM2.5/PM10 ratio and neighboring monitors.',
            is_complete: true,
            updated_at: '2025-11-14T02:00:05Z',
          },
        ]}
        researchSteps={[
          {
            step_id: 'step_web',
            phase: 'corroboration_web',
            tool_name: 'corroborate_external_sources',
            status: 'completed',
            title: 'Local News & Report Search',
            summary: 'Found Kannada Prajavani report on Peenya Phase-2 smoke.',
            language_scope: ['en', 'kn'],
            citations_found: 2,
            temporal_dropped_count: 1,
            metrics: {},
          },
        ]}
        latestScores={null}
        scoreHistory={[]}
        pivots={SAMPLE_DOSSIER.direction_pivots}
        dossier={SAMPLE_DOSSIER}
        error={null}
        onBackToMap={() => {}}
        onOpenFinalBrief={() => {}}
      />,
    );

    expect(html).toContain('1. Initial');
    expect(html).toContain('2. Wind Check');
    expect(html).toContain('3. Final');
    expect(html).toContain('Thought Process');
    expect(html).toContain('data-testid="direction-pivot-callout"');
    expect(html).toContain('Agent Changed Direction');
    expect(html).toContain('Local Factory, Waste Burning, or Dust Upwind');
    expect(html).toContain('>Sources<');
    expect(html).toContain('Peenya Sensor');
    expect(html).toContain('ಪೀಣ್ಯ ಕೈಗಾರಿಕಾ ಪ್ರದೇಶದಲ್ಲಿ ರಾತ್ರಿ ದಟ್ಟ ಹೊಗೆ');
    expect(html).toContain('prajavani.net');
    expect(html).toContain('ಕನ್ನಡ');
    expect(html).toContain('Video');
    expect(html).not.toContain('>EN<');
    expect(html).not.toContain('Residents in Peenya Phase-2 reported dense black smoke');
    expect(html).toContain('data-testid="temporal-gate-notice"');
    expect(html).toContain('1 post-incident item excluded');
    expect(html).toContain('Open Final Brief');

    // Verify minimalist live check rows (zero warning icon on 0-match external checks, zero badge soup)
    const streamingHtml = renderToStaticMarkup(
      <ActiveInvestigationView
        stationName="Peenya"
        city="Bengaluru"
        authority="KSPCB Regional Office - Peenya"
        pm25={248.4}
        severity="extreme"
        operatingMode="past_date"
        anchorTs="2025-11-14T02:00:00Z"
        connectionState="streaming"
        runInfo={null}
        thinkingTurns={[]}
        researchSteps={[
          {
            step_id: 's1',
            phase: 'measurement',
            tool_name: 'inspect_measurement_integrity',
            status: 'completed',
            title: 'Stage-1 Telemetry & Sensor Sanity Gate (Peenya)',
            summary: 'Sensor verified.',
            language_scope: ['en'],
            citations_found: 1,
            temporal_dropped_count: 0,
            metrics: { sensor_status: 'ok' },
          },
          {
            step_id: 's2',
            phase: 'corroboration_youtube',
            tool_name: 'youtube_discovery_and_video',
            status: 'warning',
            title: 'Quota-Safe YouTube Broadcast & Multimodal Video Check',
            summary: 'Quota-safe YouTube EN+KN check completed: 0 short public clips matched',
            language_scope: ['en', 'kn'],
            citations_found: 0,
            temporal_dropped_count: 2,
            metrics: {},
          },
        ]}
        latestScores={null}
        scoreHistory={[]}
        pivots={[]}
        dossier={null}
        error={null}
        onBackToMap={() => {}}
        onOpenFinalBrief={() => {}}
      />,
    );
    expect(streamingHtml).toContain('Station sensor');
    expect(streamingHtml).toContain('Verified');
    expect(streamingHtml).toContain('Local video');
    expect(streamingHtml).toContain('None');
    expect(streamingHtml).toContain('horizontal_rule');
    expect(streamingHtml).not.toContain('>warning<');
    expect(streamingHtml).not.toContain('Quota-Safe');

    // Verify humanizeCitation & humanizeResearchStep legacy SQLite sanitization
    const legacyTel = humanizeCitation({
      citation_id: 'C1',
      source_type: 'telemetry',
      title: 'CAAQMS Telemetry & Sanity Check — Silk Board (Bengaluru)',
      url: '#telemetry-silk',
      published_at: '2025-11-14T02:00:00Z',
      language: 'en',
      snippet: 'PM2.5=192.0 ug/m3, ratio=0.74, sensor_status=ok, flatline_hours=0, z=6.1.',
    });
    expect(legacyTel.title).toBe('Silk Board Sensor');
    expect(legacyTel.sourceTag).toBe('Sensor');
    expect(legacyTel.note).toContain('192.0 µg/m³');
    expect(legacyTel.note).not.toContain('sensor_status');

    const hindiCit = humanizeCitation({
      citation_id: 'C4',
      source_type: 'news',
      title: 'वजीरपुर औद्योगिक क्षेत्र में रात को फैक्ट्री धुएं पर कार्रवाई',
      url: 'https://navbharattimes.indiatimes.com/metro/delhi/wazirpur-smoke',
      published_at: '2025-11-15T01:30:00Z',
      language: 'hi',
      snippet: 'वजीरपुर में बॉयलर धुएं की शिकायत।',
    });
    expect(hindiCit.isHindi).toBe(true);
    expect(hindiCit.isKannada).toBe(false);
    expect(hindiCit.sourceTag).toBe('navbharattimes.indiatimes.com');

    expect(
      humanizeResearchStep({
        step_id: 's_prec',
        phase: 'precedent',
        tool_name: 'search_precedent_casebook',
        status: 'completed',
        title: 'Historical Precedent Casebook Lookup',
        summary: 'Matched 3 episodes.',
        language_scope: ['en'],
        citations_found: 3,
        temporal_dropped_count: 0,
        metrics: {},
      }),
    ).toMatchObject({ label: 'Past episodes', outcome: '3 matched' });
  });

  it('renders FinalBriefView with 4 key measurements, Spike vs Normal SVG chart, bilingual citations, Open Questions, Authority Handoff & Export controls', () => {
    expect(linkifyInlineCitations('Spike [C1] and Kannada report [C2].')).toBe(
      'Spike [[C1]](#citation-C1) and Kannada report [[C2]](#citation-C2).',
    );

    const html = renderToStaticMarkup(
      <FinalBriefView
        investigationId="inv_peenya_01"
        stationName="Peenya"
        city="Bengaluru"
        anchorTs="2025-11-14T02:00:00Z"
        operatingMode="past_date"
        pm25={248.4}
        dossier={SAMPLE_DOSSIER}
        provenanceTier="agent_inferred"
        onBackToInvestigation={() => {}}
        onPinToCasebook={() => {}}
        onInspectPrecedentDate={() => {}}
      />,
    );

    expect(html).toContain('PRIMARY FINDING');
    expect(html).toContain('4.1× NAAQS 60 µg/m³ limit');
    expect(html).toContain('Fine Smoke Share');
    expect(html).toContain('78%');
    expect(html).toContain('data-testid="spike-vs-baseline-chart"');
    expect(html).toContain('ಪೀಣ್ಯ ಕೈಗಾರಿಕಾ ಪ್ರದೇಶದಲ್ಲಿ ರಾತ್ರಿ ದಟ್ಟ ಹೊಗೆ');
    expect(html).toContain('Open Questions &amp; Field Checks Needed');
    expect(html).toContain('VERIFIED AUTHORITIES');
    expect(html).toContain('Jurisdiction Verified');
    expect(html).toContain('data-testid="handoff-note-textarea"');
    expect(html).toContain('Pin to Casebook');
    expect(html).toContain('Copy Summary');
    expect(html).toContain('/api/investigations/inv_peenya_01/export.md');
    expect(html).toContain('Print / PDF');

    const appHtml = renderToStaticMarkup(<App />);
    expect(appHtml).toContain('VayuDrishti');
    expect(appHtml).toContain('Loading Sensor Network &amp; Map');

    const boundaryFallbackHtml = renderToStaticMarkup(
      <GoogleMapsErrorBoundary fallback={<div data-testid="maps-boundary-fallback">Map Error</div>}>
        <div>Map Ready</div>
      </GoogleMapsErrorBoundary>,
    );
    expect(boundaryFallbackHtml).toContain('Map Ready');
  });
});
