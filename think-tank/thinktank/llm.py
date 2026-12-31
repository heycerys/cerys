"""Model access: one small wrapper over Cerys's brain, Ollama and OpenAI-compatible APIs."""

from __future__ import annotations

import ast
import json
import re
import threading
import time
from typing import Any, Callable

import httpx

from .config import CERYS_MODEL, cerys_key, get_secret, redact, role_route
from .utils import clamp_number

JSON_RETRY_PROMPT = (
    "Your previous reply could not be used ({reason}). "
    "Respond ONLY with valid JSON matching the requested schema. No markdown, no commentary."
)


class LLMError(Exception):
    """Raised when a model call fails after retries."""


class BudgetExceeded(Exception):
    """Raised when the run's call or token cap is reached."""


class Stopped(BudgetExceeded):
    """Raised when the user stops a run: it ends like a budget stop (a partial report from what exists)."""


class JSONResponseError(LLMError):
    """Raised when a model reply is not usable JSON after a retry."""


class StreamCut(Exception):
    """Raised by a streamed reply's ``on_delta`` to end it early (the council's gavel): the text so far is kept."""


def estimate_tokens(text: str) -> int:
    """A rough count for servers that don't report usage on a stream (about four characters a token)."""
    return max(1, len(text or "") // 4) if text else 0


def _strip_code_fence(text: str) -> str:
    text = text.strip().lstrip("\ufeff")
    if text.startswith("```"):
        lines = text.splitlines()
        if len(lines) >= 2 and lines[0].strip().startswith("```"):
            lines = lines[1:]
            if lines and lines[-1].strip().startswith("```"):
                lines = lines[:-1]
            text = "\n".join(lines).strip()
    return text


def _repair_json(text: str) -> str:
    text = text.replace("\u00a0", " ").replace("\u201c", '"').replace("\u201d", '"')
    text = re.sub(r",\s*([}\]])", r"\1", text)
    return text


def parse_json_text(raw: str) -> Any:
    """Parse JSON from a model reply, tolerating fences, prose and trailing commas."""
    if raw is None:
        raise ValueError("empty reply")
    text = _strip_code_fence(str(raw))
    if not text:
        raise ValueError("empty reply")

    candidates: list[str] = [text]
    # Try the outermost object/array if the model wrapped JSON in prose.
    for opener, closer in (("{", "}"), ("[", "]")):
        start = text.find(opener)
        end = text.rfind(closer)
        if start != -1 and end > start:
            candidates.append(text[start : end + 1])

    last_error: Exception | None = None
    for candidate in candidates:
        for variant in (candidate, _repair_json(candidate)):
            try:
                return json.loads(variant)
            except (json.JSONDecodeError, ValueError) as exc:
                last_error = exc
                # raw_decode ignores trailing prose after a complete value
                try:
                    decoder = json.JSONDecoder()
                    for idx, ch in enumerate(variant):
                        if ch in "{[":
                            obj, _ = decoder.raw_decode(variant[idx:])
                            return obj
                except (json.JSONDecodeError, ValueError):
                    pass
    # Last resort: Python literal (handles single-quoted pseudo-JSON safely).
    try:
        value = ast.literal_eval(text)
        if isinstance(value, (dict, list)):
            return value
    except (ValueError, SyntaxError):
        pass
    raise ValueError(f"could not parse JSON ({last_error})")


def _as_text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for item in content:
            if isinstance(item, dict):
                parts.append(str(item.get("text") or item.get("content") or ""))
            else:
                parts.append(str(item))
        return "".join(parts)
    if content is None:
        return ""
    return str(content)


def _ollama_base(config: dict[str, Any]) -> str:
    return (config.get("ollama", {}).get("base_url") or "http://localhost:11434").rstrip("/")


def _api_base(config: dict[str, Any]) -> str:
    return (config.get("api", {}).get("base_url") or "https://api.openai.com/v1").rstrip("/")


def _cerys_base(config: dict[str, Any]) -> str:
    return (config.get("cerys", {}).get("base_url") or "http://127.0.0.1:8190/v1").rstrip("/")


CERYS_NO_KEY = ("Cerys's model key isn't set up. In ~/cerys/assistant run: scripts/model_keys.py add thinktank "
                "(or point Settings → Cerys's brain → key file at another key).")


THINKING_CAP = 3000                   # thinking and answer together: a small model can think in circles for minutes


def _ollama_window(messages: list[dict[str, str]]) -> int:
    """Room for the whole prompt and an answer. Ollama's own default is small, and it cuts what doesn't fit without saying so."""
    need = estimate_tokens(" ".join(str(m.get("content") or "") for m in messages)) * 5 // 4 + 4000
    return min(65536, max(8192, (need + 4095) // 4096 * 4096))


def _looks_like_thinking_model(model: str) -> bool:
    lowered = (model or "").lower()
    return any(tag in lowered for tag in ("qwen3", "qwq", "deepseek-r1", "reasoning", "thinking"))


class Budget:
    def __init__(self, max_calls: int, max_tokens: int, stop: threading.Event | None = None) -> None:
        self.stop = stop
        self.max_calls = int(max_calls)
        self.max_tokens = int(max_tokens)
        self.calls = 0
        self.prompt_tokens = 0
        self.completion_tokens = 0
        self.tokens = 0

    def check(self) -> None:
        if self.stop is not None and self.stop.is_set():
            raise Stopped("stopped by you")
        if self.calls >= self.max_calls:
            raise BudgetExceeded(f"model call cap reached ({self.max_calls} calls)")
        if self.tokens >= self.max_tokens:
            raise BudgetExceeded(f"token cap reached ({self.max_tokens} tokens)")

    def record(self, prompt_tokens: int, completion_tokens: int) -> None:
        self.calls += 1
        self.prompt_tokens += max(0, int(prompt_tokens or 0))
        self.completion_tokens += max(0, int(completion_tokens or 0))
        self.tokens = self.prompt_tokens + self.completion_tokens

    def usage(self) -> dict[str, int]:
        return {
            "calls": self.calls,
            "prompt_tokens": self.prompt_tokens,
            "completion_tokens": self.completion_tokens,
            "tokens": self.tokens,
            "max_calls": self.max_calls,
            "max_tokens": self.max_tokens,
        }


class LLMClient:
    def __init__(
        self,
        config: dict[str, Any],
        secrets: dict[str, str] | None = None,
        budget: Budget | None = None,
        model_overrides: dict[str, dict[str, str]] | None = None,
        stop: threading.Event | None = None,
    ) -> None:
        self.config = config
        self.secrets = secrets or {}
        run_cfg = config.get("run", {})
        self.budget = budget or Budget(
            run_cfg.get("max_llm_calls", 30),
            run_cfg.get("max_tokens", 150000),
            stop=stop,
        )
        self.model_overrides = model_overrides or {}
        self.effort = ""                         # how long her brain may think before it answers: "", low, medium, high
        self.calls_log: list[dict[str, Any]] = []
        self.temperature = float(run_cfg.get("temperature", 0.2))
        self._http = httpx.Client(
            timeout=httpx.Timeout(300.0, connect=10.0),
            follow_redirects=False,              # a redirect would take the whole prompt to an address nobody chose
            headers={"User-Agent": "AI-ThinkTank/0.1"},
        )
        self._default_http = self._http
        # Loopback (Cerys's brain, Ollama) must bypass HTTP_PROXY/HTTPS_PROXY environment settings.
        self._local_http: httpx.Client | None = None

    def _client(self, local: bool = False):
        if self._http is not self._default_http:     # a test or caller supplied its own client
            return self._http
        if not local:
            return self._http
        if self._local_http is None:
            self._local_http = httpx.Client(
                timeout=httpx.Timeout(300.0, connect=10.0),
                follow_redirects=False,
                trust_env=False,
                headers={"User-Agent": "AI-ThinkTank/0.1"},
            )
        return self._local_http

    def close(self) -> None:
        for client in (self._default_http, self._local_http):
            if client is None:
                continue
            try:
                client.close()
            except Exception:
                pass

    def route(self, role: str) -> tuple[str, str]:
        if role in self.model_overrides:
            override = self.model_overrides[role]
            provider = (override.get("provider") or "").strip()
            model = (override.get("model") or "").strip()
            if provider and model:
                return provider, model
        provider, model = role_route(self.config, role)
        if role in self.model_overrides and not (self.model_overrides[role].get("model") or "").strip():
            # An explicit provider override with no model uses that provider's default.
            provider = self.model_overrides[role].get("provider") or provider
            _p, model = role_route({**self.config, "provider": provider}, role)
        return provider, model

    def _call_ollama(self, provider: str, model: str, messages: list[dict[str, str]],
                     json_mode: bool, temperature: float) -> dict[str, Any]:
        url = _ollama_base(self.config) + "/api/chat"
        payload: dict[str, Any] = {
            "model": model,
            "messages": messages,
            "stream": False,
            "options": {"temperature": temperature, "num_ctx": _ollama_window(messages)},
        }
        if json_mode:
            payload["format"] = "json"
        if _looks_like_thinking_model(model):
            payload["think"] = False

        resp = self._client(local=True).post(url, json=payload)
        if resp.status_code >= 400:
            # Some older Ollama versions reject the `think` field; retry without it.
            if "think" in payload and resp.status_code in (400, 422):
                payload.pop("think", None)
                resp = self._client(local=True).post(url, json=payload)
        if resp.status_code >= 300:
            if resp.status_code == 404:
                raise LLMError(f"Ollama doesn't have model '{model}' (not installed). Pull it with `ollama pull {model}` or choose another model in Settings.")
            raise LLMError(self._response_error("Ollama", url, resp))
        try:
            data = resp.json()
        except ValueError as exc:
            raise LLMError("Ollama returned invalid JSON envelope") from exc
        if data.get("error"):
            raise LLMError(f"Ollama error: {data['error']}")
        message = data.get("message") or {}
        content = _as_text(message.get("content"))
        if not content.strip() and message.get("thinking"):
            # Thinking-only reply: retry once with thinking disabled.
            payload["think"] = False
            resp = self._client(local=True).post(url, json=payload)
            if resp.status_code < 400:
                try:
                    data = resp.json()
                    content = _as_text((data.get("message") or {}).get("content"))
                except ValueError:
                    pass
        prompt_tokens = int(data.get("prompt_eval_count") or 0)
        completion_tokens = int(data.get("eval_count") or 0)
        return {
            "text": content,
            "prompt_tokens": prompt_tokens,
            "completion_tokens": completion_tokens,
        }

    def _call_cerys(self, provider: str, model: str, messages: list[dict[str, str]],
                    json_mode: bool, temperature: float) -> dict[str, Any]:
        """Cerys's brain: her model door speaks the OpenAI API. Her model is the one she runs ("cerys")."""
        key = cerys_key(self.config)
        if not key:
            raise LLMError(CERYS_NO_KEY)
        return self._call_openai("Cerys's brain", _cerys_base(self.config), key, CERYS_MODEL, messages,
                                 json_mode, temperature, extra={"reasoning_effort": self.effort, "max_tokens": THINKING_CAP} if self.effort else None, local=True)

    def _call_api(self, provider: str, model: str, messages: list[dict[str, str]],
                  json_mode: bool, temperature: float) -> dict[str, Any]:
        key = get_secret("api_key", self.secrets)
        if not key:
            raise LLMError("No API key set. Add one in Settings or data/secrets.json (or THINKTANK_API_KEY).")
        if not model:
            raise LLMError("No API model set. Set a default API model or per-role override in Settings.")
        return self._call_openai("API", _api_base(self.config), key, model, messages, json_mode, temperature)

    def _call_openai(self, label: str, base: str, key: str, model: str, messages: list[dict[str, str]],
                     json_mode: bool, temperature: float, extra: dict[str, Any] | None = None,
                     *, local: bool = False) -> dict[str, Any]:
        url = base + "/chat/completions" if not base.endswith("/chat/completions") else base
        headers = {"Authorization": f"Bearer {key}", "Content-Type": "application/json"}
        payload: dict[str, Any] = {
            "model": model,
            "messages": messages,
            "temperature": temperature,
            "stream": False,
            **(extra or {}),
        }
        if json_mode:
            payload["response_format"] = {"type": "json_object"}
        client = self._client(local=local)

        resp = client.post(url, json=payload, headers=headers)
        if resp.status_code in (400, 422) and json_mode and "response_format" in payload:
            # Some compatible servers do not support response_format.
            payload.pop("response_format", None)
            resp = client.post(url, json=payload, headers=headers)
        if resp.status_code >= 300:
            raise LLMError(self._response_error(label, url, resp))
        try:
            data = resp.json()
        except ValueError as exc:
            raise LLMError(f"{label} returned invalid JSON envelope") from exc
        if data.get("error"):
            error = data["error"]
            if isinstance(error, dict):
                error = error.get("message") or str(error)
            raise LLMError(f"{label} error: {str(error)[:300]}")
        choices = data.get("choices") or []
        if not choices:
            raise LLMError(f"{label} returned no choices")
        content = _as_text((choices[0].get("message") or {}).get("content"))
        usage = data.get("usage") or {}
        prompt_tokens = int(usage.get("prompt_tokens") or 0)
        completion_tokens = int(usage.get("completion_tokens") or 0)
        if not usage.get("total_tokens"):
            total = prompt_tokens + completion_tokens
        else:
            total = int(usage.get("total_tokens"))
            if prompt_tokens + completion_tokens == 0:
                prompt_tokens, completion_tokens = 0, total
        return {
            "text": content,
            "prompt_tokens": prompt_tokens,
            "completion_tokens": completion_tokens,
        }

    def _response_error(self, label: str, url: str, resp: httpx.Response) -> str:
        secrets = getattr(self, "secrets", None)
        if resp.is_redirect:
            return redact(f"{label} at {url} points to another address ({resp.headers.get('location', '')[:200]}). If that is the right one, set it in Settings.", secrets)
        snippet = ""
        try:
            snippet = resp.text[:300].replace("\n", " ")
        except Exception:
            pass
        return redact(f"{label} request failed ({resp.status_code}) at {url}: {snippet}", secrets)

    def chat(
        self,
        messages: list[dict[str, str]],
        role: str = "forecaster",
        json_mode: bool = True,
        temperature: float | None = None,
        purpose: str = "",
    ) -> dict[str, Any]:
        provider, model = self.route(role)
        if not model:
            raise LLMError(f"No model configured for role '{role}' (provider: {provider}).")
        self.budget.check()
        temp = self.temperature if temperature is None else float(temperature)
        last_error: Exception | None = None
        thinking = bool(self.effort)                    # it ran into THINKING_CAP: the same again would too, so the caller asks without the thinking
        for attempt in range(1 if thinking else 2):
            started = time.time()
            try:
                if provider == "ollama":
                    result = self._call_ollama(provider, model, messages, json_mode, temp)
                elif provider == "cerys":
                    result = self._call_cerys(provider, model, messages, json_mode, temp)
                else:
                    result = self._call_api(provider, model, messages, json_mode, temp)
                latency = round(time.time() - started, 2)
                self.budget.record(result["prompt_tokens"], result["completion_tokens"])
                entry = {
                    "role": role,
                    "provider": provider,
                    "model": model,
                    "purpose": purpose,
                    "prompt_tokens": result["prompt_tokens"],
                    "completion_tokens": result["completion_tokens"],
                    "latency_s": latency,
                }
                self.calls_log.append(entry)
                return {
                    "text": result["text"],
                    "model": model,
                    "provider": provider,
                    "usage": {
                        "prompt_tokens": result["prompt_tokens"],
                        "completion_tokens": result["completion_tokens"],
                        "total_tokens": result["prompt_tokens"] + result["completion_tokens"],
                    },
                    "latency_s": latency,
                }
            except (httpx.TimeoutException, httpx.TransportError) as exc:
                last_error = LLMError(redact(f"{provider} model '{model}' network error: {exc}", self.secrets))
                if attempt == 0 and not thinking:
                    time.sleep(1.0)
                    continue
                raise last_error from exc
            except LLMError as exc:
                last_error = exc
                # Retry only transient server-side failures once.
                transient = any(code in str(exc) for code in ("(502)", "(503)", "(504)", "(500)", "(429)"))
                if attempt == 0 and transient and not thinking:
                    time.sleep(1.0)
                    continue
                raise
        raise last_error or LLMError("model call failed")

    # ---------- streaming (the council's live lines) ----------

    def chat_stream(
        self,
        messages: list[dict[str, str]],
        role: str,
        temperature: float | None = None,
        purpose: str = "",
        on_delta: Callable[[str], None] | None = None,
        max_tokens: int | None = None,
        effort: str = "",
    ) -> dict[str, Any]:
        """A plain-text reply, streamed: ``on_delta`` gets each piece as it arrives. ``on_delta`` may raise
        :class:`StreamCut` to end the reply early (the connection is closed, so the model stops); the result then has
        ``cut: True`` and the text so far. A server that answers in one piece is fine too (one delta). Counts against
        the budget like :meth:`chat`; usage is estimated when the server doesn't report it on a stream."""
        provider, model = self.route(role)
        if not model:
            raise LLMError(f"No model configured for role '{role}' (provider: {provider}).")
        self.budget.check()
        temp = self.temperature if temperature is None else float(temperature)
        used_effort = effort or self.effort
        state: dict[str, Any] = {"parts": [], "prompt_tokens": 0, "completion_tokens": 0, "cut": False}

        def deliver(chunk: str) -> None:
            if not chunk:
                return
            if on_delta is not None:
                on_delta(chunk)                       # a StreamCut here: this piece was never shown, so not kept
            state["parts"].append(chunk)

        started = time.time()
        try:
            for attempt in range(2):
                try:
                    if provider == "ollama":
                        self._stream_ollama(model, messages, temp, max_tokens, deliver, state)
                    elif provider == "cerys":
                        key = cerys_key(self.config)
                        if not key:
                            raise LLMError(CERYS_NO_KEY)
                        extra = ({"reasoning_effort": used_effort,
                                  "max_tokens": max(THINKING_CAP, int(max_tokens or 0))}
                                 if used_effort else None)
                        self._stream_openai("Cerys's brain", _cerys_base(self.config), key, CERYS_MODEL, messages,
                                            temp, max_tokens, deliver, state, extra=extra, local=True)
                    else:
                        key = get_secret("api_key", self.secrets)
                        if not key:
                            raise LLMError("No API key set. Add one in Settings or data/secrets.json "
                                           "(or THINKTANK_API_KEY).")
                        self._stream_openai("API", _api_base(self.config), key, model, messages, temp, max_tokens,
                                            deliver, state)
                    break
                except StreamCut:
                    state["cut"] = True
                    break
                except (httpx.TimeoutException, httpx.TransportError) as exc:
                    if attempt == 0 and not state["parts"]:
                        time.sleep(1.0)
                        continue
                    raise LLMError(redact(f"{provider} model '{model}' network error: {exc}", self.secrets)) from exc
                except LLMError as exc:
                    transient = any(code in str(exc) for code in ("(502)", "(503)", "(504)", "(500)", "(429)"))
                    if attempt == 0 and transient and not state["parts"]:
                        time.sleep(1.0)
                        continue
                    raise
        finally:
            text = "".join(state["parts"])
            if text or state["prompt_tokens"] or state["completion_tokens"]:
                prompt_tokens = state["prompt_tokens"] or estimate_tokens(
                    " ".join(str(m.get("content") or "") for m in messages))
                completion_tokens = state["completion_tokens"] or estimate_tokens(text)
                state["prompt_tokens"], state["completion_tokens"] = prompt_tokens, completion_tokens
                self.budget.record(prompt_tokens, completion_tokens)
                self.calls_log.append({
                    "role": role, "provider": provider, "model": model, "purpose": purpose,
                    "prompt_tokens": prompt_tokens, "completion_tokens": completion_tokens,
                    "latency_s": round(time.time() - started, 2), "streamed": True,
                })
        return {
            "text": "".join(state["parts"]),
            "model": model,
            "provider": provider,
            "cut": state["cut"],
            "usage": {"prompt_tokens": state["prompt_tokens"], "completion_tokens": state["completion_tokens"],
                      "total_tokens": state["prompt_tokens"] + state["completion_tokens"]},
            "latency_s": round(time.time() - started, 2),
        }

    def _stream_openai(self, label: str, base: str, key: str, model: str, messages: list[dict[str, str]],
                       temperature: float, max_tokens: int | None, deliver: Callable[[str], None],
                       state: dict[str, Any], extra: dict[str, Any] | None = None,
                       *, local: bool = False) -> None:
        url = base + "/chat/completions" if not base.endswith("/chat/completions") else base
        headers = {"Authorization": f"Bearer {key}", "Content-Type": "application/json",
                   "Accept": "text/event-stream"}
        payload: dict[str, Any] = {"model": model, "messages": messages, "temperature": temperature, "stream": True,
                                   "stream_options": {"include_usage": True}}
        if max_tokens:
            payload["max_tokens"] = int(max_tokens)
        if extra:
            payload.update(extra)
        client = self._client(local=local)
        for attempt in range(2):
            with client.stream("POST", url, json=payload, headers=headers) as resp:
                if resp.status_code in (400, 422) and attempt == 0 and (
                        "stream_options" in payload or "max_tokens" in payload or "reasoning_effort" in payload):
                    # Some compatible servers reject stream_options/max_tokens/reasoning_effort: try once without them.
                    resp.read()
                    payload.pop("stream_options", None)
                    payload.pop("max_tokens", None)
                    payload.pop("reasoning_effort", None)
                    continue
                if resp.status_code >= 400:
                    resp.read()
                    raise LLMError(self._response_error(label, url, resp))
                if "text/event-stream" not in resp.headers.get("content-type", ""):
                    # It answered in one piece: take that.
                    resp.read()
                    try:
                        data = resp.json()
                    except ValueError as exc:
                        raise LLMError(f"{label} returned invalid JSON envelope") from exc
                    if data.get("error"):
                        error = data["error"]
                        raise LLMError(f"{label} error: {str(error.get('message') if isinstance(error, dict) else error)[:300]}")
                    choices = data.get("choices") or []
                    usage = data.get("usage") or {}
                    state["prompt_tokens"] = int(usage.get("prompt_tokens") or 0)
                    state["completion_tokens"] = int(usage.get("completion_tokens") or 0)
                    if choices:
                        deliver(_as_text((choices[0].get("message") or {}).get("content")))
                    return
                for line in resp.iter_lines():
                    if not line or not line.startswith("data:"):
                        continue
                    data_text = line[5:].strip()
                    if data_text == "[DONE]":
                        break
                    try:
                        obj = json.loads(data_text)
                    except ValueError:
                        continue
                    if not isinstance(obj, dict):
                        continue
                    if obj.get("error"):
                        error = obj["error"]
                        raise LLMError(f"{label} error: {str(error.get('message') if isinstance(error, dict) else error)[:300]}")
                    usage = obj.get("usage")
                    if isinstance(usage, dict):
                        state["prompt_tokens"] = int(usage.get("prompt_tokens") or 0)
                        state["completion_tokens"] = int(usage.get("completion_tokens") or 0)
                    for choice in obj.get("choices") or []:
                        if isinstance(choice, dict):
                            deliver(_as_text((choice.get("delta") or {}).get("content")))
                return

    def _stream_ollama(self, model: str, messages: list[dict[str, str]], temperature: float,
                       max_tokens: int | None, deliver: Callable[[str], None], state: dict[str, Any]) -> None:
        url = _ollama_base(self.config) + "/api/chat"
        payload: dict[str, Any] = {"model": model, "messages": messages, "stream": True,
                                   "options": {"temperature": temperature}}
        if max_tokens:
            payload["options"]["num_predict"] = int(max_tokens)
        if _looks_like_thinking_model(model):
            payload["think"] = False
        for attempt in range(2):
            with self._client(local=True).stream("POST", url, json=payload) as resp:
                if resp.status_code in (400, 422) and attempt == 0 and "think" in payload:
                    resp.read()
                    payload.pop("think", None)        # older Ollama versions reject it
                    continue
                if resp.status_code >= 400:
                    resp.read()
                    if resp.status_code == 404:
                        raise LLMError(f"Ollama doesn't have model '{model}' (not installed). Pull it with `ollama pull {model}` or choose another model in Settings.")
                    raise LLMError(self._response_error("Ollama", url, resp))
                for line in resp.iter_lines():
                    if not line.strip():
                        continue
                    try:
                        obj = json.loads(line)
                    except ValueError:
                        continue
                    if not isinstance(obj, dict):
                        continue
                    if obj.get("error"):
                        raise LLMError(f"Ollama error: {str(obj['error'])[:300]}")
                    deliver(_as_text((obj.get("message") or {}).get("content")))
                    if obj.get("done"):
                        state["prompt_tokens"] = int(obj.get("prompt_eval_count") or 0)
                        state["completion_tokens"] = int(obj.get("eval_count") or 0)
                        break
                return

    def chat_json(
        self,
        messages: list[dict[str, str]],
        role: str,
        validator: Callable[[Any], Any] | None = None,
        temperature: float | None = None,
        purpose: str = "",
        retries: int | None = None,
        effort: str = "",
    ) -> tuple[Any, dict[str, Any]]:
        """Call the model, parse JSON, validate, and retry once on invalid output. ``effort``: see :attr:`effort`."""
        before, self.effort = self.effort, effort or self.effort
        try:
            return self._chat_json(messages, role, validator, temperature, purpose, retries)
        finally:
            self.effort = before

    def _chat_json(self, messages: list[dict[str, str]], role: str, validator: Callable[[Any], Any] | None, temperature: float | None,
                   purpose: str, retries: int | None) -> tuple[Any, dict[str, Any]]:
        max_retries = 1 if retries is None else max(0, int(retries))
        convo = list(messages)
        last_error: Exception | None = None
        last_meta: dict[str, Any] = {}
        for attempt in range(max_retries + 1):
            meta = self.chat(convo, role=role, json_mode=True, temperature=temperature, purpose=purpose)
            last_meta = meta
            try:
                data = parse_json_text(meta["text"])
                if validator is not None:
                    data = validator(data)
                return data, meta
            except Exception as exc:  # parsing/validation failure
                last_error = exc
                if attempt >= max_retries:
                    break
                convo = list(messages) + [
                    {"role": "assistant", "content": (meta.get("text") or "")[:4000]},
                    {"role": "user", "content": JSON_RETRY_PROMPT.format(reason=str(exc)[:200])},
                ]
        raise JSONResponseError(f"model returned unusable JSON for {purpose or role}: {last_error}")

    def cost_estimate(self) -> float:
        api_cfg = self.config.get("api", {})
        in_cost = float(api_cfg.get("input_cost_per_mtok") or 0.0)
        out_cost = float(api_cfg.get("output_cost_per_mtok") or 0.0)
        if in_cost <= 0 and out_cost <= 0:
            return 0.0
        total = 0.0
        for entry in self.calls_log:
            if entry["provider"] != "api":
                continue
            total += entry["prompt_tokens"] / 1_000_000 * in_cost
            total += entry["completion_tokens"] / 1_000_000 * out_cost
        return round(total, 4)

    def usage_summary(self) -> dict[str, Any]:
        usage = self.budget.usage()
        usage["cost_estimate"] = self.cost_estimate()
        usage["by_provider"] = {}
        for entry in self.calls_log:
            slot = usage["by_provider"].setdefault(entry["provider"], {"calls": 0, "models": []})
            slot["calls"] += 1
            if entry["model"] not in slot["models"]:
                slot["models"].append(entry["model"])
        return usage


def list_models(config: dict[str, Any], secrets: dict[str, str] | None = None,
                provider: str | None = None) -> dict[str, Any]:
    """List models reachable through the configured provider."""
    prov = (provider or config.get("provider") or "ollama").strip()
    if prov == "cerys":
        key = cerys_key(config)
        if not key:
            return {"provider": prov, "models": [], "error": CERYS_NO_KEY}
        url = _cerys_base(config) + "/models"
        try:
            with httpx.Client(timeout=10.0, trust_env=False) as client:
                resp = client.get(url, headers={"Authorization": f"Bearer {key}"})
            if resp.status_code >= 400:
                try:
                    detail = (resp.json().get("error") or {}).get("message") or ""
                except ValueError:
                    detail = ""
                return {"provider": prov, "models": [],
                        "error": f"Cerys's brain said {resp.status_code}" + (f": {detail}" if detail else "")}
            models = sorted({str(item.get("id")) for item in resp.json().get("data", []) if item.get("id")})
            return {"provider": prov, "models": models, "error": ""}
        except Exception as exc:
            return {"provider": prov, "models": [],
                    "error": f"Could not reach Cerys's brain at {_cerys_base(config)}: {type(exc).__name__}"}
    if prov == "api":
        key = get_secret("api_key", secrets)
        if not key:
            return {"provider": prov, "models": [], "error": "Add an API key to list models."}
        base = _api_base(config)
        url = base + "/models" if not base.endswith("/models") else base
        try:
            with httpx.Client(timeout=15.0) as client:
                resp = client.get(url, headers={"Authorization": f"Bearer {key}"})
            if resp.status_code >= 400:
                return {"provider": prov, "models": [], "error": f"API returned {resp.status_code}"}
            data = resp.json()
            models = sorted({str(item.get("id")) for item in data.get("data", []) if item.get("id")})
            return {"provider": prov, "models": models, "error": ""}
        except Exception as exc:
            return {"provider": prov, "models": [], "error": redact(f"Could not reach API: {exc}", secrets)}
    # Ollama
    url = _ollama_base(config) + "/api/tags"
    try:
        with httpx.Client(timeout=5.0, trust_env=False) as client:
            resp = client.get(url)
        if resp.status_code >= 400:
            return {"provider": "ollama", "models": [], "error": f"Ollama returned {resp.status_code}"}
        data = resp.json()
        models = sorted({str(item.get("name")) for item in data.get("models", []) if item.get("name")})
        return {"provider": "ollama", "models": models, "error": ""}
    except Exception as exc:
        return {"provider": "ollama", "models": [], "error": redact(f"Could not reach Ollama at {_ollama_base(config)}: {exc}", secrets)}


def test_model(config: dict[str, Any], secrets: dict[str, str] | None, *,
               provider: str | None = None, model: str | None = None,
               role: str | None = None) -> dict[str, Any]:
    """Send one tiny JSON request to check the model route."""
    test_cfg = json.loads(json.dumps(config))
    budget = Budget(max_calls=1, max_tokens=2000)
    overrides: dict[str, dict[str, str]] = {}
    if role and role in ("scout", "forecaster", "inventor", "critic", "judge"):
        overrides[role] = {"provider": provider or "", "model": model or ""}
        client = LLMClient(test_cfg, secrets, budget=budget, model_overrides=overrides)
        target_role = role
    else:
        prov = provider or test_cfg.get("provider") or "ollama"
        chosen_model = (model or "").strip() if prov != "cerys" else CERYS_MODEL
        if not chosen_model:
            chosen_model = (test_cfg.get("api", {}).get("default_model") if prov == "api"
                            else test_cfg.get("ollama", {}).get("default_model")) or ""
        overrides["forecaster"] = {"provider": prov, "model": chosen_model}
        client = LLMClient(test_cfg, secrets, budget=budget, model_overrides=overrides)
        target_role = "forecaster"
    provider_used, model_used = client.route(target_role)
    started = time.time()
    try:
        reply = client.chat(
            [{"role": "user", "content": 'Reply with ONLY this JSON: {"ok": true}'}],
            role=target_role, json_mode=True, temperature=0.0, purpose="connection test",
        )
        parsed = parse_json_text(reply["text"])
        return {
            "ok": True,
            "provider": provider_used,
            "model": model_used,
            "latency_s": round(time.time() - started, 2),
            "reply": reply["text"][:200],
            "parsed": parsed if isinstance(parsed, dict) else {"value": parsed},
        }
    except Exception as exc:
        return {
            "ok": False,
            "provider": provider_used,
            "model": model_used,
            "latency_s": round(time.time() - started, 2),
            "error": redact(str(exc)[:500], secrets),
        }
    finally:
        client.close()


def check_routes(config: dict[str, Any], secrets: dict[str, str] | None) -> str:
    """Before a run: every role has a model and every provider in use is reachable. "" when it's all fine, else
    what to fix (shared by the dashboard, run.py and Cerys Desktop's Think Tank tab)."""
    from .config import all_role_routes

    routes = all_role_routes(config)
    missing = [role for role, route in routes.items() if not route["model"]]
    if missing:
        return f"No model configured for: {', '.join(missing)}. Set a default model in Settings."
    for prov in dict.fromkeys(route["provider"] for route in routes.values()):
        if prov == "api" and not get_secret("api_key", secrets):
            return "API provider selected but no API key is set. Add one in Settings first."
        if prov == "ollama":
            probe = list_models(config, secrets, provider="ollama")
            if probe.get("error"):
                return f"Ollama is not reachable: {probe['error']}. Start Ollama or change the provider in Settings."
            chosen = [route["model"] for route in routes.values() if route["provider"] == "ollama" and route["model"]]
            installed = [m for m in probe.get("models", []) if m]
            have = {m.removesuffix(":latest") for m in installed}
            missing = list(dict.fromkeys(m for m in chosen if m.removesuffix(":latest") not in have))
            if missing:
                return (f"These models are not installed in Ollama: {', '.join(missing)}. "
                        f"Installed: {', '.join(installed) or 'none'}. Pull them or choose another model in Settings.")
        if prov == "cerys":
            probe = list_models(config, secrets, provider="cerys")
            if probe.get("error"):
                return probe["error"]
    return ""
