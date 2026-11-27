"""Official ``google-genai >= 3.5.0`` client bundle and Neon -> Hydrogen fallback helpers.

Strictly adheres to ARCHITECTURE.md Section 6.1:
- Uses ONLY ``from google import genai`` (GA ``v1`` ``interactions.create`` + ``v1beta`` ``decisions.create``).
- NEVER uses deprecated ``google-generativeai``, ``generate_content``, ``gemini-2.x``/``1.5`` models,
  or forbidden sampling parameters (``temperature``, ``top_p``, ``top_k``, ``thinking_budget``).
- Automatically falls back from ``gemini-4-neon`` to ``gemini-4-hydrogen`` on Paid-tier / quota /
  availability errors (HTTP 403, 404, 429).
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Iterable
from dataclasses import dataclass
from typing import Any

from google import genai
from google.genai import errors as genai_errors

from app.config import Settings, get_settings

FORBIDDEN_GENERATION_KEYS = frozenset(
    {"temperature", "top_p", "top_k", "thinking_budget"}
)
FALLBACK_HTTP_CODES = frozenset({403, 404, 429})


@dataclass
class GeminiClientBundle:
    """Paired ``v1`` Interactions and ``v1beta`` Decisions SDK clients."""

    v1_client: Any
    v1beta_client: Any
    lead_model: str = "gemini-4-neon"
    fallback_model: str = "gemini-4-hydrogen"
    subagent_model: str = "gemini-4-hydrogen"
    decision_model: str = "gemini-decision-1"


def build_gemini_clients(settings: Settings | None = None) -> GeminiClientBundle | None:
    """Instantiate GA ``v1`` and ``v1beta`` ``genai.Client`` instances when ``GEMINI_API_KEY`` is set."""
    cfg = settings or get_settings()
    api_key = cfg.GEMINI_API_KEY.strip()
    if not api_key:
        return None

    v1_client = genai.Client(api_key=api_key)
    v1beta_client = genai.Client(
        api_key=api_key,
        http_options={"api_version": "v1beta"},
    )
    return GeminiClientBundle(
        v1_client=v1_client,
        v1beta_client=v1beta_client,
        lead_model=cfg.GEMINI_LEAD_MODEL,
        fallback_model=cfg.GEMINI_FALLBACK_MODEL,
        subagent_model=cfg.GEMINI_SUBAGENT_MODEL,
        decision_model=cfg.GEMINI_DECISION_MODEL,
    )


def sanitize_generation_config(config: dict[str, Any] | None) -> dict[str, Any]:
    """Enforce zero deprecated generation parameters for Gemini 4 Interactions calls."""
    if not config:
        return {}
    return {k: v for k, v in config.items() if k not in FORBIDDEN_GENERATION_KEYS}


def is_fallback_eligible_error(exc: BaseException) -> bool:
    """Return True when an exception represents a tier/quota/model-availability error."""
    if isinstance(exc, genai_errors.APIError):
        code = getattr(exc, "code", None) or getattr(exc, "status_code", None)
        if code in FALLBACK_HTTP_CODES:
            return True
    status_code = getattr(exc, "code", None) or getattr(exc, "status_code", None)
    if isinstance(status_code, int) and status_code in FALLBACK_HTTP_CODES:
        return True
    msg = str(exc).lower()
    return any(
        token in msg
        for token in ("403", "404", "429", "resource_exhausted", "paid tier", "quota")
    )


async def _iterate_sync_stream_async(stream_obj: Iterable[Any]) -> AsyncIterator[Any]:
    """Iterate a synchronous SDK SSE stream on a worker thread without blocking the event loop."""
    loop = asyncio.get_running_loop()
    queue: asyncio.Queue[tuple[str, Any]] = asyncio.Queue()

    def _Pump() -> None:
        try:
            for item in stream_obj:
                loop.call_soon_threadsafe(queue.put_nowait, ("item", item))
            loop.call_soon_threadsafe(queue.put_nowait, ("done", None))
        except BaseException as exc:  # noqa: BLE001
            loop.call_soon_threadsafe(queue.put_nowait, ("err", exc))

    pump_future = loop.run_in_executor(None, _Pump)
    try:
        while True:
            kind, payload = await queue.get()
            if kind == "item":
                yield payload
            elif kind == "done":
                break
            elif kind == "err":
                raise payload
    finally:
        await asyncio.shield(pump_future)


async def create_lead_interaction_turn(
    *,
    clients: GeminiClientBundle,
    preferred_model: str,
    input_payload: Any,
    system_instruction: str,
    tools: list[dict[str, Any]] | None = None,
    generation_config: dict[str, Any] | None = None,
    previous_interaction_id: str | None = None,
    response_format: dict[str, Any] | None = None,
    stream: bool = True,
) -> tuple[list[Any] | Any, str]:
    """Execute one stateful ``interactions.create`` turn with ``neon`` -> ``hydrogen`` fallback.

    Always re-specifies interaction-scoped ``system_instruction``, ``generation_config``, and
    ``tools`` across ``previous_interaction_id`` turns per Gemini 4 Interactions API rules.
    """
    clean_gen_cfg = sanitize_generation_config(generation_config)
    models_to_try = [preferred_model]
    if clients.fallback_model and clients.fallback_model != preferred_model:
        models_to_try.append(clients.fallback_model)

    last_exc: BaseException | None = None
    for idx, candidate_model in enumerate(models_to_try):
        kwargs: dict[str, Any] = {
            "model": candidate_model,
            "input": input_payload,
            "system_instruction": system_instruction,
            "generation_config": clean_gen_cfg,
            "stream": stream,
        }
        if tools is not None:
            kwargs["tools"] = tools
        if previous_interaction_id:
            kwargs["previous_interaction_id"] = previous_interaction_id
        if response_format is not None:
            kwargs["response_format"] = response_format

        try:
            if not stream:
                interaction = await asyncio.to_thread(
                    clients.v1_client.interactions.create,
                    **kwargs,
                )
                return interaction, candidate_model

            raw_stream = await asyncio.to_thread(
                clients.v1_client.interactions.create,
                **kwargs,
            )
            events: list[Any] = []
            if hasattr(raw_stream, "__aiter__"):
                async for ev in raw_stream:
                    events.append(ev)
            else:
                async for ev in _iterate_sync_stream_async(raw_stream):
                    events.append(ev)
            return events, candidate_model
        except BaseException as exc:
            last_exc = exc
            can_fallback = idx == 0 and len(models_to_try) > 1 and is_fallback_eligible_error(exc)
            if can_fallback:
                continue
            raise

    assert last_exc is not None
    raise last_exc


async def stream_lead_interaction_events(
    *,
    clients: GeminiClientBundle,
    preferred_model: str,
    input_payload: Any,
    system_instruction: str,
    tools: list[dict[str, Any]] | None = None,
    generation_config: dict[str, Any] | None = None,
    previous_interaction_id: str | None = None,
    response_format: dict[str, Any] | None = None,
) -> tuple[AsyncIterator[Any], str]:
    """Open a streaming ``interactions.create(..., stream=True)`` call with automatic model fallback."""
    clean_gen_cfg = sanitize_generation_config(generation_config)
    models_to_try = [preferred_model]
    if clients.fallback_model and clients.fallback_model != preferred_model:
        models_to_try.append(clients.fallback_model)

    last_exc: BaseException | None = None
    for idx, candidate_model in enumerate(models_to_try):
        kwargs: dict[str, Any] = {
            "model": candidate_model,
            "input": input_payload,
            "system_instruction": system_instruction,
            "generation_config": clean_gen_cfg,
            "stream": True,
        }
        if tools is not None:
            kwargs["tools"] = tools
        if previous_interaction_id:
            kwargs["previous_interaction_id"] = previous_interaction_id
        if response_format is not None:
            kwargs["response_format"] = response_format

        try:
            raw_stream = await asyncio.to_thread(
                clients.v1_client.interactions.create,
                **kwargs,
            )

            async def _gen(s: Any) -> AsyncIterator[Any]:
                if hasattr(s, "__aiter__"):
                    async for item in s:
                        yield item
                else:
                    async for item in _iterate_sync_stream_async(s):
                        yield item

            # Peek first event so HTTP 403/404/429 raised on stream open triggers fallback cleanly
            aiter = _gen(raw_stream).__aiter__()
            first_event = await aiter.__anext__()

            async def _chained(first: Any, rest: AsyncIterator[Any]) -> AsyncIterator[Any]:
                yield first
                async for item in rest:
                    yield item

            return _chained(first_event, aiter), candidate_model
        except StopAsyncIteration:

            async def _empty() -> AsyncIterator[Any]:
                if False:
                    yield None

            return _empty(), candidate_model
        except BaseException as exc:
            last_exc = exc
            can_fallback = idx == 0 and len(models_to_try) > 1 and is_fallback_eligible_error(exc)
            if can_fallback:
                continue
            raise

    assert last_exc is not None
    raise last_exc
