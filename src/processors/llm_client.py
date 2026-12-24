"""Google Gemini API wrapper supporting auto model discovery, JSON output, and Vision."""

from __future__ import annotations

import json
import os
import random
import re
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from google import genai
from google.genai import types

from src.utils.logger import get_logger

logger = get_logger(__name__)

class BudgetExceeded(RuntimeError):
    """Raised when one run made more Gemini calls than GEMINI_MAX_CALLS allows."""


class SearchUnavailable(RuntimeError):
    """Raised when Google Search grounding is refused (not offered to this key, or quota used up)."""


# Per-process usage counters (one workflow run = one process), shared by every client.
USAGE: Dict[str, int] = {"calls": 0, "input_tokens": 0, "output_tokens": 0}


def _max_calls() -> int:
    try:
        return max(1, int(os.getenv("GEMINI_MAX_CALLS", "90")))
    except ValueError:
        return 90


def _error_code(exc: Exception) -> Optional[int]:
    """HTTP status of a google-genai error (``APIError.code``), else parsed from the message."""
    code = getattr(exc, "code", None) or getattr(exc, "status_code", None)
    if isinstance(code, int):
        return code
    match = re.match(r"\s*(\d{3})\b", str(exc))
    return int(match.group(1)) if match else None


def _retry_delay(exc: Exception, code: Optional[int]) -> float:
    """Wait as long as Gemini asks for ("retry in 32.1s"), within reason."""
    match = re.search(r"retry in ([\d.]+)s|retryDelay\W+(\d+)", str(exc))
    asked = float(match.group(1) or match.group(2)) if match else 0.0
    return min(max(asked, 6.0 if code == 429 else 2.0), 40.0) + random.uniform(0, 1.5)


def usage_summary() -> str:
    return (
        f"Gemini: {USAGE['calls']} call(s), {USAGE['input_tokens']:,} input tokens, "
        f"{USAGE['output_tokens']:,} output tokens"
    )


_EXCLUDED_MODEL_TOKENS = (
    "embedding",
    "imagen",
    "image",
    "veo",
    "tts",
    "audio",
    "live",
    "robotics",
    "computer-use",
    "deep-research",
    "gemma",
    "aqa",
    "bisociate",
    "learnlm",
)
_VERSION_RE = re.compile(r"gemini-(\d+)(?:\.(\d+))?")


def extract_json_payload(raw_text: str) -> Dict[str, Any]:
    """Extract and parse a JSON object from an LLM response string.

    Handles raw JSON as well as accidental Markdown code fences or leading/trailing prose.

    Args:
        raw_text: Raw text returned by the LLM.

    Returns:
        Parsed JSON dictionary.

    Raises:
        ValueError: If no valid JSON object can be extracted.
    """
    cleaned = raw_text.strip()

    fence_match = re.search(r"```(?:json)?\s*(\{.*\})\s*```", cleaned, flags=re.DOTALL)
    if fence_match:
        cleaned = fence_match.group(1).strip()

    try:
        parsed = json.loads(cleaned)
        if isinstance(parsed, dict):
            return parsed
    except json.JSONDecodeError:
        pass

    start = cleaned.find("{")
    end = cleaned.rfind("}")
    if start != -1 and end != -1 and end > start:
        candidate = cleaned[start : end + 1]
        try:
            parsed = json.loads(candidate)
            if isinstance(parsed, dict):
                return parsed
        except json.JSONDecodeError as exc:
            raise ValueError(f"Failed to parse JSON from Gemini response: {exc}") from exc

    raise ValueError("Gemini response did not contain a valid JSON object.")


def rank_auto_gemini_models(model_names: List[str]) -> List[str]:
    """Rank available Gemini model names, preferring newest low-cost Flash models.

    Filters out non-general models (embeddings, Veo, Imagen, TTS, audio-only, etc.)
    and prefers stable Flash-Lite / Flash variants so token usage stays minimal.
    """
    scored: List[Tuple[Tuple[int, int, int, int, int], str]] = []
    for raw_name in model_names:
        name = raw_name.removeprefix("models/").strip()
        lower = name.lower()
        if not lower.startswith("gemini-"):
            continue
        if any(tok in lower for tok in _EXCLUDED_MODEL_TOKENS):
            continue

        ver_match = _VERSION_RE.search(lower)
        major = int(ver_match.group(1)) if ver_match else 0
        minor = int(ver_match.group(2)) if (ver_match and ver_match.group(2)) else 0

        is_flash = 1 if "flash" in lower else 0
        is_lite = 1 if "flash-lite" in lower else 0
        is_stable = 0 if any(tag in lower for tag in ("preview", "exp", "alpha", "beta")) else 1

        # Prefer: flash-lite (ultra-fast & lowest cost) > stable > highest version
        score = (is_flash, is_lite, is_stable, major, minor)
        scored.append((score, name))

    scored.sort(key=lambda item: item[0], reverse=True)
    return list(dict.fromkeys(name for _, name in scored))


class GeminiClient:
    """Thin wrapper around the official ``google-genai`` SDK for text + multimodal Vision."""

    FALLBACK_MODELS = (
        "gemini-3.5-flash-lite",
        "gemini-3.5-flash",
        "gemini-3-flash-preview",
        "gemini-2.5-flash-lite",
        "gemini-2.5-flash",
    )

    def __init__(self, api_key: str, model: str = "auto") -> None:
        """Initialize the Gemini client.

        Args:
            api_key: Google Gemini API key loaded from environment variables.
            model: Gemini model identifier, or ``"auto"`` to automatically pick the
                best available Flash model on this API key.
        """
        if not api_key:
            raise ValueError("GEMINI_API_KEY is required to initialize GeminiClient.")
        self.client = genai.Client(
            api_key=api_key,
            http_options=types.HttpOptions(timeout=30_000),
        )
        self._auto_candidates: Optional[List[str]] = None
        self.model = self._resolve_initial_model(model)

    def _discover_available_models(self) -> List[str]:
        """Query ``client.models.list()`` once and rank usable Flash models."""
        if self._auto_candidates is not None:
            return self._auto_candidates

        discovered: List[str] = []
        try:
            for item in self.client.models.list():
                name = getattr(item, "name", "") or ""
                actions = getattr(item, "supported_actions", None) or getattr(
                    item, "supported_generation_methods", None
                )
                if actions and not any("generateContent" in str(a) for a in actions):
                    continue
                if name:
                    discovered.append(name)
        except Exception as exc:
            logger.warning("Auto model discovery via models.list() failed (%s); using fallback list.", exc)

        ranked = rank_auto_gemini_models(discovered)
        merged = list(dict.fromkeys(ranked + list(self.FALLBACK_MODELS)))
        self._auto_candidates = merged
        return merged

    def _resolve_initial_model(self, requested_model: str) -> str:
        """Resolve ``auto`` to the highest-ranked available Gemini Flash model."""
        cleaned = (requested_model or "auto").strip()
        if cleaned.lower() != "auto":
            return cleaned

        candidates = self._discover_available_models()
        chosen = candidates[0] if candidates else self.FALLBACK_MODELS[0]
        logger.info("Auto-selected Gemini model: '%s' (from %d candidates).", chosen, len(candidates))
        return chosen

    # Free keys get Google Search with the 2.5 models only (ai.google.dev/pricing).
    search_down = False

    def _generate_with_search(self, contents: Any, config: types.GenerateContentConfig) -> Any:
        """Call the model of ``GEMINI_SEARCH_MODEL``. After one refusal, stop asking for this run.

        Unset by default: a free key has no Google Search on 3.x models, and 2.5 models answer 404
        ("no longer available to new users"). Set it once billing is enabled.
        """
        if GeminiClient.search_down:
            raise SearchUnavailable("Google Search was refused earlier in this run.")
        model = os.getenv("GEMINI_SEARCH_MODEL", "").strip()
        if not model:
            raise SearchUnavailable("GEMINI_SEARCH_MODEL is not set.")
        if USAGE["calls"] >= _max_calls():
            raise BudgetExceeded(f"Gemini call budget reached ({_max_calls()} calls in this run).")
        USAGE["calls"] += 1
        try:
            return self.client.models.generate_content(model=model, contents=contents, config=config)
        except Exception as exc:
            logger.warning("Google Search with '%s' refused: %s", model, str(exc)[:160])
            GeminiClient.search_down = True
            raise SearchUnavailable(str(exc)[:200]) from exc

    def _generate_with_fallback(self, contents: Any, config: types.GenerateContentConfig) -> Any:
        """Call Gemini with bounded retries.

        - 429 / 5xx / timeouts: retry once with backoff, then fall back to the next model.
        - 404 (model gone): fall back immediately.
        - any other 4xx: raise at once (retrying a bad request only burns quota).
        At most 3 models are tried, and the whole run is capped by GEMINI_MAX_CALLS.
        """
        fallback_pool = (
            self._auto_candidates
            if self._auto_candidates is not None
            else list(self.FALLBACK_MODELS)
        )
        candidates = list(dict.fromkeys([self.model] + fallback_pool))[:3]
        last_exc: Optional[Exception] = None

        for idx, candidate_model in enumerate(candidates):
            for attempt in range(2):
                if USAGE["calls"] >= _max_calls():
                    raise BudgetExceeded(
                        f"Gemini call budget reached ({_max_calls()} calls in this run). "
                        "Raise GEMINI_MAX_CALLS if this is expected."
                    )
                USAGE["calls"] += 1
                try:
                    response = self.client.models.generate_content(
                        model=candidate_model,
                        contents=contents,
                        config=config,
                    )
                    meta = getattr(response, "usage_metadata", None)
                    if meta is not None:
                        USAGE["input_tokens"] += int(getattr(meta, "prompt_token_count", 0) or 0)
                        USAGE["output_tokens"] += int(getattr(meta, "candidates_token_count", 0) or 0)
                    if candidate_model != self.model:
                        logger.info("Switched active Gemini model to '%s'.", candidate_model)
                        self.model = candidate_model
                    return response
                except Exception as exc:
                    code = _error_code(exc)
                    msg = str(exc)[:160]
                    timed_out = code is None and any(t in msg.lower() for t in ("timeout", "timed out", "deadline"))
                    transient = code == 429 or (code is not None and code >= 500) or timed_out
                    last_exc = exc
                    if transient and attempt == 0:
                        delay = _retry_delay(exc, code)
                        logger.warning("Gemini '%s' transient error (%s); retrying in %.1fs.", candidate_model, msg, delay)
                        time.sleep(delay)
                        continue
                    if (transient or code == 404) and idx < len(candidates) - 1:
                        logger.warning("Gemini '%s' unavailable (%s); falling back to '%s'.", candidate_model, msg, candidates[idx + 1])
                        break
                    raise
        raise last_exc or RuntimeError("All candidate Gemini models failed.")

    def complete_json(
        self,
        system_prompt: str,
        user_prompt: str,
        max_tokens: int = 8192,
        temperature: float = 0.4,
        use_google_search: bool = False,
    ) -> Dict[str, Any]:
        """Request a structured JSON object from Gemini with truncation protection."""
        effective_max_tokens = max(max_tokens, 8192)
        logger.debug(
            "Calling Gemini model=%s (max_tokens=%d, search=%s)",
            self.model,
            effective_max_tokens,
            use_google_search,
        )
        config_kwargs: Dict[str, Any] = {
            "system_instruction": system_prompt,
            "temperature": temperature,
            "max_output_tokens": effective_max_tokens,
        }
        if use_google_search:
            config_kwargs["tools"] = [types.Tool(google_search=types.GoogleSearch())]
        else:
            config_kwargs["response_mime_type"] = "application/json"

        last_err: Optional[Exception] = None
        for parse_attempt in range(2):
            generate = self._generate_with_search if use_google_search else self._generate_with_fallback
            response = generate(
                contents=user_prompt,
                config=types.GenerateContentConfig(**config_kwargs),
            )
            raw_text = response.text or ""
            try:
                return extract_json_payload(raw_text)
            except ValueError as exc:
                last_err = exc
                if parse_attempt == 0:
                    logger.warning("Gemini returned malformed JSON (%s); retrying once...", exc)
                    continue
        raise last_err or ValueError("Failed to parse JSON from Gemini response.")

    def complete_json_with_image(
        self,
        system_prompt: str,
        user_prompt: str,
        image_path: str | Path,
        max_tokens: int = 8192,
        temperature: float = 0.3,
    ) -> Dict[str, Any]:
        """Request a structured JSON critique from Gemini Vision inspecting a rendered PNG."""
        effective_max_tokens = max(max_tokens, 8192)
        img_file = Path(image_path)
        contents: list[Any] = [user_prompt]
        if img_file.exists():
            png_bytes = img_file.read_bytes()
            contents.append(types.Part.from_bytes(data=png_bytes, mime_type="image/png"))
            logger.debug("Attached PNG (%d bytes) for Gemini Vision review.", len(png_bytes))
        else:
            logger.warning("Image not found at %s; running text-only critique.", img_file)

        vision_cfg: Dict[str, Any] = {
            "system_instruction": system_prompt,
            "temperature": temperature,
            "max_output_tokens": effective_max_tokens,
            "response_mime_type": "application/json",
        }
        last_err: Optional[Exception] = None
        for parse_attempt in range(2):
            response = self._generate_with_fallback(
                contents=contents,
                config=types.GenerateContentConfig(**vision_cfg),
            )
            raw_text = response.text or ""
            try:
                return extract_json_payload(raw_text)
            except ValueError as exc:
                last_err = exc
                if parse_attempt == 0:
                    logger.warning("Gemini Vision returned malformed JSON (%s); retrying once...", exc)
                    continue
        raise last_err or ValueError("Failed to parse JSON from Gemini Vision response.")


LLMClient = GeminiClient
