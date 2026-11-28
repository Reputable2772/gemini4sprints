import React, { useEffect, useMemo, useState } from 'react';
import {
  APILoadingStatus,
  APIProvider,
  AdvancedMarker,
  ColorScheme,
  Map as GoogleMap,
  Polygon,
  Polyline,
  useApiLoadingStatus,
  useMap,
} from '@vis.gl/react-google-maps';
import type {
  MapDefaultCenter,
  NeighborComparisonItem,
  PrecedentEpisodeItem,
  SeverityLevel,
  SpatialSummary,
  SpikeRelationship,
  StationInspectorResponse,
  StationListItem,
  ThemeMode,
  ZoneType,
} from '../types/api';

const EARTH_RADIUS_KM = 6371.0;

export function haversineDistanceKm(
  lat1: number,
  lon1: number,
  lat2: number,
  lon2: number,
): number {
  const toRad = (d: number) => (d * Math.PI) / 180;
  const dLat = toRad(lat2 - lat1);
  const dLon = toRad(lon2 - lon1);
  const a =
    Math.sin(dLat / 2) ** 2 +
    Math.cos(toRad(lat1)) * Math.cos(toRad(lat2)) * Math.sin(dLon / 2) ** 2;
  return 2 * EARTH_RADIUS_KM * Math.asin(Math.min(1, Math.sqrt(a)));
}

export function bearingDegrees(
  lat1: number,
  lon1: number,
  lat2: number,
  lon2: number,
): number {
  const toRad = (d: number) => (d * Math.PI) / 180;
  const toDeg = (r: number) => (r * 180) / Math.PI;
  const dLon = toRad(lon2 - lon1);
  const y = Math.sin(dLon) * Math.cos(toRad(lat2));
  const x =
    Math.cos(toRad(lat1)) * Math.sin(toRad(lat2)) -
    Math.sin(toRad(lat1)) * Math.cos(toRad(lat2)) * Math.cos(dLon);
  return (toDeg(Math.atan2(y, x)) + 360) % 360;
}

export function destinationLatLon(
  lat: number,
  lon: number,
  bearingDeg: number,
  distanceKm: number,
): { lat: number; lng: number } {
  const toRad = (d: number) => (d * Math.PI) / 180;
  const toDeg = (r: number) => (r * 180) / Math.PI;
  const angDist = distanceKm / EARTH_RADIUS_KM;
  const brng = toRad(bearingDeg);
  const lat1 = toRad(lat);
  const lon1 = toRad(lon);

  const lat2 = Math.asin(
    Math.sin(lat1) * Math.cos(angDist) +
      Math.cos(lat1) * Math.sin(angDist) * Math.cos(brng),
  );
  const lon2 =
    lon1 +
    Math.atan2(
      Math.sin(brng) * Math.sin(angDist) * Math.cos(lat1),
      Math.cos(angDist) - Math.sin(lat1) * Math.sin(lat2),
    );

  return { lat: toDeg(lat2), lng: toDeg(lon2) };
}

/**
 * Builds the meteorological FROM-wind upwind sector cone polygon (wind_dir_deg +- 45 deg)
 * extending `radiusKm` upwind from the target station.
 */
export function buildUpwindSectorPolygon(
  lat: number,
  lon: number,
  windFromDeg: number,
  radiusKm = 15.0,
  steps = 14,
): Array<{ lat: number; lng: number }> {
  const pts: Array<{ lat: number; lng: number }> = [{ lat, lng: lon }];
  const startAngle = windFromDeg - 45;
  const endAngle = windFromDeg + 45;
  for (let i = 0; i <= steps; i += 1) {
    const angle = startAngle + ((endAngle - startAngle) * i) / steps;
    pts.push(destinationLatLon(lat, lon, (angle + 360) % 360, radiusKm));
  }
  pts.push({ lat, lng: lon });
  return pts;
}

function angularDifferenceDeg(a: number, b: number): number {
  const diff = Math.abs(a - b) % 360;
  return diff > 180 ? 360 - diff : diff;
}

export function degToCardinal(deg: number | null | undefined): string {
  if (deg === null || deg === undefined || Number.isNaN(deg)) return '';
  const dirs = [
    'N',
    'NNE',
    'NE',
    'ENE',
    'E',
    'ESE',
    'SE',
    'SSE',
    'S',
    'SSW',
    'SW',
    'WSW',
    'W',
    'WNW',
    'NW',
    'NNW',
  ];
  const idx = Math.round(((deg % 360) + 360) % 360 / 22.5) % 16;
  return dirs[idx] ?? 'N';
}

export function formatWindDisplay(
  speedMs: number | null | undefined,
  dirDeg: number | null | undefined,
): string {
  if (speedMs === null || speedMs === undefined || Number.isNaN(speedMs)) {
    return 'No Data';
  }
  if (speedMs < 1.0) {
    return `${speedMs.toFixed(1)} m/s Calm`;
  }
  const cardinal = degToCardinal(dirDeg);
  return cardinal
    ? `${speedMs.toFixed(1)} m/s from ${cardinal}`
    : `${speedMs.toFixed(1)} m/s`;
}

function formatZoneLabel(zone: ZoneType | string | undefined): string {
  switch (zone) {
    case 'industrial':
      return 'Industrial Area';
    case 'traffic':
      return 'Traffic Corridor';
    case 'residential':
      return 'Residential Area';
    case 'commercial':
      return 'Commercial & Mixed Area';
    case 'background':
      return 'Urban Background';
    default:
      return 'Government Monitor';
  }
}

export function cleanEpisodeTitle(raw: string | null | undefined): string {
  if (!raw) return 'Past Episode';
  return raw
    .replace(/^Approximate\s+(?:Corroborated\s+)?(?:Cause|Assessment):\s*/i, '')
    .replace(/\*\*([^*]+)\*\*/g, '$1')
    .replace(/`([^`]+)`/g, '$1')
    .trim();
}

export function cleanEpisodeSummary(raw: string | null | undefined): string {
  if (!raw) return '';
  const lines = raw
    .split(/\r?\n/)
    .map((l) => l.trim())
    .filter((l) => l.length > 0 && !/^#{1,6}\s+/.test(l))
    .map((l) =>
      l
        .replace(/^#{1,6}\s+/, '')
        .replace(/^[-*•+]\s+/, '')
        .replace(/^\*\*[^*]{2,55}:\*\*\s*/, ''),
    )
    .filter(Boolean);
  return (lines.length > 0 ? lines.join(' ') : raw)
    .replace(/#{1,6}\s*Forensic Summary\s*/gi, '')
    .replace(/-\s*\*\*[^*]{2,55}:\*\*\s*/g, '')
    .replace(/\[\[(C\d+)\]\]\(#citation-C\d+\)/g, '')
    .replace(/\s*\[C\d+(?:,\s*C\d+)*\]/g, '')
    .replace(/\[([^\]]+)\]\([^)]+\)/g, '$1')
    .replace(/\*\*([^*]+)\*\*/g, '$1')
    .replace(/__([^_]+)__/g, '$1')
    .replace(/`([^`]+)`/g, '$1')
    .replace(/\bug\/m3\b/gi, 'µg/m³')
    .replace(/\s{2,}/g, ' ')
    .trim();
}

function isStationNoData(st: StationListItem): boolean {
  return st.sensor_status === 'missing' || st.latest_pm25 === null;
}

function isStationSpike(st: StationListItem): boolean {
  if (isStationNoData(st)) return false;
  return Boolean(st.active_anomaly_id) || st.severity === 'extreme' || st.severity === 'high';
}

function markerPalette(
  severity: SeverityLevel,
  noData: boolean,
  theme: ThemeMode,
): {
  fill: string;
  halo: string;
  stroke: string;
  dashed: boolean;
  textClass: string;
} {
  if (noData) {
    return {
      fill: theme === 'dark' ? '#121316' : '#FAF9FC',
      halo: 'rgba(116, 119, 127, 0.14)',
      stroke: theme === 'dark' ? '#8E9199' : '#74777F',
      dashed: true,
      textClass: 'text-on-surface-variant',
    };
  }
  switch (severity) {
    case 'extreme':
      return {
        fill: '#B91C1C',
        halo: 'rgba(185, 28, 28, 0.22)',
        stroke: '#FFFFFF',
        dashed: false,
        textClass: 'text-severity-extreme',
      };
    case 'high':
      return {
        fill: '#C2410C',
        halo: 'rgba(194, 65, 12, 0.20)',
        stroke: '#FFFFFF',
        dashed: false,
        textClass: 'text-severity-high',
      };
    case 'moderate':
      return {
        fill: '#B45309',
        halo: 'rgba(180, 83, 9, 0.18)',
        stroke: '#FFFFFF',
        dashed: false,
        textClass: 'text-severity-moderate',
      };
    case 'normal':
    default:
      return {
        fill: '#15803D',
        halo: 'rgba(21, 128, 61, 0.16)',
        stroke: '#FFFFFF',
        dashed: false,
        textClass: 'text-severity-normal',
      };
  }
}

function pmTextColorClass(severity: SeverityLevel | undefined, noData: boolean): string {
  if (noData) return 'text-on-surface-variant';
  switch (severity) {
    case 'extreme':
      return 'text-severity-extreme';
    case 'high':
      return 'text-severity-high';
    case 'moderate':
      return 'text-severity-moderate';
    case 'normal':
    default:
      return 'text-severity-normal';
  }
}

function relationshipStrokeColor(rel: SpikeRelationship): {
  color: string;
  opacity: number;
} {
  switch (rel) {
    case 'synchronous_spike':
      return { color: '#B91C1C', opacity: 0.85 };
    case 'lagged_spike':
      return { color: '#B45309', opacity: 0.8 };
    case 'clean_normal':
      return { color: '#15803D', opacity: 0.75 };
    case 'no_data':
    default:
      return { color: '#74777F', opacity: 0.45 };
  }
}

function deriveSpatialNeighbors(
  target: StationListItem | undefined,
  stations: StationListItem[],
  windSpeedMs: number | null,
  windDirDeg: number | null,
): NeighborComparisonItem[] {
  if (!target || stations.length <= 1) return [];

  const computed = stations
    .filter((s) => s.station_id !== target.station_id)
    .map((s) => {
      const distance_km = Number(
        haversineDistanceKm(target.lat, target.lon, s.lat, s.lon).toFixed(1),
      );
      const bearing_deg = Number(
        bearingDegrees(target.lat, target.lon, s.lat, s.lon).toFixed(0),
      );

      let sector_alignment: NeighborComparisonItem['sector_alignment'] = 'calm_indeterminate';
      if (windSpeedMs !== null && windSpeedMs >= 1.0 && windDirDeg !== null) {
        const diff = angularDifferenceDeg(bearing_deg, windDirDeg);
        if (diff <= 45) sector_alignment = 'upwind';
        else if (diff >= 135) sector_alignment = 'downwind';
        else sector_alignment = 'crosswind';
      }

      let spike_relationship: SpikeRelationship = 'clean_normal';
      if (isStationNoData(s)) {
        spike_relationship = 'no_data';
      } else if (s.severity === 'extreme' || s.severity === 'high') {
        spike_relationship = 'synchronous_spike';
      } else if (s.severity === 'moderate') {
        spike_relationship = 'lagged_spike';
      }

      return {
        station_id: s.station_id,
        name: s.name,
        city: s.city,
        lat: s.lat,
        lon: s.lon,
        tier: s.tier,
        distance_km,
        bearing_deg,
        sector_alignment,
        pm25_at_anchor: s.latest_pm25,
        baseline_pm25: null,
        z_score_at_anchor: null,
        spike_relationship,
      } satisfies NeighborComparisonItem;
    })
    .sort((a, b) => a.distance_km - b.distance_km);

  const withinRadius = computed.filter((n) => n.distance_km <= 50.0);
  return withinRadius.length > 0 ? withinRadius.slice(0, 6) : computed.slice(0, 3);
}

type CameraPresetId = 'karnataka' | 'bengaluru' | 'delhi' | 'india';

const CAMERA_PRESETS: Record<CameraPresetId, { label: string; lat: number; lng: number; zoom: number }> = {
  karnataka: { label: 'Karnataka', lat: 14.5204, lng: 75.7224, zoom: 7 },
  bengaluru: { label: 'Bengaluru', lat: 12.9716, lng: 77.5946, zoom: 11 },
  delhi: { label: 'Delhi NCR', lat: 28.6139, lng: 77.2090, zoom: 11 },
  india: { label: 'India', lat: 21.1458, lng: 79.0882, zoom: 5 },
};

interface CameraRequest {
  seq: number;
  lat: number;
  lng: number;
  zoom?: number;
}

const MapCameraController: React.FC<{ request: CameraRequest | null }> = ({ request }) => {
  const map = useMap();

  useEffect(() => {
    if (!map || !request) return;
    map.panTo({ lat: request.lat, lng: request.lng });
    if (typeof request.zoom === 'number') {
      map.setZoom(request.zoom);
    }
  }, [map, request]);

  return null;
};

interface GoogleMapsErrorBoundaryProps {
  fallback: React.ReactNode;
  onError?: (error: Error) => void;
  children: React.ReactNode;
}

interface GoogleMapsErrorBoundaryState {
  hasError: boolean;
}

export class GoogleMapsErrorBoundary extends React.Component<
  GoogleMapsErrorBoundaryProps,
  GoogleMapsErrorBoundaryState
> {
  public constructor(props: GoogleMapsErrorBoundaryProps) {
    super(props);
    this.state = { hasError: false };
  }

  public static getDerivedStateFromError(): GoogleMapsErrorBoundaryState {
    return { hasError: true };
  }

  public override componentDidCatch(error: Error): void {
    this.props.onError?.(error);
  }

  public override render(): React.ReactNode {
    if (this.state.hasError) {
      return this.props.fallback;
    }
    return this.props.children;
  }
}

const GoogleMapsApiStatusGuard: React.FC<{
  onAuthOrLoadFailure: (reason: string) => void;
  children: React.ReactNode;
}> = ({ onAuthOrLoadFailure, children }) => {
  const status = useApiLoadingStatus();
  const failed =
    status === APILoadingStatus.AUTH_FAILURE || status === APILoadingStatus.FAILED;

  useEffect(() => {
    if (status === APILoadingStatus.AUTH_FAILURE) {
      onAuthOrLoadFailure(
        'Google Maps JavaScript API rejected the API key for this referrer URL.',
      );
    } else if (status === APILoadingStatus.FAILED) {
      onAuthOrLoadFailure('Google Maps JavaScript API failed to load.');
    }
  }, [status, onAuthOrLoadFailure]);

  if (failed) {
    return null;
  }
  return <>{children}</>;
};

export interface SituationalMapViewProps {
  stations: StationListItem[];
  activeRegionId?: string;
  onSelectRegion?: (regionId: string) => void;
  regionDisplayName?: string;
  defaultCenter?: MapDefaultCenter;
  googleMapsApiKey: string;
  publicConfigSettled: boolean;
  isLoadingNetwork: boolean;
  networkError: string | null;
  onRetryNetwork: () => void;
  selectedStationId: string | null;
  onSelectStation: (stationId: string) => void;
  onClearSelection: () => void;
  inspector: StationInspectorResponse | null;
  isLoadingInspector: boolean;
  inspectorError: string | null;
  spatialSummary?: SpatialSummary | null;
  onInspectPrecedentDate: (stationId: string, episodeTs: string) => void;
  onInvestigateCause: () => void;
  isLaunchingInvestigation: boolean;
  theme: ThemeMode;
}

export const SituationalMapView: React.FC<SituationalMapViewProps> = ({
  stations,
  activeRegionId = 'karnataka',
  onSelectRegion,
  regionDisplayName = 'Karnataka',
  defaultCenter = { lat: 14.5204, lon: 75.7224, zoom: 7 },
  googleMapsApiKey,
  publicConfigSettled,
  isLoadingNetwork,
  networkError,
  onRetryNetwork,
  selectedStationId,
  onSelectStation,
  onClearSelection,
  inspector,
  isLoadingInspector,
  inspectorError,
  spatialSummary,
  onInspectPrecedentDate,
  onInvestigateCause,
  isLaunchingInvestigation,
  theme,
}) => {
  const [searchQuery, setSearchQuery] = useState<string>('');
  const [markerFilter, setMarkerFilter] = useState<'all' | 'spikes'>('all');
  const [activePreset, setActivePreset] = useState<CameraPresetId>(
    activeRegionId === 'delhi' ? 'delhi' : 'karnataka',
  );
  const [cameraRequest, setCameraRequest] = useState<CameraRequest | null>(null);
  const [hoveredStationId, setHoveredStationId] = useState<string | null>(null);
  const [precedentsOpen, setPrecedentsOpen] = useState<boolean>(true);
  const [mapsAuthError, setMapsAuthError] = useState<string | null>(null);
  const [sidebarCollapsed, setSidebarCollapsed] = useState<boolean>(false);

  const trimmedMapsKey = googleMapsApiKey.trim();

  // Pan map camera when region defaultCenter or activeRegionId changes
  useEffect(() => {
    setActivePreset((curr) => {
      if (activeRegionId === 'delhi') return 'delhi';
      if (curr === 'bengaluru') return 'bengaluru';
      return 'karnataka';
    });
    setCameraRequest((prev) => ({
      seq: (prev?.seq ?? 0) + 1,
      lat: defaultCenter.lat,
      lng: defaultCenter.lon,
      zoom: defaultCenter.zoom,
    }));
  }, [activeRegionId, defaultCenter.lat, defaultCenter.lon, defaultCenter.zoom]);

  // Auto-open inspector panel whenever a station is selected on the map
  useEffect(() => {
    if (selectedStationId) {
      setSidebarCollapsed(false);
    }
  }, [selectedStationId]);

  // Reset Maps runtime/auth error when API key changes
  useEffect(() => {
    setMapsAuthError(null);
  }, [trimmedMapsKey]);

  // Listen for global `window.gm_authFailure` fired by Google Maps JS API on RefererNotAllowedMapError
  useEffect(() => {
    if (typeof window === 'undefined') return undefined;
    const win = window as Window & { gm_authFailure?: () => void };
    const previousHandler = win.gm_authFailure;
    win.gm_authFailure = () => {
      setMapsAuthError(
        'Google Maps JavaScript API authorization failed for this URL (check allowed HTTP referrers).',
      );
      previousHandler?.();
    };
    return () => {
      win.gm_authFailure = previousHandler;
    };
  }, []);

  const stationPositions = useMemo(() => {
    const map = new Map<string, { lat: number; lng: number }>();
    for (const st of stations) {
      map.set(st.station_id, { lat: st.lat, lng: st.lon });
    }
    return map;
  }, [stations]);

  const selectedStation = useMemo(
    () => (selectedStationId ? stations.find((s) => s.station_id === selectedStationId) ?? null : null),
    [stations, selectedStationId],
  );

  const spikeStations = useMemo(
    () =>
      stations
        .filter((s) => isStationSpike(s))
        .sort((a, b) => (b.latest_pm25 ?? 0) - (a.latest_pm25 ?? 0)),
    [stations],
  );

  const visibleStations = useMemo(() => {
    const q = searchQuery.trim().toLowerCase();
    return stations.filter((st) => {
      if (markerFilter === 'spikes' && !isStationSpike(st) && st.station_id !== selectedStationId) {
        return false;
      }
      if (!q) return true;
      const hay = `${st.name} ${st.city} ${st.district} ${st.station_id}`.toLowerCase();
      return hay.includes(q);
    });
  }, [stations, markerFilter, searchQuery, selectedStationId]);

  const effectiveWindSpeed =
    inspector?.wind_speed_ms ??
    spatialSummary?.wind_speed_ms ??
    selectedStation?.latest_wind_speed_ms ??
    null;
  const effectiveWindDir =
    inspector?.wind_dir_deg ??
    spatialSummary?.wind_dir_deg ??
    selectedStation?.latest_wind_dir_deg ??
    null;

  const activeNeighbors = useMemo<NeighborComparisonItem[]>(() => {
    if (spatialSummary?.neighbors && spatialSummary.neighbors.length > 0) {
      return spatialSummary.neighbors;
    }
    return deriveSpatialNeighbors(
      selectedStation ?? undefined,
      stations,
      effectiveWindSpeed,
      effectiveWindDir,
    );
  }, [spatialSummary?.neighbors, selectedStation, stations, effectiveWindSpeed, effectiveWindDir]);

  const upwindConePath = useMemo(() => {
    if (
      !selectedStation ||
      effectiveWindSpeed === null ||
      effectiveWindSpeed < 1.0 ||
      effectiveWindDir === null
    ) {
      return null;
    }
    return buildUpwindSectorPolygon(
      selectedStation.lat,
      selectedStation.lon,
      effectiveWindDir,
      15.0,
    );
  }, [selectedStation, effectiveWindSpeed, effectiveWindDir]);

  const hoveredStation = useMemo(
    () => (hoveredStationId ? stations.find((s) => s.station_id === hoveredStationId) ?? null : null),
    [stations, hoveredStationId],
  );

  const triggerPresetCamera = (presetId: CameraPresetId) => {
    const p = CAMERA_PRESETS[presetId];
    setActivePreset(presetId);
    if (presetId === 'delhi' && activeRegionId !== 'delhi') {
      onSelectRegion?.('delhi');
    } else if (
      (presetId === 'karnataka' || presetId === 'bengaluru') &&
      activeRegionId !== 'karnataka'
    ) {
      onSelectRegion?.('karnataka');
    }
    setCameraRequest((prev) => ({
      seq: (prev?.seq ?? 0) + 1,
      lat: p.lat,
      lng: p.lng,
      zoom: p.zoom,
    }));
  };

  const focusAndSelectStation = (st: StationListItem) => {
    onSelectStation(st.station_id);
    const cityLower = st.city.toLowerCase();
    const isDenseMetro =
      cityLower.includes('bengaluru') ||
      cityLower.includes('delhi') ||
      cityLower.includes('noida') ||
      cityLower.includes('gurugram') ||
      cityLower.includes('ghaziabad');
    setCameraRequest((prev) => ({
      seq: (prev?.seq ?? 0) + 1,
      lat: st.lat,
      lng: st.lon,
      zoom: isDenseMetro ? 12 : 10,
    }));
  };

  const handleSearchKeyDown = (e: React.KeyboardEvent<HTMLInputElement>) => {
    if (e.key === 'Enter' && visibleStations.length > 0) {
      e.preventDefault();
      focusAndSelectStation(visibleStations[0]);
    }
  };

  // Determine whether Google Maps can render or an honest loading/error state must be shown
  const isInitialLoading = (!publicConfigSettled || isLoadingNetwork) && stations.length === 0;
  const missingMapsKey = publicConfigSettled && !trimmedMapsKey;
  const hasFatalStationError = Boolean(networkError) && stations.length === 0;
  const hasMapsRuntimeFailure = Boolean(mapsAuthError);

  const handleRetryMapAndNetwork = () => {
    setMapsAuthError(null);
    onRetryNetwork();
  };

  const renderHonestMapErrorCard = (overrideMessage?: string) => (
    <div
      data-testid="map-honest-error-state"
      role="alert"
      className="flex h-full w-full flex-col items-center justify-center gap-gutter-md px-gutter-xl text-center"
    >
      <div className="flex h-11 w-11 items-center justify-center rounded-full bg-error-container text-on-error-container">
        <span className="material-symbols-outlined text-[22px]" aria-hidden="true">
          {hasFatalStationError ? 'cloud_off' : 'map'}
        </span>
      </div>
      <div className="max-w-md">
        <h2 className="font-headline text-headline-md text-on-surface">
          {hasFatalStationError
            ? 'Unable to Reach Sensor Network API'
            : hasMapsRuntimeFailure || overrideMessage
              ? 'Google Maps Authorization or Load Error'
              : 'Google Maps API Key Not Configured'}
        </h2>
        <p className="mt-1 font-body text-body-md text-on-surface-variant">
          {hasFatalStationError
            ? networkError
            : overrideMessage ||
              mapsAuthError ||
              'VayuDrishti requires a live Google Maps JavaScript API key from /api/public-config to render spatial monitors.'}
        </p>
      </div>
      <button
        type="button"
        onClick={handleRetryMapAndNetwork}
        data-testid="map-retry-btn"
        className="inline-flex items-center gap-gutter-xs rounded-sm bg-primary px-gutter-lg py-gutter-sm font-label text-label-lg text-on-primary transition-colors duration-state-change hover:bg-primary-container"
      >
        <span className="material-symbols-outlined text-[18px]" aria-hidden="true">
          refresh
        </span>
        <span>Retry</span>
      </button>
    </div>
  );

  // Resolve Inspector display fields (preferring `/inspector`, with live station list row while loading)
  const displayName = inspector
    ? `${inspector.name}, ${inspector.city}`
    : selectedStation
      ? `${selectedStation.name}, ${selectedStation.city}`
      : '';
  const displayMeta = inspector
    ? `${formatZoneLabel(inspector.zone_type)} · ${inspector.authority}`
    : selectedStation
      ? `${formatZoneLabel(selectedStation.zone_type)} · ${selectedStation.authority}`
      : '';

  const isNoRecentData = inspector
    ? inspector.is_no_recent_data
    : selectedStation
      ? isStationNoData(selectedStation)
      : false;

  const displaySeverity: SeverityLevel =
    inspector?.severity ?? selectedStation?.severity ?? 'normal';

  const pm25Value = inspector ? inspector.pm25 : selectedStation?.latest_pm25 ?? null;
  const pm10Value = inspector ? inspector.pm10 : selectedStation?.latest_pm10 ?? null;
  const rhValue = inspector ? inspector.rh_pct : selectedStation?.latest_rh_pct ?? null;
  const windText = inspector?.wind_display
    ? inspector.wind_display
    : formatWindDisplay(
        selectedStation?.latest_wind_speed_ms,
        selectedStation?.latest_wind_dir_deg,
      );

  const precedents: PrecedentEpisodeItem[] = inspector?.precedents ?? [];

  return (
    <main className="relative flex flex-1 min-h-0 w-full flex-col overflow-hidden bg-surface-container-low lg:flex-row">
      {/* LEFT: Full-Viewport Edge-to-Edge Google Maps Canvas */}
      <section
        id="map-container"
        aria-label="Situational Awareness Sensor Map"
        className="relative flex flex-1 min-h-[75dvh] w-full flex-col overflow-hidden bg-surface-container-lowest lg:min-h-0 lg:h-full"
      >
        {/* Floating Top Search, Filter, Camera Presets & Panel Toggle */}
        <div className="pointer-events-none absolute top-3.5 left-4 right-4 z-10 flex flex-wrap items-center justify-between gap-gutter-sm">
          <div className="pointer-events-auto flex flex-wrap items-center gap-gutter-sm rounded border border-outline-variant bg-surface-container-lowest/95 p-gutter-xs shadow-sm backdrop-blur-sm">
            <div className="relative">
              <span
                className="material-symbols-outlined pointer-events-none absolute top-1/2 left-2.5 -translate-y-1/2 text-[16px] text-on-surface-variant"
                aria-hidden="true"
              >
                search
              </span>
              <input
                id="map-search"
                type="search"
                value={searchQuery}
                onChange={(e) => setSearchQuery(e.target.value)}
                onKeyDown={handleSearchKeyDown}
                placeholder="Jump to city or sensor..."
                aria-label="Search map sensors"
                className="w-52 rounded-sm border border-outline-variant bg-surface-container-low py-1 pr-2 pl-8 font-body text-body-md text-on-surface placeholder:text-on-surface-variant focus:border-primary focus:outline-none sm:w-56"
              />
            </div>

            <div
              role="tablist"
              aria-label="Filter map markers"
              className="inline-flex items-center gap-gutter-xs rounded-sm bg-surface-container p-0.5"
            >
              <button
                type="button"
                role="tab"
                id="map-filter-all"
                aria-selected={markerFilter === 'all'}
                onClick={() => setMarkerFilter('all')}
                className={`rounded-sm px-gutter-sm py-1 font-label text-label-sm transition-colors duration-state-change ${
                  markerFilter === 'all'
                    ? 'bg-surface-container-lowest text-primary shadow-sm'
                    : 'text-on-surface-variant hover:text-on-surface'
                }`}
              >
                All ({stations.length})
              </button>
              <button
                type="button"
                role="tab"
                id="map-filter-spikes"
                aria-selected={markerFilter === 'spikes'}
                onClick={() => setMarkerFilter('spikes')}
                className={`rounded-sm px-gutter-sm py-1 font-label text-label-sm transition-colors duration-state-change ${
                  markerFilter === 'spikes'
                    ? 'bg-surface-container-lowest text-primary shadow-sm'
                    : 'text-on-surface-variant hover:text-on-surface'
                }`}
              >
                Spikes ({spikeStations.length})
              </button>
            </div>
          </div>

          {/* Right Floating Group: Camera Zoom Presets + Inspector Drawer Toggle */}
          <div className="pointer-events-auto flex items-center gap-gutter-xs">
            <div
              role="group"
              aria-label="Map region camera presets"
              className="inline-flex items-center gap-gutter-xs rounded border border-outline-variant bg-surface-container-lowest/95 p-gutter-xs shadow-sm backdrop-blur-sm"
            >
              {(['karnataka', 'bengaluru', 'delhi', 'india'] as CameraPresetId[]).map((presetId) => {
                const preset = CAMERA_PRESETS[presetId];
                const isActive = activePreset === presetId;
                return (
                  <button
                    key={presetId}
                    type="button"
                    onClick={() => triggerPresetCamera(presetId)}
                    className={`rounded-sm px-gutter-sm py-1 font-label text-label-sm transition-colors duration-state-change ${
                      isActive
                        ? 'bg-primary text-on-primary'
                        : 'text-on-surface-variant hover:bg-surface-container hover:text-on-surface'
                    }`}
                  >
                    {preset.label}
                  </button>
                );
              })}
            </div>

            <button
              type="button"
              onClick={() => setSidebarCollapsed((curr) => !curr)}
              aria-expanded={!sidebarCollapsed}
              title={sidebarCollapsed ? 'Show sensor inspector panel' : 'Expand map to full width'}
              className="hidden lg:inline-flex items-center gap-1 rounded border border-outline-variant bg-surface-container-lowest/95 px-gutter-sm py-1.5 font-label text-label-sm text-on-surface shadow-sm backdrop-blur-sm transition-colors duration-state-change hover:bg-surface-container"
            >
              <span className="material-symbols-outlined text-[16px]" aria-hidden="true">
                {sidebarCollapsed ? 'dock_to_left' : 'open_in_full'}
              </span>
              <span>{sidebarCollapsed ? 'Show Panel' : 'Full Map'}</span>
            </button>
          </div>
        </div>

        {/* Hover Tooltip */}
        {hoveredStation && (
          <div
            data-testid="map-hover-tooltip"
            role="tooltip"
            className="pointer-events-none absolute bottom-14 left-4 z-20 rounded-sm border border-outline-variant bg-surface-container-lowest/95 px-gutter-md py-gutter-xs shadow-md backdrop-blur-sm"
          >
            <div className="font-label text-label-lg text-on-surface">
              {hoveredStation.name}, {hoveredStation.city}
            </div>
            <div className="font-mono text-mono-sm text-on-surface-variant tabular-nums">
              {isStationNoData(hoveredStation)
                ? 'Sensor installed · No recent data'
                : `PM2.5: ${Math.round(hoveredStation.latest_pm25 ?? 0)} µg/m³ · Wind ${formatWindDisplay(
                    hoveredStation.latest_wind_speed_ms,
                    hoveredStation.latest_wind_dir_deg,
                  )}`}
            </div>
            <div className="font-label text-label-sm text-primary">Click to inspect</div>
          </div>
        )}

        {/* Main Map Body: Real Google Maps JS API Filling 100% of Available Height & Width */}
        <div
          className={`relative flex-1 min-h-[75dvh] lg:min-h-0 lg:h-full w-full ${
            theme === 'dark' ? 'bg-[#121316]' : 'bg-[#EAEFF5]'
          }`}
        >
            {isInitialLoading ? (
              <div
                data-testid="map-loading-state"
                className="flex h-full w-full flex-col items-center justify-center gap-gutter-md px-gutter-xl text-center"
              >
                <span
                  className="material-symbols-outlined animate-spin text-[28px] text-primary"
                  aria-hidden="true"
                >
                  progress_activity
                </span>
                <div>
                  <h2 className="font-title text-title-md text-on-surface">
                    Loading Sensor Network &amp; Map…
                  </h2>
                  <p className="mt-1 font-body text-body-md text-on-surface-variant">
                    Fetching live government air-quality monitors and Google Maps configuration.
                  </p>
                </div>
              </div>
            ) : hasFatalStationError || missingMapsKey || hasMapsRuntimeFailure ? (
              renderHonestMapErrorCard()
            ) : (
              <div data-testid="vayudrishti-google-map" className="h-full w-full">
                <GoogleMapsErrorBoundary
                  key={trimmedMapsKey}
                  fallback={renderHonestMapErrorCard(
                    'Google Maps encountered a rendering error while updating map markers.',
                  )}
                  onError={(err) => setMapsAuthError(err.message)}
                >
                  <APIProvider
                    apiKey={trimmedMapsKey}
                    onError={(err) =>
                      setMapsAuthError(
                        err instanceof Error
                          ? err.message
                          : 'Google Maps JavaScript API failed to initialize.',
                      )
                    }
                  >
                    <GoogleMapsApiStatusGuard onAuthOrLoadFailure={setMapsAuthError}>
                      <GoogleMap
                        defaultCenter={{
                          lat: selectedStation?.lat ?? defaultCenter.lat,
                          lng: selectedStation?.lon ?? defaultCenter.lon,
                        }}
                        defaultZoom={selectedStation ? 10 : defaultCenter.zoom}
                        mapId="DEMO_MAP_ID"
                        colorScheme={theme === 'dark' ? ColorScheme.DARK : ColorScheme.LIGHT}
                        gestureHandling="greedy"
                        disableDefaultUI={false}
                        mapTypeControl={false}
                        streetViewControl={false}
                        fullscreenControl={false}
                        className="h-full w-full"
                      >
                        <MapCameraController request={cameraRequest} />

                        {/* Upwind Wind-From Sector Cone Polygon (±45° out to 15 km) */}
                        {upwindConePath && (
                          <Polygon
                            paths={upwindConePath}
                            strokeColor={theme === 'dark' ? '#ADC8F5' : '#1E3A5F'}
                            strokeOpacity={0.85}
                            strokeWeight={1.8}
                            fillColor={theme === 'dark' ? '#ADC8F5' : '#1E3A5F'}
                            fillOpacity={0.14}
                          />
                        )}

                        {/* Neighbor Comparison Lines */}
                        {selectedStation &&
                          activeNeighbors.map((neighbor) => {
                            const stroke = relationshipStrokeColor(neighbor.spike_relationship);
                            return (
                              <Polyline
                                key={`neighbor-line-${neighbor.station_id}`}
                                path={[
                                  { lat: selectedStation.lat, lng: selectedStation.lon },
                                  { lat: neighbor.lat, lng: neighbor.lon },
                                ]}
                                strokeColor={stroke.color}
                                strokeOpacity={stroke.opacity}
                                strokeWeight={neighbor.sector_alignment === 'upwind' ? 3.0 : 1.8}
                              />
                            );
                          })}

                        {/* Government Sensor Markers */}
                        {visibleStations.map((st) => {
                          const noData = isStationNoData(st);
                          const spike = isStationSpike(st);
                          const isSelected = st.station_id === selectedStationId;
                          const palette = markerPalette(st.severity, noData, theme);
                          const diameter = isSelected ? 22 : spike ? 18 : 14;
                          const pos = stationPositions.get(st.station_id) ?? {
                            lat: st.lat,
                            lng: st.lon,
                          };

                          return (
                            <AdvancedMarker
                              key={st.station_id}
                              position={pos}
                              title={
                                noData
                                  ? `${st.name}, ${st.city} · No recent data`
                                  : `${st.name}, ${st.city} · PM2.5 ${Math.round(st.latest_pm25 ?? 0)} µg/m³`
                              }
                              onClick={() => onSelectStation(st.station_id)}
                            >
                              <div
                                onMouseEnter={() => setHoveredStationId(st.station_id)}
                                onMouseLeave={() =>
                                  setHoveredStationId((curr) =>
                                    curr === st.station_id ? null : curr,
                                  )
                                }
                                className="group relative flex cursor-pointer items-center"
                              >
                                {/* Halo Ring */}
                                <div
                                  className="flex items-center justify-center rounded-full transition-transform duration-state-change group-hover:scale-110"
                                  style={{
                                    width: diameter + 14,
                                    height: diameter + 14,
                                    backgroundColor: palette.halo,
                                  }}
                                >
                                  {/* Core Sensor Circle */}
                                  <div
                                    className={`rounded-full ${
                                      isSelected ? 'ring-2 ring-primary' : ''
                                    }`}
                                    style={{
                                      width: diameter,
                                      height: diameter,
                                      backgroundColor: palette.fill,
                                      border: palette.dashed
                                        ? `2px dashed ${palette.stroke}`
                                        : `2px solid ${palette.stroke}`,
                                    }}
                                  />
                                </div>

                                {/* Floating Callout Pill on Active Spikes & Selected Station */}
                                {(isSelected || (spike && visibleStations.length <= 45)) && (
                                  <div className="ml-1 whitespace-nowrap rounded-sm border border-outline-variant bg-surface-container-lowest px-1.5 py-0.5 font-label text-[11px] font-semibold text-on-surface shadow-sm">
                                    {st.name}
                                    {!noData && st.latest_pm25 !== null
                                      ? ` · ${Math.round(st.latest_pm25)} µg/m³`
                                      : ' · No data'}
                                  </div>
                                )}
                              </div>
                            </AdvancedMarker>
                          );
                        })}
                      </GoogleMap>
                    </GoogleMapsApiStatusGuard>
                  </APIProvider>
                </GoogleMapsErrorBoundary>
              </div>
            )}
          </div>

          {/* Floating Bottom-Left Legend Pill (Zero Vertical Space Stolen from Map) */}
          <div className="pointer-events-auto absolute bottom-4 left-4 z-10 flex flex-wrap items-center gap-gutter-md rounded border border-outline-variant bg-surface-container-lowest/92 px-gutter-md py-1.5 shadow-sm backdrop-blur-sm">
            <span className="font-label text-label-sm text-on-surface tabular-nums">
              {regionDisplayName} · {stations.length} Monitors
            </span>
            <div className="flex flex-wrap items-center gap-gutter-sm">
              <span className="inline-flex items-center gap-1 font-label text-[11px] text-on-surface-variant">
                <span className="h-2 w-2 rounded-full bg-severity-normal" /> Normal
              </span>
              <span className="inline-flex items-center gap-1 font-label text-[11px] text-on-surface-variant">
                <span className="h-2 w-2 rounded-full bg-severity-moderate" /> Moderate
              </span>
              <span className="inline-flex items-center gap-1 font-label text-[11px] text-on-surface-variant">
                <span className="h-2 w-2 rounded-full bg-severity-high" /> High
              </span>
              <span className="inline-flex items-center gap-1 font-label text-[11px] text-on-surface-variant">
                <span className="h-2 w-2 rounded-full bg-severity-extreme" /> Severe
              </span>
              <span className="inline-flex items-center gap-1 font-label text-[11px] text-on-surface-variant">
                <span className="h-2 w-2 rounded-full border border-dashed border-outline bg-surface-container-lowest" />{' '}
                No Data
              </span>
            </div>
          </div>
        </section>

        {/* RIGHT: Docked Full-Height Scrollable Sensor Inspector Drawer */}
        <aside
          id="right-sidebar"
          aria-label="Sensor Inspector"
          className={`flex w-full shrink-0 flex-col gap-gutter-lg border-t border-outline-variant bg-surface-container-lowest p-gutter-xl lg:h-full lg:w-[390px] xl:w-[420px] lg:overflow-y-auto lg:border-t-0 lg:border-l ${
            sidebarCollapsed ? 'lg:hidden' : ''
          }`}
        >
          {!selectedStationId ? (
            /* Default View: Plain-English Overview + Active Spikes Triage */
            <div data-testid="sidebar-overview" className="flex flex-col gap-gutter-md">
              <h1 className="font-headline text-headline-md text-balance text-on-surface">
                Why is the air bad right here?
              </h1>
              <p className="font-body text-body-md text-pretty text-on-surface-variant">
                Air quality monitors tell you when pollution spikes, but not what caused it. A
                sudden jump could be smoke blowing from a factory upwind, stalled evening traffic,
                construction dust, or a faulty sensor.
              </p>
              <p className="font-body text-body-md text-pretty text-on-surface-variant">
                VayuDrishti compares readings across nearby monitors, wind direction, and local
                reports to narrow down what is actually happening—so the right local agency can
                step in.
              </p>

              <div className="mt-gutter-xs flex items-start gap-gutter-sm rounded-sm border border-outline-variant bg-surface-container-low p-gutter-md">
                <span
                  className="material-symbols-outlined shrink-0 text-[18px] text-primary"
                  aria-hidden="true"
                >
                  touch_app
                </span>
                <p className="font-body text-body-md text-on-surface">
                  Click any sensor on the map to check its live readings and see what is behind a
                  spike.
                </p>
              </div>

              {/* Active Spikes List OR Calm Quiet Air Note */}
              {stations.length > 0 && (
                <div className="border-t border-outline-variant pt-gutter-md">
                  {spikeStations.length > 0 ? (
                    <div className="flex flex-col gap-gutter-sm">
                      <div className="flex items-center justify-between">
                        <span className="font-label text-label-sm uppercase tracking-wider text-on-surface-variant">
                          Active Spikes ({spikeStations.length})
                        </span>
                        <span className="font-label text-label-sm text-primary">
                          Select to inspect
                        </span>
                      </div>
                      <div className="flex max-h-[240px] flex-col gap-gutter-xs overflow-y-auto pr-0.5">
                        {spikeStations.slice(0, 8).map((st) => {
                          const isExtreme = st.severity === 'extreme';
                          return (
                            <button
                              key={st.station_id}
                              type="button"
                              onClick={() => focusAndSelectStation(st)}
                              className="flex items-center justify-between gap-gutter-sm rounded-sm border border-outline-variant bg-surface-container-low px-gutter-md py-gutter-sm text-left transition-colors duration-state-change hover:border-primary hover:bg-surface-container"
                            >
                              <div>
                                <div className="font-label text-label-lg text-on-surface">
                                  {st.name}
                                </div>
                                <div className="font-body text-body-md text-on-surface-variant">
                                  {st.city}
                                </div>
                              </div>
                              <span
                                className={`rounded-sm px-gutter-sm py-0.5 font-mono text-mono-sm tabular-nums ${
                                  isExtreme
                                    ? 'bg-severity-extreme-container text-on-severity-extreme-container'
                                    : 'bg-severity-high-container text-on-severity-high-container'
                                }`}
                              >
                                {st.latest_pm25 !== null
                                  ? `${Math.round(st.latest_pm25)} µg/m³`
                                  : 'Spike'}
                              </span>
                            </button>
                          );
                        })}
                      </div>
                    </div>
                  ) : (
                    <div
                      data-testid="quiet-air-callout"
                      className="flex items-start gap-gutter-sm rounded-sm border border-outline-variant bg-surface-container-low p-gutter-md"
                    >
                      <span
                        className="material-symbols-outlined shrink-0 text-[18px] text-severity-normal"
                        aria-hidden="true"
                      >
                        check_circle
                      </span>
                      <div>
                        <div className="font-label text-label-lg text-on-surface">Quiet Air</div>
                        <p className="mt-0.5 font-body text-body-md text-on-surface-variant">
                          No active pollution spikes detected across reporting monitors right now.
                          Select any station to inspect baseline readings or open History to review
                          past spikes.
                        </p>
                      </div>
                    </div>
                  )}
                </div>
              )}
            </div>
          ) : (
            /* Selected Station View: Progressive Sensor Inspector */
            <div data-testid="sensor-inspector-drawer" className="flex flex-col gap-gutter-md">
              <button
                type="button"
                onClick={onClearSelection}
                className="inline-flex items-center gap-gutter-xs self-start text-primary hover:underline"
              >
                <span className="material-symbols-outlined text-[16px]" aria-hidden="true">
                  arrow_back
                </span>
                <span className="font-label text-label-lg">Back</span>
              </button>

              <div>
                <div className="flex items-center justify-between gap-gutter-sm">
                  <h2 className="font-headline text-headline-md text-on-surface">
                    {displayName || selectedStationId}
                  </h2>
                  {isLoadingInspector && (
                    <span
                      className="material-symbols-outlined animate-spin text-[16px] text-on-surface-variant"
                      aria-label="Refreshing station readings"
                    >
                      progress_activity
                    </span>
                  )}
                </div>
                <p className="mt-0.5 font-body text-body-md text-on-surface-variant">
                  {displayMeta}
                </p>
              </div>

              {inspectorError && !inspector && (
                <div
                  role="alert"
                  className="rounded-sm border border-outline-variant bg-error-container p-gutter-sm font-body text-body-md text-on-error-container"
                >
                  {inspectorError}
                </div>
              )}

              {/* 2x2 Key Telemetry Grid */}
              <div className="grid grid-cols-2 gap-gutter-sm rounded-sm border border-outline-variant bg-surface-container-low p-gutter-md">
                <div>
                  <div className="font-label text-label-sm text-on-surface-variant">
                    Fine Dust (PM2.5)
                  </div>
                  <div
                    className={`mt-0.5 font-mono text-mono-md tabular-nums ${pmTextColorClass(
                      displaySeverity,
                      isNoRecentData || pm25Value === null,
                    )}`}
                  >
                    {!isNoRecentData && pm25Value !== null
                      ? `${Math.round(pm25Value)} µg/m³`
                      : 'No Data'}
                  </div>
                </div>

                <div>
                  <div className="font-label text-label-sm text-on-surface-variant">
                    Coarse Dust (PM10)
                  </div>
                  <div className="mt-0.5 font-mono text-mono-md text-on-surface tabular-nums">
                    {!isNoRecentData && pm10Value !== null
                      ? `${Math.round(pm10Value)} µg/m³`
                      : 'No Data'}
                  </div>
                </div>

                <div>
                  <div className="font-label text-label-sm text-on-surface-variant">
                    Wind Direction
                  </div>
                  <div className="mt-0.5 font-mono text-mono-md text-on-surface tabular-nums">
                    {isNoRecentData ? 'No Data' : windText}
                  </div>
                </div>

                <div>
                  <div className="font-label text-label-sm text-on-surface-variant">Humidity</div>
                  <div className="mt-0.5 font-mono text-mono-md text-on-surface tabular-nums">
                    {!isNoRecentData && rhValue !== null ? `${Math.round(rhValue)}%` : 'No Data'}
                  </div>
                </div>
              </div>

              {/* Stale / Missing Sensor Callout */}
              {isNoRecentData && (
                <div
                  data-testid="no-data-callout"
                  className="flex items-start gap-gutter-sm rounded-sm border border-outline-variant bg-surface-container p-gutter-sm"
                >
                  <span
                    className="material-symbols-outlined shrink-0 text-[18px] text-on-surface-variant"
                    aria-hidden="true"
                  >
                    sensors_off
                  </span>
                  <p className="font-body text-body-md text-on-surface-variant">
                    A sensor is installed here, but it has not reported any readings in the last 6
                    hours.
                  </p>
                </div>
              )}

              {/* Collapsible Similar Past Episodes */}
              <div className="rounded-sm border border-outline-variant bg-surface-container-low">
                <button
                  type="button"
                  aria-expanded={precedentsOpen}
                  onClick={() => setPrecedentsOpen((v) => !v)}
                  className="flex w-full items-center justify-between px-gutter-md py-gutter-sm text-left transition-colors duration-state-change hover:bg-surface-container"
                >
                  <span className="font-label text-label-lg text-on-surface">
                    Similar Past Episodes ({precedents.length})
                  </span>
                  <span
                    className="material-symbols-outlined text-[18px] text-on-surface-variant"
                    aria-hidden="true"
                  >
                    {precedentsOpen ? 'expand_less' : 'expand_more'}
                  </span>
                </button>

                {precedentsOpen && (
                  <div className="flex flex-col gap-gutter-xs border-t border-outline-variant p-gutter-sm">
                    {precedents.length === 0 ? (
                      <p className="px-gutter-xs py-gutter-xs font-body text-body-md text-on-surface-variant">
                        No recorded past episodes matched for this station yet.
                      </p>
                    ) : (
                      precedents.map((prec) => {
                        const isCurated = prec.provenance_tier === 'curated';
                        return (
                          <div
                            key={prec.precedent_id}
                            className="flex flex-col gap-gutter-xs rounded-sm border border-outline-variant bg-surface-container-lowest p-gutter-sm"
                          >
                            <div className="flex flex-wrap items-center justify-between gap-gutter-xs">
                              <span
                                className={`rounded-sm px-1.5 py-0.5 font-label text-label-sm ${
                                  isCurated
                                    ? 'bg-severity-normal-container text-on-severity-normal-container'
                                    : 'bg-pivot-container text-on-pivot-container'
                                }`}
                              >
                                {isCurated ? 'Curated' : 'Agent-Inferred'}
                              </span>
                              <span className="font-mono text-mono-sm text-on-surface-variant tabular-nums">
                                {Math.round(prec.peak_value)} µg/m³ · {prec.episode_ts.slice(0, 10)}
                              </span>
                            </div>

                            <div className="font-kannada-safe font-label text-label-lg text-on-surface">
                              {cleanEpisodeTitle(prec.approximate_cause_title)}
                            </div>
                            <p className="font-kannada-safe line-clamp-2 font-body text-body-md text-on-surface-variant">
                              {cleanEpisodeSummary(prec.approximate_cause_summary)}
                            </p>

                            <div className="flex justify-end pt-0.5">
                              <button
                                type="button"
                                onClick={() =>
                                  onInspectPrecedentDate(prec.station_id, prec.episode_ts)
                                }
                                className="inline-flex items-center gap-1 rounded-sm border border-outline-variant bg-surface-container px-gutter-sm py-0.5 font-label text-label-sm text-primary transition-colors duration-state-change hover:bg-surface-container-high"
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
                          </div>
                        );
                      })
                    )}
                  </div>
                )}
              </div>

              {/* Primary CTA: Investigate Cause */}
              <button
                type="button"
                data-testid="investigate-cause-btn"
                disabled={isLaunchingInvestigation}
                onClick={onInvestigateCause}
                className="inline-flex w-full items-center justify-center gap-gutter-sm rounded-sm bg-primary px-gutter-lg py-gutter-sm font-label text-label-lg text-on-primary transition-colors duration-state-change hover:bg-primary-container disabled:cursor-not-allowed disabled:opacity-60"
              >
                <span
                  className={`material-symbols-outlined text-[18px] ${
                    isLaunchingInvestigation ? 'animate-spin' : ''
                  }`}
                  aria-hidden="true"
                >
                  {isLaunchingInvestigation ? 'progress_activity' : 'science'}
                </span>
                <span>
                  {isLaunchingInvestigation ? 'Starting Investigation…' : 'Investigate Cause'}
                </span>
              </button>
            </div>
          )}
        </aside>
    </main>
  );
};

export default SituationalMapView;
