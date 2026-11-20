"""Room for the answer in a local model's slot (llama.cpp): the prompt and the answer share
the slot's context, so a prompt that leaves no room fails twice over: refused outright
when it is larger than the slot (HTTP 400, a retry with smaller frames), or answered
until the slot is full, the JSON cut off mid-sentence, and the call wasted. On a test
deployment, with a 2048-token slot, four frames at 576 px and a Russian description,
prompts of 1817 to 1943 tokens left 105 to 230 tokens for the answer and 4 % of the
local model's answers were cut off (about 35 s of the shared slot each).

`SlotBudget` measures instead of guessing: every answer says how many tokens its prompt
took (the server counts them), and a refusal or a cut-off answer says how large the slot
is. Before the next call on the same camera it estimates the new prompt from the last
one measured there (the text's length apart, and the frames' sizes apart), and picks the
largest frame size that leaves `answer` tokens free. Until it has measured anything, the
configured size is sent as before.

Images are counted as a Qwen3 vision model on llama.cpp was measured to count them, a
token per 32×32 pixels; text at three characters a token, fewer than English has, so a
longer text is estimated larger than it is. Both err on the side of room for the answer,
and every answer measures again.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field

ANSWER_TOKENS = 220  # kept free: one JSON object with a one-sentence description in Russian
CHARS_PER_TOKEN = 3.0  # fewer characters a token than English text has: estimates err high
PATCH_PX = 32
MIN_SIDE = 384  # smaller frames than this say too little: the optional text goes first
SIDE_STEP = 32


def image_tokens(sizes: list[tuple[int, int]]) -> int:
    """A token per PATCH_PX × PATCH_PX pixels: four frames at 640 × 360 came to 888 tokens
    and at 576 × 324 to 728 on a llama-server with a Qwen3 vision model (docs/vlm.md)."""
    return math.ceil(sum(w * h for w, h in sizes) / (PATCH_PX * PATCH_PX))


def scaled(size: tuple[int, int], side: int) -> tuple[int, int]:
    """A frame of `size` shrunk so its longer side is at most `side` (ffmpeg's even
    dimensions, `vidette.ffmpeg.scale_filter`)."""
    w, h = size
    longest = max(w, h)
    if longest <= side:
        return w, h
    if w >= h:
        return side, max(2, round(h * side / w / 2) * 2)
    return max(2, round(w * side / h / 2) * 2), side


def jpeg_size(data: bytes) -> tuple[int, int] | None:
    """Width and height from a JPEG's frame header; None when it is not one."""
    if len(data) < 4 or data[:2] != b"\xff\xd8":
        return None
    at = 2
    while at + 9 < len(data):
        if data[at] != 0xFF:
            return None
        marker = data[at + 1]
        if marker in (0xD8, 0x01) or 0xD0 <= marker <= 0xD7:
            at += 2
            continue
        length = int.from_bytes(data[at + 2 : at + 4], "big")
        if marker in (0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE):
            h = int.from_bytes(data[at + 5 : at + 7], "big")
            w = int.from_bytes(data[at + 7 : at + 9], "big")
            return (w, h) if w and h else None
        at += 2 + length
    return None


@dataclass(frozen=True)
class Measured:
    prompt_tokens: int  # as the server counted them
    text_chars: int
    sizes: tuple[tuple[int, int], ...]  # the images sent


@dataclass
class SlotBudget:
    """See the module docstring. `context`: the slot's size in tokens, when known (from
    the config, or learned from the server); per key (a camera), the last prompt measured."""

    context: int | None = None
    answer: int = ANSWER_TOKENS
    last: dict[str, Measured] = field(default_factory=dict)
    shrunk: int = 0  # calls sent with smaller frames than configured, to leave room
    tight: int = 0  # calls that did not fit even at MIN_SIDE

    def learn(
        self,
        key: str,
        prompt_tokens: int | None,
        text_chars: int,
        sizes: list[tuple[int, int]],
        *,
        context: int | None = None,
    ) -> None:
        if context is not None and context > 0:
            self.context = context
        if prompt_tokens is not None and prompt_tokens > 0:
            self.last[key] = Measured(prompt_tokens, text_chars, tuple(sizes))

    def estimate(self, key: str, text_chars: int, sizes: list[tuple[int, int]]) -> int | None:
        """The prompt's tokens, from the last one measured for `key`; None before any."""
        seen = self.last.get(key)
        if seen is None:
            return None
        text = math.ceil((text_chars - seen.text_chars) / CHARS_PER_TOKEN)
        return seen.prompt_tokens + text + image_tokens(sizes) - image_tokens(list(seen.sizes))

    def side(
        self, key: str, text_chars: int, frames: list[tuple[int, int]], max_side: int
    ) -> tuple[int, bool]:
        """The largest frame side, from `max_side` down to MIN_SIDE, at which the prompt
        leaves `answer` tokens free, and whether it fits at all (False: MIN_SIDE, and the
        caller drops what it can do without). `max_side` while nothing is known."""
        if self.context is None or key not in self.last:
            return max_side, True
        room = self.context - self.answer
        floor = min(MIN_SIDE, max_side)
        steps = range(max_side - max_side % SIDE_STEP, floor - 1, -SIDE_STEP)
        for side in dict.fromkeys(s for s in (max_side, *steps) if floor <= s <= max_side):
            estimate = self.estimate(key, text_chars, [scaled(f, side) for f in frames])
            if estimate is not None and estimate <= room:
                return side, True
        return floor, False
