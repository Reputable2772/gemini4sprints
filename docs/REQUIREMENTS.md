# System Requirements: Karnataka Air-Quality Anomaly Investigator

This document specifies **what** the system must do, traced to the product definition in [docs/PROJECT.md](./PROJECT.md). Every requirement, workflow, business rule, exceptional scenario, and acceptance criterion carries a unique identifier for traceability across design, implementation, and testing.

---

## 1. Requirement ID Conventions

| Prefix | Category |
| :--- | :--- |
| `FR-REG-*` | Station Registry & Regional Coverage |
| `FR-DET-*` | Telemetry Ingestion & Statistical Anomaly Detection |
| `FR-MEAS-*` | Measurement & Sensor Integrity Investigation |
| `FR-SPAT-*` | Spatial & Meteorological Expansion |
| `FR-HIST-*` | Historical Comparison & Past-Date Research |
| `FR-CORR-*` | Multi-Source External Corroboration |
| `FR-AGNT-*` | Agentic Hypothesis Management & Direction Pivoting |
| `FR-RPT-*` | Findings Report, Citations, Unresolved Questions & Authority Routing |
| `FR-MODE-*` | Operating Modes & Temporal Scoping |
| `FR-UI-*` | Interactive Map, Comparison & Investigation Interface |
| `NFR-*` | Non-Functional Requirements |
| `WF-*` | User Workflows |
| `BR-*` | Business & Domain Rules |
| `EX-*` | Exceptional & Edge-Case Scenarios |
| `AC-*` | Verifiable Acceptance Criteria |

---

## 2. Functional Requirements

### 2.1 Station Registry & Regional Coverage (`FR-REG`)

- **`FR-REG-01` — Karnataka Station Network:** The system shall maintain a metadata registry of air-quality monitoring stations across Karnataka (~35+ stations spanning Bengaluru, Mysuru, Mangaluru, Hubballi-Dharwad, Kalaburagi, and other monitored districts), including station ID, name, coordinates, city/district, zone type (e.g., industrial, traffic, residential, background), monitored pollutants, and responsible regional authority.
- **`FR-REG-02` — Region-Modular Onboarding:** Station definitions, regional languages (e.g., `Kannada` and `English` for Karnataka), regional media/RSS source lists, and authority routing mappings shall be structured by region identifier rather than hardcoded to a single city, enabling additional states/regions to be added in future sprints.

### 2.2 Telemetry Ingestion & Statistical Anomaly Detection (`FR-DET`)

- **`FR-DET-01` — Multi-Pollutant Time-Series Access:** The system shall ingest and query station time-series readings for `PM2.5` alongside available co-located parameters (`PM10`, `NO2`, `SO2`, `CO`, `O3`) for both current live windows and user-selected historical date ranges.
- **`FR-DET-02` — Statistical Anomaly Flagging:** A deterministic statistical monitoring module shall detect unusual pollutant increases against station-specific rolling, diurnal, and seasonal baselines, outputting anomaly metadata (station, pollutant, onset timestamp, peak timestamp, magnitude, baseline deviation score, and duration).
- **`FR-DET-03` — Manual Investigation Trigger:** Users shall be able to initiate a full investigation either on an automatically flagged anomaly or on any user-selected station and date/time window (live or historical).

### 2.3 Measurement & Sensor Integrity Investigation (`FR-MEAS`)

- **`FR-MEAS-01` — Telemetry Quality Checks:** Upon starting an investigation, the agent shall inspect the target station's series around the event window for missing values/dropouts, repeated/flatlined readings, abrupt single-sample vertical jumps, out-of-range saturation values, and sensor reporting status.
- **`FR-MEAS-02` — Multi-Pollutant Physical Plausibility:** The agent shall evaluate co-located pollutant behavior—specifically `PM2.5 / PM10` ratios (distinguishing fine combustion aerosols from coarse dust resuspension) and co-movement or flatlining of gases (`NO2`, `SO2`, `CO`)—to assess measurement plausibility and source class.
- **`FR-MEAS-03` — Meteorological Artifact Screening:** The agent shall check local relative humidity and weather conditions during the spike to test for hygroscopic/fog optical scattering artifacts or stagnant boundary-layer trapping.
- **`FR-MEAS-04` — Diurnal & Seasonal Baseline Check:** The agent shall compare the reading against the station's historical hour-of-day and day-of-week/seasonal norms to distinguish genuinely abnormal events from routine rush-hour or seasonal patterns.

### 2.4 Spatial & Meteorological Expansion (`FR-SPAT`)

- **`FR-SPAT-01` — Neighboring Station Comparison:** The agent shall query nearby monitoring stations within a configurable radius, recording inter-station distance, bearing relative to the target station, and whether neighboring stations exhibit synchronous, time-lagged, or absent spikes.
- **`FR-SPAT-02` — Wind & Weather Context:** The agent shall retrieve local meteorological data (wind speed, wind direction/upwind sector, temperature, relative humidity, precipitation, and atmospheric stagnation/inversion indicators) aligned to the anomaly timestamp.
- **`FR-SPAT-03` — Upwind vs. Downwind Alignment:** When wind speed is sufficient to establish directionality, the agent shall distinguish stations and potential emission zones located **upwind** of the target station from those located **downwind** or crosswind.

### 2.5 Historical Comparison & Past-Date Research (`FR-HIST`)

- **`FR-HIST-01` — Multi-Year Historical Time-Series Comparison:** The system shall maintain and query **2–3 years** of historical Karnataka station telemetry so users and the agent can compare an anomaly against prior days, same-season/festival windows in prior years, and past major spikes.
- **`FR-HIST-02` — Similar Past Episode Retrieval:** The agent shall search historical station records to identify past anomaly episodes with similar signatures (station/zone, pollutant ratios, time-of-day, season, and meteorological profile).
- **`FR-HIST-03` — Hybrid Precedent Backfill & Bounded Past-Date Research:** Major historical Karnataka anomalies shall be pre-indexed via batch research for fast precedent lookup; during an active investigation, live on-the-fly external research for *uncataloged* matching historical episodes shall be capped at the **top 1–2 matches** to bound latency, while **full multi-source research** shall run whenever a user directly selects a specific past date to investigate.
- **`FR-HIST-04` — Two-Tier Casebook Provenance & Pinning:** Newly completed investigations shall be persisted automatically with provenance status `Agent-Inferred`—kept distinct from batch-seeded or verified `Curated` precedents—and may be promoted to `Curated` status via an explicit **"Pin to Precedent Casebook"** user action.

### 2.6 Multi-Source External Corroboration (`FR-CORR`)

- **`FR-CORR-01` — Diverse Open-Source Evidence Search:** To test external hypotheses on either live events or past dates, the agent shall research corroborating evidence across:
  1. **News websites** (regional Karnataka/city and national coverage),
  2. **Blog posts** and local civic/environmental journalism portals,
  3. **YouTube news videos** (broadcast segments, titles/descriptions/transcripts or video context),
  4. **RSS feeds** (regional news, civic alerts, weather/environmental feeds),
  5. **Grounded Google Search** queries scoped by location and date window, and
  6. **Public complaints, local municipal/regulatory notices, inspection reports, and relevant industrial/land-use context** where publicly accessible.
- **`FR-CORR-02` — Spatio-Temporal Evidence Filtering:** Retrieved external items shall be evaluated for geographic relevance (proximity/upwind alignment to the station) and temporal relevance to the anomaly window before being counted as corroborating evidence.
- **`FR-CORR-03` — Multilingual Regional Media Research (`Kannada + English`):** The agent shall search and comprehend corroborating content in both **English and configured regional languages** (`Kannada` + `English` for Karnataka, extensible per region via `FR-REG-02`) across news websites, blog posts, YouTube news videos, RSS feeds, and web search—translating/synthesizing findings into the investigation report while preserving original source titles, timestamps, and links.

### 2.7 Agentic Hypothesis Management & Direction Pivoting (`FR-AGNT`)

- **`FR-AGNT-01` — Competing Hypothesis Tracking:** Rather than summarizing a single narrative, the agent shall maintain an explicit set of competing hypotheses (e.g., *Measurement / Sensor Fault*, *Meteorological / Humidity Artifact*, *Localized Upwind Point-Source Event*, *City-Wide / Regional Plume*, *Recurring Diurnal / Seasonal Traffic-Inversion*), updating the support status of each as evidence is gathered.
- **`FR-AGNT-02` — Adaptive Tool Selection:** The agent shall choose subsequent investigative actions dynamically based on prior tool outputs rather than executing a fixed, unconditional script.
- **`FR-AGNT-03` — Explicit Direction Change ("Pivot"):** When new evidence contradicts a leading hypothesis (for example, nearby and upwind stations remain normal, ruling out a regional plume; or telemetry checks reveal flatlined channels), the agent shall explicitly record a **direction change**, state why the prior path was downgraded, and redirect investigation toward the remaining plausible explanations.
- **`FR-AGNT-04` — Live Thinking & Research Process Trace:** Every step of the investigation—including the **agent's live thinking/reasoning summaries**, active research queries across sources, evidence returned, hypothesis updates, and direction pivots—shall be streamed in real time and persisted as a structured trace visible to the user.
- **`FR-AGNT-05` — Strictly Autonomous Run with Chat-Extensible State:** Investigations in the initial sprint shall execute strictly autonomously from trigger to final dossier without requiring mid-run prompts or interactive chat input, while persisting structured session/interaction identifiers so conversational follow-up chatting can be added cleanly in future sprints.

### 2.8 Investigation Findings, Citations & Authority Routing (`FR-RPT`)

- **`FR-RPT-01` — Evidence-Linked Report Generation:** At investigation completion, the system shall produce a structured report summarizing the anomaly, evaluated hypotheses, supporting and contradicting evidence for each explanation, and the most supported conclusion(s).
- **`FR-RPT-02` — Inline Source Citations:** Every factual assertion in the report shall link directly to its backing telemetry observation, weather record, historical episode, news article, blog post, YouTube video, RSS item, or public notice/report.
- **`FR-RPT-03` — Unresolved Questions Identification:** The report shall include a dedicated **Unresolved Questions** section listing missing data, unverified hypotheses, or field checks required to reach higher certainty.
- **`FR-RPT-04` — Appropriate Authority Recommendation:** Based on the investigation outcome and station metadata, the system shall recommend the appropriate reviewing authority (e.g., *Station Instrumentation & Maintenance Team*, *KSPCB Regional Office / Industrial Inspectorate*, *Municipal Solid-Waste / Ward Enforcement (BBMP / ULB)*, or *Public Health / Air-Quality Advisory Cell*) with a brief rationale.
- **`FR-RPT-05` — Dossier Export (`Markdown` & `PDF`):** The system shall support exporting any completed investigation dossier—preserving anomaly context, hypothesis evaluations, direction pivots, inline citations/URLs, unresolved questions, and authority routing—as both **Markdown (`.md`)** and **PDF (`.pdf`)** files for formal handoff.

### 2.9 Operating Modes & Temporal Scoping (`FR-MODE`)

- **`FR-MODE-01` — Live Monitoring Mode:** The system shall monitor and investigate current Karnataka telemetry and contemporary external sources.
- **`FR-MODE-02` — Retrospective Past-Date Research Mode:** Users shall be able to select any historical date/window; the agent shall retrieve historical telemetry/weather for that date and research external media/records within a bounded window defaulting to **`[T - 48 hours, T + 7 days]`** (with user override controls to widen or narrow) so contemporaneous and immediate follow-up reporting (e.g., next-day news, blogs, YouTube broadcasts, or KSPCB notices) can establish approximate historical causes.
- **`FR-MODE-03` — Strict Time-Travel Simulation Replay Mode:** Users shall be able to run a historical incident in strict as-of replay mode (`<= T`), where all telemetry, historical lookups, and external search/RSS/video queries are strictly cutoff at timestamp `T` to demonstrate real-time investigative behavior without lookahead leakage.

### 2.10 Interactive User Interface (`FR-UI`)

- **`FR-UI-01` — Karnataka Interactive Station Map:** The web UI shall render an interactive map of Karnataka stations color-coded by current/selected status and anomaly state, showing wind direction indicators and neighboring station relationships during an investigation.
- **`FR-UI-02` — Date, Mode & Window Controls:** The UI shall provide controls to switch between **Live Mode**, **Past-Date Research Mode**, and **Strict Replay Mode**, select stations/timestamps, and optionally widen or narrow the `[T - 48 hours, T + 7 days]` default search window when in Past-Date Research Mode.
- **`FR-UI-03` — Historical & Baseline Comparison View:** The UI shall display station time-series charts comparing the anomaly window against 2–3 year historical baselines, co-located pollutants, and matched past episodes alongside their approximate historical causes and provenance tier (`Curated` vs. `Agent-Inferred`).
- **`FR-UI-04` — Live Thinking, Research & Pivot Timeline:** The UI shall stream and render the agent's live thinking summaries and active multi-source research steps in real time, visually highlighting hypothesis updates and **Change Direction** events.
- **`FR-UI-05` — Citation-Backed Dossier View:** The UI shall display the structured findings report with clickable source citations, unresolved questions, and the recommended reviewing authority.
- **`FR-UI-06` — One-Click Dossier Export Controls:** The dossier view shall provide controls to download the completed investigation report as Markdown or PDF (`FR-RPT-05`).
- **`FR-UI-07` — Precedent Casebook Pinning Control:** The dossier view shall provide a 1-click **"Pin to Precedent Casebook"** action to promote an `Agent-Inferred` investigation into the `Curated` precedent tier (`FR-HIST-04`).

---

## 3. Non-Functional Requirements

- **`NFR-PERF-01` — UI & Telemetry Responsiveness:** Station map rendering, station switching, and historical time-series chart loading for a selected window shall complete within `3 seconds` under normal network conditions.
- **`NFR-PERF-02` — Streaming Investigation Feedback:** Because deep multi-source agentic investigations take multiple steps, the system shall surface incremental step/status updates to the UI within `2 seconds` of investigation start rather than blocking silently until completion.
- **`NFR-PORT-01` — Ephemeral GCP Portability:** Given the 24-hour GCP project constraint, all infrastructure definitions, data schemas, seed/backfill scripts, and exported historical precedent records shall be reproducible from the local repository so the project can be torn down, run locally, or redeployed to a fresh cloud project without data loss.
- **`NFR-EXT-01` — Reproducible Environment & Modular Codebase:** Project dependencies and toolchains shall be reproducibly declared, and backend modules (telemetry adapters, statistical detectors, media research tools, regional registries, agent loop) shall maintain clean interfaces to support future sprints.
- **`NFR-AUDIT-01` — Zero Uncited Attribution:** All external corroboration and historical cause claims surfaced in final reports must retain verifiable provenance metadata (source title, URL/identifier, publication/observation timestamp).
- **`NFR-AUDIT-02` — Deterministic Temporal Guardrails:** Temporal cutoffs in `FR-MODE-02` and `FR-MODE-03` shall be enforced programmatically in data/search tool wrappers, not solely via prompt instructions.
- **`NFR-REL-01` — Partial-Source Fault Tolerance:** Failure, rate-limiting, or timeout of any single external source (e.g., RSS feed, YouTube lookup, or one neighboring station) shall not crash the investigation; the agent shall log the unavailable source and incorporate that gap into **Unresolved Questions**.
- **`NFR-SEC-01` — Secret Hygiene & Advisory Safety:** API keys and cloud credentials shall never be exposed to backend logs or committed to version control (client-side keys such as map tokens shall remain environment-configured and domain-restrictable), and the system shall perform zero autonomous external write/enforcement actions.
- **`NFR-SEC-02` — Zero-Login Evaluator Access:** All map exploration, autonomous investigation triggers, past-date research, replay, casebook pinning, and export features shall be accessible without mandatory login barriers during evaluation.

---

## 4. User Workflows

### `WF-01` — Live Anomaly Triage & Authority Routing (Regulator / Regional Officer)
1. User opens the Karnataka station map in **Live Mode** and sees an active `PM2.5` anomaly flagged at a station (e.g., Peenya, Bengaluru).
2. User opens the anomaly; the system launches (or displays) the agentic investigation and streams step progress.
3. Agent validates measurement integrity (`FR-MEAS`), checks nearby Bengaluru stations and wind vectors (`FR-SPAT`), compares against Peenya's historical spikes and approximate past causes (`FR-HIST`), and searches regional news websites, blogs, YouTube news videos, RSS feeds, and web sources (`FR-CORR`).
4. Seeing nearby upwind stations clean, the agent pivots (`FR-AGNT-03`) from regional haze to localized upwind industrial/waste-burn investigation.
5. User reviews the cited findings report, inspects unresolved questions, uses the recommended authority routing (*KSPCB Regional Inspectorate / BBMP Ward Marshal*), and exports the Markdown or PDF dossier (`FR-RPT-05`) for handoff.

### `WF-02` — Probable Sensor / Measurement Artifact Isolation (Maintenance Engineer)
1. Statistical detector flags an abrupt `PM2.5` jump at a monitoring station.
2. Agent inspects measurement health (`FR-MEAS-01`–`03`) and discovers repeated flatlined values followed by a single-channel vertical jump while `PM10`, `NO2`, and `CO` remain unchanged (or detects `97%` relative humidity fog conditions with no combustion gas increase).
3. Agent checks nearby stations (`FR-SPAT-01`), confirms no regional corroboration, and **changes direction** (`FR-AGNT-03`) away from external pollution blame toward a probable measurement/optical artifact explanation.
4. Report highlights the telemetry anomaly evidence, avoids false industrial/public attribution, lists calibration checks under **Unresolved Questions**, and recommends the **Station Instrumentation & Maintenance Team**.

### `WF-03` — Arbitrary Past-Date Research & Historical Precedent Comparison (Analyst / Researcher)
1. User switches to **Past-Date Research Mode** (`FR-MODE-02`), selects a Karnataka station (e.g., Silk Board, Hebbal, Mysuru, or Kalaburagi) and a historical date range.
2. System displays the historical pollutant series, overlays seasonal baselines, and highlights detected historical anomalies (`FR-DET-02`, `FR-HIST-01`).
3. User triggers an investigation on a selected past spike (or asks to compare a current spike with past similar dates).
4. Agent actively researches archived news websites, blog posts, YouTube news videos, RSS archives, and grounded search within the bounded historical window around that past date (`FR-HIST-03`, `FR-CORR-01`), surfacing approximate historical causes with citations alongside any matching historical episodes.

### `WF-04` — Strict Time-Travel Incident Replay (`<= T` Audit / Demo Workflow)
1. User selects a known historical Karnataka pollution episode and enables **Strict Replay Mode** (`FR-MODE-03`) pinned to timestamp `T`.
2. System enforces a hard `<= T` filter across telemetry, historical precedent records, weather, and external media/search tools (`NFR-AUDIT-02`).
3. User watches the live hypothesis timeline as the agent investigates strictly with information available up to `T`, demonstrating genuine real-time reasoning and direction pivoting without post-incident hindsight.

---

## 5. Business & Domain Rules

- **`BR-01` (Detection != Attribution):** A statistical anomaly score alone shall never produce a root-cause label or authority escalation without executing at least measurement validation and spatial/contextual checks.
- **`BR-02` (Measurement-First Gate):** Measurement integrity checks (`FR-MEAS-01`–`03`) must always execute before external media/industrial blame is concluded. If hard telemetry corruption is confirmed (e.g., stuck sensor / impossible jump with flat co-pollutants) and nearby stations are normal, external culprit claims must be suppressed in favor of instrumentation review.
- **`BR-03` (Distance-Aware Spatial Disconfirmation & Pivot):**
  - If nearby stations within close urban proximity (e.g., `< 15 km` in Bengaluru) and particularly **upwind** stations show no corresponding increase, a *Regional Plume* hypothesis must be downgraded, triggering a mandatory pivot toward *Localized Point Source* vs. *Measurement Problem*.
  - Conversely, when the nearest operational station is far away (e.g., `> 50 km` in sparser Karnataka districts), absence of a spike at that distant station shall **not** rule out a city-scale event at the target station.
- **`BR-04` (Multi-Pollutant Physical Consistency):**
  - High `PM2.5 / PM10` ratio (typically `> 0.6`) with elevated `CO` or `NO2`/`SO2` supports combustion sources (biomass/waste burning, vehicular/DG exhaust, industrial boilers, firecrackers).
  - Low `PM2.5 / PM10` ratio (typically `< 0.4`) with low combustion gas movement supports coarse mechanical dust (construction, road resuspension, dry windblown dust).
  - Very high relative humidity (`>= 90%`) without combustion gas co-movement requires explicit evaluation of hygroscopic/fog optical sensor overestimation.
- **`BR-05` (Temporal Window Enforcement):**
  - **Live Mode:** Unbounded up to current time.
  - **Retrospective Past-Date Research Mode:** Telemetry centered on event timestamp `T`; external media/search bounded to **`[T - 48 hours, T + 7 days]`** by default (or the user-adjusted window in `FR-UI-02`) so contemporary and immediate post-event coverage is captured while excluding unrelated years/months.
  - **Strict Simulation Replay Mode:** Hard upper bound `<= T` across all data and external search tools.
- **`BR-06` (Mandatory Provenance & Approximate Cause Framing):** Every cited external event and every historical cause retrieved from media/records must carry source links and timestamps, and historical attributions inferred from secondary reporting must be labeled as **approximate / corroborated causes** rather than ground-truth legal proof.
- **`BR-07` (Epistemic Humility):** Whenever multiple hypotheses remain plausible or external corroboration is absent/contradictory, the report must present ranked competing explanations and populate **Unresolved Questions** rather than fabricating a single definitive answer.
- **`BR-08` (Authority Routing Alignment):** Recommended authority categories must align with the dominant supported hypothesis class:
  - *Probable Sensor / Telemetry Issue* -> Monitoring Network / Instrumentation Maintenance Team.
  - *Localized Open Burning / Construction Dust / Ward Nuisance* -> Local Municipal Body / Ward Environmental Cell (e.g., BBMP / ULB).
  - *Probable Industrial / Point-Source Compliance Event* -> KSPCB Regional Office / Environmental Inspectorate.
  - *Sustained City-Wide / Regional Episode* -> KSPCB + Public Health / Air-Quality Advisory Review.

---

## 6. Exceptional & Edge-Case Scenarios

| ID | Scenario | Required System Behavior |
| :--- | :--- | :--- |
| `EX-01` | **Stuck, Flatlined, or Impossible Sensor Reading** (e.g., exact identical float repeated for 8 hours, or sudden `999 ug/m3` spike for 1 interval while `PM10` < `PM2.5`) | Flag measurement anomaly in Step 2, downgrade ambient pollution hypotheses unless nearby stations independently spike, pivot to instrumentation fault check, and route to sensor maintenance (`BR-02`, `BR-08`). |
| `EX-02` | **Isolated District Station with No Close Neighbors** (e.g., station in Kalaburagi or coastal Karnataka where nearest active station is `> 80 km` away) | Record sparse spatial coverage explicitly; do not falsely dismiss a city-wide event based on distant stations (`BR-03`); increase reliance on local meteorology, historical station baselines, and local district news/RSS/YouTube sources; note spatial blind spot in **Unresolved Questions**. |
| `EX-03` | **High-Humidity / Morning Mist Optical Artifact** (`RH >= 90%`, calm dawn winds, sharp `PM2.5` rise without `NO2`/`CO`/`SO2` spike) | Elevate *Meteorological / Humidity Artifact* + *Boundary-Layer Trapping* hypotheses; caution against attributing spike to an industrial leak without independent corroboration (`BR-04`). |
| `EX-04` | **External Data or Media Source Outage / Timeout** (e.g., weather endpoint, RSS feed, or YouTube/search query fails or rate-limits) | Continue investigation using remaining available tools (`NFR-REL-01`), record failed lookup in the trace, and document the unchecked source in **Unresolved Questions**. |
| `EX-05` | **"Silent" Real Anomaly (Zero Media/Notice Coverage)** (valid sensor reading, localized spike confirmed, but zero news, blogs, YouTube videos, or public notices mention anything) | Do **not** hallucinate external events; report valid localized ambient anomaly based on sensor + meteorological + historical evidence, state explicitly that open-source corroboration returned no matches, list targeted physical inspection questions, and suggest local municipal/KSPCB review (`BR-06`, `BR-07`). |
| `EX-06` | **Conflicting Evidence Across Sources** (e.g., social/blog posts blame regional crop smoke, while upwind Karnataka stations are clean and wind blows from an industrial estate) | Present both supporting and contradicting evidence explicitly in the hypothesis table, explain why physical upwind telemetry contradicts the regional smoke claim, and highlight verification steps needed to resolve the conflict. |
| `EX-07` | **No Active Anomalies in Live Mode ("Quiet Air Day")** | Display healthy/normal status across the Karnataka map while allowing the user either to inspect any station's baseline manually (`FR-DET-03`) or switch seamlessly to **Past-Date Research** / **Strict Replay Mode** (`FR-MODE-02`, `FR-MODE-03`). |
| `EX-08` | **Historical Episode Lacks Pre-Cataloged Cause** | Trigger active past-date multi-source research (`FR-HIST-03`) across bounded historical news, blogs, YouTube videos, and RSS/search sources; if still inconclusive, label approximate cause as *Unattributed (Historical)* with physical signature tags (e.g., *Nocturnal High-PM2.5/PM10 Episode*). |

---

## 7. Verifiable Acceptance Criteria

- **`AC-01` (Measurement-First & Sensor Fault Pivot — traces to `FR-MEAS-01..03`, `FR-AGNT-03`, `BR-02`, `EX-01`):**
  - *Given* a station series containing a measurement fault signature (e.g., repeated flatlined readings, `PM2.5 > PM10` physical inconsistency, or single-point spike with flat co-pollutants and clean neighbors),
  - *When* an investigation runs,
  - *Then* the trace shows measurement checks running prior to external attribution, records an explicit pivot toward a measurement/sensor issue, refrains from blaming external sources, lists verification steps under **Unresolved Questions**, and recommends the **Station Instrumentation & Maintenance Team**.

- **`AC-02` (Spatial Expansion & Local vs. Regional Pivot — traces to `FR-SPAT-01..03`, `FR-AGNT-01..03`, `BR-03`):**
  - *Given* two contrasting spikes—one synchronous across multiple upwind/neighboring stations and one isolated to a single urban station while nearby upwind stations remain normal—
  - *When* the **same** agent investigates both cases without prompt changes,
  - *Then* it pursues a regional/meteorological trajectory for the first case and explicitly **changes direction** to localized upwind source vs. sensor investigation for the second case, reflecting inter-station distance (`EX-02`) appropriately.

- **`AC-03` (Historical Horizon, Hybrid Precedent Research & Provenance — traces to `FR-HIST-01..04`, `FR-MODE-02`, `FR-UI-02..03`, `FR-UI-07`, `WF-03`, `EX-08`):**
  - *Given* 2–3 years of Karnataka station history, a user-selected past date (or active anomaly precedent lookup), and the default `[T - 48 hours, T + 7 days]` research window,
  - *When* the investigation executes,
  - *Then* pre-indexed `Curated` precedents load immediately, live on-the-fly research of uncataloged historical matches during an active anomaly run caps at the top 1–2 episodes, direct past-date investigations run full multi-source research within the configured window, and newly saved runs carry `Agent-Inferred` provenance until explicitly pinned via **"Pin to Precedent Casebook"**.

- **`AC-04` (Multilingual Multi-Source Corroboration & Provenance — traces to `FR-CORR-01..03`, `FR-RPT-01..02`, `NFR-AUDIT-01`, `BR-06`):**
  - *Given* an anomaly window with relevant coverage across news websites, blog posts, YouTube news videos, RSS feeds, or public notices/search results in **English and/or Kannada**,
  - *When* the final report is produced,
  - *Then* corroborating items across source types and languages are retrieved, spatio-temporally filtered, synthesized clearly, and rendered with clickable original source links and timestamps—and zero external claims appear without a backing citation.

- **`AC-05` (Strict Replay Temporal Isolation — traces to `FR-MODE-03`, `NFR-AUDIT-02`, `BR-05`, `WF-04`):**
  - *Given* a historical incident replayed in **Strict Replay Mode** at cutoff timestamp `T` where post-incident news/videos exist at `T + 12 hours`,
  - *When* the investigation executes,
  - *Then* zero telemetry points, historical precedents, news articles, blog posts, RSS items, or YouTube videos dated `> T` are returned to the agent or cited in the output.

- **`AC-06` (Epistemic Humility on Silent / Ambiguous Events — traces to `FR-RPT-03..04`, `BR-07`, `EX-04`, `EX-05`, `EX-06`):**
  - *Given* a valid ambient spike with no external media/notice corroboration (or with partial tool failure),
  - *When* the investigation concludes,
  - *Then* the report does not invent a specific culprit, clearly states what external searches returned empty/failed, populates concrete **Unresolved Questions**, and suggests the appropriate reviewing authority based on physical/spatial evidence.

- **`AC-07` (Karnataka Coverage, Autonomous Live-Thinking UI, Zero-Login & Export — traces to `FR-REG-01..02`, `FR-AGNT-04..05`, `FR-RPT-05`, `FR-UI-01..07`, `NFR-PERF-01..02`, `NFR-PORT-01`, `NFR-SEC-02`):**
  - *Given* the running web application accessed with zero login wall,
  - *When* a user explores the map across Bengaluru and other Karnataka districts, switches between Live, Past-Date Research, and Strict Replay modes, triggers an autonomous investigation, watches the live stream, and exports the report,
  - *Then* stations, 2–3 year historical comparison charts, **live agent thinking summaries and active research steps**, direction pivots, cited findings, unresolved questions, casebook pinning controls, and authority recommendations all render interactively in the UI and export cleanly as both Markdown (`.md`) and PDF (`.pdf`) with citations preserved.
