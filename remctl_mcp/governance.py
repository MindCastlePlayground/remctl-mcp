from __future__ import annotations

import os
import re
import time
import uuid
from collections import deque
from pathlib import Path

from .constants import ContextProfile, Default, Env, Field, Limits, Osc, OutputConst, Regex, Signal, Text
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

    @staticmethod
    def context_profile() -> str:
        raw = (Env.get(Env.context_profile) or "").strip().lower()
        if raw in ContextProfile.values:
            return raw
        return ContextProfile.default

    @classmethod
    def inline_budget(cls) -> tuple[int, int, int]:
        profile = cls.context_profile()
        if profile == ContextProfile.full:
            return 0, 0, 0
        raw_bytes = Env.get(Env.inline_max_bytes)
        override: int | None = None
        if raw_bytes is not None and raw_bytes != "":
            try:
                override = max(0, int(raw_bytes))
            except ValueError:
                override = None
        if override == 0:
            return 0, 0, 0
        if profile == ContextProfile.standard:
            max_b = override if override is not None else OutputConst.standard_bytes
            return max_b, OutputConst.standard_lines, max(max_b * 2, OutputConst.standard_total_bytes)
        max_b = override if override is not None else OutputConst.compact_bytes
        return max_b, OutputConst.compact_lines, max(max_b * 2, OutputConst.compact_total_bytes)

    @classmethod
    def default_read_limit(cls) -> int:
        profile = cls.context_profile()
        if profile == ContextProfile.full:
            return Default.read
        if profile == ContextProfile.standard:
            return OutputConst.standard_read_limit
        return OutputConst.compact_read_limit

    @staticmethod
    def artifact_ttl() -> float:
        raw = Env.get(Env.artifact_ttl)
        if raw is None or raw == "":
            return OutputConst.artifact_ttl
        try:
            return max(0.0, float(raw))
        except ValueError:
            return OutputConst.artifact_ttl

    @staticmethod
    def artifact_max_bytes() -> int:
        raw = Env.get(Env.artifact_max_bytes)
        if raw is None or raw == "":
            return OutputConst.artifact_max_bytes
        try:
            return max(0, int(raw))
        except ValueError:
            return OutputConst.artifact_max_bytes


class OutputSanitizer:
    osc = re.compile(Osc.noise)
    csi = re.compile(Regex.ansi)
    esc = re.compile(Regex.esc)
    ctrl = re.compile(Regex.ctrl)

    @classmethod
    def collapse_cr(cls, text: str) -> str:
        if "\r" not in text:
            return text
        text = text.replace("\r\n", "\n")
        if "\r" not in text:
            return text
        lines = text.split("\n")
        out: list[str] = []
        for line in lines:
            if "\r" not in line:
                out.append(line)
                continue
            parts = line.split("\r")
            picked = ""
            for part in reversed(parts):
                if part:
                    picked = part
                    break
            out.append(picked)
        return "\n".join(out)

    @classmethod
    def clean(cls, text: str) -> str:
        if not text:
            return text
        text = cls.osc.sub(Text.empty, text)
        text = cls.csi.sub(Text.empty, text)
        text = cls.esc.sub(Text.empty, text)
        text = cls.ctrl.sub(Text.empty, text)
        text = cls.collapse_cr(text)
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


class OutputFilter:
    @staticmethod
    def apply(
        text: str,
        grep: str | None = None,
        context_lines: int = 0,
        head: int | None = None,
        tail: int | None = None,
    ) -> tuple[str, bool]:
        if not text:
            return text, False
        changed = False
        lines = text.splitlines()
        if grep:
            changed = True
            ctx = max(0, int(context_lines or 0))
            try:
                pattern = re.compile(grep, re.IGNORECASE)
                hits = [idx for idx, line in enumerate(lines) if pattern.search(line)]
            except re.error:
                needle = grep.lower()
                hits = [idx for idx, line in enumerate(lines) if needle in line.lower()]
            if not hits:
                lines = []
            else:
                kept: set[int] = set()
                for idx in hits:
                    lo = max(0, idx - ctx)
                    hi = min(len(lines) - 1, idx + ctx)
                    for pos in range(lo, hi + 1):
                        kept.add(pos)
                ordered = sorted(kept)
                out: list[str] = []
                prev = -1
                for pos in ordered:
                    if prev >= 0 and pos > prev + 1:
                        out.append(f"... [omitted lines {prev + 2}-{pos}] ...")
                    out.append(f"{pos + 1}: {lines[pos]}")
                    prev = pos
                lines = out
        if head is not None and head > 0 and tail is not None and tail > 0:
            changed = True
            if len(lines) > head + tail:
                omitted = len(lines) - head - tail
                lines = lines[:head] + [f"... [omitted {omitted} lines] ..."] + lines[-tail:]
        elif head is not None and head > 0:
            changed = True
            lines = lines[:head]
        elif tail is not None and tail > 0:
            changed = True
            lines = lines[-tail:]
        if not changed:
            return text, False
        return "\n".join(lines), True


class OutputArtifactStore:
    valid_id = re.compile(r"^out_[0-9a-f]{12,32}$")

    def __init__(self, root: Path) -> None:
        self.dir = root / OutputConst.dir

    def save(self, text: str) -> tuple[str, str, str]:
        self.dir.mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(self.dir, 0o700)
        except OSError:
            pass
        max_total = GovernanceConfig.artifact_max_bytes()
        payload = text
        if max_total > 0:
            encoded = text.encode(Text.encoding, errors="replace")
            if len(encoded) > max_total:
                half = max(64, max_total // 2 - 64)
                head = encoded[:half].decode(Text.encoding, errors="ignore")
                tail = encoded[-half:].decode(Text.encoding, errors="ignore")
                payload = f"{head}\n... [ARTIFACT CAPPED AT {max_total} BYTES] ...\n{tail}"
        oid = f"{OutputConst.id_prefix}{uuid.uuid4().hex[:16]}"
        path = self.dir / f"{oid}{OutputConst.ext}"
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
        fd = os.open(str(path), flags, 0o600)
        with os.fdopen(fd, "w", encoding=Text.encoding, errors="replace") as handle:
            handle.write(payload)
        return oid, str(path), f"{OutputConst.uri_prefix}{oid}"

    def resolve(self, output_id: str) -> Path:
        oid = output_id.strip()
        if oid.startswith(OutputConst.uri_prefix):
            oid = oid[len(OutputConst.uri_prefix):]
        if not self.valid_id.match(oid):
            raise ValueError(f"invalid output_id: {output_id}")
        path = self.dir / f"{oid}{OutputConst.ext}"
        if not path.is_file():
            raise FileNotFoundError(f"output artifact not found: {oid}")
        return path

    def read(
        self,
        output_id: str,
        start_line: int = 1,
        limit_lines: int = 120,
        tail: int | None = None,
        grep: str | None = None,
        context_lines: int = 0,
    ) -> dict:
        path = self.resolve(output_id)
        try:
            st = path.stat()
            os.utime(path, (time.time(), st.st_mtime))
        except OSError:
            pass
        oid = path.stem
        raw = path.read_text(encoding=Text.encoding, errors="replace")
        total_bytes = len(raw.encode(Text.encoding, errors="replace"))
        all_lines = raw.splitlines()
        total_lines = len(all_lines)
        if grep:
            rendered, _ = OutputFilter.apply(raw, grep=grep, context_lines=context_lines, tail=tail)
        elif tail is not None and tail > 0:
            start = max(1, total_lines - tail + 1)
            rendered = "\n".join(all_lines[start - 1:])
            start_line = start
        else:
            start = max(1, int(start_line or 1))
            limit = max(1, int(limit_lines or 120))
            rendered = "\n".join(all_lines[start - 1:start - 1 + limit])
            start_line = start
        return {
            Field.output_id: oid,
            Field.artifact_path: str(path),
            Field.artifact_uri: f"{OutputConst.uri_prefix}{oid}",
            Field.start_line: start_line,
            Field.total_lines: total_lines,
            Field.total_bytes: total_bytes,
            Field.output: rendered,
        }

    def list_uris(self) -> list[dict]:
        if not self.dir.is_dir():
            return []
        items = []
        for path in sorted(self.dir.glob(f"*{OutputConst.ext}"), key=lambda p: p.stat().st_mtime, reverse=True)[:50]:
            items.append({
                "uri": f"{OutputConst.uri_prefix}{path.stem}",
                "name": path.stem,
                "mimeType": "text/plain",
            })
        return items

    def cleanup(self, now: float | None = None) -> int:
        if not self.dir.is_dir():
            return 0
        current = time.time() if now is None else now
        ttl = GovernanceConfig.artifact_ttl()
        max_total = GovernanceConfig.artifact_max_bytes()
        removed = 0
        entries: list[tuple[float, int, Path]] = []
        for path in self.dir.glob(f"*{OutputConst.ext}"):
            try:
                st = path.stat()
            except OSError:
                continue
            if ttl > 0 and (current - st.st_mtime) >= ttl:
                try:
                    path.unlink()
                    removed += 1
                except OSError:
                    pass
                continue
            entries.append((st.st_atime, st.st_size, path))
        if max_total > 0:
            total = sum(size for _, size, _ in entries)
            if total > max_total:
                entries.sort(key=lambda item: item[0])
                for _, size, path in entries:
                    if total <= max_total:
                        break
                    try:
                        path.unlink()
                        total -= size
                        removed += 1
                    except OSError:
                        pass
        return removed


class OutputGuard:
    error_re = re.compile(OutputConst.error_pattern)

    @classmethod
    def has_error_signal(cls, text: str) -> bool:
        return bool(text and cls.error_re.search(text))

    @staticmethod
    def _merge_ranges(ranges: list[tuple[int, int]]) -> list[tuple[int, int]]:
        if not ranges:
            return []
        ordered = sorted(ranges)
        merged = [ordered[0]]
        for lo, hi in ordered[1:]:
            prev_lo, prev_hi = merged[-1]
            if lo <= prev_hi + 1:
                merged[-1] = (prev_lo, max(prev_hi, hi))
            else:
                merged.append((lo, hi))
        return merged

    @classmethod
    def _trim_single_line(cls, text: str, max_bytes: int, marker: str) -> str:
        encoded = text.encode(Text.encoding, errors="replace")
        if len(encoded) <= max_bytes:
            return text
        marker_bytes = len(marker.encode(Text.encoding, errors="replace")) + 2
        room = max(64, max_bytes - marker_bytes)
        head_len = room // 3
        tail_len = room - head_len
        head = encoded[:head_len].decode(Text.encoding, errors="ignore")
        tail = encoded[-tail_len:].decode(Text.encoding, errors="ignore")
        return f"{head}\n{marker}\n{tail}"

    @classmethod
    def _select_ranges(cls, lines: list[str], is_error: bool, max_lines: int) -> list[tuple[int, int]]:
        n = len(lines)
        head_n = min(OutputConst.head_lines, max(5, max_lines // 4))
        tail_n = min(OutputConst.tail_lines, max(10, max_lines // 2))
        ranges: list[tuple[int, int]] = [(0, min(n - 1, head_n - 1)), (max(0, n - tail_n), n - 1)]
        if is_error:
            hits = [idx for idx, line in enumerate(lines) if cls.error_re.search(line)]
            if hits:
                ctx = OutputConst.error_context
                for anchor in (hits[0], hits[-1]):
                    ranges.append((max(0, anchor - ctx), min(n - 1, anchor + ctx)))
        return cls._merge_ranges(ranges)

    @classmethod
    def guard_text(
        cls,
        text: str,
        *,
        is_error: bool = False,
        max_bytes: int | None = None,
        max_lines: int | None = None,
        store: OutputArtifactStore | None = None,
    ) -> dict:
        total_bytes = len(text.encode(Text.encoding, errors="replace"))
        lines = text.splitlines()
        total_lines = len(lines)
        cfg_bytes, cfg_lines, _ = GovernanceConfig.inline_budget()
        limit_bytes = cfg_bytes if max_bytes is None else max(0, max_bytes)
        limit_lines = cfg_lines if max_lines is None else max(0, max_lines)
        if limit_bytes == 0 and limit_lines == 0:
            return {
                Field.output: text,
                Field.truncated: False,
                Field.total_bytes: total_bytes,
                Field.total_lines: total_lines,
            }
        over_bytes = limit_bytes > 0 and total_bytes > limit_bytes
        over_lines = limit_lines > 0 and total_lines > limit_lines
        if not over_bytes and not over_lines:
            return {
                Field.output: text,
                Field.truncated: False,
                Field.total_bytes: total_bytes,
                Field.total_lines: total_lines,
            }
        oid = ""
        path = ""
        uri = ""
        if store is not None:
            try:
                oid, path, uri = store.save(text)
            except OSError:
                oid = path = uri = ""
        hint = f"; full output -> {oid} ({path})" if oid else ""
        if total_lines <= 2:
            marker = f"... [TRUNCATED: {total_bytes} bytes total{hint}] ..."
            rendered = cls._trim_single_line(text, limit_bytes or OutputConst.compact_bytes, marker)
        else:
            effective_lines = limit_lines if limit_lines > 0 else OutputConst.compact_lines
            ranges = cls._select_ranges(lines, is_error or cls.has_error_signal(text), effective_lines)
            parts: list[str] = []
            prev_hi = -1
            for lo, hi in ranges:
                if prev_hi >= 0 and lo > prev_hi + 1:
                    omitted = lo - prev_hi - 1
                    parts.append(f"... [OMITTED lines {prev_hi + 2}-{lo} ({omitted} lines) of {total_lines}{hint}] ...")
                parts.extend(lines[lo:hi + 1])
                prev_hi = hi
            rendered = "\n".join(parts)
            if limit_bytes > 0 and len(rendered.encode(Text.encoding, errors="replace")) > limit_bytes:
                marker = f"... [TRUNCATED: {total_lines} lines / {total_bytes} bytes total{hint}] ..."
                rendered = cls._trim_single_line(rendered, limit_bytes, marker)
        meta: dict = {
            Field.output: rendered,
            Field.truncated: True,
            Field.total_bytes: total_bytes,
            Field.total_lines: total_lines,
        }
        if oid:
            meta[Field.output_id] = oid
            meta[Field.artifact_path] = path
            meta[Field.artifact_uri] = uri
        return meta

    @classmethod
    def guard_exec_result(
        cls,
        res: dict,
        opts: dict | None = None,
        store: OutputArtifactStore | None = None,
        budget_bytes: int | None = None,
    ) -> dict:
        cfg = opts if isinstance(opts, dict) else {}
        grep = cfg.get(Field.grep)
        ctx = int(cfg.get(Field.context_lines, 0) or 0)
        head = cfg.get(Field.head)
        tail = cfg.get(Field.tail)
        max_chars = cfg.get(Field.max_chars)
        out = str(res.get(Field.output, ""))
        err = str(res.get(Field.stderr, ""))
        out_f, f1 = OutputFilter.apply(out, grep=grep, context_lines=ctx, head=head, tail=tail)
        err_f, f2 = OutputFilter.apply(err, grep=grep, context_lines=ctx, head=head, tail=tail) if err else (err, False)
        if f1 or f2:
            res[Field.filtered] = True
        override_bytes = int(max_chars) if max_chars is not None else budget_bytes
        is_err = not bool(res.get(Field.ok, True))
        if err_f and not out_f:
            err_meta = cls.guard_text(err_f, is_error=True, max_bytes=override_bytes, store=store)
            res[Field.output] = out_f
            res[Field.stderr] = err_meta[Field.output]
            res[Field.truncated] = err_meta[Field.truncated]
            res[Field.total_bytes] = err_meta[Field.total_bytes]
            res[Field.total_lines] = err_meta[Field.total_lines]
            for key in (Field.output_id, Field.artifact_path, Field.artifact_uri):
                if key in err_meta:
                    res[key] = err_meta[key]
            return res
        out_meta = cls.guard_text(out_f, is_error=is_err, max_bytes=override_bytes, store=store)
        res[Field.output] = out_meta[Field.output]
        res[Field.truncated] = out_meta[Field.truncated]
        res[Field.total_bytes] = out_meta[Field.total_bytes]
        res[Field.total_lines] = out_meta[Field.total_lines]
        for key in (Field.output_id, Field.artifact_path, Field.artifact_uri):
            if key in out_meta:
                res[key] = out_meta[key]
        if err_f:
            err_budget = max(OutputConst.min_item_bytes, (override_bytes or OutputConst.compact_bytes) // 2)
            err_meta = cls.guard_text(err_f, is_error=True, max_bytes=err_budget, store=store)
            res[Field.stderr] = err_meta[Field.output]
            if err_meta[Field.truncated]:
                res[Field.truncated] = True
        return res

    @classmethod
    def guard_batch(
        cls,
        results: list[dict],
        opts: dict | None = None,
        store: OutputArtifactStore | None = None,
    ) -> list[dict]:
        if not results:
            return results
        cfg = opts if isinstance(opts, dict) else {}
        max_chars = cfg.get(Field.max_chars)
        item_cap, _, total_cap = GovernanceConfig.inline_budget()
        if max_chars is not None:
            per_item = max(0, int(max_chars))
            return [cls.guard_exec_result(item, cfg, store=store, budget_bytes=per_item) for item in results]
        if total_cap == 0:
            return [cls.guard_exec_result(item, cfg, store=store, budget_bytes=0) for item in results]
        weights: list[int] = []
        last = len(results) - 1
        for idx, item in enumerate(results):
            w = 1
            if not item.get(Field.ok, True):
                w = 3
            elif cls.has_error_signal(str(item.get(Field.output, ""))) or cls.has_error_signal(str(item.get(Field.stderr, ""))):
                w = 2
            if idx == last:
                w += 1
            weights.append(w)
        total_w = sum(weights) or 1
        guarded: list[dict] = []
        for item, w in zip(results, weights):
            share = max(OutputConst.min_item_bytes, min(item_cap, int(total_cap * (w / total_w))))
            guarded.append(cls.guard_exec_result(item, cfg, store=store, budget_bytes=share))
        return guarded
