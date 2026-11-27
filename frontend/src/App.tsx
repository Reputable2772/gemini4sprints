import { useCallback, useEffect, useMemo, useState } from 'react';
import { AlertCircle, Flame, RefreshCw } from 'lucide-react';
import {
  createInvestigation,
  fetchAnomalies,
  fetchHealth,
  fetchPrecedents,
  fetchPublicConfig,
  fetchStations,
  fetchStationTimeseries,
  pinInvestigation,
} from './api/client';
import DossierView from './components/DossierView';
import InvestigationTimeline from './components/InvestigationTimeline';
import KarnatakaMap from './components/KarnatakaMap';
import ModeToolbar, {
  computeEffectiveWindowBounds,
  DEFAULT_PAST_DATE_WINDOW,
  type TemporalWindowOverride,
} from './components/ModeToolbar';
import TelemetryCharts from './components/TelemetryCharts';
import { useInvestigationStream } from './hooks/useInvestigationStream';
import type {
  AnomalyItem,
  GoldenScenarioPreset,
  HealthResponse,
  MapDefaultCenter,
  OperatingMode,
  PrecedentEpisodeItem,
  PublicConfigResponse,
  StationListItem,
  StationTimeseriesResponse,
} from './types/api';

/**
 * Resolves the browser Google Maps JS API key from runtime `/api/public-config`,
 * falling back to `import.meta.env.VITE_GOOGLE_MAPS_API_KEY || ""` only when
 * `/api/public-config` settles empty in standalone Vite dev.
 */
export function resolveRuntimeMapsApiKey(
  publicConfig: PublicConfigResponse | null,
  publicConfigSettled = true,
  viteDevFallbackKey: string | undefined = import.meta.env?.VITE_GOOGLE_MAPS_API_KEY as
    | string
    | undefined,
): string {
  const runtimeKey = (publicConfig?.google_maps_api_key ?? '').trim();
  if (runtimeKey) {
    return runtimeKey;
  }
  if (!publicConfigSettled) {
    return '';
  }
  return (viteDevFallbackKey || '').trim();
}

const FALLBACK_STATIONS: StationListItem[] = [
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
    latest_wind_speed_ms: 2.9,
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
    latest_wind_speed_ms: 2.8,
    latest_wind_dir_deg: 290.0,
    latest_rh_pct: 65.0,
    sensor_status: 'ok',
    severity: 'normal',
    active_anomaly_id: null,
  },
  {
    station_id: 'ka_blr_hebbal',
    name: 'Hebbal',
    city: 'Bengaluru',
    district: 'Bengaluru Urban',
    lat: 13.0358,
    lon: 77.597,
    zone_type: 'traffic',
    tier: 'core',
    authority: 'KSPCB Bengaluru North',
    monitored_pollutants: ['pm25', 'pm10', 'no2', 'so2', 'co', 'o3'],
    latest_ts: '2025-11-14T02:00:00Z',
    latest_pm25: 41.0,
    latest_pm10: 82.5,
    latest_wind_speed_ms: 2.7,
    latest_wind_dir_deg: 295.0,
    latest_rh_pct: 66.0,
    sensor_status: 'ok',
    severity: 'normal',
    active_anomaly_id: null,
  },
  {
    station_id: 'ka_blr_btm',
    name: 'BTM Layout',
    city: 'Bengaluru',
    district: 'Bengaluru Urban',
    lat: 12.9135,
    lon: 77.5951,
    zone_type: 'residential',
    tier: 'core',
    authority: 'KSPCB Bengaluru South',
    monitored_pollutants: ['pm25', 'pm10', 'no2', 'so2', 'co', 'o3'],
    latest_ts: '2025-11-14T02:00:00Z',
    latest_pm25: 44.5,
    latest_pm10: 88.0,
    latest_wind_speed_ms: 2.4,
    latest_wind_dir_deg: 288.0,
    latest_rh_pct: 67.0,
    sensor_status: 'ok',
    severity: 'normal',
    active_anomaly_id: null,
  },
  {
    station_id: 'ka_klb_lbs_nagar',
    name: 'Lal Bahadur Shastri Nagar',
    city: 'Kalaburagi',
    district: 'Kalaburagi',
    lat: 17.3297,
    lon: 76.8343,
    zone_type: 'residential',
    tier: 'core',
    authority: 'KSPCB Regional Office - Kalaburagi',
    monitored_pollutants: ['pm25', 'pm10', 'no2', 'so2', 'co', 'o3'],
    latest_ts: '2025-11-14T02:00:00Z',
    latest_pm25: 52.0,
    latest_pm10: 96.0,
    latest_wind_speed_ms: 1.1,
    latest_wind_dir_deg: 75.0,
    latest_rh_pct: 78.0,
    sensor_status: 'ok',
    severity: 'moderate',
    active_anomaly_id: null,
  },
];

export function App() {
  const [operatingMode, setOperatingMode] = useState<OperatingMode>('past_date');
  const [selectedStationId, setSelectedStationId] = useState<string>('ka_blr_peenya');
  const [selectedAnomalyId, setSelectedAnomalyId] = useState<string | null>(
    'anom_ka_blr_peenya_20251114T0200Z',
  );
  const [anchorTs, setAnchorTs] = useState<string>('2025-11-14T02:00:00Z');
  const [windowOverride, setWindowOverride] = useState<TemporalWindowOverride>(
    DEFAULT_PAST_DATE_WINDOW,
  );

  const [publicConfig, setPublicConfig] = useState<PublicConfigResponse | null>(null);
  const [publicConfigSettled, setPublicConfigSettled] = useState<boolean>(false);
  const [health, setHealth] = useState<HealthResponse | null>(null);
  const [stations, setStations] = useState<StationListItem[]>(FALLBACK_STATIONS);
  const [defaultCenter, setDefaultCenter] = useState<MapDefaultCenter>({
    lat: 14.5204,
    lon: 75.7224,
    zoom: 7,
  });
  const [anomalies, setAnomalies] = useState<AnomalyItem[]>([]);
  const [precedents, setPrecedents] = useState<PrecedentEpisodeItem[]>([]);
  const [timeseries, setTimeseries] = useState<StationTimeseriesResponse | null>(null);
  const [isLoadingTimeseries, setIsLoadingTimeseries] = useState<boolean>(false);
  const [apiBanner, setApiBanner] = useState<string | null>(null);

  const [activeInvestigationId, setActiveInvestigationId] = useState<string | null>(null);
  const [activeStreamUrl, setActiveStreamUrl] = useState<string | null>(null);
  const [isLaunchingRun, setIsLaunchingRun] = useState<boolean>(false);
  const [isPinning, setIsPinning] = useState<boolean>(false);

  const stream = useInvestigationStream(activeInvestigationId, {
    streamUrl: activeStreamUrl,
  });

  const asOfQueryParam = operatingMode === 'live' ? null : anchorTs;

  // Load runtime public config, regional network stations, flagged anomalies, precedents, and health
  const refreshNetworkData = useCallback(async () => {
    const [publicConfigRes, healthRes, stationsRes, anomaliesRes, precedentsRes] =
      await Promise.allSettled([
        fetchPublicConfig(),
        fetchHealth(),
        fetchStations({
          region_id: 'karnataka',
          mode: operatingMode,
          as_of_ts: asOfQueryParam,
        }),
        fetchAnomalies({
          region_id: 'karnataka',
          mode: operatingMode,
          as_of_ts: asOfQueryParam,
          limit: 50,
        }),
        fetchPrecedents({
          region_id: 'karnataka',
          mode: operatingMode,
          as_of_ts: asOfQueryParam,
          limit: 50,
        }),
      ]);

    if (publicConfigRes.status === 'fulfilled') {
      setPublicConfig(publicConfigRes.value);
    }
    setPublicConfigSettled(true);

    if (healthRes.status === 'fulfilled') {
      setHealth(healthRes.value);
    }

    if (stationsRes.status === 'fulfilled' && stationsRes.value.stations.length > 0) {
      setStations(stationsRes.value.stations);
      setDefaultCenter(stationsRes.value.default_center);
      setApiBanner(null);
    } else if (stationsRes.status === 'rejected') {
      setApiBanner(
        'Backend API (/api/*) not yet reachable — rendering embedded Karnataka station preview until FastAPI starts.',
      );
    }

    if (anomaliesRes.status === 'fulfilled') {
      setAnomalies(anomaliesRes.value.anomalies);
    }

    if (precedentsRes.status === 'fulfilled') {
      setPrecedents(precedentsRes.value.precedents);
    }
  }, [operatingMode, asOfQueryParam]);

  useEffect(() => {
    void refreshNetworkData();
  }, [refreshNetworkData]);

  // Load station multi-pollutant timeseries whenever station, mode, or anchor timestamp changes
  useEffect(() => {
    if (!selectedStationId) return undefined;
    let cancelled = false;
    setIsLoadingTimeseries(true);

    const anchorMs = Date.parse(anchorTs);
    const computedStart = !Number.isNaN(anchorMs)
      ? new Date(anchorMs - 7 * 24 * 3600_000).toISOString().replace(/\.\d{3}Z$/, 'Z')
      : null;

    fetchStationTimeseries(selectedStationId, {
      start_ts: operatingMode === 'live' ? null : computedStart,
      end_ts: operatingMode === 'live' ? null : anchorTs,
      mode: operatingMode,
      as_of_ts: asOfQueryParam,
    })
      .then((res) => {
        if (!cancelled) {
          setTimeseries(res);
        }
      })
      .catch(() => {
        if (!cancelled) {
          setTimeseries(null);
        }
      })
      .finally(() => {
        if (!cancelled) {
          setIsLoadingTimeseries(false);
        }
      });

    return () => {
      cancelled = true;
    };
  }, [selectedStationId, anchorTs, operatingMode, asOfQueryParam]);

  const googleMapsApiKey = useMemo(
    () => resolveRuntimeMapsApiKey(publicConfig, publicConfigSettled),
    [publicConfig, publicConfigSettled],
  );

  const selectedStation = useMemo(
    () =>
      stations.find((s) => s.station_id === selectedStationId) ?? {
        station_id: selectedStationId,
        name: selectedStationId,
        city: 'Karnataka',
        district: 'Karnataka',
        lat: 13.027,
        lon: 77.494,
        zone_type: 'industrial' as const,
        tier: 'core' as const,
        authority: 'KSPCB Regional Office',
        monitored_pollutants: ['pm25' as const],
        latest_ts: anchorTs,
        latest_pm25: null,
        latest_pm10: null,
        latest_wind_speed_ms: null,
        latest_wind_dir_deg: null,
        latest_rh_pct: null,
        sensor_status: 'ok',
        severity: 'normal' as const,
        active_anomaly_id: null,
      },
    [stations, selectedStationId, anchorTs],
  );

  const handleSelectStation = useCallback(
    (stationId: string) => {
      setSelectedStationId(stationId);
      const st = stations.find((item) => item.station_id === stationId);
      if (st?.active_anomaly_id) {
        setSelectedAnomalyId(st.active_anomaly_id);
        const matchingAnomaly = anomalies.find((a) => a.anomaly_id === st.active_anomaly_id);
        if (matchingAnomaly?.peak_ts && operatingMode !== 'live') {
          setAnchorTs(matchingAnomaly.peak_ts);
        }
      } else {
        setSelectedAnomalyId(null);
      }
    },
    [stations, anomalies, operatingMode],
  );

  const handleSelectScenario = useCallback((preset: GoldenScenarioPreset) => {
    setOperatingMode(preset.operating_mode);
    setSelectedStationId(preset.station_id);
    setSelectedAnomalyId(preset.anomaly_id);
    setAnchorTs(preset.anchor_ts);
    if (preset.operating_mode === 'past_date') {
      setWindowOverride(DEFAULT_PAST_DATE_WINDOW);
    }
  }, []);

  const handleSelectAnomalyCard = useCallback((anom: AnomalyItem) => {
    setSelectedStationId(anom.station_id);
    setSelectedAnomalyId(anom.anomaly_id);
    setAnchorTs(anom.peak_ts);
  }, []);

  const handleInspectPrecedentDate = useCallback((stationId: string, episodeTs: string) => {
    setOperatingMode('past_date');
    setSelectedStationId(stationId);
    setSelectedAnomalyId(null);
    setAnchorTs(episodeTs);
  }, []);

  const handleRunInvestigation = useCallback(async () => {
    if (!selectedStationId || isLaunchingRun) return;
    setIsLaunchingRun(true);
    setApiBanner(null);

    try {
      const bounds = computeEffectiveWindowBounds(
        operatingMode,
        anchorTs,
        windowOverride,
      );
      const isDefaultPastWindow =
        windowOverride.hoursBefore === DEFAULT_PAST_DATE_WINDOW.hoursBefore &&
        windowOverride.hoursAfter === DEFAULT_PAST_DATE_WINDOW.hoursAfter;

      const created = await createInvestigation({
        region_id: 'karnataka',
        station_id: selectedStationId,
        anomaly_id: selectedAnomalyId,
        pollutant: 'pm25',
        operating_mode: operatingMode,
        anchor_ts: anchorTs,
        window_start_ts:
          operatingMode === 'past_date' && !isDefaultPastWindow
            ? bounds.windowStartTs
            : null,
        window_end_ts:
          operatingMode === 'strict_replay'
            ? anchorTs
            : operatingMode === 'past_date' && !isDefaultPastWindow
              ? bounds.windowEndTs
              : null,
      });

      setActiveStreamUrl(created.stream_url);
      setActiveInvestigationId(created.investigation_id);
    } catch (err) {
      setApiBanner(
        err instanceof Error
          ? `Could not start investigation: ${err.message}`
          : 'Could not start autonomous investigation.',
      );
    } finally {
      setIsLaunchingRun(false);
    }
  }, [
    selectedStationId,
    selectedAnomalyId,
    operatingMode,
    anchorTs,
    windowOverride,
    isLaunchingRun,
  ]);

  const handlePinToCasebook = useCallback(async () => {
    if (!activeInvestigationId || isPinning) return;
    setIsPinning(true);
    try {
      const res = await pinInvestigation(activeInvestigationId, {
        curator_note: 'Promoted to Curated Casebook from Forensic Dossier UI',
      });
      stream.markPinned(res.precedent_id, res.provenance_tier);
      const updatedPrecedents = await fetchPrecedents({
        region_id: 'karnataka',
        mode: operatingMode,
        as_of_ts: asOfQueryParam,
        limit: 50,
      });
      setPrecedents(updatedPrecedents.precedents);
    } catch (err) {
      setApiBanner(
        err instanceof Error ? `Failed to pin precedent: ${err.message}` : 'Failed to pin precedent.',
      );
    } finally {
      setIsPinning(false);
    }
  }, [activeInvestigationId, isPinning, stream, operatingMode, asOfQueryParam]);

  const isInvestigating =
    isLaunchingRun ||
    stream.connectionState === 'connecting' ||
    stream.connectionState === 'streaming';

  return (
    <div className="forensic-grid-bg min-h-screen bg-slate-950 text-slate-100">
      <ModeToolbar
        operatingMode={operatingMode}
        onModeChange={setOperatingMode}
        stations={stations}
        selectedStationId={selectedStationId}
        onSelectStation={handleSelectStation}
        anchorTs={anchorTs}
        onAnchorTsChange={(nextTs) => {
          setAnchorTs(nextTs);
          setSelectedAnomalyId(null);
        }}
        windowOverride={windowOverride}
        onWindowOverrideChange={setWindowOverride}
        anomalies={anomalies}
        selectedAnomalyId={selectedAnomalyId}
        onSelectScenario={handleSelectScenario}
        onRunInvestigation={() => {
          void handleRunInvestigation();
        }}
        isInvestigating={isInvestigating}
        health={health}
      />

      <main className="print-dossier-layout mx-auto max-w-[1720px] px-4 py-4 lg:px-6">
        {/* Non-blocking API / Status Banner */}
        {apiBanner && (
          <div className="no-print mb-3 flex items-center justify-between gap-2 rounded-lg border border-amber-500/35 bg-amber-500/10 px-3.5 py-2 text-xs text-amber-200">
            <div className="flex items-center gap-2">
              <AlertCircle className="h-4 w-4 shrink-0 text-amber-400" />
              <span>{apiBanner}</span>
            </div>
            <button
              type="button"
              onClick={() => {
                void refreshNetworkData();
              }}
              className="inline-flex items-center gap-1 rounded border border-amber-500/40 bg-slate-950/60 px-2 py-1 text-[11px] text-amber-100 hover:bg-slate-900"
            >
              <RefreshCw className="h-3 w-3" />
              <span>Retry</span>
            </button>
          </div>
        )}

        {/* Detected Statistical / TimesFM Anomalies Quick-Triage Strip */}
        {anomalies.length > 0 && (
          <div className="no-print mb-4 flex items-center gap-2 overflow-x-auto rounded-xl border border-slate-800/80 bg-slate-900/60 px-3 py-2">
            <span className="flex shrink-0 items-center gap-1 text-[11px] font-semibold uppercase tracking-wider text-rose-300">
              <Flame className="h-3.5 w-3.5 text-rose-400" />
              <span>Flagged Anomalies ({anomalies.length}):</span>
            </span>

            {anomalies.slice(0, 10).map((anom) => {
              const active = selectedAnomalyId === anom.anomaly_id;
              return (
                <button
                  key={anom.anomaly_id}
                  type="button"
                  onClick={() => handleSelectAnomalyCard(anom)}
                  className={`flex shrink-0 items-center gap-1.5 rounded-lg border px-2.5 py-1 text-[11px] transition ${
                    active
                      ? 'border-rose-500/50 bg-rose-500/15 text-rose-100'
                      : 'border-slate-800 bg-slate-950/80 text-slate-300 hover:border-slate-700'
                  }`}
                >
                  <span className="font-semibold">
                    {anom.station_name || anom.station_id}
                  </span>
                  <span className="font-mono text-rose-300">
                    {anom.peak_value.toFixed(0)} µg/m³
                  </span>
                  <span className="font-mono text-[10px] text-slate-400">
                    z={anom.z_score.toFixed(1)} · {anom.peak_ts.slice(0, 13)}Z
                  </span>
                </button>
              );
            })}
          </div>
        )}

        {/* Main 12-Column Responsive Forensics Cockpit Grid */}
        <div className="grid grid-cols-1 gap-4 xl:grid-cols-12">
          {/* Left Column: Karnataka Map + Multi-Pollutant / Baseline / Precedent Charts */}
          <div className="no-print space-y-4 xl:col-span-7">
            <KarnatakaMap
              stations={stations}
              selectedStationId={selectedStationId}
              onSelectStation={handleSelectStation}
              defaultCenter={defaultCenter}
              spatialSummary={stream.dossier?.spatial_summary ?? null}
              googleMapsApiKey={googleMapsApiKey}
            />

            <TelemetryCharts
              stationName={`${selectedStation.name} (${selectedStation.city})`}
              timeseries={timeseries}
              precedents={precedents}
              anchorTs={anchorTs}
              operatingMode={operatingMode}
              isLoading={isLoadingTimeseries}
              onInspectPrecedentDate={handleInspectPrecedentDate}
            />
          </div>

          {/* Right Column: Live SSE Thinking/Pivot Timeline + Citation-Backed Dossier */}
          <div className="space-y-4 xl:col-span-5">
            <InvestigationTimeline
              connectionState={stream.connectionState}
              operatingMode={operatingMode}
              runInfo={stream.runInfo}
              thinkingTurns={stream.thinkingTurns}
              researchSteps={stream.researchSteps}
              latestScores={stream.latestScores}
              pivots={stream.pivots}
              leadInteractionId={stream.leadInteractionId}
              error={stream.error}
            />

            <DossierView
              investigationId={activeInvestigationId ?? 'inv_preview'}
              stationName={selectedStation.name}
              city={selectedStation.city}
              anchorTs={anchorTs}
              operatingMode={operatingMode}
              dossier={stream.dossier}
              provenanceTier={stream.provenanceTier}
              pinnedPrecedentId={stream.pinnedPrecedentId}
              onPinToCasebook={handlePinToCasebook}
              isPinning={isPinning}
            />
          </div>
        </div>
      </main>
    </div>
  );
}

export default App;
