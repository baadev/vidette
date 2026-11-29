"""The Claude client: the judge's questions to Anthropic's Messages API through Anthropic's
own SDK (`vidette[anthropic]`, ADR-0026). Chosen with `understanding.vlm.cloud.preset:
anthropic`; `vidette.vlm.clients.make_client` picks it by the endpoint.

The same contract as `VlmClient` (vidette.vlm.client): a system prompt, a text prompt, a
few JPEG frames and a JSON schema in; the parsed answer with latency, tokens and cost
out; `VlmError` with a `kind` for anything else. What differs:

- the answer follows the schema through structured outputs (`output_config.format`), and
  `effort` says how much the model may think first (its thinking counts in
  `max_output_tokens`);
- `cache_prefix`, the start of the text that is the same on every call (the policy), is
  marked for Anthropic's prompt cache: within five minutes of the last call it is billed
  at the cache price;
- the key is read when a call is made, never at start: `api_key`, else the file
  `api_key_file`, else `$ANTHROPIC_API_KEY`. No key, no SDK installed, a refusal by the
  vendor's safety system: each is a `VlmError`, so the judge abstains, or with
  `understanding.judge` the local model judges instead. The key is never in an error or a
  log line;
- timeouts, 429s and 5xx are retried by the SDK (`max_retries`); a request counts once
  against the day's call budget, and its estimated cost against `max_usd_per_day`;
- every call is logged at INFO: model, tokens (and how many came from the cache), images,
  cost and time. The day's totals are in the server's ledger (the bot's /status).
"""

from __future__ import annotations

import base64
import logging
import os
import time
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal, cast

from vidette.core.config import ANTHROPIC_KEY_ENV
from vidette.vlm.budget import Pace, UsageLedger
from vidette.vlm.client import (
    VlmAnswer,
    VlmError,
    check_budget,
    estimate_usd,
    parse_json_answer,
)
from vidette.vlm.endpoint import VlmEndpoint
from vidette.vlm.gate import SlotGate

if TYPE_CHECKING:
    from anthropic import AsyncAnthropic
    from anthropic.types import ImageBlockParam, Message, OutputConfigParam, TextBlockParam

logger = logging.getLogger(__name__)

Effort = Literal["low", "medium", "high", "xhigh", "max"]
SdkFactory = Callable[[VlmEndpoint, str], "AsyncAnthropic"]
INSTALL_HINT = "install `vidette[anthropic]` (uv sync --extra anthropic)"


def sdk_client(endpoint: VlmEndpoint, api_key: str) -> AsyncAnthropic:
    """The SDK's async client for this endpoint, with the key given explicitly: never a
    profile or token the machine happens to have. Tests pass a stub factory instead."""
    try:
        import anthropic
    except ImportError as exc:
        raise VlmError(
            "unavailable", f"the Anthropic SDK is not installed: {INSTALL_HINT}", sent=False
        ) from exc
    return anthropic.AsyncAnthropic(
        api_key=api_key,
        base_url=endpoint.base_url,
        timeout=endpoint.timeout_s,
        max_retries=endpoint.max_retries,
    )


def sdk_error(exc: BaseException, endpoint: VlmEndpoint) -> VlmError | None:
    """The SDK's typed errors as `VlmError`, most specific first; None for anything else
    (it is not the SDK's, let it surface). Messages never carry the key."""
    try:
        import anthropic
    except ImportError:
        return None
    host, model = endpoint.host, endpoint.model
    if isinstance(exc, anthropic.APITimeoutError):
        return VlmError(
            "timeout",
            f"{host} did not answer within {endpoint.timeout_s:g} s "
            f"({endpoint.max_retries} retries)",
        )
    if isinstance(exc, anthropic.APIConnectionError):
        return VlmError("network", f"cannot reach {host}: {type(exc).__name__}")
    if isinstance(exc, anthropic.AuthenticationError | anthropic.PermissionDeniedError):
        return VlmError("auth", f"{host} rejected the API key (HTTP {exc.status_code})")
    if isinstance(exc, anthropic.PaymentRequiredError):
        return VlmError("auth", f"{host} refused for billing (HTTP 402): check the credit")
    if isinstance(exc, anthropic.NotFoundError):
        return VlmError(
            "not_found", f"{host}: model '{model}' not found; check it against Anthropic's list"
        )
    if isinstance(exc, anthropic.RateLimitError):
        return VlmError("rate_limited", f"{host} is rate limiting (HTTP 429)")
    if isinstance(exc, anthropic.APIStatusError):
        detail = " ".join(str(exc.message).split())[:200]
        return VlmError("server", f"{host} answered HTTP {exc.status_code}: {detail}")
    if isinstance(exc, anthropic.AnthropicError):
        return VlmError("server", f"{host}: {type(exc).__name__}")
    return None


class ClaudeClient:
    """See the module docstring. `sdk` builds the SDK client from the endpoint and the key
    (default: `sdk_client`); a stub in tests, so nothing leaves the machine."""

    def __init__(
        self,
        endpoint: VlmEndpoint,
        *,
        ledger: UsageLedger,
        sdk: SdkFactory | None = None,
        clock: Callable[[], float] = time.monotonic,
        gate: SlotGate | None = None,
        background: bool = False,
    ) -> None:
        self.endpoint = endpoint
        self.gate = gate
        self.background = background
        self._ledger = ledger
        self._factory: SdkFactory = sdk or sdk_client
        self._clock = clock
        self._pace = Pace(endpoint.max_calls_per_minute)
        self._client: AsyncAnthropic | None = None
        self._client_key: str | None = None
        self._mode_warned = False

    async def aclose(self) -> None:
        client, self._client = self._client, None
        if client is not None:
            await client.close()

    def api_key(self) -> str:
        """`api_key`, else the key file, else $ANTHROPIC_API_KEY; read on every call, so a
        key dropped in later works without a restart."""
        endpoint = self.endpoint
        if endpoint.api_key and endpoint.api_key.strip():
            return endpoint.api_key.strip()
        path = endpoint.api_key_file
        if path is not None:
            key = self._read_key(path)
            if key:
                return key
        key = os.environ.get(ANTHROPIC_KEY_ENV, "").strip()
        if key:
            return key
        where = f"{path} (chmod 600)" if path else f"api_key_file or ${ANTHROPIC_KEY_ENV}"
        raise VlmError("auth", f"no Anthropic API key yet: put it in {where}", sent=False)

    def _read_key(self, path: Path) -> str:
        try:
            key = path.read_text(encoding="utf-8").strip()
            mode = path.stat().st_mode
        except FileNotFoundError:
            return ""
        except OSError as exc:
            raise VlmError(
                "auth", f"cannot read the API key file {path}: {type(exc).__name__}", sent=False
            ) from exc
        if key and mode & 0o077 and not self._mode_warned:
            self._mode_warned = True
            logger.warning("%s can be read by other users of this machine: chmod 600 it", path)
        return key

    def sdk(self) -> AsyncAnthropic:
        """The SDK client for the key in force now (built again when the key changed); a
        `VlmError` without a key or the SDK. The assistant's questions to Claude
        (vidette.assistant.claude) use it too."""
        key = self.api_key()
        if self._client is None or key != self._client_key:
            self._client = self._factory(self.endpoint, key)
            self._client_key = key
        return self._client

    def redact(self, error: VlmError) -> VlmError:
        """The error without the key, for a server that echoes what it was sent."""
        key = self._client_key
        if key and key in str(error):
            return VlmError(error.kind, str(error).replace(key, "***"))
        return error

    async def ask(
        self,
        *,
        system: str,
        text: str,
        images: list[bytes],
        schema: dict[str, Any],
        schema_name: str,
        cache_prefix: str | None = None,
        captions: list[str] | None = None,
    ) -> VlmAnswer:
        endpoint = self.endpoint
        check_budget(endpoint, await self._ledger.today(endpoint.backend.value))
        client = self.sdk()  # no key, no SDK: a VlmError before anything is counted
        blocks: list[TextBlockParam | ImageBlockParam] = []
        if cache_prefix and len(cache_prefix) < len(text) and text.startswith(cache_prefix):
            blocks.append(
                {"type": "text", "text": cache_prefix, "cache_control": {"type": "ephemeral"}}
            )
            blocks.append({"type": "text", "text": text[len(cache_prefix) :]})
        else:
            blocks.append({"type": "text", "text": text})
        for image, caption in zip(images, captions or [""] * len(images), strict=True):
            if caption:  # which picture this is, where the model sees it
                blocks.append({"type": "text", "text": caption})
            data = base64.standard_b64encode(image).decode("ascii")
            blocks.append(
                {
                    "type": "image",
                    "source": {"type": "base64", "media_type": "image/jpeg", "data": data},
                }
            )
        output: OutputConfigParam = {"format": {"type": "json_schema", "schema": schema}}
        if endpoint.effort:
            output["effort"] = cast(Effort, endpoint.effort)
        if self.gate is None:
            return await self._call(client, system, blocks, output, len(images))
        hold = self.gate.background() if self.background else self.gate.live()
        async with hold:
            return await self._call(client, system, blocks, output, len(images))

    async def _call(
        self,
        client: AsyncAnthropic,
        system: str,
        blocks: list[TextBlockParam | ImageBlockParam],
        output: OutputConfigParam,
        images: int,
    ) -> VlmAnswer:
        endpoint = self.endpoint
        backend = endpoint.backend.value
        await self._pace.wait()
        started = self._clock()
        try:
            message: Message = await client.messages.create(
                model=endpoint.model,
                max_tokens=endpoint.max_output_tokens,
                system=system,
                messages=[{"role": "user", "content": blocks}],
                output_config=output,
            )
        except Exception as exc:
            mapped = sdk_error(exc, endpoint)
            if mapped is None:
                raise
            raise self.redact(mapped) from exc
        finally:
            await self._ledger.add(backend, calls=1, usd=0.0)
        latency = self._clock() - started
        usage = message.usage
        read = usage.cache_read_input_tokens or 0
        write = usage.cache_creation_input_tokens or 0
        tokens_in = usage.input_tokens + read + write
        usd = estimate_usd(
            endpoint, tokens_in=usage.input_tokens, tokens_out=usage.output_tokens,
            images=images, cache_read=read, cache_write=write,
        )  # fmt: skip
        if usd:
            await self._ledger.add(backend, calls=0, usd=usd)
        model = message.model or endpoint.model
        cost = f"${usd:.5f}" if usd is not None else "cost unknown (no prices set)"
        logger.info(
            "claude %s: %d tokens in (%d from cache, %d to cache), %d out, %d image(s), "
            "%s, %.1f s, %s",
            model, tokens_in, read, write, usage.output_tokens, images, cost, latency,
            message.stop_reason,
        )  # fmt: skip
        if message.stop_reason == "refusal":
            details = message.stop_details
            category = details.category if details is not None else None
            raise VlmError(
                "refused",
                f"{endpoint.host} declined to judge these frames ({category or 'no category'})",
            )
        answer = "".join(block.text for block in message.content if block.type == "text")
        if message.stop_reason == "max_tokens" and not answer.strip():
            raise VlmError(
                "bad_answer",
                f"{endpoint.host}: the answer was cut at max_output_tokens "
                f"{endpoint.max_output_tokens} before any text; raise it or lower effort",
            )
        return VlmAnswer(
            data=parse_json_answer(answer),
            latency_s=round(latency, 3),
            tokens_in=tokens_in,
            tokens_out=usage.output_tokens,
            usd=usd,
            images=images,
            model=model,
            calls=1,
            tokens_cached=read,
        )
