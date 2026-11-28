# VayuDrishti (`ವಾಯುದೃಷ್ಟಿ`)

### Agentic Air Pollution Cause Investigator & Environmental Forensics Platform

[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](https://opensource.org/licenses/MIT)
[![Python: 3.12](https://img.shields.io/badge/Python-3.12-blue.svg)](https://www.python.org/)
[![FastAPI](https://img.shields.io/badge/FastAPI-0.115+-009688.svg)](https://fastapi.tiangolo.com/)
[![React: 19](https://img.shields.io/badge/React-19-61DAFB.svg)](https://react.dev/)
[![TypeScript: 5.x](https://img.shields.io/badge/TypeScript-5.x-3178C6.svg)](https://www.typescriptlang.org/)
[![Google Gemini API](https://img.shields.io/badge/Gemini_API-google--genai-8E75B2.svg)](https://ai.google.dev/)
[![Nix Flake](https://img.shields.io/badge/Nix-Flakes_Enabled-5277C3.svg)](https://nixos.wiki/wiki/Flakes)

---

## Overview

Conventional air quality monitors tell you **that** the air is polluted—emitting threshold alerts or turning a pin red on a map whenever $\text{PM}_{2.5}$ spikes. They leave environmental regulators, municipal cells, and civic researchers guessing **why** it occurred.

**VayuDrishti** is an agentic environmental forensics platform built for air-quality monitoring stations across Karnataka (42+ stations spanning Bengaluru, Mysuru, Hubballi-Dharwad, Mangaluru, and key industrial corridors). Acting as an autonomous environmental detective, VayuDrishti investigates anomaly episodes by:

1. **Validating Sensor & Telemetry Health:** Inspecting missing packets, repeated values, sensor saturation, and multi-pollutant ratios ($\text{PM}_{2.5}/\text{PM}_{10}$, $\text{NO}_2$, $\text{SO}_2$, $\text{CO}$) before attributing external blame.
2. **Spatial & Meteorological Triage:** Dynamically constructing 15 km upwind cones and comparing spatial neighbors to differentiate hyper-local emissions from broad regional inversions.
3. **Multilingual Regional Media Corroboration:** Autonomously searching and synthesizing open-source evidence across **English and Kannada (`ಕನ್ನಡ`)** news portals, blogs, YouTube broadcast summaries, civic notices, and RSS feeds.
4. **Adjudicating Competing Causes:** Progressively evaluating 5 competing hypotheses and executing visible pivots when intermediate findings rule out an explanation.
5. **Auditable Routing & Action Briefs:** Producing citation-backed dossiers (`[C1]`, `[C2]`, etc.) with explicit *Unresolved Questions* and direct routing cards to enforcement authorities (e.g., KSPCB, BBMP, Maintenance Cells).

---

## Key Features

- **3-Stage Progressive Forensic UI:**
  - **Stage 1 (Situational Map):** Spatial sensor network visualization with real-time status, 15 km upwind cones, neighbor links, and a 24-hour IST History Scrubber with **Strict Replay ($t \le T$)** temporal locking.
  - **Stage 2 (Live Investigation):** Real-time Server-Sent Events (SSE) streaming of agentic thinking turns, hypothesis scoring shifts, direction pivots, and bilingual sources consulted.
  - **Stage 3 (Final Action Brief):** Comprehensive executive summary, spike vs. seasonal baseline comparison, unverified open questions, cited evidence table, and authority dispatch card.
- **Multilingual Local Intelligence (`FR-CORR-03`):** First-class handling of local Kannada news media and official notifications alongside English sources, preserving original headlines and timestamps.
- **Curated Precedent Casebook:** 1-click pinning of landmark investigations to an internal precedent library to accelerate future anomaly matching.
- **Strict Temporal Integrity:** Fenced data access in replay mode guarantees zero lookahead bias when testing past events.
- **Multi-Jurisdiction Export:** Instant Markdown dossier export (`GET /api/investigations/{id}/export.md`) and styled print-ready PDF reporting.

---

## System Architecture

```
┌────────────────────────────────────────────────────────────────────────┐
│                        VayuDrishti Web Client                          │
│        (React 19 + TypeScript + Tailwind CSS v4 + Google Maps API)     │
└───────────────────────────────────┬────────────────────────────────────┘
                                    │ REST / SSE
┌───────────────────────────────────▼────────────────────────────────────┐
│                         FastAPI Backend Core                           │
│  ┌───────────────────────┐ ┌──────────────────────┐ ┌───────────────┐  │
│  │ Investigation Agent   │ │ Telemetry & Spatial  │ │ Multilingual  │  │
│  │ (Gemini 2.5 / 3.8 / 4)│ │ Analysis Engine      │ │ Media Crawler │  │
│  └───────────┬───────────┘ └──────────┬───────────┘ └───────┬───────┘  │
└──────────────┼────────────────────────┼─────────────────────┼──────────┘
               │                        │                     │
┌──────────────▼──────┐  ┌──────────────▼─────┐  ┌────────────▼──────────┐
│ Google Gemini API   │  │ Local SQLite /     │  │ External Feeds:       │
│ • Reasoning turns   │  │ DuckDB Datastores  │  │ • CPCB / OpenAQ       │
│ • Hypothesis rubric │  │ • Station readings │  │ • Google Custom Search│
│ • Calibrated scores │  │ • Precedent cases  │  │ • YouTube Data API    │
└─────────────────────┘  └────────────────────┘  └───────────────────────┘
```

---

## Project Structure

```
├── backend/                   # FastAPI backend service
│   ├── app/
│   │   ├── agents/            # Forensic investigator & subagents (Gemini)
│   │   ├── db/                # SQLite repository & station metadata registry
│   │   ├── tools/             # Telemetry, spatial, weather, news & YouTube tools
│   │   ├── main.py            # FastAPI endpoints & SSE streams
│   │   └── schemas.py         # Pydantic data schemas
│   ├── tests/                 # Backend test suite (pytest)
│   └── pyproject.toml         # Python project configuration (uv)
├── frontend/                  # React 19 single-page application
│   ├── src/
│   │   ├── components/        # Situational Map, Active Investigation, Final Brief
│   │   ├── api/               # Typed client wrappers for REST & SSE
│   │   └── types/             # TypeScript interfaces mirroring backend schemas
│   ├── package.json           # Node.js dependencies (Vite, Tailwind, Deck.gl)
│   └── vite.config.ts         # Vite build and proxy settings
├── config/
│   └── regions/               # Region specifications (Karnataka, Delhi)
├── data/                      # Local SQLite database & telemetry caches
├── deploy/                    # Dockerfile and GCP Cloud Run deploy script
├── docs/                      # Architectural specifications and requirements
├── scripts/                   # Data seeding and BigQuery pipelines
├── compose.yaml               # Container compose definition
└── flake.nix                  # Nix flake environment with pinned toolchain
```

---

## Getting Started

### Prerequisites

We recommend using [Nix](https://nixos.org/download.html) with Flakes for a hermetic, reproducible environment.

Alternatively, ensure you have:
- **Python:** 3.12+ (with `uv` installed)
- **Node.js:** 22+ (with `npm`)
- **SQLite:** 3.x

---

### Step 1: Environment Setup

If using Nix:
```bash
nix develop
```

Otherwise, configure `.env` by copying `.env.example`:
```bash
cp .env.example .env
```

Edit `.env` to supply required API keys:
```env
# Required: Gemini API Key
GEMINI_API_KEY=your_gemini_api_key_here

# Optional: Google Maps JavaScript API Key (for interactive spatial map)
GOOGLE_MAPS_API_KEY=your_maps_key_here

# Optional: Grounded Search & YouTube APIs
GOOGLE_CSE_API_KEY=
GOOGLE_CSE_CX=
YOUTUBE_API_KEY=
```

---

### Step 2: Database Initialization & Seeding

Populate the local SQLite store with Karnataka air-quality stations, historical incident baselines, and test anomalies:

```bash
uv run python scripts/seed_karnataka_data.py
```

---

### Step 3: Run the Application

#### 1. Backend Service
```bash
cd backend
uv run uvicorn app.main:app --reload --port 8080
```
The backend API and Swagger documentation will be available at:
- API Base: `http://localhost:8080`
- Interactive API Docs: `http://localhost:8080/docs`

#### 2. Frontend Development Server
In a new terminal:
```bash
cd frontend
npm install
npm run dev
```
The web dashboard will be accessible at `http://localhost:5173`.

---

### Step 4: Running with Containers

You can run the unified container stack via Podman or Docker:

> [!NOTE]
> On systemd-based Linux systems using Podman, run with `systemd-run`:
> ```bash
> systemd-run --user podman compose up --build
> ```

Or using Docker:
```bash
docker compose up --build
```

---

## Running Tests

### Backend Tests
```bash
cd backend
uv run pytest -v
```

### Frontend Tests
```bash
cd frontend
npm test
```

---

## Production Deployment to Google Cloud Run

An automated provisioning and deployment script is provided in `deploy/deploy_cloud_run.sh`. It automatically enables required GCP APIs, provisions scoped API keys, stores secrets in GCP Secret Manager, and deploys the containerized service to Cloud Run:

```bash
./deploy/deploy_cloud_run.sh --enable-apis --grant-secret-iam --auto-provision-keys
```

---

## License

This project is licensed under the MIT License. See [LICENSE](LICENSE) for details.
