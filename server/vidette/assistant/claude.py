"""The assistant's questions to Claude: Anthropic's Messages API with native tool use, through
the judge's own client (vidette.vlm.claude: the key file, the SDK client, its timeout and
retries, its errors). Chosen when the assistant answers from the cloud and
`understanding.vlm.cloud` is the anthropic preset (ADR-0044).

    a call ─▶ may it go? the paid model switched off (`vlm.cloud.off`), the day's spend at
              the cap, the assistant's own calls spent, no key or SDK: a `VlmError`, and
              the local model answers instead (vidette.assistant.agent)
           ─▶ messages.create: the tools and the stable part of the system prompt marked
              for the prompt cache, the volatile part (the time, the event) after it
           ─▶ counted: the call in the assistant's day (`assistant-cloud`), its estimated
              cost in the cloud's day (`cloud`), the same day the judge's
              `max_usd_per_day` reads; logged at INFO without the question

The cap: a chat question never takes the day past `max_usd_per_day`. With `on_budget: ask`
and the owner's «go on» today, up to the safety stop (ASK_HARD_STOP_TIMES the cap) like the
judge. Prices unset: the cost is unknown and no cap can apply, as for the judge.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from vidette.vlm.budget import DayUsage, UsageLedger
from vidette.vlm.claude import ClaudeClient, SdkFactory, sdk_error
from vidette.vlm.client import VlmError, estimate_usd
from vidette.vlm.endpoint import VlmEndpoint
from vidette.vlm.softcap import PAID, CloudSwitch

if TYPE_CHECKING:
    from anthropic.types import Message, MessageParam, TextBlockParam, ToolParam

logger = logging.getLogger(__name__)

LEDGER = "assistant-cloud"  # the assistant's calls to the cloud, as before ADR-0044


def anthropic_tools(specs: list[dict[str, Any]]) -> list[ToolParam]:
    """The tool list (OpenAI function specs: name, description, parameters) as Anthropic's
    `tools`. Same order, same bytes on every call, so it stays in the prompt cache."""
    return [
        {
            "name": str(spec["name"]),
            "description": str(spec.get("description") or ""),
            "input_schema": dict(spec.get("parameters") or {"type": "object", "properties": {}}),
        }
        for spec in specs
    ]


def system_blocks(stable: str, volatile: str) -> list[TextBlockParam]:
    """The system prompt in two blocks: what is the same on every question (the rules, the
    cameras), marked for the cache together with the tools before it, then what is not."""
    blocks: list[TextBlockParam] = [
        {"type": "text", "text": stable, "cache_control": {"type": "ephemeral"}}
    ]
    if volatile:
        blocks.append({"type": "text", "text": volatile})
    return blocks


def over_cap(endpoint: VlmEndpoint, usage: DayUsage, *, go_on: bool) -> str | None:
    """Why the cloud's day of spending stops a chat question; None when it does not.
    `go_on`: the owner said «go on» to today's question (on_budget: ask)."""
    asked = endpoint.ask_usd_per_day
    cap = endpoint.max_usd_per_day if asked is None or go_on else asked
    if cap is not None and usage.usd >= cap:
        return f"today's cloud spend ${usage.usd:.2f} reached ${cap:.2f}"
    return None


class ClaudeChat:
    """See the module docstring. `sdk` builds the SDK client (a stub in tests)."""

    def __init__(
        self,
        endpoint: VlmEndpoint,
        *,
        ledger: UsageLedger,
        max_calls_per_day: int,
        switch: CloudSwitch | None = None,
        sdk: SdkFactory | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.endpoint = endpoint
        self._client = ClaudeClient(endpoint, ledger=ledger, sdk=sdk)  # key, SDK, errors
        self._ledger = ledger
        self._max_calls = max_calls_per_day
        self._switch = switch
        self._clock = clock

    async def aclose(self) -> None:
        await self._client.aclose()

    async def check(self) -> None:
        """A `VlmError` when no call may go now; nothing is counted or sent."""
        mine = await self._ledger.today(LEDGER)
        if mine.calls >= self._max_calls:
            raise VlmError(
                "budget",
                f"assistant.max_calls_per_day reached ({mine.calls}/{self._max_calls} cloud "
                "calls today)",
                sent=False,
            )
        paid = await self._ledger.today(PAID)
        if paid.off is not None:
            raise VlmError("off", f"the paid model is switched off ({paid.off})", sent=False)
        question = self._switch.question() if self._switch is not None else None
        go_on = question is not None and question.answer == "continue"
        why = over_cap(self.endpoint, paid, go_on=go_on)
        if why is not None:
            raise VlmError("budget", why, sent=False)
        self._client.sdk()  # no key, no SDK: said now

    async def ask(
        self,
        *,
        system: list[TextBlockParam],
        messages: list[MessageParam],
        tools: list[ToolParam],
    ) -> Message:
        await self.check()
        endpoint = self.endpoint
        client = self._client.sdk()
        extra: dict[str, Any] = {}
        if endpoint.effort:
            extra["output_config"] = {"effort": endpoint.effort}
        started = self._clock()
        try:
            message: Message = await client.messages.create(
                model=endpoint.model,
                max_tokens=endpoint.max_output_tokens,
                system=system,
                messages=messages,
                tools=tools,
                **extra,
            )
        except Exception as exc:
            mapped = sdk_error(exc, endpoint)
            if mapped is None:
                raise
            raise self._client.redact(mapped) from exc
        finally:
            await self._ledger.add(LEDGER, calls=1, usd=0.0)
        latency = self._clock() - started
        usage = message.usage
        read = usage.cache_read_input_tokens or 0
        write = usage.cache_creation_input_tokens or 0
        usd = estimate_usd(
            endpoint, tokens_in=usage.input_tokens, tokens_out=usage.output_tokens, images=0,
            cache_read=read, cache_write=write,
        )  # fmt: skip
        if usd:
            await self._ledger.add(PAID, calls=0, usd=usd)  # the judge's day: one budget
        cost = f"${usd:.5f}" if usd is not None else "cost unknown (no prices set)"
        logger.info(
            "assistant claude %s: %d tokens in (%d from cache, %d to cache), %d out, %s, "
            "%.1f s, %s",
            message.model or endpoint.model, usage.input_tokens + read + write, read, write,
            usage.output_tokens, cost, latency, message.stop_reason,
        )  # fmt: skip
        if message.stop_reason == "refusal":
            details = message.stop_details
            category = details.category if details is not None else None
            raise VlmError(
                "refused", f"{endpoint.host} declined the question ({category or 'no category'})"
            )
        return message
