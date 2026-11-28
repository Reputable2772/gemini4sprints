import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  createInvestigation,
  fetchAnomalies,
  fetchInvestigationDetail,
  fetchPublicConfig,
  fetchStationDayRibbon,
  fetchStationInspector,
  fetchStations,
  fetchStationTimeseries,
  pinInvestigation,
} from './api/client';
import ActiveInvestigationView from './components/ActiveInvestigationView';
import FinalBriefView from './components/FinalBriefView';
import HistoryScrubberBar, {
  computeEffectiveWindowBounds,
  DEFAULT_PAST_DATE_WINDOW,
  formatIstDateInput,
  type TemporalWindowOverride,
} from './components/HistoryScrubberBar';
import SituationalMapView from './components/SituationalMapView';
import TopBar from './components/TopBar';
import { useInvestigationStream } from './hooks/useInvestigationStream';
import type {
  AnomalyItem,
  MapDefaultCenter,
  OperatingMode,
  PublicConfigResponse,
  StationDayRibbonResponse,
  StationInspectorResponse,
  StationListItem,
  ThemeMode,
  TimeseriesPoint,
  VayuViewStage,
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

function getInitialTheme(): ThemeMode {
  if (typeof window === 'undefined') return 'light';
  try {
    return window.localStorage.getItem('vayudrishti-theme') === 'dark' ? 'dark' : 'light';
  } catch {
    return 'light';
  }
}

export function App() {
  const [theme, setTheme] = useState<ThemeMode>(getInitialTheme);
  const [activeView, setActiveView] = useState<VayuViewStage>('map');

  const [operatingMode, setOperatingMode] = useState<OperatingMode>('live');
  const [lastHistorySubMode, setLastHistorySubMode] = useState<'past_date' | 'strict_replay'>(
    'past_date',
  );
  const [anchorTs, setAnchorTs] = useState<string>('');
  const [windowOverride, setWindowOverride] = useState<TemporalWindowOverride>(
    DEFAULT_PAST_DATE_WINDOW,
  );

  const [publicConfig, setPublicConfig] = useState<PublicConfigResponse | null>(null);
  const [publicConfigSettled, setPublicConfigSettled] = useState<boolean>(false);

  const [activeRegionId, setActiveRegionId] = useState<string>('karnataka');
  const [stations, setStations] = useState<StationListItem[]>([]);
  const [regionDisplayName, setRegionDisplayName] = useState<string>('Karnataka');
  const [defaultCenter, setDefaultCenter] = useState<MapDefaultCenter>({
    lat: 14.5204,
    lon: 75.7224,
    zoom: 7,
  });
  const [latestNetworkTs, setLatestNetworkTs] = useState<string>('');
  const [isLoadingNetwork, setIsLoadingNetwork] = useState<boolean>(true);
  const [networkError, setNetworkError] = useState<string | null>(null);

  const [anomalies, setAnomalies] = useState<AnomalyItem[]>([]);
  const [selectedStationId, setSelectedStationId] = useState<string | null>(null);
  const [selectedAnomalyId, setSelectedAnomalyId] = useState<string | null>(null);

  const [inspector, setInspector] = useState<StationInspectorResponse | null>(null);
  const [isLoadingInspector, setIsLoadingInspector] = useState<boolean>(false);
  const [inspectorError, setInspectorError] = useState<string | null>(null);

  const [dayRibbon, setDayRibbon] = useState<StationDayRibbonResponse | null>(null);
  const [timeseriesPoints, setTimeseriesPoints] = useState<TimeseriesPoint[]>([]);

  const [activeInvestigationId, setActiveInvestigationId] = useState<string | null>(null);
  const [activeStreamUrl, setActiveStreamUrl] = useState<string | null>(null);
  const [isLaunchingRun, setIsLaunchingRun] = useState<boolean>(false);
  const [isPinning, setIsPinning] = useState<boolean>(false);
  const [persistedHandoffNote, setPersistedHandoffNote] = useState<string | null>(null);
  const [persistedHandoffAt, setPersistedHandoffAt] = useState<string | null>(null);
  const [uiBannerError, setUiBannerError] = useState<string | null>(null);

  const inspectorCacheRef = useRef<Map<string, StationInspectorResponse>>(new Map());
  const ribbonCacheRef = useRef<Map<string, StationDayRibbonResponse>>(new Map());

  const stream = useInvestigationStream(activeInvestigationId, {
    streamUrl: activeStreamUrl,
  });

  // Sync `.dark` class on `<html>` whenever theme changes
  useEffect(() => {
    if (typeof document !== 'undefined') {
      document.documentElement.classList.toggle('dark', theme === 'dark');
    }
    if (typeof window !== 'undefined') {
      try {
        window.localStorage.setItem('vayudrishti-theme', theme);
      } catch {
        // Ignore storage quota / privacy mode restrictions
      }
    }
  }, [theme]);

  const asOfQueryParam = operatingMode === 'live' ? null : anchorTs || null;

  // Load runtime public config, government sensor network, and detected anomalies (zero fake fallbacks)
  const refreshNetworkData = useCallback(async () => {
    setIsLoadingNetwork(true);
    setNetworkError(null);

    const [publicConfigRes, stationsRes, anomaliesRes] = await Promise.allSettled([
      fetchPublicConfig(),
      fetchStations({
        region_id: activeRegionId,
        mode: operatingMode,
        as_of_ts: asOfQueryParam,
      }),
      fetchAnomalies({
        region_id: activeRegionId,
        mode: operatingMode,
        as_of_ts: asOfQueryParam,
        limit: 50,
      }),
    ]);

    if (publicConfigRes.status === 'fulfilled') {
      setPublicConfig(publicConfigRes.value);
    }
    setPublicConfigSettled(true);

    if (stationsRes.status === 'fulfilled') {
      const nextStations = stationsRes.value.stations;
      setStations(nextStations);
      if (stationsRes.value.display_name) {
        setRegionDisplayName(stationsRes.value.display_name);
      }
      if (stationsRes.value.default_center) {
        setDefaultCenter(stationsRes.value.default_center);
      }
      const discoveredTs =
        stationsRes.value.as_of_ts ||
        nextStations.find((s) => Boolean(s.latest_ts))?.latest_ts ||
        '';
      if (discoveredTs) {
        setLatestNetworkTs((prev) => prev || discoveredTs);
      }
      setNetworkError(null);
    } else {
      setStations([]);
      setNetworkError(
        stationsRes.reason instanceof Error
          ? stationsRes.reason.message
          : 'Could not load air-quality monitoring stations from /api/stations.',
      );
    }

    if (anomaliesRes.status === 'fulfilled') {
      setAnomalies(anomaliesRes.value.anomalies);
    }

    setIsLoadingNetwork(false);
  }, [activeRegionId, operatingMode, asOfQueryParam]);

  useEffect(() => {
    void refreshNetworkData();
  }, [refreshNetworkData]);

  // Support opening a saved investigation directly if `?investigation=<id>` is in URL
  useEffect(() => {
    if (typeof window === 'undefined') return;
    const invParam = new URLSearchParams(window.location.search).get('investigation');
    if (!invParam) return;
    fetchInvestigationDetail(invParam)
      .then((detail) => {
        if (detail.region_id) {
          setActiveRegionId(detail.region_id);
        } else if (detail.station_id?.startsWith('dl_')) {
          setActiveRegionId('delhi');
        }
        setSelectedStationId(detail.station_id);
        setOperatingMode(detail.operating_mode);
        setAnchorTs(detail.anchor_ts);
        setPersistedHandoffNote(detail.handoff_note ?? null);
        setPersistedHandoffAt(detail.handoff_dispatched_at ?? null);
        setActiveInvestigationId(detail.investigation_id);
        stream.hydrateFromDetail(detail);
        setActiveView(detail.dossier ? 'brief' : 'investigation');
      })
      .catch(() => {
        // Ignore invalid query param
      });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  // Load Station Inspector readings & matched precedents whenever a station is selected
  useEffect(() => {
    if (!selectedStationId) {
      setInspector(null);
      setInspectorError(null);
      return undefined;
    }

    const cacheKey = `${selectedStationId}|${operatingMode}|${asOfQueryParam ?? ''}`;
    const cachedInspector = inspectorCacheRef.current.get(cacheKey);
    if (cachedInspector) {
      setInspector(cachedInspector);
      setInspectorError(null);
      setIsLoadingInspector(false);
      return undefined;
    }

    let cancelled = false;
    setIsLoadingInspector(true);
    setInspectorError(null);

    fetchStationInspector(selectedStationId, {
      region_id: activeRegionId,
      mode: operatingMode,
      as_of_ts: asOfQueryParam,
    })
      .then((res) => {
        inspectorCacheRef.current.set(cacheKey, res);
        if (!cancelled) {
          setInspector(res);
          setInspectorError(null);
        }
      })
      .catch((err) => {
        if (!cancelled) {
          setInspector(null);
          setInspectorError(
            err instanceof Error
              ? err.message
              : 'Could not load detailed readings for this monitor.',
          );
        }
      })
      .finally(() => {
        if (!cancelled) {
          setIsLoadingInspector(false);
        }
      });

    return () => {
      cancelled = true;
    };
  }, [selectedStationId, activeRegionId, operatingMode, asOfQueryParam]);

  // Load 24-hour IST History Day Ribbon whenever History mode is active
  const ribbonStationId =
    selectedStationId ??
    stream.runInfo?.station_id ??
    anomalies[0]?.station_id ??
    stations[0]?.station_id ??
    null;

  const selectedIstDate = anchorTs ? formatIstDateInput(anchorTs) : null;

  useEffect(() => {
    if (operatingMode === 'live' || !ribbonStationId) {
      setDayRibbon(null);
      return undefined;
    }

    const ribbonCacheKey = `${ribbonStationId}|${selectedIstDate || ''}|${operatingMode}|${
      operatingMode === 'strict_replay' ? anchorTs || '' : ''
    }`;
    const cachedRibbon = ribbonCacheRef.current.get(ribbonCacheKey);
    if (cachedRibbon) {
      setDayRibbon(cachedRibbon);
      return undefined;
    }

    let cancelled = false;
    fetchStationDayRibbon(ribbonStationId, {
      region_id: activeRegionId,
      date: selectedIstDate || null,
      mode: operatingMode,
      as_of_ts: operatingMode === 'strict_replay' ? anchorTs || null : null,
    })
      .then((res) => {
        ribbonCacheRef.current.set(ribbonCacheKey, res);
        if (cancelled) return;
        setDayRibbon(res);
        // If anchorTs was empty on first entry into History, snap to a spike or latest hour on that date
        if (!anchorTs && res.hours.length > 0) {
          const spikeSlot =
            [...res.hours].reverse().find((h) => h.has_spike && !h.is_locked_future) ??
            [...res.hours].reverse().find((h) => h.pm25 !== null) ??
            res.hours[0];
          if (spikeSlot?.anchor_ts) {
            setAnchorTs(spikeSlot.anchor_ts);
          }
        }
      })
      .catch(() => {
        if (!cancelled) {
          setDayRibbon(null);
        }
      });

    return () => {
      cancelled = true;
    };
  }, [operatingMode, activeRegionId, ribbonStationId, selectedIstDate, anchorTs]);

  // Hydrate persisted handoff note & backup timeseries once an investigation completes
  useEffect(() => {
    if (!activeInvestigationId || stream.connectionState !== 'completed') {
      return undefined;
    }
    let cancelled = false;

    fetchInvestigationDetail(activeInvestigationId)
      .then((detail) => {
        if (cancelled) return;
        setPersistedHandoffNote(detail.handoff_note ?? null);
        setPersistedHandoffAt(detail.handoff_dispatched_at ?? null);
      })
      .catch(() => {
        // Non-fatal
      });

    const targetSt = selectedStationId ?? stream.runInfo?.station_id;
    const targetAnchor = stream.runInfo?.anchor_ts ?? anchorTs ?? latestNetworkTs;
    if (
      targetSt &&
      targetAnchor &&
      (!stream.dossier?.baseline_curve || stream.dossier.baseline_curve.length === 0)
    ) {
      const endMs = Date.parse(targetAnchor);
      const startIso = !Number.isNaN(endMs)
        ? new Date(endMs - 24 * 3600_000).toISOString().replace(/\.\d{3}Z$/, 'Z')
        : null;
      fetchStationTimeseries(targetSt, {
        region_id: activeRegionId,
        start_ts: startIso,
        end_ts: targetAnchor,
        mode: operatingMode,
        as_of_ts: operatingMode === 'live' ? null : targetAnchor,
      })
        .then((tsRes) => {
          if (!cancelled) {
            setTimeseriesPoints(tsRes.points);
          }
        })
        .catch(() => {
          if (!cancelled) {
            setTimeseriesPoints([]);
          }
        });
    }

    return () => {
      cancelled = true;
    };
  }, [
    activeInvestigationId,
    stream.connectionState,
    stream.dossier?.baseline_curve,
    stream.runInfo?.station_id,
    stream.runInfo?.anchor_ts,
    selectedStationId,
    anchorTs,
    latestNetworkTs,
    operatingMode,
  ]);

  const googleMapsApiKey = useMemo(
    () => resolveRuntimeMapsApiKey(publicConfig, publicConfigSettled),
    [publicConfig, publicConfigSettled],
  );

  const selectedStation = useMemo(
    () => (selectedStationId ? stations.find((s) => s.station_id === selectedStationId) ?? null : null),
    [stations, selectedStationId],
  );

  const handleSelectLiveMode = useCallback(() => {
    setOperatingMode('live');
    setUiBannerError(null);
  }, []);

  const handleSelectRegion = useCallback(
    (nextRegionId: string) => {
      if (nextRegionId === activeRegionId) return;
      setActiveRegionId(nextRegionId);
      setSelectedStationId(null);
      setSelectedAnomalyId(null);
      setInspector(null);
      setUiBannerError(null);
      setActiveView('map');
    },
    [activeRegionId],
  );

  const handleSelectHistoryMode = useCallback(() => {
    if (operatingMode !== 'live') return;
    const fallbackHistoryAnchor =
      anchorTs ||
      anomalies[0]?.peak_ts ||
      inspector?.latest_ts ||
      selectedStation?.latest_ts ||
      latestNetworkTs ||
      new Date().toISOString().replace(/\.\d{3}Z$/, 'Z');
    setAnchorTs(fallbackHistoryAnchor);
    setOperatingMode(lastHistorySubMode);
    setUiBannerError(null);
  }, [
    operatingMode,
    anchorTs,
    anomalies,
    inspector?.latest_ts,
    selectedStation?.latest_ts,
    latestNetworkTs,
    lastHistorySubMode,
  ]);

  const handleHistorySubModeChange = useCallback((nextMode: OperatingMode) => {
    if (nextMode === 'past_date' || nextMode === 'strict_replay') {
      setLastHistorySubMode(nextMode);
    }
    setOperatingMode(nextMode);
  }, []);

  const handleSelectStation = useCallback(
    (stationId: string) => {
      setSelectedStationId(stationId);
      setUiBannerError(null);
      const st = stations.find((item) => item.station_id === stationId);
      if (st?.active_anomaly_id) {
        setSelectedAnomalyId(st.active_anomaly_id);
      } else {
        setSelectedAnomalyId(null);
      }
    },
    [stations],
  );

  const handleSelectNotableSpike = useCallback((anom: AnomalyItem) => {
    setSelectedStationId(anom.station_id);
    setSelectedAnomalyId(anom.anomaly_id);
    setAnchorTs(anom.peak_ts);
    setOperatingMode((curr) => (curr === 'live' ? 'past_date' : curr));
    setActiveView('map');
  }, []);

  const handleInspectPrecedentDate = useCallback((stationId: string, episodeTs: string) => {
    if (stationId.startsWith('dl_')) {
      setActiveRegionId('delhi');
    } else if (stationId.startsWith('ka_')) {
      setActiveRegionId('karnataka');
    }
    setOperatingMode('past_date');
    setLastHistorySubMode('past_date');
    setSelectedStationId(stationId);
    setSelectedAnomalyId(null);
    setAnchorTs(episodeTs);
    setActiveView('map');
  }, []);

  const handleInvestigateCause = useCallback(async () => {
    const targetStationId = selectedStationId ?? stream.runInfo?.station_id;
    if (!targetStationId || isLaunchingRun) return;

    setIsLaunchingRun(true);
    setUiBannerError(null);
    setPersistedHandoffNote(null);
    setPersistedHandoffAt(null);
    setTimeseriesPoints([]);

    const effectiveAnchor =
      operatingMode === 'live'
        ? inspector?.latest_ts ||
          selectedStation?.latest_ts ||
          latestNetworkTs ||
          new Date().toISOString().replace(/\.\d{3}Z$/, 'Z')
        : anchorTs ||
          inspector?.latest_ts ||
          latestNetworkTs ||
          new Date().toISOString().replace(/\.\d{3}Z$/, 'Z');

    try {
      const bounds = computeEffectiveWindowBounds(
        operatingMode,
        effectiveAnchor,
        windowOverride,
      );
      const isDefaultPastWindow =
        windowOverride.hoursBefore === DEFAULT_PAST_DATE_WINDOW.hoursBefore &&
        windowOverride.hoursAfter === DEFAULT_PAST_DATE_WINDOW.hoursAfter;

      const effectiveRegionId = targetStationId.startsWith('dl_')
        ? 'delhi'
        : targetStationId.startsWith('ka_')
          ? 'karnataka'
          : activeRegionId;
      const created = await createInvestigation({
        region_id: effectiveRegionId,
        station_id: targetStationId,
        anomaly_id: selectedAnomalyId,
        pollutant: 'pm25',
        operating_mode: operatingMode,
        anchor_ts: effectiveAnchor,
        window_start_ts:
          operatingMode === 'past_date' && !isDefaultPastWindow
            ? bounds.windowStartTs
            : null,
        window_end_ts:
          operatingMode === 'strict_replay'
            ? effectiveAnchor
            : operatingMode === 'past_date' && !isDefaultPastWindow
              ? bounds.windowEndTs
              : null,
      });

      setAnchorTs(created.anchor_ts);
      setActiveInvestigationId(created.investigation_id);
      if (created.status === 'completed') {
        setActiveStreamUrl(null);
        const detail = await fetchInvestigationDetail(created.investigation_id);
        setPersistedHandoffNote(detail.handoff_note ?? null);
        setPersistedHandoffAt(detail.handoff_dispatched_at ?? null);
        stream.hydrateFromDetail(detail);
      } else {
        inspectorCacheRef.current.clear();
        setActiveStreamUrl(created.stream_url);
      }
      setActiveView('investigation');
    } catch (err) {
      setUiBannerError(
        err instanceof Error
          ? `Could not start cause investigation: ${err.message}`
          : 'Could not start cause investigation.',
      );
    } finally {
      setIsLaunchingRun(false);
    }
  }, [
    selectedStationId,
    stream.runInfo?.station_id,
    isLaunchingRun,
    operatingMode,
    inspector?.latest_ts,
    selectedStation?.latest_ts,
    latestNetworkTs,
    anchorTs,
    windowOverride,
    selectedAnomalyId,
    activeRegionId,
  ]);

  const handlePinToCasebook = useCallback(async () => {
    if (!activeInvestigationId || isPinning) return;
    setIsPinning(true);
    setUiBannerError(null);
    try {
      const res = await pinInvestigation(activeInvestigationId, {
        curator_note: 'Pinned to Curated Casebook from VayuDrishti Final Brief',
      });
      inspectorCacheRef.current.clear();
      stream.markPinned(res.precedent_id, res.provenance_tier);
    } catch (err) {
      setUiBannerError(
        err instanceof Error ? `Could not pin to casebook: ${err.message}` : 'Could not pin to casebook.',
      );
    } finally {
      setIsPinning(false);
    }
  }, [activeInvestigationId, isPinning, stream]);

  const activeStationName =
    inspector?.name ??
    selectedStation?.name ??
    stream.runInfo?.station_name ??
    selectedStationId ??
    'Selected Monitor';
  const activeStationCity =
    inspector?.city ?? selectedStation?.city ?? stream.runInfo?.city ?? regionDisplayName;
  const activeAuthority =
    inspector?.authority ?? selectedStation?.authority ?? 'KSPCB / CPCB Monitor';
  const activePm25 = inspector?.pm25 ?? selectedStation?.latest_pm25 ?? null;
  const activeAnchorTs =
    stream.runInfo?.anchor_ts ||
    anchorTs ||
    inspector?.latest_ts ||
    selectedStation?.latest_ts ||
    latestNetworkTs;

  const showHistoryRibbon =
    operatingMode !== 'live' && (activeView === 'map' || activeView === 'investigation');

  return (
    <div
      className={`${
        theme === 'dark' ? 'dark' : ''
      } flex min-h-screen flex-col bg-surface text-on-surface font-body antialiased ${
        activeView === 'map' ? 'lg:h-dvh lg:overflow-hidden' : ''
      }`}
    >
      <TopBar
        activeView={activeView}
        operatingMode={operatingMode}
        onSelectLiveMode={handleSelectLiveMode}
        onSelectHistoryMode={handleSelectHistoryMode}
        activeRegionId={activeRegionId}
        onSelectRegion={handleSelectRegion}
        theme={theme}
        onToggleTheme={() => setTheme((curr) => (curr === 'dark' ? 'light' : 'dark'))}
        onNavigateHome={() => setActiveView('map')}
      />

      {showHistoryRibbon && (
        <HistoryScrubberBar
          operatingMode={operatingMode}
          onModeChange={handleHistorySubModeChange}
          anchorTs={activeAnchorTs}
          onAnchorTsChange={(nextTs) => {
            setAnchorTs(nextTs);
            setSelectedAnomalyId(null);
          }}
          dayRibbon={dayRibbon}
          notableAnomalies={anomalies}
          selectedAnomalyId={selectedAnomalyId}
          onSelectNotableSpike={handleSelectNotableSpike}
          windowOverride={windowOverride}
          onWindowOverrideChange={setWindowOverride}
        />
      )}

      {uiBannerError && (
        <div
          role="alert"
          className="no-print border-b border-outline-variant bg-error-container px-gutter-xl py-gutter-xs text-on-error-container"
        >
          <div className="mx-auto flex max-w-[1440px] items-center justify-between gap-gutter-md font-body text-body-md">
            <span>{uiBannerError}</span>
            <button
              type="button"
              onClick={() => setUiBannerError(null)}
              className="font-label text-label-sm underline"
            >
              Dismiss
            </button>
          </div>
        </div>
      )}

      {activeView === 'map' && (
        <SituationalMapView
          stations={stations}
          activeRegionId={activeRegionId}
          onSelectRegion={handleSelectRegion}
          regionDisplayName={regionDisplayName}
          defaultCenter={defaultCenter}
          googleMapsApiKey={googleMapsApiKey}
          publicConfigSettled={publicConfigSettled}
          isLoadingNetwork={isLoadingNetwork}
          networkError={networkError}
          onRetryNetwork={() => {
            void refreshNetworkData();
          }}
          selectedStationId={selectedStationId}
          onSelectStation={handleSelectStation}
          onClearSelection={() => {
            setSelectedStationId(null);
            setSelectedAnomalyId(null);
            setInspector(null);
          }}
          inspector={inspector}
          isLoadingInspector={isLoadingInspector}
          inspectorError={inspectorError}
          spatialSummary={stream.dossier?.spatial_summary ?? null}
          onInspectPrecedentDate={handleInspectPrecedentDate}
          onInvestigateCause={() => {
            void handleInvestigateCause();
          }}
          isLaunchingInvestigation={isLaunchingRun}
          theme={theme}
        />
      )}

      {activeView === 'investigation' && (
        <ActiveInvestigationView
          stationName={activeStationName}
          city={activeStationCity}
          authority={activeAuthority}
          pm25={activePm25}
          severity={inspector?.severity ?? selectedStation?.severity}
          operatingMode={operatingMode}
          anchorTs={activeAnchorTs}
          connectionState={stream.connectionState}
          runInfo={stream.runInfo}
          thinkingTurns={stream.thinkingTurns}
          researchSteps={stream.researchSteps}
          latestScores={stream.latestScores}
          scoreHistory={stream.scoreHistory}
          pivots={stream.pivots}
          dossier={stream.dossier}
          error={stream.error}
          onBackToMap={() => setActiveView('map')}
          onOpenFinalBrief={() => {
            if (stream.dossier) {
              setActiveView('brief');
            }
          }}
          onRetryInvestigation={() => {
            void handleInvestigateCause();
          }}
        />
      )}

      {activeView === 'brief' && stream.dossier && (
        <FinalBriefView
          investigationId={activeInvestigationId ?? 'inv_active'}
          stationName={activeStationName}
          city={activeStationCity}
          anchorTs={activeAnchorTs}
          operatingMode={operatingMode}
          pm25={activePm25}
          dossier={stream.dossier}
          provenanceTier={stream.provenanceTier}
          pinnedPrecedentId={stream.pinnedPrecedentId}
          initialHandoffNote={persistedHandoffNote}
          initialHandoffDispatchedAt={persistedHandoffAt}
          timeseriesPoints={timeseriesPoints}
          onBackToInvestigation={() => setActiveView('investigation')}
          onPinToCasebook={handlePinToCasebook}
          isPinning={isPinning}
          onInspectPrecedentDate={handleInspectPrecedentDate}
        />
      )}
    </div>
  );
}

export default App;
