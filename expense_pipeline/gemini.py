"""Small Gemini REST client: throttling, retries and a response cache."""
import hashlib
import json
import random
import re
import time
import urllib.error
import urllib.request
from pathlib import Path

DEFAULT_URL = "https://generativelanguage.googleapis.com/v1beta"
RETRYABLE = {408, 429, 500, 502, 503, 504}


class ModelError(Exception):
    """This one request could not be completed."""


class FatalModelError(ModelError):
    """No later request can succeed either (bad key, daily quota used up)."""


class GeminiClient:
    def __init__(self, api_key, model, rpm=12, cache_dir=None, base_url=DEFAULT_URL,
                 max_attempts=6, sleep=time.sleep, log=print):
        self.api_key, self.model, self.base_url = api_key, model, base_url
        self.min_interval = 60.0 / rpm
        self.cache_dir = Path(cache_dir) if cache_dir else None
        self.max_attempts, self.sleep, self.log = max_attempts, sleep, log
        self._last_request = None

    def generate_json(self, system: str, prompt: str, schema: dict) -> dict:
        body = {
            "systemInstruction": {"parts": [{"text": system}]},
            "contents": [{"role": "user", "parts": [{"text": prompt}]}],
            "generationConfig": {
                "temperature": 0,
                "responseMimeType": "application/json",
                "responseSchema": schema,
            },
        }
        payload = json.dumps(body, sort_keys=True).encode()
        cached = self._cache_path(payload)
        if cached and cached.exists():
            return json.loads(cached.read_text(encoding="utf-8"))

        response = self._post(payload)
        try:
            parts = response["candidates"][0]["content"]["parts"]
            result = json.loads("".join(p.get("text", "") for p in parts if not p.get("thought")))
        except (KeyError, IndexError, TypeError, ValueError) as exc:
            raise ModelError("the model returned no valid JSON") from exc
        if cached:
            cached.parent.mkdir(parents=True, exist_ok=True)
            cached.write_text(json.dumps(result, ensure_ascii=False, indent=1), encoding="utf-8")
        return result

    def _cache_path(self, payload: bytes):
        if not self.cache_dir:
            return None
        return self.cache_dir / (hashlib.sha256(self.model.encode() + payload).hexdigest() + ".json")

    def _throttle(self) -> None:
        if self._last_request is not None:
            wait = self.min_interval - (time.monotonic() - self._last_request)
            if wait > 0:
                self.sleep(wait)
        self._last_request = time.monotonic()

    def _post(self, payload: bytes) -> dict:
        url = f"{self.base_url}/models/{self.model}:generateContent"
        headers = {"Content-Type": "application/json", "x-goog-api-key": self.api_key}
        reason = ""
        for attempt in range(1, self.max_attempts + 1):
            self._throttle()  # retries count towards the per-minute limit too
            hint = None
            try:
                request = urllib.request.Request(url, data=payload, headers=headers)
                with urllib.request.urlopen(request, timeout=60) as resp:
                    return json.load(resp)
            except urllib.error.HTTPError as exc:
                detail = exc.read().decode("utf-8", "replace")
                reason = f"HTTP {exc.code}"
                if exc.code == 429 and "PerDay" in detail:
                    raise FatalModelError("the daily API quota is used up") from exc
                if exc.code not in RETRYABLE:
                    kind = FatalModelError if exc.code in (400, 401, 403, 404) else ModelError
                    raise kind(f"{reason}: {_error_message(detail)}") from exc
                hint = _retry_hint(detail, exc.headers.get("Retry-After"))
            except (OSError, ValueError) as exc:  # network failure, timeout, truncated body
                reason = type(exc).__name__
            if attempt < self.max_attempts:
                delay = min(60, 2 ** attempt) + random.uniform(0, 1)
                delay = max(delay, min(hint or 0, 120))
                self.log(f"    {reason}, retrying in {delay:.0f}s ({attempt}/{self.max_attempts})")
                self.sleep(delay)
        raise ModelError(f"no answer after {self.max_attempts} attempts (last error: {reason})")


def _retry_hint(detail: str, header: str | None) -> float | None:
    match = re.search(r'"retryDelay":\s*"([\d.]+)s"', detail)
    if match:
        return float(match.group(1)) + 1
    return float(header) if header and header.isdigit() else None


def _error_message(detail: str) -> str:
    try:
        return json.loads(detail)["error"]["message"]
    except (ValueError, KeyError, TypeError):
        return detail[:200]
