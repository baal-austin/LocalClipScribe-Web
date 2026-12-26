"""OpenAI-compatible Qwen/local LLM adapter with bounded, injectable transport."""
import asyncio
import json
import urllib.error
import urllib.request
from collections.abc import Callable
from urllib.parse import urlsplit

from app.core.domain import LLMResult, TokenUsage
from app.core.provider_errors import ProviderError, ProviderErrorCode

MAX_RESPONSE_BYTES = 2 * 1024 * 1024
MAX_PROMPT_CHARS = 200_000


def _validate_endpoint(endpoint: str) -> None:
    parsed = urlsplit(endpoint)
    if (parsed.scheme not in {"https", "http"} or not parsed.hostname or parsed.username
        or parsed.password or parsed.fragment or parsed.query
        or (parsed.hostname not in {"127.0.0.1", "localhost", "::1"}
            and parsed.port not in (None, 80, 443))
        or parsed.port == 0
        or (parsed.scheme == "http" and parsed.hostname not in {"127.0.0.1", "localhost", "::1"})):
        raise ValueError("endpoint must be HTTPS or loopback HTTP")


def _post(url: str, headers: dict, body: bytes, timeout: float) -> bytes:
    request = urllib.request.Request(url, data=body, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            if response.status != 200:
                raise ProviderError(ProviderErrorCode.TEMPORARY_FAILURE, retryable=response.status >= 500)
            data = response.read(MAX_RESPONSE_BYTES + 1)
            if len(data) > MAX_RESPONSE_BYTES:
                raise ProviderError(ProviderErrorCode.INVALID_RESULT)
            return data
    except urllib.error.HTTPError as error:
        if error.code in (401, 403):
            raise ProviderError(ProviderErrorCode.ACCESS_DENIED) from None
        if error.code == 429:
            raise ProviderError(ProviderErrorCode.RATE_LIMITED, retryable=True) from None
        if error.code >= 500:
            raise ProviderError(ProviderErrorCode.TEMPORARY_FAILURE, retryable=True) from None
        raise ProviderError(ProviderErrorCode.INVALID_RESULT) from None
    except (urllib.error.URLError, TimeoutError, OSError):
        raise ProviderError(ProviderErrorCode.TEMPORARY_FAILURE, retryable=True) from None


class OpenAICompatibleLLM:
    def __init__(self, *, endpoint: str, model: str, api_key: str | None = None,
                 timeout: float = 45, max_prompt_chars: int = MAX_PROMPT_CHARS,
                 transport: Callable = _post, require_model_id: bool = False):
        _validate_endpoint(endpoint)
        if not model or timeout <= 0 or max_prompt_chars <= 0:
            raise ValueError("invalid LLM configuration")
        self.endpoint = endpoint.rstrip("/") + "/chat/completions"
        self.model, self.api_key, self.timeout = model, api_key, timeout
        self.max_prompt_chars, self.transport = max_prompt_chars, transport
        self.require_model_id = require_model_id

    async def generate(self, messages, options, ctx) -> LLMResult:
        ctx.checkpoint()
        if options.model != self.model:
            raise ProviderError(ProviderErrorCode.MODEL_UNAVAILABLE)
        if not 1 <= options.max_output_tokens <= 8192 or not 0 <= options.temperature <= 2 or not messages:
            raise ProviderError(ProviderErrorCode.INVALID_RESULT)
        if sum(len(m.content) for m in messages) > self.max_prompt_chars:
            raise ProviderError(ProviderErrorCode.INVALID_RESULT)
        payload = {"model": self.model, "messages": [
            {"role": m.role, "content": m.content} for m in messages
        ], "max_tokens": options.max_output_tokens, "temperature": options.temperature, "stream": False}
        headers = {"Content-Type": "application/json", "Accept": "application/json"}
        if self.api_key:
            headers["Authorization"] = "Bearer " + self.api_key
        try:
            remaining = min(self.timeout, ctx.deadline - ctx.clock())
            if remaining <= 0:
                ctx.checkpoint()
            raw = await asyncio.wait_for(asyncio.to_thread(
                self.transport, self.endpoint, headers, json.dumps(payload, ensure_ascii=False).encode(), remaining
            ), timeout=remaining)
            ctx.checkpoint()
            if len(raw) > MAX_RESPONSE_BYTES:
                raise ProviderError(ProviderErrorCode.INVALID_RESULT)
            data = json.loads(raw)
            choice = data["choices"][0]
            content, finish, model = choice["message"]["content"], choice["finish_reason"], data.get("model", None if self.require_model_id else self.model)
            usage = data.get("usage", {})
            if not isinstance(content, str) or not content.strip() or not isinstance(finish, str) or not finish:
                raise ValueError
            if not isinstance(model, str) or not model:
                raise ValueError
            if finish == "length":
                raise ProviderError(ProviderErrorCode.INVALID_RESULT)
            token_usage = TokenUsage(
                input_tokens=usage.get("prompt_tokens"),
                output_tokens=usage.get("completion_tokens"),
                reasoning_tokens=usage.get("completion_tokens_details", {}).get("reasoning_tokens"),
            )
            request_id = data.get("id")
            return LLMResult(content, finish, model, token_usage, request_id)
        except ProviderError:
            raise
        except TimeoutError:
            ctx.checkpoint()
            raise ProviderError(ProviderErrorCode.TEMPORARY_FAILURE, retryable=True) from None
        except (ValueError, TypeError, KeyError, IndexError, AttributeError, json.JSONDecodeError):
            raise ProviderError(ProviderErrorCode.INVALID_RESULT) from None
