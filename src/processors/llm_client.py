"""Google Gemini API wrapper supporting structured JSON, search grounding, and Vision."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Dict, Optional

from google import genai
from google.genai import types

from src.utils.logger import get_logger

logger = get_logger(__name__)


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


class GeminiClient:
    """Thin wrapper around the official ``google-genai`` SDK for text + multimodal Vision."""

    FALLBACK_MODELS = (
        "gemini-3.5-flash-lite",
        "gemini-3-flash-preview",
        "gemini-2.5-flash-lite",
        "gemini-2.5-flash",
    )

    def __init__(self, api_key: str, model: str = "gemini-3.5-flash-lite") -> None:
        """Initialize the Gemini client.

        Args:
            api_key: Google Gemini API key loaded from environment variables.
            model: Gemini model identifier (e.g. ``gemini-2.5-flash``).
        """
        if not api_key:
            raise ValueError("GEMINI_API_KEY is required to initialize GeminiClient.")
        self.client = genai.Client(api_key=api_key)
        self.model = model

    def complete_json(
        self,
        system_prompt: str,
        user_prompt: str,
        max_tokens: int = 4096,
        temperature: float = 0.4,
        use_google_search: bool = False,
    ) -> Dict[str, Any]:
        """Request a structured JSON object from Gemini.

        Args:
            system_prompt: System instructions defining role and output format.
            user_prompt: Task-specific user prompt with grounded context.
            max_tokens: Maximum output tokens.
            temperature: Sampling temperature.
            use_google_search: Enables Google Search Grounding for live fact verification.

        Returns:
            Parsed JSON dictionary from Gemini's response.
        """
        logger.debug(
            "Calling Gemini model=%s (max_tokens=%d, search=%s)",
            self.model,
            max_tokens,
            use_google_search,
        )
        config_kwargs: Dict[str, Any] = {
            "system_instruction": system_prompt,
            "temperature": temperature,
            "max_output_tokens": max_tokens,
        }
        if use_google_search:
            config_kwargs["tools"] = [types.Tool(google_search=types.GoogleSearch())]
        else:
            config_kwargs["response_mime_type"] = "application/json"

        response = self._generate_with_fallback(
            contents=user_prompt,
            config=types.GenerateContentConfig(**config_kwargs),
        )
        raw_text = response.text or ""
        return extract_json_payload(raw_text)

    def _generate_with_fallback(self, contents: Any, config: types.GenerateContentConfig) -> Any:
        """Invoke Gemini and automatically fall back if a model returns 404 NOT_FOUND."""
        candidates = [self.model] + [m for m in self.FALLBACK_MODELS if m != self.model]
        last_exc: Optional[Exception] = None
        for idx, candidate_model in enumerate(candidates):
            try:
                response = self.client.models.generate_content(
                    model=candidate_model,
                    contents=contents,
                    config=config,
                )
                if candidate_model != self.model:
                    logger.info("Switched active Gemini model to '%s'.", candidate_model)
                    self.model = candidate_model
                return response
            except Exception as exc:
                err_str = str(exc)
                if ("404" in err_str or "NOT_FOUND" in err_str) and idx < len(candidates) - 1:
                    logger.warning(
                        "Gemini model '%s' unavailable (404); trying fallback '%s'.",
                        candidate_model,
                        candidates[idx + 1],
                    )
                    last_exc = exc
                    continue
                raise
        raise last_exc or RuntimeError("All candidate Gemini models failed.")

    def complete_json_with_image(
        self,
        system_prompt: str,
        user_prompt: str,
        image_path: str | Path,
        max_tokens: int = 2048,
        temperature: float = 0.3,
    ) -> Dict[str, Any]:
        """Request a structured JSON critique from Gemini Vision inspecting a rendered PNG.

        Args:
            system_prompt: System instructions for the visual/content critic.
            user_prompt: Prompt containing the post copy and evaluation criteria.
            image_path: Path to the rendered PNG image to inspect visually.
            max_tokens: Maximum output tokens.
            temperature: Sampling temperature.

        Returns:
            Parsed JSON dictionary from Gemini Vision's response.
        """
        img_file = Path(image_path)
        contents: list[Any] = [user_prompt]
        if img_file.exists():
            png_bytes = img_file.read_bytes()
            contents.append(types.Part.from_bytes(data=png_bytes, mime_type="image/png"))
            logger.debug("Attached PNG (%d bytes) for Gemini Vision review.", len(png_bytes))
        else:
            logger.warning("Image not found at %s; running text-only critique.", img_file)

        response = self._generate_with_fallback(
            contents=contents,
            config=types.GenerateContentConfig(
                system_instruction=system_prompt,
                temperature=temperature,
                max_output_tokens=max_tokens,
                response_mime_type="application/json",
            ),
        )
        raw_text = response.text or ""
        return extract_json_payload(raw_text)


# Backward-compatible alias during migration
LLMClient = GeminiClient
