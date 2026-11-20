"""The client for an endpoint: Anthropic's API through its SDK (vidette.vlm.claude), every
other backend through the OpenAI-compatible client (vidette.vlm.client)."""

from __future__ import annotations

from vidette.vlm.budget import UsageLedger
from vidette.vlm.client import VisionClient, VlmClient
from vidette.vlm.endpoint import VlmEndpoint
from vidette.vlm.gate import SlotGate


def make_client(
    endpoint: VlmEndpoint,
    *,
    ledger: UsageLedger,
    gate: SlotGate | None = None,
    background: bool = False,
) -> VisionClient:
    if endpoint.api == "anthropic":
        from vidette.vlm.claude import ClaudeClient

        return ClaudeClient(endpoint, ledger=ledger, gate=gate, background=background)
    return VlmClient(endpoint, ledger=ledger, gate=gate, background=background)
