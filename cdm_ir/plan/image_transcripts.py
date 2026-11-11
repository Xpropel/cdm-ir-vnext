"""Stored plan image transcripts (docs/llm-assisted-tools-architecture.md §3.8, §3.9; WP1-1).

What ``plan.image_transcribe`` read from a picture is kept as one ``Claim`` per image
content in the assist stream ``workspace/assist.jsonl``:

- ``stable_key`` ``assist:plan.image_transcribe:<sha256>``; a later, different answer is
  the next revision;
- ``subject_ref`` and ``evidence_refs`` ``plan-image:<sha256>``, ``predicate``
  ``plan.image_transcript``, ``basis`` ``llm_transcription``, ``origin`` llm, ``status``
  proposed, ``derivation_ref`` the model call (``assist-call:…``);
- ``value``: ``transcript`` (``image_kind``, ``rows``, ``free_text``, ``illegible``,
  ``uncertain``), ``transcription`` (task, prompt and rules version, model, thinking,
  flags, time, the label "图片转写·待核对") and ``image`` (id, type, pixel size).

The shared proposal reader skips these records (they carry no ``assist`` block), and
nothing here writes Ground. ``TranscriptReader`` and ``PlanImageReads`` only read (what
``plan.read`` and ``plan.search`` get); ``TranscriptWriter`` holds the append handle and
belongs to ``plan.read_images`` and its jobs. Nothing here imports the model layer.
"""

from __future__ import annotations

import json
import threading
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from cdm_ir.kernel.contracts import RecordOrigin, RecordScope, deserialize_record
from cdm_ir.workspace import Claim, WorkspaceStore

from .images import IMAGE_REF_PREFIX, MODEL_IMAGE_VERSION, image_id_for


TRANSCRIBE_TASK_ID = "plan.image_transcribe"
READ_IMAGES_ID = "plan.read_images"
MAX_IMAGE_IDS = 8  # images one plan.read_images call takes
TRANSCRIPT_LABEL = "图片转写·待核对"
# A warning the agent repeats as it stands, so a sentence rather than a code.
TRANSCRIPTS_WARNING = f"含模型读图的转写（{TRANSCRIPT_LABEL}），不是方案原文，未经核对。"
TRANSCRIPT_ORIGIN = "llm_transcription"
PREDICATE = "plan.image_transcript"
TASK_UNAVAILABLE = "task_unavailable"  # the task module did not load
SECOND_READ_MISSING = "second_read_missing"  # flag of a transcript read once where two were due
# transcript_status of an image block without a transcript (§3.9); skipped_decorative and
# unsupported_format are the image's own status (cdm_ir.plan.images).
NOT_RUN = "not_run"
DISABLED = "disabled"
RUNNING = "running"
UNAVAILABLE = "unavailable"
OMITTED = "omitted"  # transcribed, left out of this response for size
_LINE_MARK = f'"predicate":"{PREDICATE}"'


@dataclass(frozen=True, slots=True)
class StoredTranscript:
    record_id: str  # the proposal_ref: "assist:plan.image_transcribe:<sha256>@<revision>"
    revision: int
    sha256: str
    image_kind: str
    rows: tuple[tuple[str, ...], ...]
    free_text: tuple[str, ...]
    illegible: bool
    uncertain: tuple[str, ...]
    prompt_version: str
    model: str | None
    call_ref: str | None
    flags: tuple[str, ...]
    transcribed_at: str | None
    image_version: str | None = None  # how the picture was prepared (images.MODEL_IMAGE_VERSION)
    # The second read's comparison: {"reads", "places", "agreed", "all_uncertain", "rule"}
    # (assist_tasks.cross_checked); None for a picture without text.
    read_check: Mapping[str, Any] | None = None

    @property
    def image_id(self) -> str:
        return image_id_for(self.sha256)

    @property
    def has_text(self) -> bool:
        return any(cell for row in self.rows for cell in row) or any(self.free_text)

    def places(self) -> Iterator[tuple[str, str]]:
        """(place, text) of every cell and line with text: ``r1c2`` (1-based), ``t3``."""

        for row_index, row in enumerate(self.rows, start=1):
            for column_index, cell in enumerate(row, start=1):
                if cell:
                    yield f"r{row_index}c{column_index}", cell
        for line_index, line in enumerate(self.free_text, start=1):
            if line:
                yield f"t{line_index}", line

    def text(self) -> str:
        """The transcript as one text: a row per line (cells joined by " | "), then the lines.
        Every cell and line is a substring of it, for quote checks."""

        rows = [" | ".join(row) for row in self.rows if any(row)]
        return "\n".join([*rows, *(line for line in self.free_text if line)])

    def block(self) -> dict[str, Any]:
        """The ``transcript`` block of ``plan.read`` and ``plan.read_images`` (§3.9)."""

        block: dict[str, Any] = {
            "origin": TRANSCRIPT_ORIGIN,
            "status": "proposed",
            "label": TRANSCRIPT_LABEL,
            "image_kind": self.image_kind,
            "rows": [list(row) for row in self.rows],
            "free_text": list(self.free_text),
            "illegible": self.illegible,
            "proposal_ref": self.record_id,
        }
        if self.uncertain:
            block["uncertain"] = list(self.uncertain)
        if self.read_check:
            block["read_check"] = {key: value for key, value in self.read_check.items() if key not in ("call_ref", "rule")}
        return block

    def content(self) -> dict[str, Any]:
        return {
            "image_kind": self.image_kind,
            "rows": [list(row) for row in self.rows],
            "free_text": list(self.free_text),
            "illegible": self.illegible,
            "uncertain": list(self.uncertain),
        }


class TranscriptReader:
    """The transcripts in ``workspace/assist.jsonl``, read only; re-read when the file changes."""

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path).expanduser().resolve()
        self._cached: tuple[tuple[int, int], dict[str, StoredTranscript]] | None = None
        self._lock = threading.Lock()

    def version(self) -> tuple[int, int] | None:
        try:
            stat = self.path.stat()
        except OSError:
            return None
        return (stat.st_mtime_ns, stat.st_size)

    def latest(self, sha256: str) -> StoredTranscript | None:
        """The image's last transcript, whatever prompt version made it."""

        return self._index().get(sha256)

    def current(
        self,
        sha256: str,
        prompt_version: str,
        image_version: str = MODEL_IMAGE_VERSION,
        *,
        check_version: str | None = None,
    ) -> StoredTranscript | None:
        """The image's last transcript when the current prompt version made it from the picture
        prepared the current way and, read twice, compared it by ``check_version``'s rules.
        Never one whose second read did not come back (``second_read_missing``, stored by
        WP1-1 before such a read was tried again)."""

        found = self.latest(sha256)
        if found is None or (found.prompt_version, found.image_version) != (prompt_version, image_version):
            return None
        if SECOND_READ_MISSING in found.flags:
            return None
        check = found.read_check or {}
        if check_version is not None and check.get("reads") == 2 and check.get("rule") != check_version:
            return None
        return found

    def current_for(self, entry: Any, sha256: str) -> StoredTranscript | None:
        """``current`` for the task as registered (``entry``): its prompt version and the rules
        it compares two reads by."""

        return self.current(sha256, entry.prompt_version, check_version=getattr(entry.task, "check_version", None))

    def _index(self) -> dict[str, StoredTranscript]:
        version = self.version()
        with self._lock:
            cached = self._cached
            if version is not None and cached is not None and cached[0] == version:
                return cached[1]
        index: dict[str, StoredTranscript] = {}
        try:
            with self.path.open(encoding="utf-8") as stream:
                lines = [line for line in stream if _LINE_MARK in line]
        except FileNotFoundError:
            lines = []
        for line in lines:
            try:
                stored = _stored(deserialize_record(json.loads(line)))
            except Exception:  # noqa: BLE001 - one damaged line hides that transcript only
                continue
            if stored is not None:
                current = index.get(stored.sha256)
                if current is None or stored.revision > current.revision:
                    index[stored.sha256] = stored
        if version is not None and self.version() == version:
            with self._lock:
                self._cached = (version, index)
        return index


class TranscriptWriter:
    """Appends transcripts to ``workspace/assist.jsonl`` (``plan.read_images`` and its jobs only)."""

    def __init__(self, path: str | Path, *, project_ref: str) -> None:
        self.reader = TranscriptReader(path)
        self.project_ref = project_ref
        self._store = WorkspaceStore(path)
        self._lock = threading.Lock()

    def save(
        self,
        sha256: str,
        payload: Mapping[str, Any],
        *,
        prompt_version: str,
        model: str | None,
        thinking: str,
        call_ref: str | None,
        flags: Sequence[str] = (),
        validator_refs: Sequence[str] = (),
        rules_version: str | None = None,
        image: Mapping[str, Any] | None = None,
        image_version: str = MODEL_IMAGE_VERSION,
        read_check: Mapping[str, Any] | None = None,
    ) -> StoredTranscript:
        """The image's live transcript after storing ``payload``: appended as the next revision,
        or the stored one when it says the same with the same prompt and image versions."""

        ref = IMAGE_REF_PREFIX + sha256
        transcript = {
            "image_kind": str(payload.get("image_kind") or "other"),
            "rows": [[str(cell) for cell in row] for row in payload.get("rows") or ()],
            "free_text": [str(line) for line in payload.get("free_text") or ()],
            "illegible": bool(payload.get("illegible")),
            "uncertain": [str(place) for place in payload.get("uncertain") or ()],
        }
        with self._lock:
            for attempt in range(3):
                latest = self.reader.latest(sha256)
                if (
                    latest is not None and (latest.prompt_version, latest.image_version) == (prompt_version, image_version)
                    and latest.content() == transcript and dict(latest.read_check or {}) == dict(read_check or {})
                    and not set(latest.flags) ^ set(flags)
                ):
                    return latest
                value = {
                    "transcript": transcript,
                    "transcription": {
                        "task": TRANSCRIBE_TASK_ID,
                        "prompt_version": prompt_version,
                        "rules_version": rules_version,
                        "image_version": image_version,
                        "model": model,
                        "thinking": thinking,
                        "call_ref": call_ref,
                        "flags": list(flags),
                        "read_check": dict(read_check) if read_check else None,
                        "transcribed_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                        "label": TRANSCRIPT_LABEL,
                    },
                    "image": {"image_id": image_id_for(sha256), "sha256": sha256, **dict(image or {})},
                }
                claim = Claim(
                    stable_key=f"assist:{TRANSCRIBE_TASK_ID}:{sha256}",
                    scope=RecordScope(project_ref=self.project_ref),
                    subject_ref=ref,
                    predicate=PREDICATE,
                    value=value,
                    basis=TRANSCRIPT_ORIGIN,
                    evidence_refs=(ref,),
                    origin=RecordOrigin.LLM,
                    derivation_ref=call_ref,
                    validator_refs=tuple(validator_refs),
                    revision=1 if latest is None else latest.revision + 1,
                    supersedes_refs=() if latest is None else (latest.record_id,),
                )
                try:
                    record = self._store.append(claim)
                except ValueError:
                    # Another writer appended a revision of this image between the read and the append.
                    if attempt == 2:
                        raise
                    continue
                stored = _stored(deserialize_record(record))
                assert stored is not None
                return stored
        raise AssertionError("unreachable")


class PlanImageReads:
    """What ``plan.read`` and ``plan.search`` see of image transcripts: the stored ones and
    whether the task is on. ``reads`` is the project's ``AssistReads`` (switches and task
    registry); nothing reachable from here calls a model, submits a job or appends."""

    def __init__(self, reads: Any, *, offline: bool = False) -> None:
        self._reads = reads
        self.offline = offline  # the project's provider is a replay or a script
        self.transcripts = TranscriptReader(reads.proposals.path)

    def switch(self) -> str | None:
        """None while transcripts are shown, else the reason (``assist_off``, ``task_disabled``,
        ``vision_disabled`` … or ``task_unavailable``). Stored transcripts need no model, so
        ``CDM_IR_REAL_LLM_DISABLED`` does not hide them."""

        return self._blocked(offline_provider=True)

    def transcription_blocked(self) -> str | None:
        """None while ``plan.read_images`` could have a picture transcribed now, else why not:
        the switches as ``switch``, and ``CDM_IR_REAL_LLM_DISABLED`` unless the provider is
        offline."""

        return self._blocked(offline_provider=self.offline)

    def _blocked(self, *, offline_provider: bool) -> str | None:
        entry = self._entry()
        if entry is None:
            return TASK_UNAVAILABLE
        reason = self._reads.config().disabled_reason(
            entry.task_id, enabled_by_default=entry.enabled_by_default,
            offline_provider=offline_provider, needs_vision=entry.vision,
        )
        return None if reason is None else str(getattr(reason, "value", reason))

    def transcript(self, sha256: str) -> StoredTranscript | None:
        """The image's current transcript (``TranscriptReader.current_for``), else None."""

        entry = self._entry()
        return None if entry is None else self.transcripts.current_for(entry, sha256)

    def _entry(self) -> Any:
        try:
            return self._reads.registry().find(TRANSCRIBE_TASK_ID)
        except Exception:  # noqa: BLE001 - a registry that does not load: the task is unavailable
            return None


def _stored(record: Any) -> StoredTranscript | None:
    if getattr(record, "predicate", None) != PREDICATE:
        return None
    subject = str(getattr(record, "subject_ref", "") or "")
    value = getattr(record, "value", None)
    if not subject.startswith(IMAGE_REF_PREFIX) or not isinstance(value, Mapping):
        return None
    transcript = value.get("transcript")
    meta = value.get("transcription")
    if not isinstance(transcript, Mapping) or not isinstance(meta, Mapping):
        return None
    return StoredTranscript(
        record_id=str(record.record_id),
        revision=int(record.revision),
        sha256=subject[len(IMAGE_REF_PREFIX):],
        image_kind=str(transcript.get("image_kind") or "other"),
        rows=tuple(tuple(str(cell) for cell in row) for row in transcript.get("rows") or ()),
        free_text=tuple(str(line) for line in transcript.get("free_text") or ()),
        illegible=bool(transcript.get("illegible")),
        uncertain=tuple(str(place) for place in transcript.get("uncertain") or ()),
        prompt_version=str(meta.get("prompt_version") or ""),
        model=meta.get("model"),
        call_ref=meta.get("call_ref"),
        flags=tuple(str(flag) for flag in meta.get("flags") or ()),
        transcribed_at=meta.get("transcribed_at"),
        image_version=meta.get("image_version"),
        read_check=dict(meta["read_check"]) if isinstance(meta.get("read_check"), Mapping) else None,
    )


__all__ = [
    "DISABLED",
    "MAX_IMAGE_IDS",
    "NOT_RUN",
    "OMITTED",
    "PREDICATE",
    "PlanImageReads",
    "READ_IMAGES_ID",
    "RUNNING",
    "SECOND_READ_MISSING",
    "StoredTranscript",
    "TASK_UNAVAILABLE",
    "TRANSCRIBE_TASK_ID",
    "TRANSCRIPTS_WARNING",
    "TRANSCRIPT_LABEL",
    "TRANSCRIPT_ORIGIN",
    "TranscriptReader",
    "TranscriptWriter",
    "UNAVAILABLE",
]
