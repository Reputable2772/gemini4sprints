# Product Definition: Karnataka Air-Quality Anomaly Investigator

## 1. Product Overview

**Karnataka Air-Quality Anomaly Investigator** is an agentic environmental forensics application starting with air-quality monitoring stations across Karnataka (~35+ stations spanning Bengaluru, Mysuru, Mangaluru, Hubballi-Dharwad, Kalaburagi, and other districts), and structured so additional cities, states, and regions can be onboarded over subsequent sprints.

Rather than stopping at threshold alerts or statistical outlier flags, the system investigates **why** an unusual pollution reading occurred (on either live feeds or selected past dates), **whether** the measurement itself is trustworthy, **how** it compares to historical patterns and approximate past causes, and **what** corroborating evidence supports or falsifies each competing explanation—producing an auditable, citation-backed investigation dossier for human review.

---

## 2. Problem Statement

Conventional air-quality platforms solve **detection**, not **investigation**:

1. **Alerts without explanation:** A statistical monitor can flag an abrupt $\text{PM}_{2.5}$ spike, but a raw alert cannot distinguish a localized waste fire, an industrial plume, a city-wide festival/traffic inversion event, or an optical sensor glitch caused by 95% morning humidity.
2. **Fragmented manual triage:** Validating a single live or historical anomaly requires cross-referencing raw multi-pollutant telemetry, sensor health indicators, wind vectors, nearby station readings, historical precedents, news websites, local broadcasts/videos, blogs, RSS feeds, and regulatory notices across disconnected sources.
3. **High cost of both false positives and slow response:**
   - Treating instrumentation errors or meteorological artifacts as real pollution emergencies wastes inspector bandwidth and erodes public trust.
   - Conversely, slow manual investigation delays targeted field action on genuine localized emissions.
4. **Rigid pipelines fail on real-world anomalies:** A fixed, linear summarization script runs the same steps regardless of what intermediate data shows. Real investigation requires **changing direction** when evidence contradicts an initial hypothesis (for example, pivoting from a regional plume hypothesis to a hyper-local emission vs. sensor-fault investigation when upwind and neighboring stations remain clean).

---

## 3. Target Users

| User Group | Primary Need | Key Decision Supported |
| :--- | :--- | :--- |
| **Environmental Regulators & Regional Officers** (e.g., KSPCB / CPCB officers, municipal environmental cells such as BBMP) | Rapid, evidence-backed triage of pollution spikes across monitored stations | Decide whether to dispatch a local site inspector, escalate to industrial compliance, issue a public advisory, or hold pending verification |
| **Monitoring Network & Sensor Maintenance Teams** | Early separation of probable sensor / telemetry faults from true ambient events | Prioritize station inspection, calibration checks, or inlet maintenance before faulty readings propagate |
| **Environmental Analysts & Civic Researchers** | Deep investigation of both live and historical episodes, seasonal baselines, and precedent causes | Research past anomaly dates, compare active spikes against historical episodes and approximate causes, and identify unresolved evidentiary gaps |

---

## 4. Objectives

1. **Demonstrate genuine investigative agency over static detection:** Formulate competing hypotheses upon anomaly detection, select verification steps dynamically, and visibly pivot investigative direction when intermediate checks rule out an explanation.
2. **Validate the measurement before attributing external blame:** Inspect missing values, flatlined/repeated readings, single-channel jumps, multi-pollutant ratios (e.g., $\text{PM}_{2.5}/\text{PM}_{10}$, co-located gases), and meteorological conditions before searching for external culprits.
3. **Ground investigations in historical precedent and active past-date research:** Allow users and the agent to investigate **past dates as well as live events**—comparing anomalies against historical station baselines and similar past spike signatures while actively researching historical dates to uncover, verify, and compare approximate historical causes.
4. **Corroborate across diverse open-source media and records:** Cross-check spatial station neighbors and weather/wind conditions alongside evidence researched from **news websites, blog posts, YouTube news videos, RSS feeds, grounded Google Search, public complaints, local notices, inspection reports, and other relevant public/industrial sources** (for both current and historical dates).
5. **Produce auditable, epistemically honest findings:** Generate an evidence-linked report that explicitly separates supported findings from unresolved questions and recommends the appropriate reviewing authority.
6. **Operate reliably across live monitoring and historical date workflows:** Support live Karnataka monitoring alongside historical date investigation and time-travel replay.

---

## 5. Constraints

- **Single-Day Hackathon Sprint + Multi-Sprint Extensibility:** Initial delivery must be achievable within a single-day sprint while maintaining modular regional boundaries, clean data contracts, and reproducible setup so subsequent sprints can add new geographies, data sources, or agent capabilities without rewrites.
- **One-Day Ephemeral GCP Window:** Full Google Cloud project resources are available for a 24-hour window; code, schemas, infrastructure setup, and curated historical datasets must remain portable and reproducible outside ephemeral cloud state.
- **Date-Scoped Research & Temporal Integrity:**
  - When simulating a real-time incident replay as-of timestamp $T$, telemetry and live-simulation queries are bounded to $\le T$ to prevent lookahead bias.
  - When actively researching past dates or attributing approximate historical causes for historical spikes, queries are scoped to a bounded date window around the historical episode so contemporary and immediate follow-up reporting (news articles, blogs, YouTube news segments, notices) from that period can be retrieved accurately without mixing in unrelated modern events.
- **Uneven Public Data & Unlabeled Raw History:** Public monitoring networks exhibit uneven station density, intermittent telemetry gaps, and raw historical series without pre-existing "root cause" labels—requiring active multi-source historical research to infer approximate causes.
- **Human-in-the-Loop Governance:** The system operates strictly as decision-support; uncertain or conflicting evidence must surface as open questions rather than fabricated certainty.

---

## 6. Scope (Initial Sprint)

- **Geographic Coverage:** Karnataka-wide monitoring network (~35+ stations across Bengaluru, Mysuru, Mangaluru, Hubballi-Dharwad, Kalaburagi, and other monitored districts).
- **End-to-End Investigative Loop (Live & Past Dates):**
  1. **Detect:** Statistical anomaly detection over station pollutant series (live stream or selected historical window).
  2. **Investigate Measurement:** Sensor/telemetry sanity checks (missing values, repeated readings, multi-pollutant plausibility, historical diurnal/seasonal baselines).
  3. **Expand Spatially & Meteorologically:** Nearby/upwind station comparison and local weather data (wind speed/direction, humidity, temperature/inversion indicators).
  4. **Historical Comparison & Past-Date Research:** Visual and programmatic comparison against historical station data and matching past anomaly episodes, backed by active historical research on past dates to determine and compare approximate historical causes.
  5. **Corroborate Externally:** Multi-source research across **news websites, blog posts, YouTube news videos, RSS feeds, grounded Google Search, public complaints, local notices, inspection reports, and other relevant public/industrial records**—executed for both current events and past dates.
  6. **Pivot & Conclude:** Hypothesis re-evaluation ("change direction") when spatial or sensor evidence diverges, culminating in an evidence-linked report, unresolved questions, and authority routing recommendation.
- **Operating Modes & Execution Model:**
  - **Strictly Autonomous Runs with Live Thinking & Research Visibility:** Investigations execute end-to-end autonomously while streaming the agent's live thinking process, active source research, hypothesis updates, and direction pivots in real time (while keeping session state structured for conversational follow-up in future sprints).
  - **Live Mode:** Continuous/on-demand monitoring and investigation of current Karnataka air-quality feeds (zero-login access for evaluators).
  - **Historical Investigation & Replay Mode:** Backed by **2–3 years** of Karnataka station history and a two-tier precedent casebook (`Curated` vs. `Agent-Inferred`), supporting both retrospective past-date research (default `[T - 48 hours, T + 7 days]`, adjustable) and strict `<= T` time-travel replay.
- **Application Stack Surface:** Python backend powering data ingestion, statistical detection, hybrid historical precedent indexing/retrieval, multilingual (`Kannada + English`) multi-source agentic research, and Markdown/PDF dossier export; React/TypeScript web frontend providing an interactive station map, historical comparison views, live thinking/research/pivot trace, casebook pinning, and cited investigation reports.

---

## 7. Future Goals (Subsequent Sprints)

- **Interactive Conversational Follow-Up & Hypothesis Steering:** Allow users to chat with a completed or active investigation session to challenge hypotheses, ask follow-up questions, and trigger targeted additional checks.
- **Geographic Expansion Beyond Karnataka:** Incrementally onboard additional Indian cities/states (pan-India CPCB/SPCB networks) and international regions as time allows—plugging in region-specific station registries, configured regional languages, local news/RSS/YouTube/blog sources, and local regulatory authority mappings on top of the same core engine.
- **Expanded Regional Source Connectors:** Deeper regional document corpora (e.g., state pollution board consent/inspection archives, municipal grievance portals) as new regions are added.

---

## 8. Non-Goals (Out of Scope)

- **Full physics-based atmospheric dispersion / chemical transport modeling** (e.g., WRF-Chem / AERMOD simulation) or training bespoke meteorological foundation models from scratch.
- **Autonomous enforcement, automated legal notices, or unreviewed public emergency broadcasts**—routing recommendations are advisory outputs for human authorities.
- **Direct IoT hardware integration, edge firmware deployment, or remote physical sensor calibration.**
- **Forcing a single definitive root cause when evidence is lacking**—identifying what *cannot* yet be proven is an explicit product feature, not a defect.
