import type {
  AnomalyListResponse,
  AnomalySeverity,
  CreateInvestigationRequest,
  CreateInvestigationResponse,
  HandoffNoteRequest,
  HandoffNoteResponse,
  HealthResponse,
  HypothesisId,
  InvestigationDetailResponse,
  OperatingMode,
  PinInvestigationRequest,
  PinInvestigationResponse,
  PrecedentListResponse,
  ProvenanceTier,
  PublicConfigResponse,
  StationDayRibbonResponse,
  StationInspectorResponse,
  StationListResponse,
  StationTimeseriesResponse,
} from '../types/api';

const API_BASE = '/api';

export class ApiClientError extends Error {
  public readonly status: number;
  public readonly detail: string;

  constructor(status: number, detail: string) {
    super(`API ${status}: ${detail}`);
    this.name = 'ApiClientError';
    this.status = status;
    this.detail = detail;
  }
}

function buildQueryString(
  params?: Record<string, string | number | boolean | null | undefined>,
): string {
  if (!params) return '';
  const search = new URLSearchParams();
  for (const [key, value] of Object.entries(params)) {
    if (value !== undefined && value !== null && value !== '') {
      search.set(key, String(value));
    }
  }
  const qs = search.toString();
  return qs ? `?${qs}` : '';
}

async function requestJson<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await fetch(`${API_BASE}${path}`, {
    ...init,
    headers: {
      Accept: 'application/json',
      ...(init?.body ? { 'Content-Type': 'application/json' } : {}),
      ...(init?.headers ?? {}),
    },
  });

  if (!response.ok) {
    let detail = response.statusText || 'Request failed';
    try {
      const errBody = (await response.json()) as { detail?: unknown; message?: unknown };
      if (typeof errBody?.detail === 'string') {
        detail = errBody.detail;
      } else if (errBody?.detail) {
        detail = JSON.stringify(errBody.detail);
      } else if (typeof errBody?.message === 'string') {
        detail = errBody.message;
      }
    } catch {
      // Ignore JSON parse errors on non-JSON error responses
    }
    throw new ApiClientError(response.status, detail);
  }

  return (await response.json()) as T;
}

/** 0. GET /api/public-config */
export function fetchPublicConfig(): Promise<PublicConfigResponse> {
  return requestJson<PublicConfigResponse>('/public-config');
}

/** 1. GET /api/health */
export function fetchHealth(): Promise<HealthResponse> {
  return requestJson<HealthResponse>('/health');
}

/** 2. GET /api/stations */
export function fetchStations(params?: {
  region_id?: string;
  mode?: OperatingMode;
  as_of_ts?: string | null;
}): Promise<StationListResponse> {
  return requestJson<StationListResponse>(`/stations${buildQueryString(params)}`);
}

/** 2b. GET /api/stations/{station_id}/inspector */
export function fetchStationInspector(
  stationId: string,
  params?: {
    region_id?: string;
    mode?: OperatingMode;
    as_of_ts?: string | null;
  },
): Promise<StationInspectorResponse> {
  return requestJson<StationInspectorResponse>(
    `/stations/${encodeURIComponent(stationId)}/inspector${buildQueryString(params)}`,
  );
}

/** 2c. GET /api/stations/{station_id}/day-ribbon */
export function fetchStationDayRibbon(
  stationId: string,
  params?: {
    region_id?: string;
    date?: string | null;
    mode?: OperatingMode;
    as_of_ts?: string | null;
  },
): Promise<StationDayRibbonResponse> {
  return requestJson<StationDayRibbonResponse>(
    `/stations/${encodeURIComponent(stationId)}/day-ribbon${buildQueryString(params)}`,
  );
}

/** 3. GET /api/stations/{station_id}/timeseries */
export function fetchStationTimeseries(
  stationId: string,
  params?: {
    region_id?: string;
    start_ts?: string | null;
    end_ts?: string | null;
    mode?: OperatingMode;
    as_of_ts?: string | null;
  },
): Promise<StationTimeseriesResponse> {
  return requestJson<StationTimeseriesResponse>(
    `/stations/${encodeURIComponent(stationId)}/timeseries${buildQueryString(params)}`,
  );
}

/** 4. GET /api/anomalies */
export function fetchAnomalies(params?: {
  region_id?: string;
  station_id?: string | null;
  start_ts?: string | null;
  end_ts?: string | null;
  severity?: AnomalySeverity | null;
  mode?: OperatingMode;
  as_of_ts?: string | null;
  limit?: number;
}): Promise<AnomalyListResponse> {
  return requestJson<AnomalyListResponse>(`/anomalies${buildQueryString(params)}`);
}

/** 5. GET /api/precedents */
export function fetchPrecedents(params?: {
  region_id?: string;
  station_id?: string | null;
  provenance_tier?: ProvenanceTier | null;
  dominant_hypothesis?: HypothesisId | null;
  mode?: OperatingMode;
  as_of_ts?: string | null;
  limit?: number;
}): Promise<PrecedentListResponse> {
  return requestJson<PrecedentListResponse>(`/precedents${buildQueryString(params)}`);
}

/** 6. POST /api/investigations */
export function createInvestigation(
  payload: CreateInvestigationRequest,
): Promise<CreateInvestigationResponse> {
  return requestJson<CreateInvestigationResponse>('/investigations', {
    method: 'POST',
    body: JSON.stringify({
      region_id: 'karnataka',
      pollutant: 'pm25',
      ...payload,
    }),
  });
}

/** 7. GET /api/investigations/{investigation_id} */
export function fetchInvestigationDetail(
  investigationId: string,
): Promise<InvestigationDetailResponse> {
  return requestJson<InvestigationDetailResponse>(
    `/investigations/${encodeURIComponent(investigationId)}`,
  );
}

/** 8. GET /api/investigations/{investigation_id}/stream */
export function getInvestigationStreamUrl(
  investigationId: string,
  overrideStreamUrl?: string | null,
): string {
  if (overrideStreamUrl && overrideStreamUrl.startsWith('/')) {
    return overrideStreamUrl;
  }
  return `${API_BASE}/investigations/${encodeURIComponent(investigationId)}/stream`;
}

/** 9. POST /api/investigations/{investigation_id}/pin */
export function pinInvestigation(
  investigationId: string,
  payload: PinInvestigationRequest = {},
): Promise<PinInvestigationResponse> {
  return requestJson<PinInvestigationResponse>(
    `/investigations/${encodeURIComponent(investigationId)}/pin`,
    {
      method: 'POST',
      body: JSON.stringify(payload),
    },
  );
}

/** 9b. POST /api/investigations/{investigation_id}/handoff */
export function saveHandoffNote(
  investigationId: string,
  payload: HandoffNoteRequest,
): Promise<HandoffNoteResponse> {
  return requestJson<HandoffNoteResponse>(
    `/investigations/${encodeURIComponent(investigationId)}/handoff`,
    {
      method: 'POST',
      body: JSON.stringify(payload),
    },
  );
}

/** 10. GET /api/investigations/{investigation_id}/export.md */
export function getExportMarkdownUrl(investigationId: string): string {
  return `${API_BASE}/investigations/${encodeURIComponent(investigationId)}/export.md`;
}
