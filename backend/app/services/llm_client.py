"""Optional LLM access behind a provider-neutral client.

Mock-first: with no API key the client is inert and the deterministic query
engine answers on its own. A key enables exactly one thing, routing a question
the keyword matcher could not place onto a whitelisted intent.

Provider selection: mock if forced, else Anthropic if ANTHROPIC_API_KEY is
set, else OpenAI if OPENAI_API_KEY is set, else mock.
"""

import json
from dataclasses import dataclass
from functools import lru_cache
from typing import Any, Optional

import structlog

from app.config import settings

logger = structlog.get_logger(__name__)

# Routing runs inside a user's request. The SDK defaults (10-minute timeout)
# would let one slow call hold a worker thread for the whole of that.
REQUEST_TIMEOUT_SECONDS = 15.0
# The SDKs already retry 408/409/429/5xx and connection errors with backoff.
SDK_MAX_RETRIES = 1
# One extra round trip when a reply that should be JSON does not parse.
JSON_REPAIR_ATTEMPTS = 1

JSON_ONLY_INSTRUCTION = (
    "\n\nRespond with ONLY valid JSON. No markdown fencing, no explanation outside the JSON."
)
JSON_REPAIR_INSTRUCTION = (
    "\n\nIMPORTANT: Your previous response was not valid JSON. "
    "Respond with ONLY valid JSON, no markdown fencing."
)
MOCK_REPLY = "Mock LLM response. Set ANTHROPIC_API_KEY or OPENAI_API_KEY for live results."


@dataclass
class LLMResponse:
    content: str
    tokens_used: int
    model: str
    raw_json: Optional[Any] = None


class _AnthropicAdapter:
    provider = "anthropic"

    def __init__(self, api_key: str, model: str):
        import anthropic

        self._client = anthropic.Anthropic(
            api_key=api_key,
            timeout=REQUEST_TIMEOUT_SECONDS,
            max_retries=SDK_MAX_RETRIES,
        )
        self.model = model

    def complete(self, prompt: str, system: str, max_tokens: int, json_mode: bool) -> LLMResponse:
        response = self._client.messages.create(
            model=self.model,
            max_tokens=max_tokens,
            system=system,
            # Short classification work: low effort keeps latency and cost down.
            output_config={"effort": "low"},
            messages=[{
                "role": "user",
                "content": prompt + JSON_ONLY_INSTRUCTION if json_mode else prompt,
            }],
        )
        tokens = response.usage.input_tokens + response.usage.output_tokens
        if response.stop_reason == "refusal":
            # A declined request has no usable content; callers fall back to
            # the deterministic path.
            logger.warning("llm_refused", provider=self.provider, model=response.model)
            return LLMResponse(content="", tokens_used=tokens, model=response.model)
        # Thinking is on by default on current models, so the reply can open
        # with thinking blocks. Read text blocks by type, not by position.
        text = "".join(block.text for block in response.content if block.type == "text")
        return LLMResponse(content=text, tokens_used=tokens, model=response.model)


class _OpenAIAdapter:
    provider = "openai"

    def __init__(self, api_key: str, model: str):
        import openai

        self._client = openai.OpenAI(
            api_key=api_key,
            timeout=REQUEST_TIMEOUT_SECONDS,
            max_retries=SDK_MAX_RETRIES,
        )
        self.model = model

    def complete(self, prompt: str, system: str, max_tokens: int, json_mode: bool) -> LLMResponse:
        response = self._client.chat.completions.create(
            model=self.model,
            max_tokens=max_tokens,
            messages=[
                {"role": "system", "content": system},
                {"role": "user", "content": prompt},
            ],
            **({"response_format": {"type": "json_object"}} if json_mode else {}),
        )
        return LLMResponse(
            content=response.choices[0].message.content or "",
            tokens_used=response.usage.total_tokens if response.usage else 0,
            model=self.model,
        )


class _MockAdapter:
    """Canned reply, no network. The default when no API key is configured."""

    provider = "mock"
    model = "mock"

    def complete(self, prompt: str, system: str, max_tokens: int, json_mode: bool) -> LLMResponse:
        return LLMResponse(content=MOCK_REPLY, tokens_used=0, model=self.model)


def _build_adapter(mock: bool):
    candidates = (
        (settings.anthropic_api_key, _AnthropicAdapter, settings.anthropic_model),
        (settings.openai_api_key, _OpenAIAdapter, settings.openai_model),
    )
    if not mock:
        for api_key, adapter_class, model in candidates:
            if not api_key:
                continue
            try:
                return adapter_class(api_key, model)
            except Exception:
                logger.warning(
                    "llm_provider_init_failed", provider=adapter_class.provider, exc_info=True,
                )
                break
    return _MockAdapter()


class LLMClient:
    """Provider-neutral completion client; see the module docstring for
    provider selection."""

    def __init__(self, mock: bool = False):
        self._adapter = _build_adapter(mock)
        logger.info("llm_client_initialized", provider=self.provider, model=self._adapter.model)

    @property
    def provider(self) -> str:
        return self._adapter.provider

    @property
    def is_mock(self) -> bool:
        return self.provider == "mock"

    def complete(
        self,
        prompt: str,
        system: str = "You are a helpful data analyst.",
        max_tokens: int = 2048,
        json_mode: bool = False,
    ) -> LLMResponse:
        """Send one completion. With `json_mode`, the parsed reply is on
        `raw_json` (None if it never parsed). Provider errors propagate."""
        response = self._adapter.complete(prompt, system, max_tokens, json_mode)
        if not json_mode or self.is_mock:
            return response

        response.raw_json = _parse_json(response.content)
        for _ in range(JSON_REPAIR_ATTEMPTS):
            if response.raw_json is not None or not response.content:
                break
            logger.warning("llm_json_parse_retry", provider=self.provider)
            response = self._adapter.complete(
                prompt + JSON_REPAIR_INSTRUCTION, system, max_tokens, json_mode,
            )
            response.raw_json = _parse_json(response.content)

        logger.info(
            "llm_complete", provider=self.provider, model=response.model,
            tokens=response.tokens_used,
        )
        return response

    def route_query(self, question: str, allowed_intents: list) -> Optional[dict]:
        """Map a question to ONE whitelisted intent (+ simple params) via the LLM.

        Returns ``{"intent": str, "params": dict}`` or ``None``. Returns ``None``
        in mock mode (the deterministic engine stays authoritative) and on any
        failure or out-of-whitelist answer. The model can only choose an intent
        and extract scalar params — it never produces SQL.
        """
        if self.is_mock:
            return None
        system = (
            "You are a query router for a customer-intelligence analytics tool. "
            "Map the user's question to exactly one intent from the allowed list, "
            "or 'unsupported' if none fit. Optionally extract params: 'limit' (int) "
            "for top-N questions, 'query' (string) for a customer name/company/id. "
            "Respond with ONLY a JSON object of the form "
            '{"intent": "<intent>", "params": {"limit": <int?>, "query": "<str?>"}}.'
        )
        prompt = f"Allowed intents: {', '.join(allowed_intents)}\nQuestion: {question}"
        try:
            data = self.complete(prompt=prompt, system=system, json_mode=True).raw_json
        except Exception as exc:
            # Routing is an enhancement: any provider failure falls back to the
            # deterministic answer. Log the type so a misconfiguration (bad key,
            # unknown model) is not mistaken for a transient blip.
            logger.warning(
                "query_routing_failed",
                provider=self.provider,
                error_type=type(exc).__name__,
                error=str(exc),
            )
            return None

        if not isinstance(data, dict):
            return None
        intent = data.get("intent")
        if not isinstance(intent, str) or intent not in allowed_intents:
            return None
        params = data.get("params")
        return {"intent": intent, "params": params if isinstance(params, dict) else {}}


@lru_cache(maxsize=1)
def get_llm_client() -> LLMClient:
    """Process-wide client, so requests share one SDK connection pool instead
    of building a new client (and logging its startup) per question."""
    return LLMClient()


def _parse_json(text: str) -> Optional[Any]:
    """Try to parse JSON from LLM output, stripping markdown fences if present."""
    text = text.strip()
    if text.startswith("```"):
        text = "\n".join(
            line for line in text.split("\n") if not line.strip().startswith("```")
        ).strip()
    try:
        return json.loads(text)
    except ValueError:
        return None
