import React, { useEffect, useMemo, useRef, useState } from 'react';
import {
  APIProvider,
  AdvancedMarker,
  ColorScheme,
  InfoWindow,
  Map as GoogleMap,
  Polygon,
  Polyline,
  useMap,
} from '@vis.gl/react-google-maps';
import { GoogleMapsOverlay } from '@deck.gl/google-maps';
import { ArcLayer, ScatterplotLayer } from '@deck.gl/layers';
import {
  AlertTriangle,
  Compass,
  Layers,
  MapPin,
  Maximize2,
  Minimize2,
  Navigation,
  Wind,
} from 'lucide-react';
import type {
  MapDefaultCenter,
  NeighborComparisonItem,
  SeverityLevel,
  SpatialSummary,
  SpikeRelationship,
  StationListItem,
} from '../types/api';

const EARTH_RADIUS_KM = 6371.0;

/** Simplified geo-accurate polygon of Karnataka state border [lon, lat] for keyless SVG mode */
const KARNATAKA_BORDER_LON_LAT: Array<[number, number]> = [
  [74.12, 14.85],
  [74.38, 15.48],
  [74.26, 15.88],
  [74.52, 16.45],
  [75.15, 16.95],
  [75.92, 17.35],
  [76.68, 17.78],
  [77.22, 18.42],
  [77.62, 18.02],
  [77.48, 17.32],
  [77.38, 16.58],
  [77.45, 15.88],
  [77.08, 15.18],
  [77.52, 14.52],
  [77.88, 13.95],
  [78.52, 13.32],
  [78.22, 12.82],
  [77.78, 12.48],
  [77.38, 11.92],
  [76.62, 11.68],
  [75.98, 11.98],
  [75.52, 12.38],
  [74.85, 12.78],
  [74.68, 13.45],
  [74.42, 14.18],
  [74.12, 14.85],
];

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
 * extending `radiusKm` upwind from the target station (FR-SPAT-03, Section 10.1).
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

function severityColors(
  severity: SeverityLevel | undefined,
  sensorStatus?: string,
): { hex: string; ring: string; label: string; rgb: [number, number, number] } {
  if (sensorStatus === 'missing') {
    return { hex: '#64748b', ring: '#94a3b8', label: 'No Data / Sparse', rgb: [100, 116, 139] };
  }
  if (sensorStatus && sensorStatus !== 'ok') {
    return { hex: '#e879f9', ring: '#f5d0fe', label: `Sensor ${sensorStatus}`, rgb: [232, 121, 249] };
  }
  switch (severity) {
    case 'extreme':
      return { hex: '#f43f5e', ring: '#fda4af', label: 'Extreme Anomaly', rgb: [244, 63, 94] };
    case 'high':
      return { hex: '#f97316', ring: '#fdba74', label: 'High Anomaly', rgb: [249, 115, 22] };
    case 'moderate':
      return { hex: '#eab308', ring: '#fde047', label: 'Moderate Elevation', rgb: [234, 179, 8] };
    case 'normal':
    default:
      return { hex: '#10b981', ring: '#6ee7b7', label: 'Normal', rgb: [16, 185, 129] };
  }
}

function relationshipStroke(rel: SpikeRelationship): {
  color: string;
  rgb: [number, number, number];
  dashed: boolean;
  label: string;
} {
  switch (rel) {
    case 'synchronous_spike':
      return { color: '#fb7185', rgb: [251, 113, 133], dashed: false, label: 'Synchronous Spike' };
    case 'lagged_spike':
      return { color: '#fbbf24', rgb: [251, 191, 36], dashed: false, label: 'Time-Lagged Spike' };
    case 'clean_normal':
      return { color: '#34d399', rgb: [52, 211, 153], dashed: false, label: 'Clean / Normal' };
    case 'no_data':
    default:
      return { color: '#64748b', rgb: [100, 116, 139], dashed: true, label: 'No Active Data' };
  }
}

function derivePreviewNeighbors(
  target: StationListItem | undefined,
  stations: StationListItem[],
  windSpeedMs: number | null,
  windDirDeg: number | null,
): { neighbors: NeighborComparisonItem[]; nearestActiveKm: number | null; isSparse: boolean } {
  if (!target || stations.length <= 1) {
    return { neighbors: [], nearestActiveKm: null, isSparse: false };
  }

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
      if (s.latest_pm25 === null || s.sensor_status === 'missing') {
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

  const activeNeighbors = computed.filter((n) => n.spike_relationship !== 'no_data');
  const nearestActiveKm = activeNeighbors.length > 0 ? activeNeighbors[0].distance_km : null;
  const isSparse = nearestActiveKm !== null ? nearestActiveKm > 50.0 : true;

  // Show stations within 50 km, or the closest 4 stations if in a sparse district
  const withinRadius = computed.filter((n) => n.distance_km <= 50.0);
  const neighbors = withinRadius.length > 0 ? withinRadius.slice(0, 8) : computed.slice(0, 4);

  return { neighbors, nearestActiveKm, isSparse };
}

/** Optional Deck.gl ScatterplotLayer + ArcLayer overlay attached to Google Map */
const DeckGlPlumeOverlay: React.FC<{
  enabled: boolean;
  stations: StationListItem[];
  targetStation?: StationListItem;
  neighbors: NeighborComparisonItem[];
  onSelectStation: (stationId: string) => void;
}> = ({ enabled, stations, targetStation, neighbors, onSelectStation }) => {
  const map = useMap();
  const overlayRef = useRef<GoogleMapsOverlay | null>(null);

  useEffect(() => {
    if (!map || !enabled) {
      if (overlayRef.current) {
        overlayRef.current.setMap(null);
        overlayRef.current.finalize();
        overlayRef.current = null;
      }
      return undefined;
    }

    if (!overlayRef.current) {
      overlayRef.current = new GoogleMapsOverlay({ interleaved: false, layers: [] });
      overlayRef.current.setMap(map);
    }

    const scatterLayer = new ScatterplotLayer<StationListItem>({
      id: 'ka-stations-plume-pulse',
      data: stations,
      pickable: true,
      opacity: 0.45,
      stroked: true,
      filled: true,
      radiusScale: 1,
      radiusMinPixels: 10,
      radiusMaxPixels: 42,
      lineWidthMinPixels: 1.5,
      getPosition: (d) => [d.lon, d.lat],
      getRadius: (d) => Math.max(900, (d.latest_pm25 ?? 35) * 32),
      getFillColor: (d) => [...severityColors(d.severity, d.sensor_status).rgb, 115],
      getLineColor: (d) => [...severityColors(d.severity, d.sensor_status).rgb, 230],
      onClick: (info) => {
        if (info.object?.station_id) {
          onSelectStation(info.object.station_id);
        }
      },
    });

    const arcLayer =
      targetStation && neighbors.length > 0
        ? new ArcLayer<NeighborComparisonItem>({
            id: 'ka-neighbor-arcs',
            data: neighbors,
            pickable: false,
            getWidth: 2.5,
            getSourcePosition: (n) => [n.lon, n.lat],
            getTargetPosition: () => [targetStation.lon, targetStation.lat],
            getSourceColor: (n) => [...relationshipStroke(n.spike_relationship).rgb, 210],
            getTargetColor: () => [34, 211, 238, 235],
          })
        : null;

    overlayRef.current.setProps({
      layers: arcLayer ? [scatterLayer, arcLayer] : [scatterLayer],
    });

    return () => {
      if (overlayRef.current) {
        overlayRef.current.setMap(null);
        overlayRef.current.finalize();
        overlayRef.current = null;
      }
    };
  }, [map, enabled, stations, targetStation, neighbors, onSelectStation]);

  return null;
};

export interface KarnatakaMapProps {
  stations: StationListItem[];
  selectedStationId: string;
  onSelectStation: (stationId: string) => void;
  defaultCenter?: MapDefaultCenter;
  spatialSummary?: SpatialSummary | null;
  googleMapsApiKey?: string;
}

export const KarnatakaMap: React.FC<KarnatakaMapProps> = ({
  stations,
  selectedStationId,
  onSelectStation,
  defaultCenter = { lat: 14.5204, lon: 75.7224, zoom: 7 },
  spatialSummary,
  googleMapsApiKey = '',
}) => {
  const resolvedApiKey = googleMapsApiKey.trim();

  const [deckGlEnabled, setDeckGlEnabled] = useState<boolean>(false);
  const [forceSvgFallback, setForceSvgFallback] = useState<boolean>(false);
  const [svgClusterZoom, setSvgClusterZoom] = useState<'karnataka' | 'bengaluru'>('karnataka');
  const [hoveredStationId, setHoveredStationId] = useState<string | null>(null);

  const selectedStation = useMemo(
    () => stations.find((s) => s.station_id === selectedStationId),
    [stations, selectedStationId],
  );

  const effectiveWindSpeed =
    spatialSummary?.wind_speed_ms ?? selectedStation?.latest_wind_speed_ms ?? null;
  const effectiveWindDir =
    spatialSummary?.wind_dir_deg ?? selectedStation?.latest_wind_dir_deg ?? null;

  const previewSpatial = useMemo(
    () =>
      derivePreviewNeighbors(
        selectedStation,
        stations,
        effectiveWindSpeed,
        effectiveWindDir,
      ),
    [selectedStation, stations, effectiveWindSpeed, effectiveWindDir],
  );

  const activeNeighbors: NeighborComparisonItem[] =
    spatialSummary?.neighbors && spatialSummary.neighbors.length > 0
      ? spatialSummary.neighbors
      : previewSpatial.neighbors;

  const nearestActiveKm: number | null =
    spatialSummary?.nearest_active_km !== undefined
      ? spatialSummary.nearest_active_km
      : previewSpatial.nearestActiveKm;

  const isSparseDistrict: boolean =
    spatialSummary?.is_sparse_district !== undefined
      ? Boolean(spatialSummary.is_sparse_district)
      : previewSpatial.isSparse;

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

  const useLiveGoogleMaps = Boolean(resolvedApiKey) && !forceSvgFallback;

  // Projection helper for interactive SVG Geo-coordinate Karnataka fallback
  const svgBounds =
    svgClusterZoom === 'bengaluru'
      ? { minLon: 77.42, maxLon: 77.78, minLat: 12.80, maxLat: 13.16 }
      : { minLon: 73.9, maxLon: 78.75, minLat: 11.45, maxLat: 18.65 };

  const projectToSvg = (lat: number, lon: number): { x: number; y: number } => {
    const width = 620;
    const height = 460;
    const padX = 36;
    const padY = 28;
    const x =
      padX +
      ((lon - svgBounds.minLon) / (svgBounds.maxLon - svgBounds.minLon)) *
        (width - padX * 2);
    const y =
      height -
      padY -
      ((lat - svgBounds.minLat) / (svgBounds.maxLat - svgBounds.minLat)) *
        (height - padY * 2);
    return { x, y };
  };

  const hoveredStation = useMemo(
    () => stations.find((s) => s.station_id === (hoveredStationId ?? selectedStationId)),
    [stations, hoveredStationId, selectedStationId],
  );

  const extremeOrHighCount = useMemo(
    () =>
      stations.filter((s) => s.severity === 'extreme' || s.severity === 'high').length,
    [stations],
  );

  return (
    <section
      aria-label="Karnataka Station Spatial Forensics Map"
      className="no-print relative overflow-hidden rounded-xl border border-slate-800/90 bg-slate-900/75 shadow-xl"
    >
      {/* Top Map Forensic Header Bar */}
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-slate-800/80 bg-slate-950/75 px-3.5 py-2.5">
        <div className="flex items-center gap-2">
          <MapPin className="h-4 w-4 text-cyan-400" />
          <div>
            <h2 className="text-xs font-semibold uppercase tracking-wider text-slate-200">
              Karnataka Spatial &amp; Upwind Plume Network
            </h2>
            <p className="text-[11px] text-slate-400">
              {stations.length} Stations ({stations.filter((s) => s.tier === 'core').length} Core ·{' '}
              {stations.filter((s) => s.tier !== 'core').length} Sparse/District) ·{' '}
              <span className="text-rose-300">{extremeOrHighCount} Active High/Extreme</span>
            </p>
          </div>
        </div>

        <div className="flex flex-wrap items-center gap-1.5">
          {/* Sparse District Alert Badge (> 50 km per EX-02 & BR-03) */}
          {selectedStation && isSparseDistrict && (
            <span
              data-testid="sparse-district-badge"
              title="Nearest active neighbor > 50 km away: distant clean stations do NOT rule out a city-scale event (EX-02 / BR-03)"
              className="inline-flex items-center gap-1 rounded-md border border-amber-500/40 bg-amber-500/15 px-2 py-1 font-mono text-[10px] font-semibold text-amber-200"
            >
              <AlertTriangle className="h-3 w-3 text-amber-400" />
              Sparse District (&gt;50 km
              {nearestActiveKm !== null ? `: ${nearestActiveKm.toFixed(0)} km` : ''})
            </span>
          )}

          {/* Wind-From Vector Pill */}
          {effectiveWindSpeed !== null && (
            <span className="inline-flex items-center gap-1 rounded-md border border-cyan-500/30 bg-cyan-500/10 px-2 py-1 font-mono text-[10px] text-cyan-200">
              <Wind className="h-3 w-3 text-cyan-400" />
              {effectiveWindSpeed < 1.0
                ? `Calm ${effectiveWindSpeed.toFixed(1)} m/s`
                : `${effectiveWindSpeed.toFixed(1)} m/s from ${effectiveWindDir?.toFixed(0) ?? '--'}°`}
            </span>
          )}

          {/* Optional Deck.gl Plume Pulse Toggle */}
          <button
            type="button"
            onClick={() => setDeckGlEnabled((v) => !v)}
            className={`inline-flex items-center gap-1 rounded-md border px-2 py-1 text-[11px] font-medium transition ${
              deckGlEnabled
                ? 'border-violet-500/50 bg-violet-500/20 text-violet-200'
                : 'border-slate-700/80 bg-slate-900 text-slate-300 hover:border-slate-600'
            }`}
          >
            <Layers className="h-3 w-3 text-violet-400" />
            <span>Deck.gl Plume Pulse</span>
          </button>

          {!useLiveGoogleMaps ? (
            <button
              type="button"
              onClick={() =>
                setSvgClusterZoom((z) => (z === 'karnataka' ? 'bengaluru' : 'karnataka'))
              }
              className="inline-flex items-center gap-1 rounded-md border border-slate-700/80 bg-slate-900 px-2 py-1 text-[11px] font-medium text-slate-200 hover:bg-slate-800"
            >
              {svgClusterZoom === 'karnataka' ? (
                <>
                  <Maximize2 className="h-3 w-3 text-cyan-400" />
                  <span>Bengaluru Cluster Zoom</span>
                </>
              ) : (
                <>
                  <Minimize2 className="h-3 w-3 text-cyan-400" />
                  <span>All Karnataka View</span>
                </>
              )}
            </button>
          ) : (
            <button
              type="button"
              onClick={() => setForceSvgFallback((v) => !v)}
              className="rounded-md border border-slate-700/80 bg-slate-900 px-2 py-1 text-[11px] text-slate-300 hover:bg-slate-800"
            >
              Geo-Grid View
            </button>
          )}
        </div>
      </div>

      {/* Main Map Canvas: Google Maps (@vis.gl/react-google-maps) OR Keyless Geo-Coordinate SVG Fallback */}
      <div className="relative h-[430px] w-full bg-slate-950">
        {useLiveGoogleMaps ? (
          <div data-testid="karnataka-google-map" className="h-full w-full">
            <APIProvider apiKey={resolvedApiKey}>
            <GoogleMap
              defaultCenter={{
                lat: selectedStation?.lat ?? defaultCenter.lat,
                lng: selectedStation?.lon ?? defaultCenter.lon,
              }}
              defaultZoom={selectedStation ? 10 : defaultCenter.zoom}
              mapId="DEMO_MAP_ID"
              colorScheme={ColorScheme.DARK}
              gestureHandling="greedy"
              disableDefaultUI={false}
              className="h-full w-full"
            >
              {/* Upwind Wind-From Sector Cone Polygon (±45° out to 15 km) */}
              {upwindConePath && (
                <Polygon
                  paths={upwindConePath}
                  strokeColor="#22d3ee"
                  strokeOpacity={0.85}
                  strokeWeight={1.8}
                  fillColor="#06b6d4"
                  fillOpacity={0.18}
                />
              )}

              {/* Neighbor Comparison Polylines */}
              {selectedStation &&
                activeNeighbors.map((neighbor) => {
                  const stroke = relationshipStroke(neighbor.spike_relationship);
                  return (
                    <Polyline
                      key={`line-${neighbor.station_id}`}
                      path={[
                        { lat: selectedStation.lat, lng: selectedStation.lon },
                        { lat: neighbor.lat, lng: neighbor.lon },
                      ]}
                      strokeColor={stroke.color}
                      strokeOpacity={stroke.dashed ? 0.55 : 0.9}
                      strokeWeight={neighbor.sector_alignment === 'upwind' ? 3.2 : 2.0}
                    />
                  );
                })}

              {/* All 36+ Karnataka Station Markers */}
              {stations.map((st) => {
                const palette = severityColors(st.severity, st.sensor_status);
                const isSelected = st.station_id === selectedStationId;
                return (
                  <AdvancedMarker
                    key={st.station_id}
                    position={{ lat: st.lat, lng: st.lon }}
                    title={`${st.name} (${st.city}) · PM2.5: ${st.latest_pm25 ?? 'N/A'} µg/m³`}
                    onClick={() => onSelectStation(st.station_id)}
                  >
                    <div
                      className={`flex items-center justify-center rounded-full transition-transform ${
                        isSelected ? 'scale-125 ring-2 ring-white' : 'hover:scale-110'
                      }`}
                      style={{
                        width: st.tier === 'core' ? 20 : 14,
                        height: st.tier === 'core' ? 20 : 14,
                        backgroundColor: palette.hex,
                        border:
                          st.tier === 'core'
                            ? `2px solid ${palette.ring}`
                            : '1.5px dashed #cbd5e1',
                        boxShadow: `0 0 12px ${palette.hex}88`,
                      }}
                    >
                      {st.active_anomaly_id && (
                        <span className="h-1.5 w-1.5 rounded-full bg-slate-950" />
                      )}
                    </div>
                  </AdvancedMarker>
                );
              })}

              {/* InfoWindow for Active Selected Station */}
              {selectedStation && (
                <InfoWindow
                  position={{ lat: selectedStation.lat, lng: selectedStation.lon }}
                  pixelOffset={[0, -14]}
                  headerDisabled
                >
                  <div className="min-w-[180px] rounded bg-slate-900 p-1.5 text-xs text-slate-100">
                    <div className="font-semibold text-cyan-300">
                      {selectedStation.name} · {selectedStation.city}
                    </div>
                    <div className="mt-0.5 font-mono text-[11px] text-slate-300">
                      PM2.5: {selectedStation.latest_pm25?.toFixed(1) ?? '—'} µg/m³ | PM10:{' '}
                      {selectedStation.latest_pm10?.toFixed(1) ?? '—'}
                    </div>
                    <div className="text-[10px] text-slate-400">
                      Zone: {selectedStation.zone_type} · Tier: {selectedStation.tier}
                    </div>
                  </div>
                </InfoWindow>
              )}

              <DeckGlPlumeOverlay
                enabled={deckGlEnabled}
                stations={stations}
                targetStation={selectedStation}
                neighbors={activeNeighbors}
                onSelectStation={onSelectStation}
              />
            </GoogleMap>
          </APIProvider>
          </div>
        ) : (
          /* Interactive Geo-Coordinate SVG Karnataka Fallback Map (Zero-Key / CI / Offline Ready) */
          <div
            data-testid="karnataka-svg-map"
            className="relative h-full w-full select-none bg-[#050b18]"
          >
            <svg
              viewBox="0 0 620 460"
              className="h-full w-full"
              role="img"
              aria-label="Interactive Geo-Coordinate Map of Karnataka Air-Quality Stations"
            >
              <defs>
                <radialGradient id="upwindConeGrad" cx="50%" cy="50%" r="65%">
                  <stop offset="0%" stopColor="#22d3ee" stopOpacity="0.34" />
                  <stop offset="100%" stopColor="#06b6d4" stopOpacity="0.05" />
                </radialGradient>
              </defs>

              {/* Coordinate Graticule Lines */}
              {[12, 13, 14, 15, 16, 17, 18]
                .filter((lat) => lat >= svgBounds.minLat && lat <= svgBounds.maxLat)
                .map((lat) => {
                  const { y } = projectToSvg(lat, svgBounds.minLon);
                  return (
                    <g key={`lat-${lat}`}>
                      <line
                        x1={28}
                        y1={y}
                        x2={592}
                        y2={y}
                        stroke="rgba(148,163,184,0.09)"
                        strokeDasharray="3 4"
                      />
                      <text
                        x={8}
                        y={y + 3}
                        fill="#64748b"
                        fontSize="9"
                        fontFamily="monospace"
                      >
                        {lat}°N
                      </text>
                    </g>
                  );
                })}

              {[74, 75, 76, 77, 78]
                .filter((lon) => lon >= svgBounds.minLon && lon <= svgBounds.maxLon)
                .map((lon) => {
                  const { x } = projectToSvg(svgBounds.minLat, lon);
                  return (
                    <g key={`lon-${lon}`}>
                      <line
                        x1={x}
                        y1={18}
                        x2={x}
                        y2={442}
                        stroke="rgba(148,163,184,0.09)"
                        strokeDasharray="3 4"
                      />
                      <text
                        x={x - 10}
                        y={454}
                        fill="#64748b"
                        fontSize="9"
                        fontFamily="monospace"
                      >
                        {lon}°E
                      </text>
                    </g>
                  );
                })}

              {/* Karnataka State Outline (in Statewide View) */}
              {svgClusterZoom === 'karnataka' && (
                <polygon
                  points={KARNATAKA_BORDER_LON_LAT.map(([lon, lat]) => {
                    const p = projectToSvg(lat, lon);
                    return `${p.x.toFixed(1)},${p.y.toFixed(1)}`;
                  }).join(' ')}
                  fill="rgba(15, 23, 42, 0.72)"
                  stroke="rgba(56, 189, 248, 0.32)"
                  strokeWidth={1.5}
                />
              )}

              {/* Upwind Wind-From Sector Cone Polygon */}
              {upwindConePath && (
                <polygon
                  data-testid="upwind-sector-cone"
                  points={upwindConePath
                    .map((pt) => {
                      const p = projectToSvg(pt.lat, pt.lng);
                      return `${p.x.toFixed(1)},${p.y.toFixed(1)}`;
                    })
                    .join(' ')}
                  fill="url(#upwindConeGrad)"
                  stroke="#22d3ee"
                  strokeWidth={1.5}
                  strokeDasharray="4 2"
                />
              )}

              {/* Neighbor Comparison Polylines */}
              {selectedStation &&
                activeNeighbors.map((neighbor) => {
                  const p1 = projectToSvg(selectedStation.lat, selectedStation.lon);
                  const p2 = projectToSvg(neighbor.lat, neighbor.lon);
                  const stroke = relationshipStroke(neighbor.spike_relationship);
                  const midX = (p1.x + p2.x) / 2;
                  const midY = (p1.y + p2.y) / 2;
                  return (
                    <g key={`svg-line-${neighbor.station_id}`}>
                      <line
                        x1={p1.x}
                        y1={p1.y}
                        x2={p2.x}
                        y2={p2.y}
                        stroke={stroke.color}
                        strokeWidth={neighbor.sector_alignment === 'upwind' ? 2.4 : 1.5}
                        strokeDasharray={stroke.dashed ? '4 4' : undefined}
                        opacity={0.85}
                      />
                      {deckGlEnabled && (
                        <path
                          d={`M ${p1.x} ${p1.y} Q ${midX} ${midY - 22} ${p2.x} ${p2.y}`}
                          fill="none"
                          stroke="#a78bfa"
                          strokeWidth={1.6}
                          opacity={0.75}
                        />
                      )}
                    </g>
                  );
                })}

              {/* Station Nodes */}
              {stations
                .filter(
                  (st) =>
                    st.lon >= svgBounds.minLon - 0.12 &&
                    st.lon <= svgBounds.maxLon + 0.12 &&
                    st.lat >= svgBounds.minLat - 0.12 &&
                    st.lat <= svgBounds.maxLat + 0.12,
                )
                .map((st) => {
                  const { x, y } = projectToSvg(st.lat, st.lon);
                  const palette = severityColors(st.severity, st.sensor_status);
                  const isSelected = st.station_id === selectedStationId;
                  const radius = isSelected ? 8.5 : st.tier === 'core' ? 6.2 : 4.6;

                  return (
                    <g
                      key={st.station_id}
                      data-testid={`station-marker-${st.station_id}`}
                      onClick={() => onSelectStation(st.station_id)}
                      onMouseEnter={() => setHoveredStationId(st.station_id)}
                      onMouseLeave={() => setHoveredStationId(null)}
                      className="cursor-pointer"
                    >
                      {(isSelected || deckGlEnabled) && (
                        <circle
                          cx={x}
                          cy={y}
                          r={deckGlEnabled ? Math.min(24, Math.max(11, (st.latest_pm25 ?? 30) / 11)) : 14}
                          fill={palette.hex}
                          opacity={isSelected ? 0.24 : 0.16}
                        />
                      )}
                      <circle
                        cx={x}
                        cy={y}
                        r={radius}
                        fill={palette.hex}
                        stroke={isSelected ? '#ffffff' : palette.ring}
                        strokeWidth={isSelected ? 2.2 : st.tier === 'core' ? 1.4 : 1.0}
                        strokeDasharray={st.tier === 'live_sparse' ? '2 1.5' : undefined}
                      />
                      {(isSelected ||
                        svgClusterZoom === 'bengaluru' ||
                        (st.tier === 'core' && st.city !== 'Bengaluru') ||
                        st.station_id === 'ka_blr_peenya') && (
                        <text
                          x={x + radius + 4}
                          y={y + 3}
                          fill={isSelected ? '#f8fafc' : '#cbd5e1'}
                          fontSize={isSelected ? '10.5' : '9.2'}
                          fontWeight={isSelected ? '600' : '400'}
                        >
                          {st.name}
                        </text>
                      )}
                    </g>
                  );
                })}
            </svg>

            {/* Floating Compass & Active Station Telemetry Card */}
            {hoveredStation && (
              <div className="pointer-events-none absolute top-3 left-3 max-w-[270px] rounded-lg border border-slate-700/80 bg-slate-950/90 p-2.5 text-xs shadow-lg backdrop-blur">
                <div className="flex items-center justify-between gap-2">
                  <span className="font-semibold text-slate-100">{hoveredStation.name}</span>
                  <span className="rounded bg-slate-800 px-1.5 py-0.5 font-mono text-[10px] uppercase text-cyan-300">
                    {hoveredStation.tier === 'core' ? 'Core 2-3yr' : 'Sparse'}
                  </span>
                </div>
                <div className="text-[11px] text-slate-400">
                  {hoveredStation.city} · {hoveredStation.zone_type}
                </div>
                <div className="mt-1.5 grid grid-cols-2 gap-1.5 border-t border-slate-800 pt-1.5 font-mono text-[11px]">
                  <div>
                    <span className="text-slate-400">PM2.5:</span>{' '}
                    <strong className="text-slate-100">
                      {hoveredStation.latest_pm25 !== null
                        ? `${hoveredStation.latest_pm25.toFixed(1)}`
                        : '—'}
                    </strong>
                  </div>
                  <div>
                    <span className="text-slate-400">PM10:</span>{' '}
                    <strong className="text-slate-100">
                      {hoveredStation.latest_pm10 !== null
                        ? `${hoveredStation.latest_pm10.toFixed(1)}`
                        : '—'}
                    </strong>
                  </div>
                  <div>
                    <span className="text-slate-400">RH:</span>{' '}
                    <span className="text-slate-200">
                      {hoveredStation.latest_rh_pct !== null
                        ? `${hoveredStation.latest_rh_pct.toFixed(0)}%`
                        : '—'}
                    </span>
                  </div>
                  <div>
                    <span className="text-slate-400">Status:</span>{' '}
                    <span className="text-slate-200">{hoveredStation.sensor_status}</span>
                  </div>
                </div>
              </div>
            )}

            {/* Wind Compass Indicator */}
            <div className="pointer-events-none absolute top-3 right-3 flex items-center gap-2 rounded-lg border border-slate-800 bg-slate-950/85 px-2.5 py-1.5 text-[11px] text-slate-300">
              <Navigation
                className="h-4 w-4 text-cyan-400 transition-transform"
                style={{
                  transform: `rotate(${((effectiveWindDir ?? 0) + 180) % 360}deg)`,
                }}
              />
              <div>
                <div className="font-mono text-[10px] text-slate-400">UPWIND SECTOR</div>
                <div className="font-mono font-semibold text-cyan-200">
                  {effectiveWindDir !== null && (effectiveWindSpeed ?? 0) >= 1
                    ? `${effectiveWindDir.toFixed(0)}° ± 45°`
                    : 'Calm / Omni'}
                </div>
              </div>
            </div>
          </div>
        )}
      </div>

      {/* Bottom Spatial Legend & Active Neighbor Strip */}
      <div className="border-t border-slate-800/80 bg-slate-950/80 px-3.5 py-2 text-[11px]">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="flex flex-wrap items-center gap-3 text-slate-400">
            <span className="inline-flex items-center gap-1">
              <span className="h-2.5 w-2.5 rounded-full bg-emerald-500" /> Normal
            </span>
            <span className="inline-flex items-center gap-1">
              <span className="h-2.5 w-2.5 rounded-full bg-yellow-500" /> Moderate
            </span>
            <span className="inline-flex items-center gap-1">
              <span className="h-2.5 w-2.5 rounded-full bg-orange-500" /> High
            </span>
            <span className="inline-flex items-center gap-1">
              <span className="h-2.5 w-2.5 rounded-full bg-rose-500" /> Extreme
            </span>
            <span className="inline-flex items-center gap-1">
              <span className="h-2.5 w-2.5 rounded-full border border-dashed border-slate-400 bg-slate-600" />{' '}
              Sparse Tier
            </span>
          </div>

          <div className="flex flex-wrap items-center gap-2.5 font-mono text-[10px] text-slate-400">
            <span className="inline-flex items-center gap-1 text-emerald-300">
              <Compass className="h-3 w-3" /> Clean Neighbor
            </span>
            <span className="inline-flex items-center gap-1 text-rose-300">
              — Sync Spike
            </span>
            <span className="inline-flex items-center gap-1 text-amber-300">
              — Lagged
            </span>
            <span className="inline-flex items-center gap-1 text-cyan-300">
              ◢ Upwind Cone (15 km)
            </span>
          </div>
        </div>

        {/* Neighbor Comparison Pill Strip */}
        {activeNeighbors.length > 0 && (
          <div className="mt-2 flex items-center gap-1.5 overflow-x-auto border-t border-slate-800/60 pt-2">
            <span className="shrink-0 font-mono text-[10px] uppercase tracking-wider text-slate-400">
              Neighbors:
            </span>
            {activeNeighbors.slice(0, 5).map((n) => {
              const rel = relationshipStroke(n.spike_relationship);
              return (
                <button
                  key={n.station_id}
                  type="button"
                  onClick={() => onSelectStation(n.station_id)}
                  className="flex shrink-0 items-center gap-1.5 rounded border border-slate-800 bg-slate-900/90 px-2 py-0.5 text-[10px] text-slate-200 hover:border-slate-700"
                >
                  <span
                    className="h-2 w-2 rounded-full"
                    style={{ backgroundColor: rel.color }}
                  />
                  <span className="font-medium">{n.name}</span>
                  <span className="font-mono text-slate-400">
                    {n.distance_km.toFixed(1)}km · {n.sector_alignment}
                  </span>
                  {n.pm25_at_anchor !== null && (
                    <span className="font-mono text-cyan-300">
                      {n.pm25_at_anchor.toFixed(0)}
                    </span>
                  )}
                </button>
              );
            })}
          </div>
        )}
      </div>
    </section>
  );
};

export default KarnatakaMap;
