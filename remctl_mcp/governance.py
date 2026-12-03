from __future__ import annotations

import re
from collections import deque

from .constants import Env, Limits, Osc, Regex, Signal, Text
from .models import OutputChunk


class GovernanceConfig:
    @staticmethod
    def idle_ttl() -> float:
        raw = Env.get(Env.idle_ttl)
        if raw is None or raw == "":
            return Limits.idle_ttl
        try:
            return max(0.0, float(raw))
        except ValueError:
            return Limits.idle_ttl

    @staticmethod
    def max_output_bytes() -> int:
        raw = Env.get(Env.max_output)
        if raw is None or raw == "":
            return Limits.max_output_bytes
        try:
            return max(0, int(raw))
        except ValueError:
            return Limits.max_output_bytes


class OutputSanitizer:
    osc = re.compile(Osc.noise)
    csi = re.compile(Regex.ansi)
    esc = re.compile(Regex.esc)
    ctrl = re.compile(Regex.ctrl)

    @classmethod
    def clean(cls, text: str) -> str:
        if not text:
            return text
        text = cls.osc.sub(Text.empty, text)
        text = cls.csi.sub(Text.empty, text)
        text = cls.esc.sub(Text.empty, text)
        text = cls.ctrl.sub(Text.empty, text)
        return text


class SignalResolver:
    @staticmethod
    def resolve(value: str) -> str | None:
        if not value:
            return None
        if value in Signal.raw_values:
            return value
        return Signal.named.get(value.strip().upper())


class OutputRingBuffer:
    def __init__(self, max_bytes: int | None = None, max_chunks: int = Limits.chunks) -> None:
        self.max_bytes = GovernanceConfig.max_output_bytes() if max_bytes is None else max(0, max_bytes)
        self.max_chunks = max_chunks
        self.seq = 0
        self.start_cursor = 0
        self.total_bytes = 0
        self.chunks: deque[tuple[OutputChunk, int]] = deque()

    def add(self, text: str) -> int:
        if not text:
            return self.seq
        start = self.seq
        self.seq += len(text)
        size = len(text.encode(Text.encoding, errors="replace"))
        self.chunks.append((OutputChunk(seq=self.seq, text=text, start=start), size))
        self.total_bytes += size
        self._trim()
        return self.seq

    def _trim(self) -> None:
        while len(self.chunks) > self.max_chunks:
            _, size = self.chunks.popleft()
            self.total_bytes -= size
        if self.max_bytes > 0:
            while self.total_bytes > self.max_bytes and len(self.chunks) > 1:
                _, size = self.chunks.popleft()
                self.total_bytes -= size
            if self.total_bytes > self.max_bytes and len(self.chunks) == 1:
                chunk, _ = self.chunks[0]
                encoded = chunk.text.encode(Text.encoding, errors="replace")
                trimmed = encoded[-self.max_bytes:].decode(Text.encoding, errors="ignore")
                dropped_chars = len(chunk.text) - len(trimmed)
                new_chunk = OutputChunk(seq=chunk.seq, text=trimmed, start=chunk.start + dropped_chars, at=chunk.at)
                new_size = len(trimmed.encode(Text.encoding, errors="replace"))
                self.chunks[0] = (new_chunk, new_size)
                self.total_bytes = new_size
        if self.chunks:
            self.start_cursor = self.chunks[0][0].start
        else:
            self.start_cursor = self.seq

    def read(self, cursor: int, limit: int, start_seq: int = 0) -> tuple[str, int, bool, int]:
        effective = max(cursor, start_seq)
        truncated = effective < self.start_cursor
        pos_start = max(effective, self.start_cursor)
        text = ""
        nxt = pos_start
        for chunk, _ in self.chunks:
            if chunk.seq <= pos_start:
                continue
            if len(text) >= limit:
                break
            pos = max(pos_start, chunk.start)
            off = pos - chunk.start
            room = limit - len(text)
            part = chunk.text[off:off + room]
            text += part
            nxt = pos + len(part)
        return text, nxt, truncated, self.start_cursor
