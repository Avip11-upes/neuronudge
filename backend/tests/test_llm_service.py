import os
import sys
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

BACKEND_DIR = Path(__file__).resolve().parent.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.services.llm_service import LLMService


class TestLLMService(unittest.IsolatedAsyncioTestCase):
    def test_llm_prompt_zero_pii(self):
        """Verify prompt never contains child name or identifiers."""
        metrics_summary = {
            "indicators": [
                {
                    "condition": "adhd",
                    "level": "moderate",
                    "task_metrics": {"reaction_time_mean_ms": 680},
                    "cv_metrics": {"on_screen_gaze_ratio": 0.65},
                }
            ],
            "most_likely": "adhd",
            "least_likely": "autism",
        }
        prompt = LLMService._build_sanitized_prompt(child_age=7, metrics_summary=metrics_summary)

        # Verify zero PII
        self.assertNotIn("Alex", prompt)
        self.assertTrue("child_age" in prompt or "age 7" in prompt)
        self.assertIn("reaction_time_mean_ms", prompt)
        self.assertIn("CRITICAL CLINICAL & PRIVACY SAFEGUARDS", prompt)
        self.assertIn("NO DIAGNOSES", prompt)

    async def test_llm_deterministic_fallback_when_unreachable(self):
        """Verify fallback executes gracefully when services are offline."""
        metrics_summary = {
            "summary": "Default deterministic test summary.",
            "observations": ["Obs 1", "Obs 2"],
            "recommendations": ["Rec 1", "Rec 2"],
            "confidence_note": "Stable tracking.",
        }
        with patch.dict(os.environ, {"GEMINI_API_KEY": "", "GOOGLE_API_KEY": ""}):
            with patch.object(LLMService, "_call_ollama", new=AsyncMock(return_value=None)):
                result = await LLMService.generate_report_synthesis(child_age=8, metrics_summary=metrics_summary)
                self.assertTrue(result["is_fallback"])
                self.assertEqual(result["model_used"], "fallback")
                self.assertEqual(result["summary"], "Default deterministic test summary.")
                self.assertEqual(len(result["observations"]), 2)
                self.assertEqual(len(result["recommendations"]), 2)

    async def test_llm_live_response_parsing(self):
        """Verify successful LLM response sets model_used and is_fallback=False."""
        mock_response = {
            "summary": "Observed steady focus during interactive games.",
            "observations": ["Consistent central gaze alignment."],
            "recommendations": ["Incorporate movement breaks."],
            "confidence_note": "Valid calibration throughout.",
        }

        with patch.object(LLMService, "_call_gemini_api", new=AsyncMock(return_value={
            **mock_response,
            "model_used": "models/gemma-4-26b-a4b-it",
            "is_fallback": False,
        })):
            result = await LLMService.generate_report_synthesis(child_age=7, metrics_summary={})
            self.assertFalse(result["is_fallback"])
            self.assertEqual(result["model_used"], "models/gemma-4-26b-a4b-it")
            self.assertEqual(result["summary"], "Observed steady focus during interactive games.")

    def test_validate_llm_json_robustness(self):
        """Verify that _validate_llm_json handles string or list formats gracefully."""
        sample_json = {
            "report_text": "Good engagement.",
            "observations": "Single string observation",
            "recommendations": ["Rec A", "Rec B"],
            "limitations": "Webcam limitations apply.",
        }
        validated = LLMService._validate_llm_json(sample_json)
        self.assertEqual(validated["summary"], "Good engagement.")
        self.assertIsInstance(validated["observations"], list)
        self.assertEqual(len(validated["observations"]), 1)
        self.assertIsInstance(validated["recommendations"], list)
        self.assertEqual(len(validated["recommendations"]), 2)
        self.assertEqual(validated["confidence_note"], "Webcam limitations apply.")


if __name__ == "__main__":
    unittest.main()
