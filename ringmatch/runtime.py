"""Shared command-line progress, checkpoint resolution, and JSONL I/O."""

from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path

from tqdm import tqdm


def log(message: str) -> None:
    tqdm.write(f"{time.strftime('%H:%M:%S')}  {message}", file=sys.stderr)


class Progress:
    """One live bar per stage, or occasional plain lines in redirected logs."""

    def __init__(self, name: str, total: int, enabled: bool = True, position: int = 0):
        self.name, self.total, self.enabled = name, total, enabled
        self.tty = sys.stderr.isatty()
        self.bar = tqdm(
            desc=name,
            total=total,
            position=position,
            dynamic_ncols=True,
            disable=not (enabled and self.tty),
            unit="case",
        )
        self.start = time.monotonic()
        self.last = None
        self.done = 0

    def update(self, done: int, detail: str = "") -> None:
        if not self.enabled:
            return
        now = time.monotonic()
        final = done == self.total and self.done < self.total
        first = self.last is None
        report = first or final or (self.done == 0 and done > 0) or now - self.last >= 30
        self.done = done
        if self.tty:
            self.bar.set_postfix_str(detail, refresh=False)
            refreshed = self.bar.update(done - self.bar.n)
            if not refreshed:
                if not first and not final and now - self.last < 0.25:
                    return
                self.bar.refresh()
        elif report:
            elapsed = max(now - self.start, 0.001)
            info = f"{self.name}  {done}/{self.total} ({done / self.total:.0%})"
            if done:
                info += f"  {done / elapsed:.2f} cases/s"
                if done < self.total:
                    info += f"  ETA {tqdm.format_interval(elapsed * (self.total - done) / done)}"
            log(f"{info}  {detail}".rstrip())
        else:
            return
        self.last = now

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.bar.close()


def resolve_model(name: str, offline: bool) -> str:
    if offline:
        os.environ["HF_HUB_OFFLINE"] = "1"
        os.environ["TRANSFORMERS_OFFLINE"] = "1"
    path = Path(name).expanduser()
    if path.is_dir():
        if not (path / "config.json").is_file():
            raise ValueError(f"Missing config.json in checkpoint directory: {path}")
        return str(path.resolve())
    if offline or name.startswith(("/", ".", "~")):
        raise ValueError(f"Local checkpoint directory does not exist: {path}")
    return name


def rows(path: Path, limit: int = 0):
    count = 0
    with path.open(encoding="utf-8") as handle:
        for line_no, line in enumerate(handle, 1):
            if not line.strip():
                continue
            try:
                yield json.loads(line)
            except json.JSONDecodeError as exc:
                raise ValueError(f"Invalid JSON in {path} at line {line_no}: {exc}") from exc
            count += 1
            if limit and count >= limit:
                break


def prepare_output(source: Path, output: Path, limit: int) -> int:
    if limit < 0:
        raise ValueError("--limit must be nonnegative")
    if source.resolve() == output.resolve() or (output.exists() and source.samefile(output)):
        raise ValueError("Input and output must be different files")
    with source.open("rb") as handle:
        count = 0
        for line in handle:
            if line.strip():
                count += 1
                if limit and count >= limit:
                    break
    if not count:
        raise ValueError(f"No records in {source}")
    output.parent.mkdir(parents=True, exist_ok=True)
    return count
