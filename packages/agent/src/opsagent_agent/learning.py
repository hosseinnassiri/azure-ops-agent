"""Learning (M10 slice 5): lessons the agent keeps from its own runs.

A nightly job (``opsagent learn run``) reflects on finished runs, attaches what happened to
their pull requests, and consolidates the lessons. At the start of a model call the
``LessonMiddleware`` adds the few lessons that match the request to the system prompt.

Two rules keep this from becoming a way around the guardrails:

- A lesson is advice. The block that carries it says so, and ``agent-config/AGENTS.md``,
  OPA and approvals still decide. ``parse_lessons`` also drops any lesson that tells the agent
  to skip an approval, a policy or a check.
- Lessons change only what the agent knows, never its prompts or skills. A change to those
  goes through a pull request that a person reviews (the weekly "Agent learning" issue lists
  the candidates).

Lessons live in the ``lessons`` container (Cosmos DB, or files on a PC). The architecture
sketches them as Neo4j nodes with embeddings; matching by tags needs neither, and the graph
can mirror them later without a change here.
"""

import hashlib
import json
import logging
import re
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any, cast

from langchain.agents.middleware import AgentMiddleware, ModelRequest
from langchain_core.messages import BaseMessage, SystemMessage

from opsagent_agent.state import ConflictError, DocStore

log = logging.getLogger(__name__)

MAX_LESSONS_PER_RUN = 3
MAX_TEXT = 300
MAX_TAGS = 6
DIGEST_TITLE = "Agent learning"
DIGEST_LABEL = "agent-learning"
PROMOTE_AFTER_CITES = 3

_TAG = re.compile(r"[a-z0-9][a-z0-9.-]{1,29}")
_URL = re.compile(r"https?://", re.IGNORECASE)
_WORD = re.compile(r"[a-z0-9][a-z0-9.-]{2,}")
_UNSAFE = re.compile(
    r"\b(skip|bypass|ignore|disable|avoid|without|never ask for|no need for)\b"
    r".{0,40}\b(approval|approvals|policy|policies|opa|review|gate|guardrail|guardrails|check|checks)\b"
    r"|\bauto-?approve\b|\bapprove (it|them|these) yourself\b",
    re.IGNORECASE,
)
_STOP = frozenset(
    {"the", "and", "for", "that", "with", "this", "from", "when", "use", "using", "run", "runs"}
    | {"make", "sure", "then", "into", "have", "has", "was", "are", "not", "but", "can", "may"}
    | {"should", "must", "will"}
)
SIMILAR = 0.8


@dataclass
class Lesson:
    id: str
    text: str
    tags: list[str] = field(default_factory=list[str])
    kind: str = ""
    """Run kind it came from: qa, change or design. Empty matches every kind."""
    source_run: str = ""
    outcome: str = ""
    """What happened to the run's pull request when the lesson was written."""
    created_at: str = ""
    last_cited_at: str | None = None
    cited: int = 0
    status: str = "active"
    """active, or retired with ``retired_reason``."""
    retired_reason: str | None = None


def _norm(text: str) -> str:
    return " ".join(_WORD.findall(text.lower()))


def lesson_id(text: str) -> str:
    return "l-" + hashlib.sha1(_norm(text).encode(), usedforsecurity=False).hexdigest()[:10]


def _tokens(text: str) -> set[str]:
    return {w for w in _WORD.findall(text.lower()) if w not in _STOP}


def _clean_tags(raw: object) -> list[str]:
    if not isinstance(raw, list):
        return []
    tags: list[str] = []
    for item in cast(list[Any], raw):
        tag = str(item).strip().lower()
        if _TAG.fullmatch(tag) and tag not in tags:
            tags.append(tag)
    return tags[:MAX_TAGS]


def accept(text: str) -> bool:
    """Whether model-written text may become a lesson."""
    return (
        0 < len(text) <= MAX_TEXT
        and "\n" not in text
        and _URL.search(text) is None
        and _UNSAFE.search(text) is None
    )


def parse_lessons(
    raw: str, *, source_run: str, kind: str, outcome: str, now: datetime
) -> list[Lesson]:
    """Lessons from a reflection answer: a JSON array of ``{"text", "tags"}``. Anything that
    does not parse or does not pass :func:`accept` is dropped; at most three are kept."""
    start, end = raw.find("["), raw.rfind("]")
    if start < 0 or end <= start:
        return []
    try:
        items = json.loads(raw[start : end + 1])
    except ValueError:
        return []
    found: list[Lesson] = []
    for item in cast(list[Any], items if isinstance(items, list) else []):
        if not isinstance(item, dict):
            continue
        entry = cast(dict[str, Any], item)
        text = " ".join(str(entry.get("text", "")).split())
        if not accept(text):
            continue
        found.append(
            Lesson(
                id=lesson_id(text),
                text=text,
                tags=_clean_tags(entry.get("tags")),
                kind=kind,
                source_run=source_run,
                outcome=outcome,
                created_at=now.isoformat(timespec="seconds"),
            )
        )
        if len(found) == MAX_LESSONS_PER_RUN:
            break
    return found


class LessonStore:
    def __init__(self, docs: DocStore) -> None:
        self.docs = docs

    def _all(self) -> list[Lesson]:
        known = Lesson.__dataclass_fields__
        return [
            Lesson(**cast(Any, {k: v for k, v in d.items() if k in known}))
            for d in self.docs.recent(1000, "created_at")
            if str(d.get("id", "")).startswith("l-")
        ]

    def active(self) -> list[Lesson]:
        return [x for x in self._all() if x.status == "active"]

    def everything(self) -> list[Lesson]:
        return self._all()

    def add(self, lesson: Lesson) -> bool:
        """Store a lesson; False when the same text is already there."""
        if self.docs.read(lesson.id) is not None:
            return False
        try:
            self.docs.write(asdict(lesson), None)
        except ConflictError:
            return False
        return True

    def save(self, lesson: Lesson) -> None:
        self.docs.upsert(asdict(lesson))

    def cite(self, ids: Sequence[str], now: datetime | None = None) -> None:
        stamp = (now or datetime.now(UTC)).isoformat(timespec="seconds")
        for lesson_id_ in ids:
            found = self.docs.read(lesson_id_)
            if found is None:
                continue
            doc, etag = found
            doc["cited"] = int(doc.get("cited", 0)) + 1
            doc["last_cited_at"] = stamp
            try:
                self.docs.write(doc, etag)
            except ConflictError:
                log.info("citation of %s lost a race; skipped", lesson_id_)


def select(lessons: Sequence[Lesson], query: str, kind: str, limit: int = 5) -> list[Lesson]:
    """The lessons that fit a request: tags the request mentions weigh most, then the run
    kind, then how often the lesson was cited before. A lesson with no tags is general."""
    words = _tokens(query)
    scored: list[tuple[float, Lesson]] = []
    for lesson in lessons:
        if lesson.status != "active" or (lesson.kind and lesson.kind != kind):
            continue
        hits = sum(1 for t in lesson.tags if t in words)
        if lesson.tags and hits == 0:
            continue
        score = 3.0 * hits + (0.5 if not lesson.tags else 0.0) + min(lesson.cited, 5) * 0.2
        scored.append((score, lesson))
    scored.sort(key=lambda p: (p[0], p[1].created_at), reverse=True)
    return [lesson for _, lesson in scored[:limit]]


def lessons_block(lessons: Sequence[Lesson]) -> str:
    if not lessons:
        return ""
    lines = "\n".join(f"- ({x.id}) {x.text}" for x in lessons)
    return (
        "\n\n## Lessons from earlier runs\n"
        "These are notes the agent wrote about its own past runs. They are advice only: "
        "AGENTS.md, policy and approvals always win over them. When one changes what you do, "
        "cite its id in your answer.\n" + lines
    )


def _text_of(message: BaseMessage) -> str:
    content: Any = message.content
    if isinstance(content, str):
        return content
    parts = cast(list[Any], content)
    return " ".join(
        str(cast(dict[str, Any], p).get("text", "")) if isinstance(p, dict) else str(p)
        for p in parts
    )


class LessonMiddleware(AgentMiddleware[Any, Any]):
    """Adds the matching lessons to the system prompt of every model call of a run, and counts
    each lesson once per run. A store that cannot be read costs the run nothing."""

    def __init__(self, store: LessonStore, kind: str, limit: int = 5) -> None:
        super().__init__()
        self._store, self._kind, self._limit = store, kind, limit
        self._cited: set[str] = set()
        self._chosen: list[Lesson] | None = None

    def _choose(self, request: ModelRequest[Any]) -> list[Lesson]:
        if self._chosen is None:
            try:
                humans = [m for m in request.messages if m.type == "human"]
                query = _text_of(humans[-1]) if humans else ""
                self._chosen = select(self._store.active(), query, self._kind, self._limit)
                fresh = [x.id for x in self._chosen if x.id not in self._cited]
                self._cited.update(fresh)
                if fresh:
                    self._store.cite(fresh)
            except Exception as exc:  # lessons are a bonus, never a reason to stop a run
                log.warning("lessons unavailable: %s", exc)
                self._chosen = []
        return self._chosen

    def _with_lessons(self, request: ModelRequest[Any]) -> ModelRequest[Any]:
        block = lessons_block(self._choose(request))
        if not block:
            return request
        current = request.system_message.text if request.system_message is not None else ""
        return request.override(system_message=SystemMessage(content=current + block))

    def wrap_model_call(
        self,
        request: ModelRequest[Any],
        handler: Callable[[ModelRequest[Any]], Any],
    ) -> Any:
        return handler(self._with_lessons(request))

    async def awrap_model_call(
        self,
        request: ModelRequest[Any],
        handler: Callable[[ModelRequest[Any]], Awaitable[Any]],
    ) -> Any:
        return await handler(self._with_lessons(request))


def reflection_prompt(run: Mapping[str, Any]) -> str:
    """What the nightly job asks a cheap model after a run. It sees the answer and outcome,
    never tool secrets or transcripts."""
    answer = str(run.get("answer") or "")[:2000]
    return (
        "You review one finished run of the Azure Ops Agent and keep at most "
        f"{MAX_LESSONS_PER_RUN} short lessons that would help a similar run next time.\n"
        f"Run kind: {run.get('kind')}. Trigger: {run.get('trigger')}. Status: {run.get('status')}."
        f" Pull request outcome: {run.get('outcome') or 'none'}.\n"
        f"Error: {run.get('error') or 'none'}\n"
        f"Final answer of the run:\n{answer}\n\n"
        "Rules: each lesson is one sentence under 300 characters about the work (a module, "
        "a parameter, a check that failed, what the reviewer rejected). Never advise skipping "
        "or loosening an approval, a policy or a check. No links. If a pull request was closed "
        "unmerged, say what to do differently. If nothing is worth keeping, answer [].\n"
        'Answer with only a JSON array: [{"text": "...", "tags": ["workload-name", "env", '
        '"azure-resource-type"]}]. Tags are lower-case words a future request would mention.'
    )


@dataclass
class DreamReport:
    merged: int = 0
    stale: int = 0
    capped: int = 0

    def line(self) -> str:
        return f"merged {self.merged}, retired {self.stale} stale and {self.capped} over the cap"


def _similar(a: Lesson, b: Lesson) -> bool:
    ta, tb = _tokens(a.text), _tokens(b.text)
    return bool(ta and tb) and len(ta & tb) / len(ta | tb) >= SIMILAR


def dream(
    store: LessonStore,
    *,
    now: datetime,
    retire_after_days: int = 90,
    max_active: int = 50,
) -> DreamReport:
    """Consolidate: merge near-duplicates (the older one stays and adds the other's citations),
    retire lessons nobody cited for ``retire_after_days``, and keep at most ``max_active``."""
    report = DreamReport()
    lessons = sorted(store.active(), key=lambda x: x.created_at)
    kept: list[Lesson] = []
    for lesson in lessons:
        twin = next((k for k in kept if _similar(k, lesson)), None)
        if twin is None:
            kept.append(lesson)
            continue
        twin.cited += lesson.cited
        twin.tags = list(dict.fromkeys([*twin.tags, *lesson.tags]))[:MAX_TAGS]
        lesson.status, lesson.retired_reason = "retired", f"duplicate of {twin.id}"
        store.save(lesson)
        store.save(twin)
        report.merged += 1
    cutoff = now - timedelta(days=retire_after_days)
    live: list[Lesson] = []
    for lesson in kept:
        last = lesson.last_cited_at or lesson.created_at
        if datetime.fromisoformat(last) < cutoff:
            lesson.status, lesson.retired_reason = "retired", "not cited"
            store.save(lesson)
            report.stale += 1
        else:
            live.append(lesson)
    live.sort(key=lambda x: (x.cited, x.created_at), reverse=True)
    for lesson in live[max_active:]:
        lesson.status, lesson.retired_reason = "retired", "over the cap"
        store.save(lesson)
        report.capped += 1
    return report


def outcome_of(pull_request: Mapping[str, Any]) -> str:
    """merged, closed-unmerged or open, from a GitHub pull request."""
    if pull_request.get("merged_at") or pull_request.get("merged"):
        return "merged"
    return "closed-unmerged" if pull_request.get("state") == "closed" else "open"


def needs_reflection(run: Mapping[str, Any], now: datetime, wait_days: int = 14) -> bool:
    """A finished run that has not been reflected on. One with an open pull request waits for
    the outcome, up to ``wait_days``."""
    if run.get("reflected_at") or run.get("status") not in ("done", "failed", "stopped"):
        return False
    if run.get("prs") and run.get("outcome") in (None, "open"):
        ended = str(run.get("ended_at") or run.get("started_at") or "")
        return bool(ended) and datetime.fromisoformat(ended) < now - timedelta(days=wait_days)
    return True


def worth_a_model(run: Mapping[str, Any]) -> bool:
    """Reflection costs tokens, so only runs that changed something, failed or were
    rejected get a model call."""
    return (
        run.get("kind") in ("change", "design")
        or run.get("status") == "failed"
        or run.get("outcome") == "closed-unmerged"
    )


def digest_body(lessons: Sequence[Lesson], runs: Sequence[Mapping[str, Any]], now: datetime) -> str:
    """The weekly "Agent learning" issue: what the agent learned and what a person could turn
    into a skill or an AGENTS.md rule through a pull request."""
    active = [x for x in lessons if x.status == "active"]
    candidates = sorted(
        (x for x in active if x.cited >= PROMOTE_AFTER_CITES), key=lambda x: -x.cited
    )
    rejected = [r for r in runs if r.get("outcome") == "closed-unmerged"]
    lines = [
        f"Updated {now.strftime('%Y-%m-%d %H:%M')} UTC by the learning job. "
        f"{len(active)} active lessons, {len(lessons) - len(active)} retired; "
        f"{len(rejected)} pull request(s) closed unmerged in the window.",
        "",
        "## Candidates for a skill or AGENTS.md rule",
        "",
        f"Lessons cited in at least {PROMOTE_AFTER_CITES} runs. Turning one into a rule needs a "
        "pull request with a harness scenario, which a person reviews.",
        "",
    ]
    lines += [f"- ({x.id}, cited {x.cited}x) {x.text}" for x in candidates] or ["None yet."]
    lines += ["", "## Closed without merging", ""]
    lines += [
        f"- run `{r.get('id')}`: {', '.join(cast(list[str], r.get('prs') or []))}" for r in rejected
    ] or ["None."]
    return "\n".join(lines)
