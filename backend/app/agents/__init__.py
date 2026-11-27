"""Gemini 4 Interactions & Decision 1 agentic forensics engine (`backend/app/agents/`)."""

from __future__ import annotations

from app.agents.decision_scorer import (
    DECISION_QUESTIONS,
    detect_score_pivot,
    score_deterministic_fallback,
    score_hypotheses_and_authority,
)
from app.agents.gemini_client import (
    GeminiClientBundle,
    build_gemini_clients,
    create_lead_interaction_turn,
    stream_lead_interaction_events,
)
from app.agents.investigator import run_autonomous_investigation
from app.agents.prompts import build_lead_system_instruction
from app.agents.subagents import run_parallel_corroboration_subagents

__all__ = [
    "DECISION_QUESTIONS",
    "GeminiClientBundle",
    "build_gemini_clients",
    "build_lead_system_instruction",
    "create_lead_interaction_turn",
    "detect_score_pivot",
    "run_autonomous_investigation",
    "run_parallel_corroboration_subagents",
    "score_deterministic_fallback",
    "score_hypotheses_and_authority",
    "stream_lead_interaction_events",
]
