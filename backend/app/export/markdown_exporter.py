"""Citation-preserved Markdown (`.md`) dossier exporter (`FR-RPT-05`, `FR-CORR-03`, `BR-06`)."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from app.schemas import (
    HYPOTHESIS_LABELS,
    InvestigationDetailResponse,
    InvestigationDossier,
    StationMetadata,
)


def _fmt_num(val: Any, suffix: str = "", digits: int = 2) -> str:
    if val is None:
        return "N/A"
    try:
        return f"{float(val):.{digits}f}{suffix}"
    except (TypeError, ValueError):
        return str(val)


def render_investigation_markdown(
    investigation: Mapping[str, Any] | InvestigationDetailResponse,
    station: StationMetadata | None = None,
) -> str:
    """Render a completed investigation record into a formal citation-backed Markdown dossier."""
    inv = (
        investigation.model_dump(mode="json")
        if isinstance(investigation, InvestigationDetailResponse)
        else dict(investigation)
    )
    raw_dossier = inv.get("dossier")
    if raw_dossier is None:
        raise ValueError(
            f"Investigation '{inv.get('investigation_id')}' does not have a completed dossier yet."
        )

    dossier = (
        raw_dossier
        if isinstance(raw_dossier, InvestigationDossier)
        else InvestigationDossier.model_validate(raw_dossier)
    )

    station_label = (
        f"{station.name} (`{station.station_id}`), {station.city}, {station.district} ({station.zone_type}, `{station.tier}`)"
        if station is not None
        else f"`{inv['station_id']}`"
    )
    dominant_label = HYPOTHESIS_LABELS.get(dossier.dominant_hypothesis, dossier.dominant_hypothesis)

    lines: list[str] = [
        "# Karnataka Air-Quality Anomaly Investigation Dossier",
        "",
        f"> **Headline Conclusion:** {dossier.headline_conclusion}",
        "",
        "## 1. Incident & Temporal Scope Metadata",
        "",
        "| Field | Value |",
        "| :--- | :--- |",
        f"| **Investigation ID** | `{inv['investigation_id']}` |",
        f"| **Station** | {station_label} |",
        f"| **Pollutant** | `{str(inv.get('pollutant', 'pm25')).upper()}` |",
        f"| **Operating Mode** | `{inv['operating_mode']}` |",
        f"| **Anchor Timestamp (`T`)** | `{inv['anchor_ts']}` |",
        f"| **Evidence Temporal Fence** | `{inv['window_start_ts']}` to `{inv['window_end_ts']}` |",
        f"| **Dominant Hypothesis** | **{dominant_label}** (`{dossier.dominant_hypothesis}`) |",
        f"| **Certainty Level** | `{dossier.certainty_level}` |",
        f"| **Casebook Provenance Tier** | `{inv.get('provenance_tier', 'agent_inferred')}` |",
        f"| **Lead Model** | `{inv.get('lead_model_used', 'gemini-4-neon')}` |",
    ]
    if inv.get("lead_interaction_id"):
        lines.append(f"| **Gemini Interaction ID** | `{inv['lead_interaction_id']}` |")
    if inv.get("pinned_precedent_id"):
        lines.append(f"| **Linked Precedent ID** | `{inv['pinned_precedent_id']}` |")

    # Section 2: Executive Summary
    lines.extend(
        [
            "",
            "## 2. Executive Summary",
            "",
            dossier.executive_summary_markdown.strip(),
        ]
    )

    # Section 3: Measurement & Spatial Diagnostics
    meas = dossier.measurement_summary or {}
    spat = dossier.spatial_summary or {}
    lines.extend(
        [
            "",
            "## 3. Measurement Integrity & Spatial-Meteorological Context",
            "",
            "### 3.1 Stage-1 Sensor & Multi-Pollutant Physics (`BR-02`, `BR-04`)",
            f"- **Sensor Status:** `{meas.get('sensor_status', 'ok')}`",
            f"- **PM2.5 / PM10 Ratio:** {_fmt_num(meas.get('pm25_pm10_ratio'))}",
            f"- **Flatline Streak:** `{meas.get('flatline_hours', 0)} hours`",
            f"- **Diurnal/Seasonal Z-Score:** {_fmt_num(meas.get('z_score'))}",
            f"- **Quality / Artifact Flags:** {', '.join(f'`{f}`' for f in (meas.get('flags') or [])) or 'None'}",
            "",
            "### 3.2 Wind, Boundary Layer & Regional Network Alignment (`BR-03`, `EX-02`)",
            f"- **Wind Vector:** {_fmt_num(spat.get('wind_speed_ms'), ' m/s', 1)} from {_fmt_num(spat.get('wind_dir_deg'), ' deg', 0)}",
            f"- **Relative Humidity (`RH`):** {_fmt_num(spat.get('rh_pct') if spat.get('rh_pct') is not None else meas.get('rh_pct'), '%', 1)}",
            f"- **Boundary Layer Height (`BLH`):** {_fmt_num(spat.get('blh_m') if spat.get('blh_m') is not None else meas.get('blh_m'), ' m', 0)}",
            f"- **Nearest Active Station:** {_fmt_num(spat.get('nearest_active_km'), ' km', 1)} (`is_sparse_district={bool(spat.get('is_sparse_district', False))}`)",
        ]
    )

    neighbors = spat.get("neighbors") or []
    if neighbors:
        lines.extend(
            [
                "",
                "| Neighbor Station | City | Distance | Bearing | Wind Sector | PM2.5 (`ug/m3`) | Relationship |",
                "| :--- | :--- | :--- | :--- | :--- | :--- | :--- |",
            ]
        )
        for n in neighbors[:10]:
            n_dict = n if isinstance(n, Mapping) else n.model_dump(mode="json")
            lines.append(
                f"| {n_dict.get('name', n_dict.get('station_id'))} | {n_dict.get('city', '')} | "
                f"{_fmt_num(n_dict.get('distance_km'), ' km', 1)} | "
                f"{_fmt_num(n_dict.get('bearing_deg'), ' deg', 0)} | "
                f"`{n_dict.get('sector_alignment', 'N/A')}` | "
                f"{_fmt_num(n_dict.get('pm25_at_anchor'), '', 1)} | "
                f"`{n_dict.get('spike_relationship', 'no_data')}` |"
            )

    # Section 4: Competing Hypotheses Matrix
    lines.extend(
        [
            "",
            "## 4. Competing Hypotheses Evaluation (`gemini-decision-1`)",
            "",
            "| Hypothesis | Status | Probability | Independent Support | Citations |",
            "| :--- | :--- | :--- | :--- | :--- |",
        ]
    )
    for hyp in dossier.hypotheses:
        cites = ", ".join(f"[{cid}]" for cid in hyp.citation_ids) or "—"
        lines.append(
            f"| **{hyp.label}** (`{hyp.hypothesis_id}`) | `{hyp.status}` | "
            f"{hyp.probability * 100:.1f}% | {hyp.independent_support * 100:.1f}% | {cites} |"
        )

    for hyp in dossier.hypotheses:
        lines.extend(["", f"### {hyp.label} (`{hyp.status}` — {hyp.probability * 100:.1f}%)"])
        if hyp.supporting_evidence:
            lines.append("- **Supporting Evidence:**")
            for item in hyp.supporting_evidence:
                lines.append(f"  - {item}")
        if hyp.contradicting_evidence:
            lines.append("- **Contradicting Evidence:**")
            for item in hyp.contradicting_evidence:
                lines.append(f"  - {item}")

    # Section 5: Investigative Direction Pivots
    pivots = list(dossier.direction_pivots)
    if not pivots and inv.get("pivots"):
        pivots_raw = inv["pivots"]
        from app.schemas import DirectionPivotPayload

        pivots = [DirectionPivotPayload.model_validate(p) for p in pivots_raw]

    lines.extend(["", "## 5. Investigative Direction Pivots (`FR-AGNT-03`)", ""])
    if pivots:
        for p in pivots:
            lines.extend(
                [
                    (
                        f"- **`{p.pivot_id}` (`{p.checkpoint}` at `{p.seq_ts}`):** "
                        f"`{p.from_hypothesis}` -> **`{p.to_hypothesis}`** *(trigger: `{p.trigger_source}`)*"
                    ),
                    f"  - Rationale: {p.rationale}",
                ]
            )
    else:
        lines.append("- No trajectory reversal was triggered during this run.")

    # Section 6: Matched Historical Precedents
    if dossier.matched_precedents:
        lines.extend(["", "## 6. Matched Historical Precedents (`FR-HIST-02`, `BR-06`)", ""])
        for prec in dossier.matched_precedents:
            p_title = prec.get("approximate_cause_title", "Historical Episode")
            p_ts = prec.get("episode_ts", "N/A")
            p_tier = prec.get("provenance_tier", "curated")
            p_peak = _fmt_num(prec.get("peak_value"), " ug/m3", 1)
            p_sum = prec.get("approximate_cause_summary", "")
            lines.append(f"- **{p_title}** (`{p_ts}`, peak `{p_peak}`, tier: `{p_tier}`): {p_sum}")

    # Section 7: Unresolved Questions & Tool Warnings
    lines.extend(["", "## 7. Unresolved Questions & Verification Gaps (`FR-RPT-03`, `BR-07`)", ""])
    if dossier.unresolved_questions:
        for q in dossier.unresolved_questions:
            lines.append(f"- [ ] {q}")
    else:
        lines.append("- None identified.")

    if dossier.tool_warnings:
        lines.extend(["", "### External Source / Tool Warnings (`NFR-REL-01`)", ""])
        for warn in dossier.tool_warnings:
            lines.append(f"- {warn}")

    # Section 8: Recommended Reviewing Authority
    auth = dossier.authority_recommendation
    lines.extend(
        [
            "",
            "## 8. Recommended Reviewing Authority (`FR-RPT-04`, `BR-08`)",
            "",
            f"- **Authority:** **{auth.authority_title}** (`{auth.authority_id}`)",
            f"- **Routing Confidence:** {auth.confidence * 100:.1f}%",
            f"- **Rationale:** {auth.rationale}",
        ]
    )
    if auth.recommended_actions:
        lines.append("- **Recommended Human-in-the-Loop Actions:**")
        for action in auth.recommended_actions:
            lines.append(f"  1. {action}")

    # Section 9: Verifiable Source Citations (Preserving Kannada & English Titles)
    lines.extend(
        [
            "",
            "## 9. Verifiable Source Citations (`FR-RPT-02`, `FR-CORR-03`, `NFR-AUDIT-01`)",
            "",
        ]
    )
    if dossier.citations:
        for c in dossier.citations:
            rel_clause = f" — *{c.spatial_relevance}*" if c.spatial_relevance else ""
            lines.extend(
                [
                    (
                        f"- **[{c.citation_id}]** [{c.title}]({c.url}) "
                        f"(`{c.source_type}`, lang: `{c.language}`, timestamp: `{c.published_at}`){rel_clause}"
                    ),
                    f"  > {c.snippet}",
                ]
            )
    else:
        lines.append("- No external or internal citation records attached.")

    lines.extend(
        [
            "",
            "---",
            (
                "*Advisory Note (`BR-06`, `NFR-SEC-01`): Secondary media and historical precedent attributions "
                "are presented as corroborated approximate causes to assist KSPCB / municipal human review and "
                "do not constitute automated legal enforcement.*"
            ),
            "",
        ]
    )

    return "\n".join(lines)
