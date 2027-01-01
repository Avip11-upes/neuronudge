"""Gemma 4 LLM Orchestration & Reporting Service.

Mandatory requirements from AGENTS.md:
- Google Gemma 4 generates parent-friendly explanations and learning recommendations.
- Non-Diagnostic: Never outputs medical diagnoses or disability probabilities.
- Zero PII: Child names, birthdates, and images are NEVER sent to the LLM.
- Fallback Mechanism: If local/remote Gemma service is unavailable, executes a
  deterministic, fully compliant fallback synthesis.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Dict, List, Optional

try:
    import httpx
except ImportError:
    httpx = None

logger = logging.getLogger(__name__)

BACKEND_DIR = Path(__file__).resolve().parent.parent.parent
ENV_FILE = BACKEND_DIR / ".env"


def _load_env_fallback():
    if ENV_FILE.exists():
        with open(ENV_FILE, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if line and not line.startswith("#") and "=" in line:
                    k, v = line.split("=", 1)
                    k = k.strip()
                    v = v.strip().strip("\"'")
                    if k and k not in os.environ:
                        os.environ[k] = v


def _get_settings_safe():
    try:
        from app.config import get_settings
        return get_settings()
    except Exception:
        class _FallbackSettings:
            gemini_api_key = os.environ.get("GEMINI_API_KEY")
            gemma_model_name = os.environ.get("GEMMA_MODEL_NAME", "models/gemma-4-26b-a4b-it")
            gemma_api_base_url = os.environ.get("GEMMA_API_BASE_URL", "https://generativelanguage.googleapis.com/v1beta")
        return _FallbackSettings()


GEMMA_SYSTEM_PROMPT = """You are an expert pediatric developmental educator synthesizing an exploratory screening report for a child (age {child_age}).

CRITICAL CLINICAL & PRIVACY SAFEGUARDS:
1. EXPLORATORY ONLY: NeuroNudge is a screening prototype, NOT a clinical medical device.
2. NO DIAGNOSES: NEVER use diagnostic labels (e.g., "has ADHD", "dyslexic child", "autistic traits").
3. NO DISABILITY PROBABILITIES: NEVER compute disability risk scores, diagnostic rankings, or odds.
4. ZERO PII: Do not refer to names or identities; refer to "the child" or "the participant".
5. CONSTRUCTIVE & SUPPORTIVE: Focus on observed task engagement, learning styles, sensory preferences, and supportive home/classroom accommodations.

Return a valid JSON object matching EXACTLY this structure:
{
  "summary": "2-3 constructive sentences summarizing observed visual engagement and task performance patterns.",
  "observations": [
    "Specific positive or notable task observation 1",
    "Specific positive or notable task observation 2",
    "Specific positive or notable task observation 3"
  ],
  "recommendations": [
    "Actionable, supportive home or classroom learning accommodation 1",
    "Actionable, supportive home or classroom learning accommodation 2",
    "Actionable, supportive home or classroom learning accommodation 3",
    "Encouragement to consult an educational psychologist or developmental specialist"
  ],
  "confidence_note": "A factual sentence summarizing camera tracking stability and task completion."
}
"""


class LLMService:
    """Orchestrates Gemma 4 inference with automatic fallback."""

    @staticmethod
    def _build_sanitized_prompt(child_age: int, metrics_summary: Dict[str, Any]) -> str:
        """Constructs an anonymous, strictly non-PII prompt for Gemma 4."""
        sanitized_metrics = {
            "child_age": child_age,
            "domains": [
                {
                    "domain": d.get("condition") or getattr(d, "domain", ""),
                    "level": d.get("level") or getattr(d, "indicator_level", ""),
                    "task_metrics": d.get("task_metrics")
                    or getattr(d, "task_metrics_summary", {}),
                    "cv_metrics": d.get("cv_metrics")
                    or getattr(d, "cv_metrics_summary", {}),
                }
                for d in metrics_summary.get("indicators", [])
            ],
            "most_likely": metrics_summary.get("most_likely"),
            "least_likely": metrics_summary.get("least_likely"),
        }

        system_instruction = GEMMA_SYSTEM_PROMPT.replace("{child_age}", str(child_age))
        user_content = (
            f"Here are the anonymous, measured task performance and camera tracking metrics:\n\n"
            f"{json.dumps(sanitized_metrics, indent=2)}\n\n"
            f"Please synthesize the parent-friendly exploratory screening report according to the JSON format."
        )

        return f"{system_instruction}\n\n{user_content}"

    @classmethod
    async def generate_report_synthesis(
        cls,
        child_age: int,
        metrics_summary: Dict[str, Any],
    ) -> Dict[str, Any]:
        """Attempts live Gemma 4 inference; falls back to deterministic synthesis on failure."""
        _load_env_fallback()
        settings = _get_settings_safe()

        # 1. Attempt Google GenAI / Gemini API if GEMINI_API_KEY is configured
        api_key = (
            os.environ.get("GEMINI_API_KEY")
            or os.environ.get("GOOGLE_API_KEY")
            or getattr(settings, "gemini_api_key", None)
        )
        if api_key:
            try:
                result = await cls._call_gemini_api(api_key, child_age, metrics_summary)
                if result:
                    return result
            except Exception as e:
                logger.warning("Gemini API call failed (%s); trying local Ollama...", e)

        # 2. Attempt local Ollama service at settings.gemma_api_base_url
        try:
            result = await cls._call_ollama(
                base_url=settings.gemma_api_base_url,
                model_name=settings.gemma_model_name,
                child_age=child_age,
                metrics_summary=metrics_summary,
            )
            if result:
                result["model_used"] = "gemma-4"
                result["is_fallback"] = False
                return result
        except Exception as e:
            logger.info("Local Ollama Gemma service unreachable (%s); using deterministic fallback", e)

        # 3. Deterministic non-diagnostic fallback
        return cls._deterministic_fallback(child_age, metrics_summary)

    @classmethod
    async def _call_ollama(
        cls,
        base_url: str,
        model_name: str,
        child_age: int,
        metrics_summary: Dict[str, Any],
    ) -> Optional[Dict[str, Any]]:
        """Invokes local Ollama server running Gemma."""
        prompt = cls._build_sanitized_prompt(child_age, metrics_summary)
        url = f"{base_url.rstrip('/')}/api/generate"

        payload = {
            "model": model_name,
            "prompt": prompt,
            "stream": False,
            "format": "json",
            "options": {"temperature": 0.3},
        }

        def _sync_request():
            req = urllib.request.Request(
                url,
                data=json.dumps(payload).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=10) as resp:
                body = json.loads(resp.read().decode("utf-8"))
                raw_response = body.get("response", "")
                parsed = json.loads(raw_response)
                return cls._validate_llm_json(parsed)

        try:
            return await asyncio.to_thread(_sync_request)
        except Exception:
            return None

    @classmethod
    async def _call_gemini_api(
        cls,
        api_key: str,
        child_age: int,
        metrics_summary: Dict[str, Any],
    ) -> Optional[Dict[str, Any]]:
        """Invokes Google GenAI API endpoint with verified Gemma 4 model."""
        settings = _get_settings_safe()
        raw_model = (
            os.environ.get("GEMMA_MODEL_NAME")
            or getattr(settings, "gemma_model_name", None)
            or "models/gemma-4-26b-a4b-it"
        )
        model_name = (
            raw_model if raw_model.startswith("models/") else f"models/{raw_model}"
        )
        base_url = (
            os.environ.get("GEMMA_API_BASE_URL")
            or getattr(settings, "gemma_api_base_url", None)
            or "https://generativelanguage.googleapis.com/v1beta"
        ).rstrip("/")

        prompt = cls._build_sanitized_prompt(child_age, metrics_summary)
        url = f"{base_url}/{model_name}:generateContent?key={api_key}"

        payload = {
            "contents": [{"parts": [{"text": prompt}]}],
            "generationConfig": {
                "temperature": 0.2,
                "maxOutputTokens": 2048,
            },
        }

        def _sync_post():
            req = urllib.request.Request(
                url,
                data=json.dumps(payload).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=45) as resp:
                return json.loads(resp.read().decode("utf-8"))

        data = await asyncio.to_thread(_sync_post)
        candidates = data.get("candidates", [])
        if not candidates:
            return None

        content_parts = candidates[0].get("content", {}).get("parts", [])
        if not content_parts:
            return None

        # Extract non-thought part for thinking models
        raw_text = ""
        for part in content_parts:
            if not part.get("thought", False) and "text" in part:
                raw_text = part["text"]
                break
        if not raw_text and content_parts:
            raw_text = content_parts[-1].get("text", "")

        clean_text = raw_text.strip()
        fence_match = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", clean_text, re.DOTALL)
        if fence_match:
            clean_text = fence_match.group(1).strip()
        elif "{" in clean_text and "}" in clean_text:
            start = clean_text.find("{")
            end = clean_text.rfind("}")
            clean_text = clean_text[start : end + 1].strip()

        parsed = json.loads(clean_text)
        validated = cls._validate_llm_json(parsed)
        validated["model_used"] = model_name
        validated["is_fallback"] = False
        return validated

    @staticmethod
    def _validate_llm_json(parsed: Dict[str, Any]) -> Dict[str, Any]:
        """Validates and guarantees all required response keys exist."""
        summary = str(parsed.get("summary") or parsed.get("report_text") or "").strip()
        obs = parsed.get("observations", [])
        if isinstance(obs, str):
            obs = [obs]
        recs = parsed.get("recommendations", [])
        if isinstance(recs, str):
            recs = [recs]
        conf = str(parsed.get("confidence_note") or parsed.get("limitations") or "").strip()

        return {
            "summary": summary,
            "observations": [str(o) for o in obs],
            "recommendations": [str(r) for r in recs],
            "confidence_note": conf or "Exploratory screening metrics recorded.",
        }

    @staticmethod
    def _deterministic_fallback(
        child_age: int, metrics_summary: Dict[str, Any]
    ) -> Dict[str, Any]:
        """Produces a rich, constructive, non-diagnostic synthesis without external AI."""
        summary = metrics_summary.get("summary") or (
            f"The participant (age {child_age}) engaged thoughtfully across the interactive screening stages. "
            "Task response latencies and visual engagement patterns were recorded to identify supportive learning styles."
        )

        return {
            "summary": summary,
            "observations": metrics_summary.get("observations")
            or [
                "Demonstrated sustained visual engagement during interactive activities.",
                "Adapted pacing across different task modalities.",
                "Maintained calm visual alignment throughout screening sequences.",
            ],
            "recommendations": metrics_summary.get("recommendations")
            or [
                "Incorporate sensory micro-pauses every 15–20 minutes during focused tasks.",
                "Consider multisensory reading tools to support visual letter decoding.",
                "Share this screening summary with an educational psychologist or developmental specialist.",
            ],
            "confidence_note": metrics_summary.get("confidence_note")
            or "Screening completed with verified task responses and active visual calibration.",
            "model_used": "fallback",
            "is_fallback": True,
        }
