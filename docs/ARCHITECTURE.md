# System Architecture: Karnataka Air-Quality Anomaly Investigator

This document is the **single source of truth** for implementing the **Karnataka Air-Quality Anomaly Investigator** defined in [PROJECT.md](./PROJECT.md) and [REQUIREMENTS.md](./REQUIREMENTS.md). Every directory path, database table/column, Pydantic request/response field, Server-Sent Events (SSE) payload, Gemini SDK invocation, and temporal guardrail specified here is binding across parallel data, backend, frontend, and deployment tracks.

---

## 1. Architectural Decisions & System Overview

### 1.1 Locked Architectural Decisions

1. **Unified Runtime Storage (`DuckDB` + `SQLite`):**
   - Historical and live station telemetry plus pre-computed statistical anomalies are stored in Apache Parquet (`data/parquet/telemetry.parquet`, `data/parquet/anomalies.parquet`) and queried in `< 15 ms` via an embedded read-mostly **DuckDB** repository (`backend/app/db/duckdb_repo.py`).
   - Investigation sessions, streaming trace logs, two-tier precedent episodes (`curated` vs. `agent_inferred`), and external API caches live in embedded **SQLite** (`data/casebook.db` in WAL mode via `backend/app/db/sqlite_repo.py`).
   - **BigQuery (`AI.DETECT_ANOMALIES` with TimesFM + `ML.SEASONALITY`)** runs strictly as an optional offline Day-1 batch pipeline (`scripts/gcp_bigquery_pipeline.py`) that writes directly to `data/parquet/*.parquet`, preserving 100% local and Cloud Run portability (`NFR-PORT-01`) with zero dual-database dialect drift.
2. **Tiered Karnataka Station Registry (`36+` Stations across `core` and `live_sparse` Tiers):**
   - `config/regions/karnataka.json` registers **36 Karnataka CPCB/KSPCB monitoring stations** across Bengaluru and major districts (Mysuru, Mangaluru, Hubballi-Dharwad, Kalaburagi, Belagavi, Shivamogga, Davanagere, Ballari, Vijayapura, Raichur, Bidar, Tumakuru, Kolar, Udupi, Chikkamagaluru, Hassan, Karwar, Madikeri, Gadag, Bagalkote, Koppal, Haveri, Ramanagara, Yadgir, Chamarajanagar, Chikkaballapur).
   - **`tier = "core"` (`16` high-completeness stations):** Guaranteed 2–3 year multi-pollutant + meteorological hourly history and pre-indexed `curated` precedents.
   - **`tier = "live_sparse"` (`20` district/sparse stations):** Rendered on the Karnataka map with live/recent feeds, gap-free Open-Meteo weather, and explicit sparse-coverage handling (`EX-02`, `BR-03`).
3. **Gemini 4 Interactions API + Calibrated Decisions API (`google-genai >= 3.5.0` Only):**
   - Exclusively uses the official Python `google-genai >= 3.5.0` SDK (`from google import genai`) and GA **Interactions API** (`client.interactions.create(..., stream=True)`). Legacy SDKs, `generate_content` calls, `types.*` config wrappers, and `temperature`/`top_p`/`top_k`/`thinking_budget` parameters are strictly prohibited.
   - **Lead Investigator:** `gemini-4-neon` (with automatic runtime fallback to `gemini-4-hydrogen` on free-tier or quota errors), streaming live `thought_summary` deltas and orchestrating tools across stateful `previous_interaction_id` turns (`FR-AGNT-04`, `FR-AGNT-05`).
   - **Parallel Research Subagents & Multimodal Video Inspector:** `gemini-4-hydrogen` executing concurrent multilingual (`English` + `Kannada`) corroboration and direct YouTube video understanding.
   - **Hypothesis & Routing Calibration:** `gemini-decision-1` on `v1beta` (`client.decisions.create(model="gemini-decision-1", ...)`) computing zero-output-token calibrated probabilities and `confidence` over the 5 competing hypotheses and 4 reviewing authorities.
4. **Deterministic Python Temporal Fencing (`NFR-AUDIT-02`, `AC-05`):**
   - All custom external search/news/video tools pass through a mandatory Python publication-date gate (`backend/app/tools/temporal_gate.py`): unbounded (`<= now`) in `live` mode, `[T - 48h, T + 7d]` default (or user-adjusted `[window_start_ts, window_end_ts]`) in `past_date` mode, and hard `<= T` in `strict_replay` mode.
   - Gemini's server-side `{"type": "google_search"}` and live publisher RSS/Atom feeds are enabled **only in `live` mode**, eliminating any possibility of `> T` server-side search leakage during `strict_replay`.
5. **Quota-Safe Multilingual YouTube Pipeline:**
   - Zero YouTube API calls in offline batch backfill.
   - Candidate news clips (`English` + `Kannada`) are discovered without burning the 100-unit YouTube `search.list` quota via `yt-dlp --dump-json --skip-download --flat-playlist "ytsearch8:..."`, `site:youtube.com/watch` web search, and (in `live` mode) channel Atom XML feeds (`youtube.com/feeds/videos.xml`).
   - Exact upload/publish timestamps and clip durations are verified via `yt-dlp` video metadata or 1-unit `youtube.videos.list` (when `YOUTUBE_API_KEY` is configured), enforced through the Python temporal gate, cached in SQLite `tool_cache`, and capped at the **top 1 short public clip (`<= 240s`)** passed directly to `gemini-4-hydrogen` via `{"type": "video", "uri": youtube_url, "mime_type": "video/mp4"}`.
6. **Zero-Tofu Kannada Dossier Export & Pragmatic Map Overlays:**
   - Dossiers export as `.md` (`GET /api/investigations/{id}/export.md`) and Kannada-safe `.pdf` via `@media print` CSS (`window.print()`) backed by `Noto Sans Kannada` web fonts so Chromium shapes Kannada + English citations natively without headless Cairo/Pango container bloat.
   - Map visualization uses `@vis.gl/react-google-maps` markers, neighbor polylines, and upwind sector polygons first, with an optional toggleable `Deck.gl` (`@deck.gl/google-maps`) layer.

### 1.2 System Architecture Diagram

```mermaid
flowchart TB
    subgraph Offline["Offline Seed & Day-1 Batch Pipeline (scripts/)"]
        S1["seed_karnataka_data.py (OpenAQ S3 + Open-Meteo + CPCB + Golden Scenarios)"]
        S2["gcp_bigquery_pipeline.py (Optional BigQuery TimesFM + ML.SEASONALITY)"]
        S1 --> P1["data/parquet/telemetry.parquet"]
        S1 --> P2["data/parquet/anomalies.parquet"]
        S1 --> DB1["data/casebook.db (Curated Precedents)"]
        S2 -.-> P2
    end

    subgraph Runtime["FastAPI Runtime & Agent Engine (backend/app/)"]
        REG["config/regions/karnataka.json (36+ Stations: core + live_sparse)"]
        DUCK["DuckDB Repo (Telemetry & Anomalies Views)"]
        SQLITE["SQLite Repo (Investigations, Precedents, Tool Cache)"]
        API["FastAPI REST + SSE Stream (/api/*)"]
        LEAD["Lead Investigator (gemini-4-neon, Interactions API stream=True)"]
        DEC["Hypothesis Calibrator (gemini-decision-1, v1beta Decisions API)"]
        SUBA["Subagent A: EN+KN News, Web & Blogs (CSE + GNews RSS + GDELT)"]
        SUBB["Subagent B: Notices, Grievances & Live-Only RSS/Google Search"]
        SUBC["Subagent C: Quota-Safe YouTube Discovery + Video Multimodal (gemini-4-hydrogen)"]
        GATE["Deterministic Python Temporal Gate (live | past_date | strict_replay <= T)"]

        P1 --> DUCK
        P2 --> DUCK
        DB1 --> SQLITE
        REG --> API
        DUCK --> API
        SQLITE --> API
        API --> LEAD
        LEAD --> DUCK
        LEAD --> SQLITE
        LEAD --> DEC
        LEAD --> SUBA
        LEAD --> SUBB
        LEAD --> SUBC
        SUBA --> GATE
        SUBB --> GATE
        SUBC --> GATE
    end

    subgraph UI["React + TypeScript + Vite Frontend (frontend/src/)"]
        MAP["Karnataka Station Map (@vis.gl/react-google-maps + Optional Deck.gl)"]
        TOOLBAR["Mode & Window Controls (Live | Past-Date | Strict Replay <= T)"]
        CHARTS["Recharts Multi-Pollutant, Weather, 2-3yr Baseline & Precedents"]
        TRACE["Live SSE Thinking, Research & Direction Pivot Timeline"]
        DOSSIER["Cited Dossier + Pin to Casebook + .md & Kannada Print-PDF"]
    end

    API <--> MAP
    API <--> TOOLBAR
    API <--> CHARTS
    API --> TRACE
    API <--> DOSSIER
```

---

## 2. Monorepo Directory Layout & Ownership

All commands and builds execute inside the reproducible multi-architecture Nix flake (`nix develop --command ...`).

```text
Gemini4Sprints/
├── flake.nix                                 # Multi-arch Nix devShell (python312, uv, nodejs_22, duckdb, sqlite, yt-dlp, gcloud)
├── flake.lock                                # Pinned Nixpkgs lockfile
├── .env.example                              # Documented environment variable template (zero secrets committed)
├── .gitignore                                # Ignores .env, __pycache__, .venv, node_modules, dist
├── docs/
│   ├── PROJECT.md                            # Product definition
│   ├── REQUIREMENTS.md                       # Functional, non-functional, business rules & acceptance criteria
│   └── ARCHITECTURE.md                       # This implementation contract
├── config/
│   └── regions/
│       └── karnataka.json                    # 36+ Karnataka stations (16 core + 20 live_sparse), authorities, KN+EN feeds
├── scripts/
│   ├── seed_karnataka_data.py                # Standalone OpenAQ + Open-Meteo + live feed ingestion, baseline/anomaly compute, curated precedents & golden demo cases
│   └── gcp_bigquery_pipeline.py              # Optional Day-1 BigQuery AI.DETECT_ANOMALIES (TimesFM) + ML.SEASONALITY batch exporter
├── data/
│   ├── parquet/
│   │   ├── telemetry.parquet                 # Hourly multi-pollutant + weather + rolling/seasonal baseline series
│   │   └── anomalies.parquet                 # Flagged statistical/TimesFM anomaly episodes with pre-sanity metadata
│   └── casebook.db                           # SQLite database (investigations, precedent_episodes, tool_cache)
├── backend/
│   ├── pyproject.toml                        # Python 3.12 deps managed by uv (google-genai>=3.5.0, fastapi, duckdb, etc.)
│   ├── uv.lock                               # Locked Python dependency graph
│   ├── app/
│   │   ├── __init__.py
│   │   ├── main.py                           # FastAPI app, CORS, /api router mount, SPA static serving for Cloud Run
│   │   ├── config.py                         # Pydantic Settings (.env loader, model IDs, paths, timeouts)
│   │   ├── schemas.py                        # Canonical Pydantic request/response & SSE event schemas
│   │   ├── db/
│   │   │   ├── __init__.py
│   │   │   ├── registry.py                   # RegionConfig & StationMetadata loader for config/regions/*.json
│   │   │   ├── duckdb_repo.py                # Parameterized DuckDB queries over telemetry.parquet & anomalies.parquet
│   │   │   └── sqlite_repo.py                # Async-safe SQLite CRUD for investigations, precedent_episodes, tool_cache
│   │   ├── detection/
│   │   │   ├── __init__.py
│   │   │   ├── statistical.py                # Deterministic rolling/diurnal/seasonal MAD anomaly detector (live + ad-hoc windows)
│   │   │   ├── sanity.py                     # FR-MEAS-01..04 telemetry quality, PM2.5/PM10 physics, RH artifact checks
│   │   │   └── spatial.py                    # FR-SPAT-01..03 Haversine distance, bearing, upwind cone, sparse-station logic
│   │   ├── tools/
│   │   │   ├── __init__.py
│   │   │   ├── temporal_gate.py              # TemporalFence model & hard publication-date verifier/filter
│   │   │   ├── telemetry_tools.py            # Agent tool: inspect_measurement_integrity
│   │   │   ├── spatial_weather_tools.py      # Agent tool: analyze_spatial_neighbors_and_wind
│   │   │   ├── precedent_tools.py            # Agent tool: search_precedent_casebook (with uncataloged episode research cap)
│   │   │   ├── web_news_tools.py             # Custom Search JSON API + Google News RSS + GDELT DOC 2.0 + HTML date parser + live RSS
│   │   │   └── youtube_tools.py              # Quota-safe yt-dlp / 1-unit videos.list discovery + date fence + top-1 clip selector
│   │   ├── agents/
│   │   │   ├── __init__.py
│   │   │   ├── gemini_client.py              # google-genai >= 3.5.0 v1 Interactions & v1beta Decisions client factory + Neon->Hydrogen fallback
│   │   │   ├── prompts.py                    # System instructions for Lead Investigator & Research Subagents
│   │   │   ├── decision_scorer.py            # gemini-decision-1 calibrated 5-hypothesis & 4-authority scorer + pivot detector
│   │   │   ├── subagents.py                  # Parallel gemini-4-hydrogen subagents (Web/News EN+KN, Civic/RSS, YouTube Multimodal)
│   │   │   └── investigator.py               # Autonomous streaming Lead Investigator loop & SSE event emitter
│   │   └── export/
│   │       ├── __init__.py
│   │       └── markdown_exporter.py          # Renders Investigation Dossier to citation-preserved Markdown (.md)
│   └── tests/
│       ├── test_temporal_gate.py             # Verifies AC-05 strict <= T cutoff across web, RSS, YouTube, telemetry, precedents
│       ├── test_measurement_and_spatial.py   # Verifies AC-01 sensor fault gate & AC-02 / EX-02 distance-aware spatial pivots
│       ├── test_api_contracts.py             # Verifies all 10 REST/SSE endpoints & SQLite casebook pinning (AC-03, AC-07)
│       └── test_agent_loop.py                # Verifies autonomous run, pivot recording, epistemic humility (AC-06), and Gemini 4 calls
├── frontend/
│   ├── package.json                          # React, @vis.gl/react-google-maps, deck.gl, recharts, tailwindcss, lucide-react
│   ├── vite.config.ts                        # Vite dev server proxying /api -> http://127.0.0.1:8000
│   ├── index.html                            # Loads Inter + Noto Sans Kannada fonts for crisp UI & Print-to-PDF shaping
│   └── src/
│       ├── main.tsx
│       ├── App.tsx                           # Main responsive dashboard layout (zero-login evaluator entry)
│       ├── index.css                         # Tailwind v4 imports + @media print Kannada-safe dossier rules
│       ├── types/
│       │   └── api.ts                        # Exact TypeScript mirrors of backend/app/schemas.py
│       ├── api/
│       │   └── client.ts                     # Typed fetch wrappers for /api/* REST endpoints
│       ├── hooks/
│       │   └── useInvestigationStream.ts     # EventSource hook consuming GET /api/investigations/{id}/stream
│       └── components/
│           ├── ModeToolbar.tsx               # Live | Past-Date | Strict Replay selector, date/time picker, [T-48h, T+7d] overrides
│           ├── KarnatakaMap.tsx              # Google Maps markers, wind-from cone polygon, neighbor polylines, optional Deck.gl layer
│           ├── TelemetryCharts.tsx           # Recharts multi-pollutant + weather + 2-3yr seasonal baseline + precedent comparison
│           ├── InvestigationTimeline.tsx     # Real-time thinking_delta, research_step, hypothesis bars & Direction Pivot banners
│           └── DossierView.tsx               # Cited findings, hypothesis matrix, unresolved questions, authority card, Pin, .md & Print-PDF
└── deploy/
    ├── Dockerfile                            # Multi-stage Node 22 build + Python 3.12/uv/yt-dlp Cloud Run container
    └── deploy_cloud_run.sh                   # Reproducible gcloud run deploy script (scale-to-zero, zero-login access)
```

---

## 3. Environment Variables & Configuration Contract

`backend/app/config.py` uses `pydantic_settings.BaseSettings` reading from the repository root `.env` (never committed; documented in `.env.example`):

| Variable | Required | Default | Purpose |
| :--- | :--- | :--- | :--- |
| `GEMINI_API_KEY` | **Yes** (for live LLM calls) | `""` | Authenticates `google-genai` Interactions (`v1`) and Decisions (`v1beta`) clients (`NFR-SEC-01`). |
| `GEMINI_LEAD_MODEL` | No | `"gemini-4-neon"` | Primary model for Lead Investigator (`client.interactions.create`). |
| `GEMINI_FALLBACK_MODEL` | No | `"gemini-4-hydrogen"` | Automatic fallback if `gemini-4-neon` returns Paid-tier/quota error (`HTTP 403`/`429`). |
| `GEMINI_SUBAGENT_MODEL` | No | `"gemini-4-hydrogen"` | Model for parallel research subagents and YouTube video multimodal inspection. |
| `GEMINI_DECISION_MODEL` | No | `"gemini-decision-1"` | Model for `client.decisions.create` (`v1beta`) hypothesis/authority calibration. |
| `VITE_GOOGLE_MAPS_API_KEY` | Recommended | `""` | Browser-side Google Maps JS key (`@vis.gl/react-google-maps`); UI renders clean fallback SVG/coordinate map if unset in CI. |
| `GOOGLE_CSE_API_KEY` | No | `""` | Enables Google Custom Search JSON API (`sort=date:r:YYYYMMDD:YYYYMMDD`) in `web_news_tools.py`. |
| `GOOGLE_CSE_CX` | No | `""` | Programmable Search Engine ID paired with `GOOGLE_CSE_API_KEY`. |
| `YOUTUBE_API_KEY` | No | `""` | Enables 1-unit `youtube.videos.list` exact `publishedAt` & `duration` check alongside `yt-dlp`. |
| `OPENAQ_API_KEY` | No | `""` | Optional `X-API-Key` for live OpenAQ v3 refreshes in `seed_karnataka_data.py`. |
| `DATA_GOV_IN_API_KEY` | No | `""` | Optional CPCB `data.gov.in` real-time AQI feed key. |
| `GCP_PROJECT_ID` | No | `""` | Used only by `scripts/gcp_bigquery_pipeline.py` and `deploy/deploy_cloud_run.sh`. |
| `DATA_DIR` | No | `"<repo_root>/data"` | Directory holding `parquet/telemetry.parquet`, `parquet/anomalies.parquet`, and `casebook.db`. |
| `REGIONS_DIR` | No | `"<repo_root>/config/regions"` | Directory holding regional station & media registries (`karnataka.json`). |
| `DEFAULT_REGION_ID` | No | `"karnataka"` | Default region loaded when `region_id` query param is omitted. |

---

## 4. Region & Station Registry Contract (`config/regions/karnataka.json`)

To satisfy `FR-REG-01`, `FR-REG-02`, `FR-CORR-03`, `BR-08`, and `EX-02`, every region file `config/regions/{region_id}.json` conforms to this exact JSON structure:

```json
{
  "region_id": "karnataka",
  "display_name": "Karnataka Air-Quality Monitoring Network (KSPCB / CPCB)",
  "default_center": { "lat": 14.5204, "lon": 75.7224, "zoom": 7 },
  "urban_cluster_radius_km": 15.0,
  "sparse_neighbor_threshold_km": 50.0,
  "languages": ["en", "kn"],
  "language_names": {
    "en": "English",
    "kn": "Kannada"
  },
  "authorities": {
    "instrumentation_maintenance": {
      "authority_id": "instrumentation_maintenance",
      "title": "Station Instrumentation & Monitoring Network Maintenance Team (KSPCB / CPCB CAAQMS Cell)",
      "jurisdiction": "Sensor calibration, optical chamber drying, telemetry logger & inlet maintenance"
    },
    "municipal_ward_enforcement": {
      "authority_id": "municipal_ward_enforcement",
      "title": "Municipal Solid-Waste & Ward Environmental Enforcement (BBMP / Local ULB)",
      "jurisdiction": "Open waste/biomass burning, road dust suppression, construction debris & ward-level nuisances"
    },
    "kspcb_industrial_inspectorate": {
      "authority_id": "kspcb_industrial_inspectorate",
      "title": "KSPCB Regional Office & Industrial Environmental Inspectorate",
      "jurisdiction": "Industrial estate boilers, stack emissions, DG sets, hazardous/chemical plumes & consent compliance"
    },
    "public_health_advisory": {
      "authority_id": "public_health_advisory",
      "title": "KSPCB Central Lab & State Public Health / Air-Quality Advisory Cell",
      "jurisdiction": "City-wide smog/inversion advisories, festival emission advisories & vulnerable-group alerts"
    }
  },
  "regional_rss_feeds": [
    {
      "feed_id": "the_hindu_karnataka",
      "name": "The Hindu - Karnataka",
      "lang": "en",
      "kind": "rss",
      "url": "https://www.thehindu.com/news/national/karnataka/feeder/default.rss"
    },
    {
      "feed_id": "deccan_herald_bengaluru",
      "name": "Deccan Herald - Bengaluru",
      "lang": "en",
      "kind": "rss",
      "url": "https://www.deccanherald.com/bengaluru.rss"
    },
    {
      "feed_id": "prajavani_karnataka",
      "name": "Prajavani (ಪ್ರಜಾವಾಣಿ) - Karnataka",
      "lang": "kn",
      "kind": "rss",
      "url": "https://www.prajavani.net/karnataka/feed"
    },
    {
      "feed_id": "vijaya_karnataka",
      "name": "Vijaya Karnataka (ವಿಜಯ ಕರ್ನಾಟಕ)",
      "lang": "kn",
      "kind": "rss",
      "url": "https://vijaykarnataka.com/rssfeedsdefault.cms"
    },
    {
      "feed_id": "yt_tv9_kannada",
      "name": "TV9 Kannada Official YouTube",
      "lang": "kn",
      "kind": "youtube_atom",
      "url": "https://www.youtube.com/feeds/videos.xml?channel_id=UC8dnBi4WUErqYQHZ4PfsLTg"
    },
    {
      "feed_id": "yt_public_tv_kannada",
      "name": "Public TV Kannada Official YouTube",
      "lang": "kn",
      "kind": "youtube_atom",
      "url": "https://www.youtube.com/feeds/videos.xml?channel_id=UCloUu2T0zO4h3xR7fB9bY2Q"
    }
  ],
  "stations": [
    {
      "station_id": "ka_blr_peenya",
      "cpcb_station_code": "site_309",
      "openaq_location_id": 5610,
      "name": "Peenya",
      "city": "Bengaluru",
      "district": "Bengaluru Urban",
      "lat": 13.0270,
      "lon": 77.4940,
      "zone_type": "industrial",
      "tier": "core",
      "authority": "KSPCB Regional Office - Peenya & BBMP Dasarahalli Zone",
      "monitored_pollutants": ["pm25", "pm10", "no2", "so2", "co", "o3"],
      "languages": ["en", "kn"],
      "local_search_aliases": {
        "en": ["Peenya", "Peenya Industrial Area", "Dasarahalli", "Bengaluru"],
        "kn": ["ಪೀಣ್ಯ", "ಪೀಣ್ಯ ಕೈಗಾರಿಕಾ ಪ್ರದೇಶ", "ದಾಸರಹಳ್ಳಿ", "ಬೆಂಗಳೂರು"]
      }
    }
  ]
}
```

### Station Coverage Requirements for `config/regions/karnataka.json`
`karnataka.json` MUST define **at least 36 real CPCB/KSPCB CAAQMS stations**:
- **`tier = "core"` (`16` stations — full 2–3 year hourly multi-pollutant + weather history & seeded precedents):**
  1. `ka_blr_peenya` (Peenya, Bengaluru — `industrial`)
  2. `ka_blr_btm` (BTM Layout, Bengaluru — `residential`)
  3. `ka_blr_silk_board` (Silk Board, Bengaluru — `traffic`)
  4. `ka_blr_hebbal` (Hebbal, Bengaluru — `traffic`)
  5. `ka_blr_jayanagar` (Jayanagar 5th Block, Bengaluru — `residential`)
  6. `ka_blr_hombegowda` (Hombegowda Nagar, Bengaluru — `background`)
  7. `ka_blr_kadubeesanahalli` (BWSSB Kadubeesanahalli, Bengaluru — `traffic`)
  8. `ka_blr_city_railway` (City Railway Station, Bengaluru — `traffic`)
  9. `ka_blr_sanegurava` (Sanegurava Halli, Bengaluru — `residential`)
  10. `ka_blr_rvce_mailasandra` (RVCE Mailasandra, Bengaluru — `residential`)
  11. `ka_mys_hebbal` (Hebbal 1st Stage, Mysuru — `industrial`)
  12. `ka_mng_kadri` (Kadri, Mangaluru — `residential`)
  13. `ka_hub_deshpande` (Deshpande Nagar, Hubballi-Dharwad — `commercial`)
  14. `ka_klb_lbs_nagar` (Lal Bahadur Shastri Nagar, Kalaburagi — `residential`)
  15. `ka_blg_ramteerth` (Ramteerth Nagar, Belagavi — `residential`)
  16. `ka_smg_vinoba` (Vinoba Nagar, Shivamogga — `residential`)
- **`tier = "live_sparse"` (`20+` stations — live/recent status + Open-Meteo weather + sparse-history/neighbor handling per `EX-02`):**
  - Additional Bengaluru CAAQMS (`ka_blr_kasturi_nagar`, `ka_blr_jigani`, `ka_blr_bapuji_nagar`) plus district CAAQMS across Hubballi-Dharwad (`ka_dwd_lingaraj`), Kalaburagi (`ka_klb_basaveshwara`), Davanagere (`ka_dvg_devraj_urs`), Ballari (`ka_bly_parvathi_nagar`), Vijayapura (`ka_vjp_ibrahimpur`), Raichur (`ka_rcr_haji_colony`), Bidar (`ka_bdr_naubad`), Tumakuru (`ka_tmk_antharasanahalli`), Kolar (`ka_klr_tamaka`), Chikkaballapur (`ka_ckb_chikkaballapur`), Chikkamagaluru (`ka_ckm_kalyana_nagar`), Hassan (`ka_hsn_bm_road`), Udupi (`ka_udp_brahmagiri`), Karwar (`ka_krw_kaiga_road`), Madikeri (`ka_mdk_stuart_hill`), Gadag (`ka_gdg_panchal_nagar`), Bagalkote (`ka_bgk_vidyagiri`), Koppal (`ka_kpl_diwator_nagar`), Haveri (`ka_hvr_ashwini_nagar`), Ramanagara (`ka_rmn_vijaynagar`), Yadgir (`ka_ydg_collectorate`), and Chamarajanagar (`ka_cmr_urban`).

---

## 5. Exact Data Storage Contracts (`DuckDB` + `SQLite`)

### 5.1 DuckDB Parquet Views (`backend/app/db/duckdb_repo.py`)

At startup, `DuckDBRepo` opens an in-memory DuckDB handle and creates read views over `data/parquet/telemetry.parquet` and `data/parquet/anomalies.parquet` using exact column contracts:

```sql
CREATE OR REPLACE VIEW telemetry AS
SELECT
    CAST(station_id AS VARCHAR)            AS station_id,
    CAST(ts AS TIMESTAMPTZ)                AS ts,                    -- Hourly UTC timestamp
    CAST(pm25 AS DOUBLE)                   AS pm25,                  -- ug/m3 (nullable)
    CAST(pm10 AS DOUBLE)                   AS pm10,                  -- ug/m3 (nullable)
    CAST(no2 AS DOUBLE)                    AS no2,                   -- ug/m3 (nullable)
    CAST(so2 AS DOUBLE)                    AS so2,                   -- ug/m3 (nullable)
    CAST(co AS DOUBLE)                     AS co,                    -- mg/m3 (nullable)
    CAST(o3 AS DOUBLE)                     AS o3,                    -- ug/m3 (nullable)
    CAST(temp_c AS DOUBLE)                 AS temp_c,                -- deg C (Open-Meteo temperature_2m)
    CAST(rh_pct AS DOUBLE)                 AS rh_pct,                -- % 0..100 (Open-Meteo relative_humidity_2m)
    CAST(wind_speed_ms AS DOUBLE)          AS wind_speed_ms,         -- m/s (Open-Meteo wind_speed_10m)
    CAST(wind_dir_deg AS DOUBLE)           AS wind_dir_deg,          -- deg 0..360 meteorological FROM bearing
    CAST(precip_mm AS DOUBLE)              AS precip_mm,             -- mm (Open-Meteo precipitation)
    CAST(blh_m AS DOUBLE)                  AS blh_m,                 -- m (Open-Meteo boundary_layer_height)
    CAST(sensor_status AS VARCHAR)         AS sensor_status,         -- 'ok'|'missing'|'flatlined'|'saturated'|'suspect'
    CAST(data_source AS VARCHAR)           AS data_source,           -- 'openaq_archive'|'cpcb_live'|'openaq_live'|'seeded_golden'
    CAST(baseline_pm25_median AS DOUBLE)   AS baseline_pm25_median,  -- Rolling seasonal hour-of-day median
    CAST(baseline_pm25_iqr AS DOUBLE)      AS baseline_pm25_iqr      -- Rolling seasonal hour-of-day IQR
FROM read_parquet('data/parquet/telemetry.parquet');

CREATE OR REPLACE VIEW anomalies AS
SELECT
    CAST(anomaly_id AS VARCHAR)            AS anomaly_id,            -- e.g. 'anom_ka_blr_peenya_20251114T0200Z'
    CAST(station_id AS VARCHAR)            AS station_id,
    CAST(pollutant AS VARCHAR)             AS pollutant,             -- 'pm25'|'pm10'|'no2'|'so2'|'co'|'o3'
    CAST(onset_ts AS TIMESTAMPTZ)          AS onset_ts,
    CAST(peak_ts AS TIMESTAMPTZ)           AS peak_ts,
    CAST(end_ts AS TIMESTAMPTZ)            AS end_ts,
    CAST(duration_hours AS INTEGER)        AS duration_hours,
    CAST(peak_value AS DOUBLE)             AS peak_value,
    CAST(baseline_value AS DOUBLE)         AS baseline_value,
    CAST(z_score AS DOUBLE)                AS z_score,               -- Robust seasonal MAD score
    CAST(anomaly_probability AS DOUBLE)    AS anomaly_probability,   -- 0.0..1.0 (TimesFM AI.DETECT_ANOMALIES or calibrated score)
    CAST(severity AS VARCHAR)              AS severity,              -- 'moderate'|'high'|'extreme'
    CAST(detector_source AS VARCHAR)       AS detector_source,       -- 'timesfm_bq'|'rolling_seasonal_mad'
    CAST(pm25_pm10_ratio AS DOUBLE)        AS pm25_pm10_ratio,       -- nullable
    CAST(rh_at_peak AS DOUBLE)             AS rh_at_peak,            -- nullable
    CAST(wind_speed_at_peak AS DOUBLE)     AS wind_speed_at_peak,    -- nullable
    CAST(wind_dir_at_peak AS DOUBLE)       AS wind_dir_at_peak,      -- nullable
    CAST(blh_at_peak AS DOUBLE)            AS blh_at_peak,           -- nullable
    CAST(pre_sanity_flags AS VARCHAR)      AS pre_sanity_flags       -- JSON array string, e.g. '["pm25_gt_pm10","flatline_streak"]'
FROM read_parquet('data/parquet/anomalies.parquet');
```

**Temporal Guardrail in `DuckDBRepo` (`FR-MODE-03`, `AC-05`):**
Every query method in `DuckDBRepo` accepts `max_ts: datetime | None`. Whenever `operating_mode == "strict_replay"`, `max_ts` is set to `anchor_ts` (`T`), and SQL queries enforce `AND ts <= $max_ts` (on `telemetry`) and `AND onset_ts <= $max_ts` (with `peak_ts` clamped/recomputed up to `$max_ts` on `anomalies`) so zero future telemetry points `> T` ever leak into charts or agent tools.

### 5.2 SQLite Schema (`data/casebook.db` in `backend/app/db/sqlite_repo.py`)

`SQLiteRepo` initializes `data/casebook.db` with `PRAGMA journal_mode=WAL; PRAGMA foreign_keys=ON;` and exact DDL:

```sql
CREATE TABLE IF NOT EXISTS investigations (
    investigation_id        TEXT PRIMARY KEY,          -- UUID4 e.g. 'inv_8f3a2c10...'
    region_id               TEXT NOT NULL DEFAULT 'karnataka',
    station_id              TEXT NOT NULL,
    anomaly_id              TEXT,                      -- Nullable when triggered manually via FR-DET-03
    pollutant               TEXT NOT NULL DEFAULT 'pm25',
    operating_mode          TEXT NOT NULL CHECK (operating_mode IN ('live', 'past_date', 'strict_replay')),
    anchor_ts               TEXT NOT NULL,             -- ISO-8601 UTC timestamp T of the investigated spike
    window_start_ts         TEXT NOT NULL,             -- Effective temporal fence lower bound (ISO-8601 UTC)
    window_end_ts           TEXT NOT NULL,             -- Effective temporal fence upper bound (ISO-8601 UTC; == anchor_ts in strict_replay)
    status                  TEXT NOT NULL CHECK (status IN ('running', 'completed', 'failed')),
    lead_model_used         TEXT NOT NULL,             -- 'gemini-4-neon' or 'gemini-4-hydrogen'
    lead_interaction_id     TEXT,                      -- Persisted Gemini Interactions API ID for FR-AGNT-05 chat extensibility
    dominant_hypothesis     TEXT,                      -- One of the 5 canonical HypothesisId values
    recommended_authority   TEXT,                      -- One of the 4 canonical AuthorityId values
    hypothesis_scores_json  TEXT NOT NULL DEFAULT '{}',-- Latest HypothesisScoresPayload serialized JSON
    pivots_json             TEXT NOT NULL DEFAULT '[]',-- Array of DirectionPivotPayload serialized JSON
    trace_events_json       TEXT NOT NULL DEFAULT '[]',-- Ordered array of all emitted SSEEventEnvelope JSON objects
    dossier_json            TEXT,                      -- Full InvestigationDossier JSON once status='completed'
    provenance_tier         TEXT NOT NULL DEFAULT 'agent_inferred'
                            CHECK (provenance_tier IN ('curated', 'agent_inferred')),
    pinned_precedent_id     TEXT,                      -- References precedent_episodes(precedent_id)
    error_message           TEXT,
    created_at              TEXT NOT NULL,             -- ISO-8601 UTC
    completed_at            TEXT                       -- ISO-8601 UTC
);

CREATE INDEX IF NOT EXISTS idx_investigations_station_ts
    ON investigations(station_id, anchor_ts DESC);

CREATE TABLE IF NOT EXISTS precedent_episodes (
    precedent_id              TEXT PRIMARY KEY,        -- e.g. 'prec_ka_blr_btm_20241101_diwali' or 'prec_inv_...'
    region_id                 TEXT NOT NULL DEFAULT 'karnataka',
    station_id                TEXT NOT NULL,
    zone_type                 TEXT NOT NULL,
    episode_ts                TEXT NOT NULL,           -- ISO-8601 UTC peak timestamp of historical episode
    pollutant                 TEXT NOT NULL DEFAULT 'pm25',
    peak_value                REAL NOT NULL,
    pm25_pm10_ratio           REAL,
    rh_pct                    REAL,
    wind_speed_ms             REAL,
    wind_dir_deg              REAL,
    blh_m                     REAL,
    season                    TEXT NOT NULL CHECK (season IN ('winter_dry', 'summer_premonsoon', 'monsoon', 'postmonsoon_festive')),
    hour_of_day               INTEGER NOT NULL CHECK (hour_of_day BETWEEN 0 AND 23),
    signature_tags_json       TEXT NOT NULL DEFAULT '[]', -- e.g. '["high_pm25_pm10_ratio","nocturnal_inversion","elevated_co"]'
    approximate_cause_title   TEXT NOT NULL,              -- Framed as approximate/corroborated per BR-06 / EX-08
    approximate_cause_summary TEXT NOT NULL,
    dominant_hypothesis       TEXT NOT NULL,
    citations_json            TEXT NOT NULL DEFAULT '[]', -- Array of CitationItem JSON objects
    provenance_tier           TEXT NOT NULL CHECK (provenance_tier IN ('curated', 'agent_inferred')),
    source_investigation_id   TEXT,                       -- Nullable for batch-seeded curated precedents
    created_at                TEXT NOT NULL,
    updated_at                TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_precedents_lookup
    ON precedent_episodes(region_id, provenance_tier, episode_ts DESC);

CREATE INDEX IF NOT EXISTS idx_precedents_station
    ON precedent_episodes(station_id, episode_ts DESC);

CREATE TABLE IF NOT EXISTS tool_cache (
    cache_key          TEXT PRIMARY KEY,               -- SHA-256 of (tool_name | query_fingerprint | window_start_ts | window_end_ts)
    tool_name          TEXT NOT NULL,                  -- 'web_news_search' | 'youtube_discovery' | 'youtube_video_analysis'
    query_fingerprint  TEXT NOT NULL,
    window_start_ts    TEXT NOT NULL,
    window_end_ts      TEXT NOT NULL,
    response_json      TEXT NOT NULL,
    created_at         TEXT NOT NULL,
    expires_at         TEXT                            -- Nullable (permanent for historical windows; +30m TTL in live mode)
);
```

---

## 6. Gemini 4 & Decisions API Agentic Architecture

### 6.1 Mandatory Gemini SDK & Parameter Rules

1. **SDK Import & Clients (`backend/app/agents/gemini_client.py`):**
   - Only `from google import genai` (`google-genai >= 3.5.0`).
   - Instantiate two clients sharing `settings.GEMINI_API_KEY`:
     - `v1_client = genai.Client(api_key=settings.GEMINI_API_KEY)` for GA `v1` `interactions.create(...)`.
     - `v1beta_client = genai.Client(api_key=settings.GEMINI_API_KEY, http_options={"api_version": "v1beta"})` for `v1beta` `decisions.create(...)`.
2. **Gemini 4 Config Rules:**
   - Never pass `temperature`, `top_p`, `top_k`, or `thinking_budget`.
   - Always pass plain Python dicts (`generation_config={"thinking_level": "high", "thinking_summaries": "auto", "max_output_tokens": 32768}`, `tools=[...]`, `system_instruction="..."`).
   - Because `tools`, `system_instruction`, and `generation_config` are **interaction-scoped** in the Interactions API, re-specify them on **every** `interactions.create(..., previous_interaction_id=...)` continuation turn.
   - Keep `store=True` (default) so `previous_interaction_id` works across the multi-turn tool loop and the final `lead_interaction_id` remains stored for future conversational follow-up (`FR-AGNT-05`).
   - Wrap `gemini-4-neon` calls in a helper that catches `genai.errors.APIError` with status `403`, `404`, or `429` (e.g., Free-tier evaluator key where `gemini-4-neon` is unavailable) and transparently retries with `gemini-4-hydrogen`, recording `lead_model_used` on the `investigations` record.

### 6.2 Canonical Hypothesis & Authority Taxonomies

Every module (SQLite, Decisions API, Lead Investigator, REST, SSE, and Frontend UI) uses these **exact enum identifiers**:

| `HypothesisId` | Display Label | Core Physical & Evidentiary Signature |
| :--- | :--- | :--- |
| `sensor_fault` | Measurement / Sensor Fault | Flatlined streak (`>= 4` identical readings), `PM2.5 > PM10`, saturation (`>= 995 ug/m3`), or single-point vertical jump with flat co-pollutants & clean neighbors (`BR-02`, `EX-01`). |
| `humidity_inversion_artifact` | Humidity Artifact / Stagnant Inversion | `RH >= 90%` mist/fog optical scattering overestimate and/or shallow `blh_m < 250 m` calm winds (`< 1.2 m/s`) without combustion gas (`CO`/`SO2`/`NO2`) surge (`BR-04`, `EX-03`). |
| `localized_upwind_source` | Localized Upwind Emission Event | Valid sensor physics (`PM2.5/PM10 > 0.6` combustion or `< 0.4` coarse dust) while upwind/nearby stations `< 15 km` stay normal; corroborated or localized to industrial/ward corridor (`BR-03`). |
| `regional_or_festival_plume` | City-Wide / Regional or Festival Plume | Synchronous or wind-lagged increases across multiple stations (e.g., Deepavali crackers, regional crop/biomass smoke, broad urban smog episode). |
| `routine_diurnal_traffic` | Routine Diurnal / Seasonal Traffic Pattern | Reading falls near historical rush-hour/seasonal envelope (`z_score < 2.2`) with typical `NO2`/`CO` commuter co-movement and rapid post-peak dissipation (`FR-MEAS-04`). |

| `AuthorityId` | Default Alignment (`BR-08`) |
| :--- | :--- |
| `instrumentation_maintenance` | Selected when `sensor_fault` dominates. |
| `municipal_ward_enforcement` | Selected for `localized_upwind_source` involving open waste/biomass burning, construction/road dust, or ward nuisances (BBMP / ULB). |
| `kspcb_industrial_inspectorate` | Selected for `localized_upwind_source` in industrial zones/upwind industrial corridors (`SO2`/stack/boiler/chemical signatures) or unverified localized industrial plumes. |
| `public_health_advisory` | Selected for sustained `regional_or_festival_plume` or severe city-wide `humidity_inversion_artifact` stagnation episodes (`routine_diurnal_traffic` also routes here as advisory/no-escalation). |

### 6.3 Calibrated Scoring & Pivot Detection via `gemini-decision-1` (`backend/app/agents/decision_scorer.py`)

At three checkpoints (`post_measurement`, `post_spatial`, and `final`), `decision_scorer.py` builds a compact structured evidence dossier string (telemetry sanity metrics, pollutant ratios, neighbor/upwind deltas, meteorology, precedent matches, and temporally-verified media citations) and calls `v1beta_client.decisions.create` in **one single 0-output-token pass**:

```python
result = v1beta_client.decisions.create(
    model=settings.GEMINI_DECISION_MODEL,  # "gemini-decision-1"
    input=evidence_summary_text,
    questions={
        "dominant_hypothesis": {
            "type": "choice",
            "instructions": "Given all verified telemetry, spatial, meteorological, precedent, and external evidence so far, which single root-cause hypothesis best explains this air-quality reading?",
            "criteria": {
                "sensor_fault": "Telemetry corruption, flatlining, PM2.5 > PM10 physical impossibility, saturation, or isolated single-channel jump with flat co-pollutants.",
                "humidity_inversion_artifact": "High relative humidity (>=90%) hygroscopic optical scattering artifact and/or shallow boundary-layer stagnation without new emission surge.",
                "localized_upwind_source": "Valid localized emission (industrial stack/boiler, waste/garbage fire, construction dust) where nearby/upwind urban stations remain normal.",
                "regional_or_festival_plume": "City-wide or regional pollution episode affecting multiple stations or corroborated festival/regional smoke plume.",
                "routine_diurnal_traffic": "Normal or mildly elevated rush-hour/seasonal traffic pattern consistent with station diurnal baseline.",
            },
        },
        "recommended_authority": {
            "type": "choice",
            "instructions": "Which reviewing authority should handle follow-up action based on the supported hypothesis and station context?",
            "criteria": {
                "instrumentation_maintenance": "Sensor calibration, optical inlet drying, or telemetry logger inspection.",
                "municipal_ward_enforcement": "BBMP or local municipal ward enforcement for open waste burning, construction dust, or local civic nuisance.",
                "kspcb_industrial_inspectorate": "KSPCB regional environmental inspectorate for industrial emissions, boilers, DG sets, or hazardous plumes.",
                "public_health_advisory": "KSPCB & public health air-quality advisory cell for city-wide/festival plumes, meteorological stagnation, or routine monitoring.",
            },
        },
        "support_sensor_fault": {
            "type": "noul",
            "instructions": "Does the evidence independently support an instrumentation or sensor telemetry fault?",
        },
        "support_humidity_inversion": {
            "type": "noul",
            "instructions": "Does the evidence independently support a high-humidity optical artifact or boundary-layer inversion mechanism?",
        },
        "support_localized_source": {
            "type": "noul",
            "instructions": "Does the evidence independently support a localized upwind emission source near this station?",
        },
        "support_regional_plume": {
            "type": "noul",
            "instructions": "Does the evidence independently support a city-wide, festival, or regional pollution plume?",
        },
        "support_routine_traffic": {
            "type": "noul",
            "instructions": "Is this spike largely explainable by routine diurnal rush-hour traffic?",
        },
    },
)
```

- `dominant_hypothesis.probabilities` supplies normalized probabilities summing to `1.0` across all 5 hypotheses; `support_*` (`noul` in `0.01..0.99`) supplies independent multi-factor plausibility scores (e.g., when both `localized_upwind_source` AND `humidity_inversion_artifact` co-occur at dawn!).
- **Direction Pivot Rule (`FR-AGNT-03`, `BR-02`, `BR-03`):** Whenever the top `dominant_hypothesis.choice` changes between checkpoints, OR a previously leading/co-leading hypothesis (`p >= 0.25`) drops by `>= 0.18` due to disconfirming measurement or spatial evidence, OR the Lead Investigator calls the `record_direction_pivot` tool, the engine records a `DirectionPivotPayload` and immediately streams a `direction_pivot` SSE event.

### 6.4 Autonomous Multi-Turn Agent Sequence Diagram

```mermaid
sequenceDiagram
    participant UI as React Frontend (SSE Client)
    participant API as FastAPI Investigator
    participant DUCK as DuckDB + Physics Engine
    participant LEAD as Gemini 4 Neon (Interactions API)
    participant DEC as Gemini Decision 1 (v1beta)
    participant SUB as 3x Gemini 4 Hydrogen Subagents
    participant SQL as SQLite Casebook

    UI->>API: POST /api/investigations (station_id, anchor_ts, mode)
    API->>SQL: Insert investigation (status='running')
    API-->>UI: 202 Accepted (investigation_id, stream_url)
    UI->>API: GET /api/investigations/{id}/stream
    API-->>UI: SSE event: run_started

    API->>LEAD: interactions.create(stream=True, tools=[measurement, spatial, precedent, corroborate, pivot])
    LEAD-->>UI: SSE event: thinking_delta (thought_summary chunks)
    LEAD->>DUCK: Tool 1: inspect_measurement_integrity (BR-02 Mandatory First Gate)
    DUCK-->>API: Sanity metrics, PM2.5/PM10 ratio, RH%, diurnal z-score
    API-->>UI: SSE event: research_step (tool='inspect_measurement_integrity')
    API->>DEC: decisions.create(checkpoint='post_measurement')
    DEC-->>UI: SSE event: hypothesis_scores

    LEAD->>DUCK: Tool 2: analyze_spatial_neighbors_and_wind (previous_interaction_id)
    DUCK-->>API: Neighbor deltas, upwind cone alignment, sparse-station check (EX-02)
    API-->>UI: SSE event: research_step (tool='analyze_spatial_neighbors_and_wind')
    API->>DEC: decisions.create(checkpoint='post_spatial')
    DEC-->>UI: SSE event: hypothesis_scores
    opt Hypothesis Disconfirmed (e.g. upwind neighbors <15km clean or sensor fault)
        LEAD->>API: Tool: record_direction_pivot (or deterministic score shift)
        API-->>UI: SSE event: direction_pivot
    end

    LEAD->>SQL: Tool 3: search_precedent_casebook (Curated + Agent-Inferred, <=T gated)
    API-->>UI: SSE event: research_step (tool='search_precedent_casebook')

    opt External Corroboration Needed (skipped if hard sensor_fault confirmed with clean neighbors)
        LEAD->>SUB: Tool 4: corroborate_external_sources (asyncio.gather EN+KN)
        par Subagent A: EN+KN News/Blogs
            SUB->>SUB: CSE + GNews RSS + GDELT + HTML Date Gate
        and Subagent B: Notices & Live RSS
            SUB->>SUB: KSPCB/BBMP notices + (live-only RSS & google_search)
        and Subagent C: Quota-Safe YouTube
            SUB->>SUB: yt-dlp / 1-unit videos.list -> Date Gate -> Top 1 <=240s video URI
        end
        SUB-->>API: Spatio-temporally verified citations + video findings
        API-->>UI: SSE event: research_step (per corroboration channel)
    end

    API->>DEC: decisions.create(checkpoint='final')
    DEC-->>UI: SSE event: hypothesis_scores (final)
    API->>LEAD: interactions.create(previous_interaction_id, response_format=InvestigationDossier JSON)
    LEAD-->>API: Structured cited Dossier + final lead_interaction_id
    API->>SQL: Save dossier, trace, lead_interaction_id + insert agent_inferred precedent
    API-->>UI: SSE event: dossier_ready
```

### 6.5 Lead Investigator Function Tools (`backend/app/tools/`)

The Lead Investigator (`gemini-4-neon`) is provided these exact 5 function declarations (`{"type": "function", "name": ..., "description": ..., "parameters": ...}`):

1. `inspect_measurement_integrity(window_hours_before: int = 12, window_hours_after: int = 4)`
   - Enforces `BR-02` (`window_hours_after` is forced to `0` in `strict_replay` mode!).
   - Inspects missing dropout rate, flatlined identical-float runs (`>= 4` consecutive hours), saturation (`>= 995 ug/m3`), physical impossibility (`pm25 > pm10 * 1.05`), single-sample vertical spike ratio, `pm25 / pm10` source-class ratio (`> 0.6` fine combustion vs `< 0.4` coarse dust per `BR-04`), gas co-movement (`no2`, `so2`, `co`), `rh_pct >= 90%` hygroscopic mist flag (`EX-03`), `blh_m < 250 m` inversion flag, and station hour-of-day/seasonal baseline `z_score` (`FR-MEAS-01..04`).
2. `analyze_spatial_neighbors_and_wind(radius_km: float = 50.0)`
   - Queries Open-Meteo / station meteorology at `anchor_ts` (`wind_speed_ms`, `wind_dir_deg`, `rh_pct`, `temp_c`, `precip_mm`, `blh_m`) and compares all active Karnataka stations (`FR-SPAT-01..03`).
   - Computes exact Haversine `distance_km`, `bearing_deg` from target station to neighbor, and `sector_alignment` (`"upwind"` when `wind_speed_ms >= 1.0` and angular difference `|bearing_deg - wind_dir_deg| <= 45°`, `"downwind"` when `135°..225°`, `"crosswind"` otherwise, or `"calm_indeterminate"` when `wind_speed_ms < 1.0`).
   - Sets `is_sparse_district = True` when `nearest_active_station_km > 50.0`, instructing the agent per `BR-03` and `EX-02` **not** to rule out a city-scale event from distant stations and to record a spatial blind spot in `unresolved_questions`.
3. `search_precedent_casebook(top_k: int = 5, research_uncataloged_matches: bool = True)`
   - Searches `precedent_episodes` (filtered to `episode_ts < anchor_ts` in `strict_replay`) + historical `anomalies` table (`2–3 years` of station/zone history) ranked by similarity over `(station_id/zone_type, pm25_pm10_ratio, season, hour_of_day, rh_pct, wind_dir_deg)` (`FR-HIST-01..02`).
   - Per `FR-HIST-03` and `EX-08`: Pre-indexed `curated` precedents return immediately; if uncataloged historical spikes match during an active investigation, live past-date research on uncataloged matches is hard-capped at **at most `1`–`2` episodes** (`max_uncataloged = 2`) using `[episode_ts - 48h, episode_ts + 7d]` (and only if `episode_ts + 7d <= anchor_ts` when in `strict_replay`), labeling inconclusive historical lookups as `"Unattributed (Historical)"` with physical signature tags.
4. `corroborate_external_sources(focus_queries_en: list[str], focus_queries_kn: list[str], source_focus: Literal["all", "localized_industrial_or_ward", "regional_or_festival"])`
   - Runs the 3 parallel `gemini-4-hydrogen` subagents across English and Kannada (`FR-CORR-01..03`) strictly bounded by the active `TemporalFence`.
5. `record_direction_pivot(from_hypothesis: HypothesisId, to_hypothesis: HypothesisId, trigger_source: str, rationale: str)`
   - Explicitly logs a reasoned investigative pivot (`FR-AGNT-03`) and streams a `direction_pivot` SSE event immediately to the UI.

---

## 7. Temporal Fencing & Quota-Safe Media Research Specification

### 7.1 Deterministic Python Temporal Gate (`backend/app/tools/temporal_gate.py`)

```python
class TemporalFence(BaseModel):
    operating_mode: Literal["live", "past_date", "strict_replay"]
    anchor_ts: datetime           # UTC timezone-aware timestamp T
    window_start_ts: datetime     # UTC lower bound
    window_end_ts: datetime       # UTC upper bound
    allow_builtin_google_search: bool
    allow_live_publisher_rss: bool
```

| Operating Mode | Default `window_start_ts` | Default `window_end_ts` | User Override Allowed? | Built-In `{"type": "google_search"}` | Live Publisher RSS / YT Atom | Missing/Unparsed Pub Date Handling |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| `live` (`FR-MODE-01`) | `anchor_ts - 72h` | `now_utc()` | No | **Enabled** (in Subagent B) | **Enabled** | Allowed only if fetched from live RSS/search with `fetched_at <= now_utc()`. |
| `past_date` (`FR-MODE-02`) | `anchor_ts - 48h` | `anchor_ts + 7d` | **Yes** (`FR-UI-02`) | **Disabled** | **Disabled** (RSS holds no 2024/2025 archive) | **Dropped** unless verified `window_start_ts <= published_at <= window_end_ts`. |
| `strict_replay` (`FR-MODE-03`) | `anchor_ts - 72h` | **`anchor_ts` (`<= T` hard lock)** | **No** (locked to `<= T`) | **Disabled (`AC-05`)** | **Disabled (`AC-05`)** | **Strictly Dropped (`AC-05`, `NFR-AUDIT-02`)** — any item with `published_at is None` or `published_at > T` is discarded in Python before `function_result` reaches Gemini. |

### 7.2 Multilingual Web, News, Blogs & Notices Pipeline (`backend/app/tools/web_news_tools.py`)

For both English (`focus_queries_en` + `station.local_search_aliases["en"]`) and Kannada (`focus_queries_kn` + `station.local_search_aliases["kn"]` + terms like `"ವಾಯು ಮಾಲಿನ್ಯ"`, `"ಹೊಗೆ"`, `"ಬೆಂಕಿ"`, `"ಕೈಗಾರಿಕೆ"`):

1. **Google Custom Search JSON API** (when `GOOGLE_CSE_API_KEY` and `GOOGLE_CSE_CX` are non-empty):
   - `GET https://customsearch.googleapis.com/customsearch/v1` with `sort=date:r:YYYYMMDD:YYYYMMDD` covering `[window_start_ts, window_end_ts]`, querying general news/blogs as well as civic/regulatory domains (`site:kspcb.karnataka.gov.in OR site:bbmp.gov.in OR site:cpcb.nic.in`).
2. **Google News Date-Scoped RSS** (keyless, supports both `hl=en-IN&gl=IN&ceid=IN:en` and Kannada `hl=kn&gl=IN&ceid=IN:kn`):
   - `GET https://news.google.com/rss/search?q={encoded_query}+after:{YYYY-MM-DD}+before:{YYYY-MM-DD_plus_1d}&hl={lang}&gl=IN&ceid=IN:{ceid}` parsed via `feedparser` (extracting `<pubDate>` to exact UTC `datetime`).
3. **GDELT DOC 2.0 API** (keyless global/regional news & blog archive):
   - `GET https://api.gdeltproject.org/api/v2/doc/doc?query={encoded_query}&mode=ArtList&format=json&maxrecords=15&STARTDATETIME={YYYYMMDDHHMMSS}&ENDDATETIME={YYYYMMDDHHMMSS}` parsing exact UTC `seendate`.
4. **Live Publisher RSS Feeds** (`live` mode only):
   - Queries `regional_rss_feeds` (`kind == "rss"`) from `config/regions/karnataka.json`.
5. **HTML Metadata Publication-Date Verification:**
   - When an item's feed timestamp has only day-precision or needs sub-day verification (critical when `published_date == anchor_ts.date()` in `strict_replay`), `httpx` fetches the page (`timeout=5.0s`) and extracts exact UTC publication timestamps in priority order:
     1. `<meta property="article:published_time" content="...">` / `<meta name="pubdate" content="...">`
     2. `<script type="application/ld+json">` -> `datePublished` / `uploadDate`
     3. `<time datetime="...">`
   - If only a calendar date without time-of-day is available during `strict_replay` on the exact day of `T`, it is treated conservatively as `23:59:59 UTC` of that date (so same-day articles without verified `< T` hour timestamps are excluded rather than risking `T + 12h` leakage per `AC-05`!).

### 7.3 Quota-Safe YouTube Discovery & Multimodal Video Analysis (`backend/app/tools/youtube_tools.py`)

To stay well below the `10,000 units/day` YouTube Data API ceiling (avoiding 100-unit `search.list` calls):

1. **Zero Batch Backfill Calls:** `scripts/seed_karnataka_data.py` NEVER calls YouTube search or video endpoints.
2. **SQLite Cache Check First:** Compute `cache_key` in `tool_cache` for `(query_fingerprint, window_start_ts, window_end_ts)`; return cached result immediately on hit.
3. **Quota-Free Candidate Discovery (`English` + `Kannada`):**
   - **Primary:** Run `yt-dlp --dump-json --skip-download --no-warnings --flat-playlist "ytsearch8:{query}"` via `asyncio.create_subprocess_exec` (`timeout=12s`) for 1 English query (e.g., `"{station_name} {city} air pollution smoke fire news"`) and 1 Kannada query (e.g., `"{kn_alias} ವಾಯು ಮಾಲಿನ್ಯ ಹೊಗೆ ಬೆಂಕಿ ಸುದ್ದಿ"`).
   - **Secondary:** Query `site:youtube.com/watch` via Google News/CSE date-bounded search, plus YouTube channel Atom feeds (`kind == "youtube_atom"`, `live` mode only).
4. **Exact Timestamp & Duration Verification (`1-unit` or `0-unit`):**
   - If `YOUTUBE_API_KEY` is set, batch up to 10 candidate `video_id`s into **a single 1-unit call**: `GET https://www.googleapis.com/youtube/v3/videos?part=snippet,contentDetails,status&id={comma_separated_ids}&key={YOUTUBE_API_KEY}` to read exact ISO-8601 UTC `snippet.publishedAt`, `contentDetails.duration` (ISO-8601 duration), `snippet.title`, `snippet.channelTitle`, and `status.privacyStatus == "public"`.
   - Otherwise, run `yt-dlp --dump-json --skip-download --no-warnings "https://www.youtube.com/watch?v={video_id}"` on top candidates to read `timestamp` (UTC epoch) / `upload_date` and `duration`.
5. **Hard Temporal & Duration Gate:**
   - Deterministically discard any video where `published_at` is missing or outside `[window_start_ts, window_end_ts]` (`<= T` in `strict_replay`).
   - Prefer short broadcast news segments with `duration_sec <= 240` (hard reject `> 360s` or livestreams).
6. **Direct Gemini 4 Multimodal Video Inspection (Top 1 Clip Only):**
   - Select the **top 1** geographically and temporally matching public YouTube URL (`https://www.youtube.com/watch?v={video_id}`) and call `gemini-4-hydrogen` (`v1_client.interactions.create`) with native YouTube video input:

```python
video_interaction = v1_client.interactions.create(
    model=settings.GEMINI_SUBAGENT_MODEL,  # "gemini-4-hydrogen"
    input=[
        {
            "type": "video",
            "uri": youtube_url,
            "mime_type": "video/mp4",
        },
        {
            "type": "text",
            "text": (
                f"Inspect this Karnataka news broadcast ({video_title}, published {published_at_iso}). "
                f"Target station: {station.name}, {station.city}. "
                "Extract: (1) exact location/ward/industrial area mentioned in audio, chyrons, or visuals "
                "(comprehending Kannada and/or English), (2) visible emission type (black smoke, white mist/fog, "
                "firecrackers, garbage fire, construction dust, industrial stack), (3) key video timestamps (MM:SS), "
                "and (4) whether it corroborates an air-quality spike around the target station."
            ),
        },
    ],
    generation_config={
        "thinking_level": "medium",
        "max_output_tokens": 32768,
    },
)
```

- All external tool errors or timeouts (`httpx`, `feedparser`, `yt-dlp`, API rate limits) are caught per-channel (`NFR-REL-01`, `EX-04`), returning structured `ToolWarning` entries that the Lead Investigator surfaces in `unresolved_questions` without aborting the run.

---

## 8. Exact FastAPI REST Endpoints & Pydantic Schemas (`backend/app/schemas.py`)

All timestamps in REST and SSE payloads are **ISO-8601 UTC strings** ending in `Z` (e.g., `"2025-11-14T02:00:00Z"`).

### 8.1 Shared Domain Types

```python
from typing import Literal
from pydantic import BaseModel, Field

OperatingMode = Literal["live", "past_date", "strict_replay"]
StationTier = Literal["core", "live_sparse"]
ZoneType = Literal["industrial", "traffic", "residential", "background", "commercial"]
PollutantId = Literal["pm25", "pm10", "no2", "so2", "co", "o3"]
SeverityLevel = Literal["normal", "moderate", "high", "extreme"]
ProvenanceTier = Literal["curated", "agent_inferred"]

HypothesisId = Literal[
    "sensor_fault",
    "humidity_inversion_artifact",
    "localized_upwind_source",
    "regional_or_festival_plume",
    "routine_diurnal_traffic",
]

AuthorityId = Literal[
    "instrumentation_maintenance",
    "municipal_ward_enforcement",
    "kspcb_industrial_inspectorate",
    "public_health_advisory",
]

CitationSourceType = Literal[
    "telemetry",
    "weather",
    "precedent",
    "news",
    "blog",
    "youtube_video",
    "rss",
    "civic_notice",
    "grounded_search",
]

class CitationItem(BaseModel):
    citation_id: str                       # e.g. "C1", "C2"
    source_type: CitationSourceType
    title: str                             # Preserves original Kannada or English title (FR-CORR-03)
    url: str                               # External http(s) URL or internal anchor "#telemetry-peenya-20251114T0200Z"
    published_at: str                      # ISO-8601 UTC observation or publication timestamp
    language: Literal["en", "kn", "other"] = "en"
    snippet: str                           # Concise verified excerpt / English translation summary
    spatial_relevance: str | None = None   # e.g. "1.8 km WNW (upwind) of Peenya station"

class HypothesisEvaluation(BaseModel):
    hypothesis_id: HypothesisId
    label: str
    probability: float                     # 0.0..1.0 from gemini-decision-1 choice probabilities
    independent_support: float             # 0.01..0.99 from gemini-decision-1 noul check
    status: Literal["leading", "plausible", "downgraded", "ruled_out"]
    supporting_evidence: list[str]
    contradicting_evidence: list[str]
    citation_ids: list[str]

class DirectionPivotPayload(BaseModel):
    pivot_id: str                          # e.g. "piv_1"
    seq_ts: str                            # ISO-8601 UTC when pivot occurred
    checkpoint: str                        # "post_measurement" | "post_spatial" | "post_corroboration" | "agent_tool"
    from_hypothesis: HypothesisId
    to_hypothesis: HypothesisId
    trigger_source: str                    # e.g. "analyze_spatial_neighbors_and_wind"
    rationale: str                         # Human-readable explanation of why the prior trajectory was downgraded

class AuthorityRecommendation(BaseModel):
    authority_id: AuthorityId
    authority_title: str                   # Specific Karnataka office e.g. "KSPCB Regional Office - Peenya"
    confidence: float                      # 0.0..1.0 from gemini-decision-1
    rationale: str
    recommended_actions: list[str]         # Advisory human-in-the-loop verification steps

class NeighborComparisonItem(BaseModel):
    station_id: str
    name: str
    city: str
    lat: float
    lon: float
    tier: StationTier
    distance_km: float
    bearing_deg: float                     # 0..360 bearing from target station TO neighbor
    sector_alignment: Literal["upwind", "downwind", "crosswind", "calm_indeterminate"]
    pm25_at_anchor: float | None
    baseline_pm25: float | None
    z_score_at_anchor: float | None
    spike_relationship: Literal["synchronous_spike", "lagged_spike", "clean_normal", "no_data"]

class InvestigationDossier(BaseModel):
    headline_conclusion: str               # Epistemically honest summary (approximate/corroborated framing per BR-06)
    executive_summary_markdown: str        # Markdown with inline [C1], [C2] markers
    certainty_level: Literal["high", "moderate", "low_ambiguous"]
    dominant_hypothesis: HypothesisId
    hypotheses: list[HypothesisEvaluation] # All 5 hypotheses ranked by probability DESC
    direction_pivots: list[DirectionPivotPayload]
    spatial_summary: dict                  # Includes wind_speed_ms, wind_dir_deg, blh_m, rh_pct, nearest_active_km, is_sparse_district, neighbors: list[NeighborComparisonItem]
    measurement_summary: dict              # Includes sensor_status, pm25_pm10_ratio, flatline_hours, flags, co_pollutant_deltas
    matched_precedents: list[dict]         # PrecedentEpisodeItem summaries used for comparison
    citations: list[CitationItem]
    unresolved_questions: list[str]        # Mandatory non-empty list when uncertainty/tool-outage/sparse coverage exists (FR-RPT-03, EX-04, EX-05)
    tool_warnings: list[str]               # Any rate-limited/unavailable external sources (NFR-REL-01)
    authority_recommendation: AuthorityRecommendation
```

### 8.2 Exact Endpoint Specifications

#### 1. `GET /api/health`
- **Purpose:** Readiness check for local dev and Cloud Run.
- **Response `200 OK` (`HealthResponse`):**
  ```json
  {
    "status": "ok",
    "region_id": "karnataka",
    "station_count": 36,
    "core_station_count": 16,
    "telemetry_row_count": 315360,
    "anomaly_count": 64,
    "curated_precedent_count": 20,
    "gemini_configured": true,
    "maps_configured": true
  }
  ```

#### 2. `GET /api/stations`
- **Query Params:**
  - `region_id: str = "karnataka"`
  - `mode: OperatingMode = "live"`
  - `as_of_ts: str | None = None` (ISO-8601 UTC; in `strict_replay` or `past_date`, computes station status/reading at `<= as_of_ts`)
- **Response `200 OK` (`StationListResponse`):**
  ```json
  {
    "region_id": "karnataka",
    "display_name": "Karnataka Air-Quality Monitoring Network (KSPCB / CPCB)",
    "default_center": { "lat": 14.5204, "lon": 75.7224, "zoom": 7 },
    "languages": ["en", "kn"],
    "as_of_ts": "2025-11-14T02:00:00Z",
    "stations": [
      {
        "station_id": "ka_blr_peenya",
        "name": "Peenya",
        "city": "Bengaluru",
        "district": "Bengaluru Urban",
        "lat": 13.027,
        "lon": 77.494,
        "zone_type": "industrial",
        "tier": "core",
        "authority": "KSPCB Regional Office - Peenya & BBMP Dasarahalli Zone",
        "monitored_pollutants": ["pm25", "pm10", "no2", "so2", "co", "o3"],
        "latest_ts": "2025-11-14T02:00:00Z",
        "latest_pm25": 248.4,
        "latest_pm10": 318.0,
        "latest_wind_speed_ms": 2.9,
        "latest_wind_dir_deg": 292.0,
        "latest_rh_pct": 64.0,
        "sensor_status": "ok",
        "severity": "extreme",
        "active_anomaly_id": "anom_ka_blr_peenya_20251114T0200Z"
      }
    ]
  }
  ```

#### 3. `GET /api/stations/{station_id}/timeseries`
- **Query Params:**
  - `start_ts: str | None = None` (defaults to `end_ts - 7d`)
  - `end_ts: str | None = None` (defaults to latest telemetry timestamp or `as_of_ts`)
  - `mode: OperatingMode = "live"`
  - `as_of_ts: str | None = None` (hard clamps `end_ts <= as_of_ts` when `mode == "strict_replay"`)
- **Response `200 OK` (`StationTimeseriesResponse`):**
  ```json
  {
    "station_id": "ka_blr_peenya",
    "tier": "core",
    "start_ts": "2025-11-07T02:00:00Z",
    "end_ts": "2025-11-14T02:00:00Z",
    "history_span_summary": {
      "min_ts": "2023-11-01T00:00:00Z",
      "max_ts": "2025-11-14T02:00:00Z",
      "total_hours_available": 17850,
      "completeness_pct": 94.2,
      "annual_p50_pm25": 38.5,
      "annual_p95_pm25": 112.0,
      "same_season_prior_year_median_pm25": 44.1
    },
    "points": [
      {
        "ts": "2025-11-14T02:00:00Z",
        "pm25": 248.4,
        "pm10": 318.0,
        "no2": 58.2,
        "so2": 31.4,
        "co": 2.15,
        "o3": 19.0,
        "temp_c": 20.4,
        "rh_pct": 64.0,
        "wind_speed_ms": 2.9,
        "wind_dir_deg": 292.0,
        "precip_mm": 0.0,
        "blh_m": 340.0,
        "sensor_status": "ok",
        "baseline_pm25_median": 46.0,
        "baseline_pm25_iqr": 18.5
      }
    ],
    "flagged_anomalies": []
  }
  ```

#### 4. `GET /api/anomalies`
- **Query Params:**
  - `region_id: str = "karnataka"`
  - `station_id: str | None = None`
  - `start_ts: str | None = None`
  - `end_ts: str | None = None`
  - `severity: Literal["moderate", "high", "extreme"] | None = None`
  - `mode: OperatingMode = "live"`
  - `as_of_ts: str | None = None` (enforces `onset_ts <= as_of_ts` in `strict_replay`)
  - `limit: int = 50`
- **Response `200 OK` (`AnomalyListResponse`):**
  ```json
  {
    "anomalies": [
      {
        "anomaly_id": "anom_ka_blr_peenya_20251114T0200Z",
        "station_id": "ka_blr_peenya",
        "station_name": "Peenya",
        "city": "Bengaluru",
        "pollutant": "pm25",
        "onset_ts": "2025-11-13T23:00:00Z",
        "peak_ts": "2025-11-14T02:00:00Z",
        "end_ts": "2025-11-14T06:00:00Z",
        "duration_hours": 7,
        "peak_value": 248.4,
        "baseline_value": 46.0,
        "z_score": 8.42,
        "anomaly_probability": 0.98,
        "severity": "extreme",
        "detector_source": "timesfm_bq",
        "pm25_pm10_ratio": 0.78,
        "rh_at_peak": 64.0,
        "wind_speed_at_peak": 2.9,
        "wind_dir_at_peak": 292.0,
        "blh_at_peak": 340.0,
        "pre_sanity_flags": [],
        "demo_scenario_label": "Golden 2: Localized Industrial/Waste Plume Pivot"
      }
    ]
  }
  ```

#### 5. `GET /api/precedents`
- **Query Params:**
  - `region_id: str = "karnataka"`
  - `station_id: str | None = None`
  - `provenance_tier: ProvenanceTier | None = None`
  - `dominant_hypothesis: HypothesisId | None = None`
  - `mode: OperatingMode = "live"`
  - `as_of_ts: str | None = None` (enforces `episode_ts <= as_of_ts` in `strict_replay`)
  - `limit: int = 50`
- **Response `200 OK` (`PrecedentListResponse`):**
  ```json
  {
    "precedents": [
      {
        "precedent_id": "prec_ka_blr_btm_20241101_diwali",
        "region_id": "karnataka",
        "station_id": "ka_blr_btm",
        "station_name": "BTM Layout",
        "city": "Bengaluru",
        "zone_type": "residential",
        "episode_ts": "2024-11-01T16:00:00Z",
        "pollutant": "pm25",
        "peak_value": 312.0,
        "pm25_pm10_ratio": 0.81,
        "rh_pct": 72.0,
        "wind_speed_ms": 1.4,
        "wind_dir_deg": 85.0,
        "blh_m": 210.0,
        "season": "postmonsoon_festive",
        "hour_of_day": 21,
        "signature_tags": ["high_pm25_pm10_ratio", "city_wide_synchronous", "nocturnal_inversion"],
        "approximate_cause_title": "Approximate Cause: Deepavali Nocturnal Firecracker & Inversion Episode",
        "approximate_cause_summary": "City-wide post-dusk PM2.5 surge corroborated by KSPCB post-festival monitoring reports and Kannada/English media.",
        "dominant_hypothesis": "regional_or_festival_plume",
        "citations": [],
        "provenance_tier": "curated",
        "source_investigation_id": null,
        "updated_at": "2025-01-01T00:00:00Z"
      }
    ]
  }
  ```

#### 6. `POST /api/investigations`
- **Purpose:** Initiates a strictly autonomous investigation (`FR-AGNT-05`, `FR-DET-03`) in the background via `asyncio.create_task` and returns immediately (`< 100 ms`) so the client connects to SSE within `2 seconds` (`NFR-PERF-02`).
- **Request Body (`CreateInvestigationRequest`):**
  ```json
  {
    "region_id": "karnataka",
    "station_id": "ka_blr_peenya",
    "anomaly_id": "anom_ka_blr_peenya_20251114T0200Z",
    "pollutant": "pm25",
    "operating_mode": "past_date",
    "anchor_ts": "2025-11-14T02:00:00Z",
    "window_start_ts": null,
    "window_end_ts": null
  }
  ```
  *(Validation Rules: If `anomaly_id` is provided and `anchor_ts` is omitted, `anchor_ts` defaults to `anomaly.peak_ts` [or `min(anomaly.peak_ts, as_of_ts)`]. In `past_date` mode, null `window_start_ts`/`window_end_ts` default to `anchor_ts - 48h` and `anchor_ts + 7d`. In `strict_replay` mode, `window_end_ts` is **forcibly overwritten** on the server to equal `anchor_ts` regardless of client input!)*
- **Response `202 Accepted` (`CreateInvestigationResponse`):**
  ```json
  {
    "investigation_id": "inv_9d71b240c8",
    "status": "running",
    "operating_mode": "past_date",
    "station_id": "ka_blr_peenya",
    "anchor_ts": "2025-11-14T02:00:00Z",
    "window_start_ts": "2025-11-12T02:00:00Z",
    "window_end_ts": "2025-11-21T02:00:00Z",
    "stream_url": "/api/investigations/inv_9d71b240c8/stream"
  }
  ```

#### 7. `GET /api/investigations/{investigation_id}`
- **Response `200 OK` (`InvestigationDetailResponse`):**
  ```json
  {
    "investigation_id": "inv_9d71b240c8",
    "region_id": "karnataka",
    "station_id": "ka_blr_peenya",
    "anomaly_id": "anom_ka_blr_peenya_20251114T0200Z",
    "pollutant": "pm25",
    "operating_mode": "past_date",
    "anchor_ts": "2025-11-14T02:00:00Z",
    "window_start_ts": "2025-11-12T02:00:00Z",
    "window_end_ts": "2025-11-21T02:00:00Z",
    "status": "completed",
    "lead_model_used": "gemini-4-neon",
    "lead_interaction_id": "v1_int_01JXYZ...",
    "provenance_tier": "agent_inferred",
    "pinned_precedent_id": "prec_inv_9d71b240c8",
    "hypothesis_scores": {},
    "pivots": [],
    "trace_events": [],
    "dossier": {},
    "error_message": null,
    "created_at": "2025-11-27T08:30:00Z",
    "completed_at": "2025-11-27T08:30:22Z"
  }
  ```

#### 8. `GET /api/investigations/{investigation_id}/stream`
- **Content-Type:** `text/event-stream` (`sse-starlette` `EventSourceResponse` with `Cache-Control: no-cache`, `X-Accel-Buffering: no`).
- **Reconnect / Late-Join Guarantee:** Replays all already-persisted `trace_events` for `investigation_id` in sequence order first, then streams live `asyncio.Queue` events if `status == "running"`, closing cleanly right after `dossier_ready` or `run_error`.

#### 9. `POST /api/investigations/{investigation_id}/pin`
- **Purpose:** Promotes an `agent_inferred` investigation and its linked `precedent_episodes` record to `provenance_tier = "curated"` (`FR-HIST-04`, `FR-UI-07`).
- **Request Body (`PinInvestigationRequest`, optional overrides):**
  ```json
  {
    "approximate_cause_title": null,
    "curator_note": "Verified against KSPCB regional notice"
  }
  ```
- **Response `200 OK` (`PinInvestigationResponse`):**
  ```json
  {
    "investigation_id": "inv_9d71b240c8",
    "precedent_id": "prec_inv_9d71b240c8",
    "provenance_tier": "curated",
    "updated_at": "2025-11-27T08:35:00Z"
  }
  ```

#### 10. `GET /api/investigations/{investigation_id}/export.md`
- **Purpose:** Downloads the complete citation-backed Markdown dossier (`FR-RPT-05`, `FR-UI-06`).
- **Headers:** `Content-Type: text/markdown; charset=utf-8`, `Content-Disposition: attachment; filename="karnataka_aq_dossier_{investigation_id}.md"`.

---

## 9. Exact SSE Event Protocol (`GET /api/investigations/{id}/stream`)

Every SSE frame uses named SSE `event:` matching `event_type`, sequential integer `id:`, and a JSON `data:` envelope:

```text
event: <event_type>
id: <seq>
data: {"seq": <int>, "event_type": "<event_type>", "investigation_id": "<str>", "ts": "<ISO-8601 UTC>", "payload": { ... }}
```

### Exact `payload` Schemas for the 7 SSE Event Types

1. **`run_started`:**
   ```json
   {
     "station_id": "ka_blr_peenya",
     "station_name": "Peenya",
     "city": "Bengaluru",
     "pollutant": "pm25",
     "operating_mode": "strict_replay",
     "anchor_ts": "2025-11-14T02:00:00Z",
     "window_start_ts": "2025-11-11T02:00:00Z",
     "window_end_ts": "2025-11-14T02:00:00Z",
     "lead_model": "gemini-4-neon"
   }
   ```
2. **`thinking_delta`:**
   ```json
   {
     "turn_index": 1,
     "delta_text": "Checking Peenya telemetry around 02:00 UTC first to rule out flatlining or PM2.5 > PM10 optical glitches before checking external sources...",
     "is_complete": false
   }
   ```
3. **`research_step`:**
   ```json
   {
     "step_id": "step_2",
     "phase": "spatial",
     "tool_name": "analyze_spatial_neighbors_and_wind",
     "status": "completed",
     "title": "Spatial & Upwind Station Check (Bengaluru Cluster)",
     "summary": "WNW wind (2.9 m/s from 292 deg). Sanegurava Halli (5.4 km) and Hebbal (8.9 km) remain normal (PM2.5 34-41 ug/m3), disconfirming a city-wide plume.",
     "language_scope": ["en", "kn"],
     "citations_found": 2,
     "temporal_dropped_count": 0,
     "metrics": {
       "nearest_active_km": 5.4,
       "is_sparse_district": false,
       "wind_speed_ms": 2.9,
       "wind_dir_deg": 292.0
     }
   }
   ```
   *(`phase` enum: `"measurement" | "spatial" | "precedent" | "corroboration_web" | "corroboration_notice_rss" | "corroboration_youtube" | "synthesis"`; `status` enum: `"started" | "completed" | "warning"`)*
4. **`hypothesis_scores`:**
   ```json
   {
     "checkpoint": "post_spatial",
     "dominant_hypothesis": "localized_upwind_source",
     "dominant_confidence": 0.91,
     "recommended_authority": "kspcb_industrial_inspectorate",
     "probabilities": {
       "sensor_fault": 0.03,
       "humidity_inversion_artifact": 0.08,
       "localized_upwind_source": 0.79,
       "regional_or_festival_plume": 0.06,
       "routine_diurnal_traffic": 0.04
     },
     "independent_support": {
       "sensor_fault": 0.04,
       "humidity_inversion_artifact": 0.22,
       "localized_upwind_source": 0.93,
       "regional_or_festival_plume": 0.08,
       "routine_diurnal_traffic": 0.11
     }
   }
   ```
5. **`direction_pivot`:**
   ```json
   {
     "pivot_id": "piv_1",
     "seq_ts": "2025-11-27T08:30:09Z",
     "checkpoint": "post_spatial",
     "from_hypothesis": "regional_or_festival_plume",
     "to_hypothesis": "localized_upwind_source",
     "trigger_source": "analyze_spatial_neighbors_and_wind",
     "rationale": "Nearby Bengaluru stations within 10 km (Sanegurava Halli 5.4 km, Hebbal 8.9 km) show normal PM2.5 (34-41 ug/m3) under steady WNW winds, ruling out a city-wide plume and redirecting search toward localized upwind industrial/waste-burn emissions in Peenya."
   }
   ```
6. **`dossier_ready`:**
   ```json
   {
     "investigation_id": "inv_9d71b240c8",
     "provenance_tier": "agent_inferred",
     "pinned_precedent_id": "prec_inv_9d71b240c8",
     "lead_interaction_id": "v1_int_01JXYZ...",
     "dossier": { "...full InvestigationDossier object..." }
   }
   ```
7. **`run_error`:**
   ```json
   {
     "code": "gemini_api_error",
     "message": "Human-readable error detail without exposing secrets",
     "recoverable": false
   }
   ```

---

## 10. Frontend Architecture (`frontend/src/`)

### 10.1 Responsive Dashboard Layout & Zero-Login UX (`NFR-SEC-02`, `NFR-PERF-01`)
- **Top Control Bar (`ModeToolbar.tsx`):**
  - Segmented pill switcher for **Live Mode (`live`)**, **Past-Date Research (`past_date`)**, and **Strict Replay `<= T` (`strict_replay`)** (`FR-UI-02`).
  - Station dropdown (grouped by `Core 2-3yr History` vs `District / Live Feed`), Quick Demo Scenario selector (4 one-click Golden Scenarios + Quiet Day view per `EX-07`), anchor UTC/IST date-time selector, and an expandable `[T - 48h, T + 7d]` window override control active in `past_date` mode.
  - Primary **"Run Autonomous Investigation"** button (`POST /api/investigations` -> attaches `useInvestigationStream`).
- **Left Column (`KarnatakaMap.tsx` + `TelemetryCharts.tsx`):**
  - **Map (`@vis.gl/react-google-maps`):** Displays all 36+ Karnataka stations color-coded by severity (`emerald` normal, `amber` moderate, `orange` high, `rose` extreme, `slate` sparse/missing), distinguishing `core` vs `live_sparse` markers. When a station or investigation is active, renders:
    1. An **upwind sector cone** (`google.maps.Polygon` spanning `wind_dir_deg ± 45°` out to `15 km`),
    2. **Neighbor polylines** color-coded by `spike_relationship` (`synchronous_spike` vs `clean_normal`) with distance/bearing tooltips, and
    3. An optional **"3D / Deck.gl Plume Pulse"** toggle (`@deck.gl/google-maps` `ScatterplotLayer` + `ArcLayer`).
    4. If `VITE_GOOGLE_MAPS_API_KEY` is blank in automated testing, renders a crisp interactive SVG geo-projected Karnataka station map with identical click/wind/neighbor interactions so tests and keyless local runs never blank-screen.
  - **Comparison Charts (`TelemetryCharts.tsx` via `Recharts`):**
    - Tab 1: `PM2.5` + `PM10` overlaid against the 2–3 year seasonal baseline band (`baseline_pm25_median ± baseline_pm25_iqr`) and prior-year seasonal reference line (`FR-UI-03`, `FR-HIST-01`).
    - Tab 2: Co-located gases (`NO2`, `SO2`, `CO`, `O3`) + meteorology (`rh_pct`, `blh_m`, `wind_speed_ms`) to inspect `BR-04` physics visually.
    - Tab 3: **Matched Historical Precedents & Casebook** showing approximate historical causes and distinct `Curated` (emerald shield badge) vs `Agent-Inferred` (sky badge) provenance tags (`FR-HIST-04`).
- **Right Column (`InvestigationTimeline.tsx` + `DossierView.tsx`):**
  - **Live Hypothesis Meter:** Real-time horizontal probability & confidence bars driven by `hypothesis_scores` SSE events.
  - **Live Thinking & Research Trace (`FR-UI-04`):** Streams `thinking_delta` summaries, `research_step` cards (highlighting `EN + KN` queries and `<= T` temporal filter counts), and prominent high-contrast **Direction Pivot (`direction_pivot`)** cards showing `from_hypothesis -> to_hypothesis` and trigger rationale.
  - **Citation-Backed Dossier (`DossierView.tsx`):**
    - Executive summary (`react-markdown` + `remark-gfm`), competing hypothesis matrix, **Unresolved Questions** warning panel (`FR-RPT-03`), **Recommended Reviewing Authority** routing card (`FR-RPT-04`), clickable inline source citations preserving Kannada/English titles & timestamps (`FR-UI-05`), **1-Click "Pin to Precedent Casebook"** button (`POST /api/investigations/{id}/pin`, `FR-UI-07`), **Download `.md`** link (`GET /api/investigations/{id}/export.md`), and **Export PDF** button (`window.print()`).

### 10.2 Kannada-Safe Print-to-PDF Specification (`frontend/index.html` & `frontend/src/index.css`)
- `frontend/index.html` loads Google Fonts `Inter` and `Noto Sans Kannada` (`wght@400;500;600;700`).
- `frontend/src/index.css` sets `--font-sans: 'Inter', 'Noto Sans Kannada', system-ui, sans-serif;` and includes `@media print` rules that hide interactive map/toolbar chrome, expand the full `DossierView` + Pivot History + Inline Citation URL table onto clean A4 pages (`break-inside: avoid`), and preserve clickable `href` links and Kannada script without glyph tofu (`FR-RPT-05`).

---

## 11. Data Seeding, BigQuery Pipeline & Cloud Run Deployment

### 11.1 Standalone Seed & Golden Scenarios (`scripts/seed_karnataka_data.py`)
Executed via `nix develop --command bash -c "cd backend && uv run python ../scripts/seed_karnataka_data.py"`:
1. Loads `config/regions/karnataka.json` (36+ stations).
2. Fetches gap-free hourly meteorology (`temperature_2m`, `relative_humidity_2m`, `wind_speed_10m`, `wind_direction_10m`, `precipitation`, `boundary_layer_height`) and air-quality series from Open-Meteo Archive / Air-Quality APIs + available OpenAQ S3 / CPCB live snapshots across a 2–3 year horizon for all `16` `core` stations and recent live windows for all `20+` `live_sparse` stations.
3. Computes station-specific hour-of-day + seasonal rolling medians & IQRs, runs `statistical.py` (`rolling_seasonal_mad`), and writes `data/parquet/telemetry.parquet` and `data/parquet/anomalies.parquet`.
4. Seeds **20 `curated` historical Karnataka precedents** into `data/casebook.db` (`precedent_episodes` with `provenance_tier='curated'`, zero YouTube API calls) plus **4 deterministic Golden Scenarios** in `anomalies.parquet` & `telemetry.parquet`:
   - **Scenario 1 (`anom_ka_blr_hebbal_sensor_fault`):** 8-hour flatlined `PM2.5` followed by `999.0 ug/m3` spike with `PM10 = 62.0 ug/m3` (`PM2.5 > PM10`), flat `NO2`/`CO`, clean neighbors (`AC-01`, `WF-02`, `EX-01`).
   - **Scenario 2 (`anom_ka_blr_peenya_20251114T0200Z`):** Localized Peenya industrial/waste-burn spike (`PM2.5 = 248.4`, `PM2.5/PM10 = 0.78`, elevated `CO` & `SO2`, steady WNW wind, clean upwind Bengaluru neighbors `< 10 km` away -> forces regional-to-local pivot per `AC-02`, `WF-01`).
   - **Scenario 3 (`anom_ka_blr_btm_diwali_plume`):** Multi-station synchronous Bengaluru festival plume with English + Kannada media/video coverage and post-incident `T + 12h` reporting to verify `past_date` `[T - 48h, T + 7d]` corroboration (`AC-03`, `AC-04`) vs `strict_replay` `<= T` isolation (`AC-05`, `WF-04`).
   - **Scenario 4 (`anom_ka_klb_dawn_mist_silent`):** Isolated Kalaburagi district station (`nearest_active_km > 110 km`) with `95% RH` calm dawn mist / zero external media coverage -> verifies `EX-02` sparse-neighbor rule, `EX-03` humidity screening, and `EX-05`/`AC-06` epistemic humility.

### 11.2 Optional Day-1 BigQuery Batch Pipeline (`scripts/gcp_bigquery_pipeline.py`)
When `GCP_PROJECT_ID` is configured during the 24-hour GCP window:
- Uploads `data/parquet/telemetry.parquet` to BigQuery dataset `karnataka_aq`, executes BigQuery `AI.DETECT_ANOMALIES` (TimesFM time-series foundation model) and `ML.SEASONALITY` across the 16 `core` stations, merges `anomaly_probability` (`detector_source = 'timesfm_bq'`) back into `data/parquet/anomalies.parquet` locally, so the artifact persists permanently in the repo even after the ephemeral GCP project expires (`NFR-PORT-01`).

### 11.3 Scale-to-Zero Cloud Run Deployment (`deploy/`)
- `deploy/Dockerfile` builds `frontend/dist` with Node 22, installs `backend` via `uv` + `yt-dlp` on `python:3.12-slim`, bundles `config/` and seeded `data/`, and serves both `/api/*` and SPA static assets from `backend/app/main.py` on `0.0.0.0:${PORT:-8080}`.
- `deploy/deploy_cloud_run.sh` deploys with `--allow-unauthenticated --min-instances 0 --max-instances 3 --cpu 2 --memory 2Gi --timeout 300`, ensuring zero idle billable cost, zero-login evaluator access (`NFR-SEC-02`), and unbuffered SSE streaming (`X-Accel-Buffering: no`).

---

## 12. Complete Requirement Traceability Matrix

| Requirement IDs | Architectural Module(s) & Verification Contract |
| :--- | :--- |
| `FR-REG-01`, `FR-REG-02` | `config/regions/karnataka.json` (36+ Karnataka stations across Bengaluru & districts, `core` vs `live_sparse` tiers, `languages: ["en","kn"]`, `authorities`, `regional_rss_feeds`), `backend/app/db/registry.py`, `GET /api/stations`. |
| `FR-DET-01`, `FR-DET-02`, `FR-DET-03` | `data/parquet/telemetry.parquet` & `anomalies.parquet`, `backend/app/db/duckdb_repo.py`, `backend/app/detection/statistical.py`, `scripts/gcp_bigquery_pipeline.py`, `GET /api/stations/{station_id}/timeseries`, `GET /api/anomalies`, `POST /api/investigations` (auto anomaly or manual user window). |
| `FR-MEAS-01`, `FR-MEAS-02`, `FR-MEAS-03`, `FR-MEAS-04`, `BR-01`, `BR-02`, `BR-04`, `EX-01`, `EX-03`, `AC-01` | `backend/app/detection/sanity.py`, `backend/app/tools/telemetry_tools.py` (`inspect_measurement_integrity` mandatory Stage 1 gate checking dropouts, flatlines, saturation, `PM2.5/PM10` ratio, gas co-movement, `RH >= 90%` mist, and diurnal/seasonal baseline `z_score`), `decision_scorer.py`, `test_measurement_and_spatial.py`. |
| `FR-SPAT-01`, `FR-SPAT-02`, `FR-SPAT-03`, `BR-03`, `EX-02`, `AC-02` | `backend/app/detection/spatial.py` (Haversine distance, bearing, `±45°` upwind sector alignment, Open-Meteo `wind_speed_ms`/`wind_dir_deg`/`blh_m`, `nearest_active_km > 50 km` sparse-station guardrail), `spatial_weather_tools.py`, `KarnatakaMap.tsx`. |
| `FR-HIST-01`, `FR-HIST-02`, `FR-HIST-03`, `FR-HIST-04`, `WF-03`, `EX-08`, `AC-03` | `telemetry.parquet` (2–3 yr core history), `SQLiteRepo` (`precedent_episodes` with `provenance_tier IN ('curated','agent_inferred')`), `precedent_tools.py` (top 1–2 uncataloged past-episode live research cap + `"Unattributed (Historical)"` fallback), `POST /api/investigations/{id}/pin`, `TelemetryCharts.tsx`, `DossierView.tsx`. |
| `FR-CORR-01`, `FR-CORR-02`, `FR-CORR-03`, `NFR-AUDIT-01`, `BR-06`, `AC-04` | `backend/app/agents/subagents.py` (`gemini-4-hydrogen` EN+KN parallel subagents), `web_news_tools.py` (Google CSE, GNews RSS, GDELT DOC 2.0, HTML date extraction, civic notices, live RSS), `youtube_tools.py` (`yt-dlp` / 1-unit `videos.list` + top-1 `<=240s` multimodal video), `CitationItem` inline provenance & approximate-cause framing. |
| `FR-AGNT-01`, `FR-AGNT-02`, `FR-AGNT-03`, `FR-AGNT-04`, `FR-AGNT-05` | `backend/app/agents/investigator.py` (`gemini-4-neon` `interactions.create(stream=True)` adaptive tool loop + `previous_interaction_id` persisted as `lead_interaction_id`), `decision_scorer.py` (`gemini-decision-1` `v1beta`), `DirectionPivotPayload` (`record_direction_pivot`), `InvestigationTimeline.tsx`. |
| `FR-RPT-01`, `FR-RPT-02`, `FR-RPT-03`, `FR-RPT-04`, `FR-RPT-05`, `BR-07`, `BR-08`, `EX-04`, `EX-05`, `EX-06`, `AC-06` | `InvestigationDossier` schema (`hypotheses`, `citations`, `unresolved_questions`, `tool_warnings`, `authority_recommendation`), `markdown_exporter.py` (`GET /api/investigations/{id}/export.md`), `frontend/src/index.css` (`@media print` + `Noto Sans Kannada` PDF). |
| `FR-MODE-01`, `FR-MODE-02`, `FR-MODE-03`, `NFR-AUDIT-02`, `BR-05`, `WF-04`, `EX-07`, `AC-05` | `backend/app/tools/temporal_gate.py` (`TemporalFence`: `live` unbounded, `past_date` `[T-48h, T+7d]` overrideable, `strict_replay` hard `<= T` with server-side `google_search` & live RSS disabled), `DuckDBRepo` (`ts <= max_ts`), `SQLiteRepo` (`episode_ts <= max_ts`), Quiet Air Day support (`EX-07`), `test_temporal_gate.py`. |
| `FR-UI-01`, `FR-UI-02`, `FR-UI-03`, `FR-UI-04`, `FR-UI-05`, `FR-UI-06`, `FR-UI-07`, `WF-01`, `WF-02`, `AC-07` | `ModeToolbar.tsx`, `KarnatakaMap.tsx`, `TelemetryCharts.tsx`, `InvestigationTimeline.tsx`, `DossierView.tsx`, `useInvestigationStream.ts`. |
| `NFR-PERF-01`, `NFR-PERF-02`, `NFR-PORT-01`, `NFR-EXT-01`, `NFR-REL-01`, `NFR-SEC-01`, `NFR-SEC-02` | DuckDB Parquet `<15ms` reads (`<3s` UI target), async `202 Accepted` + immediate `run_started` SSE (`<2s`), `flake.nix` + portable `scripts/seed_karnataka_data.py`, per-tool fault isolation (`tool_warnings`), `.env.example` secret hygiene, zero-login Cloud Run deploy (`deploy/`). |
