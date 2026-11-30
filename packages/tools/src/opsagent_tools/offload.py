"""FR-3: tool outputs over a token limit are written to /scratch and replaced by head, tail
and a path, so the model keeps context and can read more on demand."""

import hashlib
from dataclasses import dataclass
from pathlib import Path

CHARS_PER_TOKEN = 4


def estimate_tokens(text: str) -> int:
    """Cheap, model-agnostic estimate. Good enough to decide whether to offload."""
    return (len(text) + CHARS_PER_TOKEN - 1) // CHARS_PER_TOKEN


@dataclass(frozen=True)
class OffloadResult:
    content: str
    offloaded: bool
    path: Path | None = None


def offload_if_large(
    text: str,
    *,
    run_id: str,
    tool_name: str,
    scratch_dir: Path,
    max_tokens: int = 20_000,
    keep_lines: int = 40,
) -> OffloadResult:
    """Return ``text`` unchanged if small, otherwise write it under
    ``scratch_dir/<run_id>/`` and return a head/tail summary with the file path."""
    if estimate_tokens(text) <= max_tokens:
        return OffloadResult(content=text, offloaded=False)

    digest = hashlib.sha256(text.encode()).hexdigest()[:12]
    run_dir = scratch_dir / run_id
    run_dir.mkdir(parents=True, exist_ok=True)
    path = run_dir / f"{tool_name}-{digest}.txt"
    path.write_text(text, encoding="utf-8")

    lines = text.splitlines()
    head = "\n".join(lines[:keep_lines])
    tail = "\n".join(lines[-keep_lines:]) if len(lines) > keep_lines * 2 else ""
    omitted = max(len(lines) - 2 * keep_lines, 0)
    parts = [
        f"[output of {tool_name} was ~{estimate_tokens(text)} tokens; full text at {path}]",
        head,
    ]
    if tail:
        parts += [f"... [{omitted} lines omitted] ...", tail]
    return OffloadResult(content="\n".join(parts), offloaded=True, path=path)
