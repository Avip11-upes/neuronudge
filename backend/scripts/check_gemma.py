import json
import os
import sys
import urllib.error
import urllib.request
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent
ENV_FILE = BACKEND_DIR / ".env"


def load_env_file():
    if not ENV_FILE.exists():
        return
    with open(ENV_FILE, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            if "=" in line:
                k, v = line.split("=", 1)
                os.environ[k.strip()] = v.strip().strip("\"'")


def smoke_test_gemma():
    load_env_file()

    api_key = os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY")
    if not api_key:
        print("ERROR: GEMINI_API_KEY not found in backend/.env or environment.")
        return False

    raw_model = os.environ.get("GEMMA_MODEL_NAME", "models/gemma-4-26b-a4b-it")
    model_name = raw_model if raw_model.startswith("models/") else f"models/{raw_model}"
    prompt = "Respond with exactly: NeuroNudge Gemma 4 connection successful."

    url = f"https://generativelanguage.googleapis.com/v1beta/{model_name}:generateContent?key={api_key}"
    headers = {"Content-Type": "application/json"}
    payload = {
        "contents": [
            {
                "parts": [{"text": prompt}]
            }
        ],
        "generationConfig": {
            "temperature": 0.1,
            "maxOutputTokens": 64,
        },
    }

    print(f"Testing Gemma 4 smoke test...")
    print(f"Provider: Google AI Studio / Gemini API")
    print(f"Model ID: {model_name}")
    print(f"Prompt: \"{prompt}\"")

    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers=headers,
        method="POST",
    )

    try:
        with urllib.request.urlopen(req, timeout=45) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            candidates = data.get("candidates", [])
            if candidates:
                text = candidates[0].get("content", {}).get("parts", [{}])[0].get("text", "")
                print(f"SUCCESS: Received response from Gemma 4:")
                print(f"---\n{text.strip()}\n---")
                return True
            else:
                print(f"Received empty candidates list: {data}")
                return False
    except urllib.error.HTTPError as e:
        err_body = e.read().decode("utf-8", errors="replace")
        print(f"HTTPError {e.code}: {e.reason}")
        print(f"Details: {err_body}")
        return False
    except Exception as e:
        print(f"Error during Gemma 4 smoke test: {e}")
        return False


if __name__ == "__main__":
    success = smoke_test_gemma()
    sys.exit(0 if success else 1)
