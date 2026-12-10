"""Assist contract (§3.4–3.7): statuses, reason codes, cases, items, outcomes, provider protocol.

Tasks show the model closed candidates under short aliases ("c1", "e2", "o3",
"m4"); the alias → real reference map stays in code. Real references have one
of four forms: a Ground record (``ground.<kind>:<key>@n``, or the older
``ground:…@n``), ``cad:<drawing_id>:<handle>``,
``plan:<inbox_entry_id>:<paragraph_id>``, ``plan-image:<sha256>``.
"""

from __future__ import annotations

import datetime as _datetime
import hashlib
import json
import math
import re
from dataclasses import dataclass, field
from enum import Enum
from types import MappingProxyType
from typing import Any, Iterable, Mapping, Protocol, Sequence

from .values import ANY_TEXT, MAX_EVIDENCE_CHARS, normalise_value, validate_value_pattern


SCHEMA_VERSION = "1.0.0"
PROPOSAL_RECORD_TYPE = "AssistProposal"
PROPOSAL_SCHEMA_VERSION = "1.1.0"
ASSIST_REF_PREFIX = "assist:"
ABSTAIN_OPTION_ID = "unknown"
REF_PREFIXES = ("ground:", "ground.", "cad:", "plan:", "plan-image:")
# Ground record ids are revision ids of stable keys in a ``ground.*`` namespace
# (cdm_ir.kernel.contracts.stable_id / revision_id).
_GROUND_RECORD_RE = re.compile(r"ground\.[^\s:@]+:[^\s:@]+@\d+")
EVIDENCE_ROLES = frozenset(
    {"subject", "same_line", "next_line", "header", "cell", "heading"}
)
VALUE_POLICIES = frozenset({"none", "verbatim", "label_in_evidence"})
IMAGE_MEDIA_TYPES = frozenset({"image/png", "image/jpeg", "image/webp"})
# V7: superset of cdm_ir.adjudication.runner.FORBIDDEN_KEYS (equivalence is tested).
FORBIDDEN_KEYS = frozenset(
    {
        "geometry",
        "center",
        "radius",
        "bbox",
        "paper_diameter_mm",
        "thickness_mm",
        "offset",
        "coordinates",
        "point",
        "points",
        "coord",
        "coords",
        "x",
        "y",
        "z",
        "xy",
        "xyz",
        "position",
        "vertices",
        "polygon",
        "extent",
        "extents",
        "handle",
        "handles",
        "bounds",
        "box",
        "boxes",
        "corner",
        "corners",
        "insert",
        "location",
        "origin",
        "polyline",
        "positions",
        "rect",
        "rotation",
        "vertex",
    }
)
_ALIAS_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_-]{0,31}$")
_CODE_RE = re.compile(r"^[a-z][a-z0-9_]{0,63}$")
_REF_SEGMENT_RE = re.compile(r"[:@]")
# What a provider reports passes into metadata and the audit only in these shapes.
_USAGE_KEY_RE = re.compile(r"[A-Za-z][A-Za-z0-9_]{0,39}")
_MODEL_NAME_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/@+-]{0,79}")
_FINISH_REASON_RE = re.compile(r"[a-z0-9_]{1,32}")
MAX_USAGE_KEYS = 16
MAX_USAGE_VALUE = 10**12
UNRECOGNISED = "unrecognised"


class _Token(str, Enum):
    def __str__(self) -> str:
        return str(self.value)

    def __format__(self, spec: str) -> str:
        return format(str(self.value), spec)


class AssistStatus(_Token):
    """Outcome status (§3.7). Only COMPLETED and PARTIAL carry items."""

    COMPLETED = "completed"
    PARTIAL = "partial"
    DISABLED = "disabled"
    UNAVAILABLE = "unavailable"
    TIMEOUT = "timeout"
    BUDGET_EXHAUSTED = "budget_exhausted"
    INVALID_OUTPUT = "invalid_output"


# §3.7 mapping onto the legacy ``standard_llm_meta`` vocabulary.
LEGACY_STATUS = MappingProxyType(
    {
        AssistStatus.COMPLETED: "completed",
        AssistStatus.PARTIAL: "completed",
        AssistStatus.DISABLED: "not_requested",
        AssistStatus.UNAVAILABLE: "provider_unavailable",
        AssistStatus.TIMEOUT: "provider_unavailable",
        AssistStatus.BUDGET_EXHAUSTED: "not_requested",
        AssistStatus.INVALID_OUTPUT: "provider_unavailable",
    }
)


class ItemState(_Token):
    ACCEPTED = "accepted"
    ABSTAINED = "abstained"
    DROPPED = "dropped"
    NOT_ATTEMPTED = "not_attempted"
    # Read from an image with no text to check it against: kept, never counted as verified.
    UNVERIFIABLE_TRANSCRIPTION = "unverifiable_transcription"


class ReasonCode(_Token):
    """Why an item was not accepted. V1–V8 are the §3.6 codes."""

    INVALID_OUTPUT = "invalid_output"  # V1, whole call
    UNKNOWN_CASE = "unknown_case"  # V2
    DUPLICATE_CASE = "duplicate_case"  # V2, every copy is dropped
    OPTION_NOT_IN_CLOSED_SET = "option_not_in_closed_set"  # V3
    EVIDENCE_NOT_IN_CLOSED_SET = "evidence_not_in_closed_set"  # V4
    VALUE_NOT_VERBATIM = "value_not_verbatim"  # V5
    VALUE_PATTERN_MISMATCH = "value_pattern_mismatch"  # V6
    FORBIDDEN_CONTENT = "forbidden_content"  # V7, whole response
    LABEL_NOT_IN_EVIDENCE = "label_not_in_evidence"  # V8
    VALUE_MISSING = "value_missing"
    VALUE_NOT_ALLOWED = "value_not_allowed"
    VALUE_SOURCE_INVALID = "value_source_invalid"
    UNKNOWN_ID = "unknown_id"
    DUPLICATE_ID = "duplicate_id"
    AXIS_NOT_IN_EVIDENCE = "axis_not_in_evidence"
    EVIDENCE_TOO_LONG = "evidence_too_long"  # a direct check got a text over MAX_EVIDENCE_CHARS
    CONFLICT = "conflict"
    MALFORMED_ITEM = "malformed_item"
    NO_DECISION = "no_decision"  # abstained: the case was left unanswered
    TIMEOUT = "timeout"  # not_attempted
    UNAVAILABLE = "unavailable"  # not_attempted
    DISABLED = "disabled"  # not_attempted
    BUDGET_EXHAUSTED = "budget_exhausted"  # not_attempted


class CheckName(_Token):
    """Names recorded in ``AssistItemResult.checks`` (passed rules)."""

    CLOSED_IDS = "closed_ids"  # V2 and generic id closure
    CLOSED_OPTION = "closed_option"  # V3
    CLOSED_EVIDENCE = "closed_evidence"  # V4
    VALUE_POLICY = "value_policy"
    VERBATIM = "verbatim"  # V5
    RANGE_ENDPOINT = "range_endpoint"  # V5, value is one end of a written range
    VALUE_PATTERN = "value_pattern"  # V6
    LABEL_IN_EVIDENCE = "label_in_evidence"  # V8
    TOKEN = "token"
    AXIS_LABEL = "axis_label"
    ENUM = "enum"
    UNIQUE = "unique"


class ItemFlag(_Token):
    CONFLICTS_WITH_DETERMINISTIC = "conflicts_with_deterministic"  # V9, not a drop


class OutcomeReason(_Token):
    """Why a run (or one of its calls) did not complete; ``meta["reason"]``."""

    REAL_LLM_DISABLED = "real_llm_disabled"
    ASSIST_OFF = "assist_off"
    CONFIG_MISSING = "config_missing"
    PROJECT_DISABLED = "project_disabled"
    PROJECT_SETTINGS_INVALID = "project_settings_invalid"
    TASK_DISABLED = "task_disabled"
    VISION_DISABLED = "vision_disabled"
    NO_PROVIDER = "no_provider"
    PROVIDER_NOT_READY = "provider_not_ready"
    PROVIDER_ERROR = "provider_error"
    VISION_MODEL_NOT_ALLOWED = "vision_model_not_allowed"
    VISION_SELF_CHECK_FAILED = "vision_self_check_failed"
    RATE_LIMITED = "rate_limited"
    SERVER_ERROR = "server_error"
    MAX_CALLS = "max_calls"
    DEADLINE = "deadline"
    SESSION_QUOTA = "session_quota"
    BUDGET_TOO_SMALL_FOR_LEVEL = "budget_too_small_for_level"  # window below the thinking level's floor
    CONCURRENCY_LIMIT = "concurrency_limit"  # no process-wide request slot freed in time
    STOPPED = "stopped"  # the budget's stop signal: nothing more sent, requests in flight abandoned
    CALL_TIMEOUT = "call_timeout"
    TRUNCATED = "truncated"
    REASONING_TRUNCATED = "reasoning_truncated"  # the output budget went to reasoning: not split
    EMPTY_RESPONSE = "empty_response"
    INCOMPLETE_RESPONSE = "incomplete_response"
    MALFORMED_RESPONSE = "malformed_response"
    INVALID_JSON = "invalid_json"
    SCHEMA_MISMATCH = "schema_mismatch"
    FORBIDDEN_CONTENT = "forbidden_content"
    TASK_MISMATCH = "task_mismatch"
    VERIFY_ERROR = "verify_error"
    UNSUPPORTED_IMAGE = "unsupported_image"
    INTERNAL_ERROR = "internal_error"


class ProviderErrorKind(_Token):
    """Provider failure classes; the runner maps each one to an outcome status (§3.12)."""

    TIMEOUT = "timeout"  # → timeout
    RATE_LIMITED = "rate_limited"  # → unavailable (the backend already retried once)
    SERVER_ERROR = "server_error"  # → unavailable (the backend already retried once)
    TRUNCATED = "truncated"  # → split the batch once, else invalid_output
    INVALID_OUTPUT = "invalid_output"  # → invalid_output
    DISABLED = "disabled"  # → disabled
    UNAVAILABLE = "unavailable"  # → unavailable
    UNSUPPORTED_IMAGE = "unsupported_image"  # → unavailable; the vision self-check remembers it


class AssistRequestError(ValueError):
    """Caller contract violation (coordinates or real refs in candidates, bad task).

    Raised by ``AssistRunner.run`` before any request is sent: it marks a bug
    in the calling tool, not a failure of the assist.
    """


class AssistHarnessError(AssertionError):
    """Test-harness failure that must surface (missing replay sample, script exhausted).

    Besides ``AssistRequestError`` the only exception ``AssistRunner.run`` lets
    through; a plain ``AssertionError`` from a task or provider is a runtime
    failure and becomes an outcome status.
    """


class AssistAnswerRejected(Exception):
    """Raised by a task's ``verify`` to void the whole answer of one call.

    The runner turns it into ``invalid_output`` with ``reason`` (e.g.
    ``task_mismatch``); every item of the call is dropped.
    """

    def __init__(self, reason: "OutcomeReason | str", message: str = "") -> None:
        self.reason = OutcomeReason(reason)
        super().__init__(message or self.reason.value)


class AssistProviderError(Exception):
    """Provider failure with a kind the runner maps to a status.

    ``reason`` refines the outcome reason (e.g. ``schema_mismatch`` for an
    ``invalid_output`` kind); the runner derives one from ``kind`` when absent.
    """

    def __init__(
        self,
        kind: ProviderErrorKind | str,
        message: str = "",
        *,
        reason: "OutcomeReason | str | None" = None,
    ) -> None:
        self.kind = ProviderErrorKind(kind)
        self.reason = None if reason is None else OutcomeReason(reason)
        super().__init__(message or self.kind.value)


def is_alias(value: Any) -> bool:
    return isinstance(value, str) and bool(_ALIAS_RE.match(value))


def is_real_ref(value: Any) -> bool:
    if not isinstance(value, str) or any(ch.isspace() for ch in value):
        return False
    if value.startswith("ground."):
        return bool(_GROUND_RECORD_RE.fullmatch(value))
    return any(
        value.startswith(prefix) and len(value) > len(prefix) for prefix in REF_PREFIXES
    )


def is_reason_code(value: Any) -> bool:
    return isinstance(value, str) and bool(_CODE_RE.match(value))


def _finite_number(value: Any) -> bool:
    if isinstance(value, bool):
        return False
    return isinstance(value, int) or (isinstance(value, float) and math.isfinite(value))


def safe_name(value: Any) -> str | None:
    """A model or backend name as reported by a provider, if it looks like one
    (``[A-Za-z0-9._:/@+-]``, at most 80 characters); otherwise "unrecognised:"
    and 12 hex digits of its SHA-256, so two odd names never share a cache key."""

    if value is None:
        return None
    try:
        text = str(value)
    except Exception:  # noqa: BLE001 - a broken __str__ is just unrecognised
        return UNRECOGNISED
    if not text:
        return None
    if _MODEL_NAME_RE.fullmatch(text):
        return text
    digest = hashlib.sha256(text.encode("utf-8", "surrogatepass")).hexdigest()[:12]
    return f"{UNRECOGNISED}:{digest}"


def _utc_now() -> str:
    return _datetime.datetime.now(_datetime.timezone.utc).isoformat()


def ref_segments(ref: str) -> frozenset[str]:
    """Lower-cased pieces of a real ref after its prefix (drawing id, handle, fact id…)."""

    body = ref.split(":", 1)[1] if ":" in ref else ref
    return frozenset(part.lower() for part in _REF_SEGMENT_RE.split(body) if part)


def _require_aliases_hide(kind: str, aliases: Iterable[str], refs: Iterable[str]) -> None:
    owner: dict[str, str] = {}
    for ref in refs:
        for segment in ref_segments(ref):
            owner.setdefault(segment, ref)
    for alias in aliases:
        ref = owner.get(alias.lower())
        if ref is not None:
            raise ValueError(
                f"{kind} {alias!r} repeats a segment of {ref!r}; aliases must not expose handles or ids"
            )


def canonical_json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def sha256_ref(text: str) -> str:
    return "sha256:" + hashlib.sha256(text.encode("utf-8")).hexdigest()


def case_fingerprint(
    task_id: str,
    prompt_version: str,
    subject_ref: str,
    evidence: Iterable["AssistEvidence"],
    rules_version: str | None = None,
) -> str:
    """sha256(task, prompt version, rules version, subject_ref, evidence ref + text), order-free."""

    material = {
        "task": task_id,
        "prompt_version": prompt_version,
        "subject_ref": subject_ref,
        "evidence": sorted([item.ref, item.text] for item in evidence),
    }
    if rules_version is not None:
        material["rules_version"] = rules_version
    return sha256_ref(canonical_json(material))


def _require_alias(kind: str, value: Any) -> None:
    if not is_alias(value):
        raise ValueError(
            f"{kind} must be a short alias like 'e1' (letters, digits, '_' or '-'), got {value!r}"
        )


def _require_ref(kind: str, value: Any) -> None:
    if not is_real_ref(value):
        raise ValueError(f"{kind} must start with one of {REF_PREFIXES}, got {value!r}")


@dataclass(frozen=True, slots=True)
class AssistImage:
    """An image sent with an image-reading task; the prompt shows only its alias and sha256."""

    image_id: str
    data: bytes = field(repr=False)
    media_type: str = "image/png"
    ref: str | None = None
    sha256: str = field(init=False, default="")

    def __post_init__(self) -> None:
        _require_alias("image_id", self.image_id)
        if not isinstance(self.data, (bytes, bytearray)) or not self.data:
            raise ValueError("image data must be non-empty bytes")
        if self.media_type not in IMAGE_MEDIA_TYPES:
            raise ValueError(f"unsupported image media type {self.media_type!r}")
        if self.ref is not None:
            _require_ref("image ref", self.ref)
            _require_aliases_hide("image_id", (self.image_id,), (self.ref,))
        object.__setattr__(self, "data", bytes(self.data))
        object.__setattr__(self, "sha256", hashlib.sha256(self.data).hexdigest())


@dataclass(frozen=True, slots=True)
class AssistEvidence:
    evidence_id: str  # prompt alias "e1".."eN", unique within its case
    ref: str  # real reference, never shown to the model
    text: str  # the original text; the prompt and the checks use normalise_value(text)
    role: str = "subject"  # subject | same_line | next_line | header | cell | heading
    meta: Mapping[str, Any] = field(default_factory=dict)  # discrete hints only (row, column)

    def __post_init__(self) -> None:
        _require_alias("evidence_id", self.evidence_id)
        _require_ref("evidence ref", self.ref)
        _require_aliases_hide("evidence_id", (self.evidence_id,), (self.ref,))
        if not isinstance(self.text, str) or not normalise_value(self.text):
            raise ValueError(f"evidence {self.evidence_id} has no text")
        if len(self.text) > MAX_EVIDENCE_CHARS:
            raise ValueError(
                f"evidence {self.evidence_id} is longer than {MAX_EVIDENCE_CHARS} characters; "
                "pass the sentence or cell, not the whole document"
            )
        if self.role not in EVIDENCE_ROLES:
            raise ValueError(f"evidence role must be one of {sorted(EVIDENCE_ROLES)}")
        meta = dict(self.meta or {})
        for key, value in meta.items():
            if not is_reason_code(key) or key in FORBIDDEN_KEYS:
                raise ValueError(f"evidence meta key {key!r} is not allowed")
            if isinstance(value, float) or not (
                value is None or isinstance(value, (str, int, bool))
            ):
                raise ValueError(
                    f"evidence meta {key!r} must be a discrete hint (str, int, bool or None)"
                )
        object.__setattr__(self, "meta", meta)


@dataclass(frozen=True, slots=True)
class AssistOption:
    option_id: str  # "o1"..; "unknown" is reserved for abstaining
    label: str
    value_policy: str = "none"  # none | verbatim | label_in_evidence

    def __post_init__(self) -> None:
        _require_alias("option_id", self.option_id)
        if self.option_id == ABSTAIN_OPTION_ID:
            raise ValueError(f"option id {ABSTAIN_OPTION_ID!r} is reserved for abstaining")
        if not isinstance(self.label, str) or not self.label.strip():
            raise ValueError(f"option {self.option_id} needs a label")
        if self.value_policy not in VALUE_POLICIES:
            raise ValueError(f"value_policy must be one of {sorted(VALUE_POLICIES)}")


@dataclass(frozen=True, slots=True)
class AssistCase:
    """One closed-choice question. Build it with ``ClosedChoiceTask.make_case``."""

    case_id: str
    subject_ref: str
    question: str
    options: tuple[AssistOption, ...]
    evidence: tuple[AssistEvidence, ...]
    value_pattern: str | None  # one of values.VALUE_PATTERNS, a safe regex, or ANY_TEXT
    fingerprint: str
    deterministic_value: str | None = None  # V9: existing deterministic value, if any

    def __post_init__(self) -> None:
        _require_alias("case_id", self.case_id)
        _require_ref("subject_ref", self.subject_ref)
        if not isinstance(self.question, str) or not self.question.strip():
            raise ValueError(f"case {self.case_id} needs a question")
        options = tuple(self.options)
        evidence = tuple(self.evidence)
        if not options or not all(isinstance(item, AssistOption) for item in options):
            raise ValueError(f"case {self.case_id} needs AssistOption options")
        if not evidence or not all(isinstance(item, AssistEvidence) for item in evidence):
            raise ValueError(f"case {self.case_id} needs AssistEvidence evidence")
        if len({item.option_id for item in options}) != len(options):
            raise ValueError(f"case {self.case_id} has duplicate option ids")
        if len({item.evidence_id for item in evidence}) != len(evidence):
            raise ValueError(f"case {self.case_id} has duplicate evidence ids")
        _require_aliases_hide(
            "case alias",
            (self.case_id, *(item.evidence_id for item in evidence)),
            (self.subject_ref, *(item.ref for item in evidence)),
        )
        if self.value_pattern is not None:
            validate_value_pattern(self.value_pattern)
        elif any(item.value_policy == "verbatim" for item in options):
            raise ValueError(
                f"case {self.case_id} has a verbatim option and needs a value_pattern (V6): "
                f"one of VALUE_PATTERNS, a safe regex, or {ANY_TEXT!r}"
            )
        if not isinstance(self.fingerprint, str) or not self.fingerprint.startswith("sha256:"):
            raise ValueError(f"case {self.case_id} needs a sha256 fingerprint")
        object.__setattr__(self, "options", options)
        object.__setattr__(self, "evidence", evidence)


@dataclass(frozen=True, slots=True)
class AssistCandidates:
    """Candidates of a task-supplied-schema task.

    ``view`` is what the model sees (short ids, original text, drawing numbers,
    axis labels); ``refs`` maps those ids to real references; ``context`` holds
    whatever ``verify`` needs that the model must not see.
    """

    view: Mapping[str, Any]
    refs: Mapping[str, str] = field(default_factory=dict)
    context: Mapping[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not isinstance(self.view, Mapping):
            raise ValueError("candidates view must be a mapping")
        refs = dict(self.refs or {})
        for alias, ref in refs.items():
            _require_alias("candidate id", alias)
            _require_ref(f"ref of {alias}", ref)
        _require_aliases_hide("candidate id", refs, refs.values())
        object.__setattr__(self, "refs", refs)
        object.__setattr__(self, "context", dict(self.context or {}))


@dataclass(frozen=True, slots=True)
class ExpectedItem:
    """An item a batch must account for. Unanswered ones become ``abstained``
    (``no_decision``); those of failed batches ``not_attempted`` or ``dropped``."""

    item_id: str
    subject_ref: str | None = None
    fingerprint: str | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.item_id, str) or not self.item_id:
            raise ValueError("item_id must be a non-empty string")


@dataclass(frozen=True, slots=True)
class AssistItemResult:
    item_id: str  # case_id, clause id, group index…, chosen by the task
    state: str  # ItemState
    payload: Mapping[str, Any] = field(default_factory=dict)  # verified content only
    evidence_refs: tuple[str, ...] = ()  # real references, never aliases
    checks: tuple[str, ...] = ()  # rules passed
    drop_reason: str | None = None  # required for dropped / not_attempted
    subject_ref: str | None = None
    fingerprint: str | None = None  # staleness key, e.g. AssistCase.fingerprint
    flags: tuple[str, ...] = ()  # e.g. conflicts_with_deterministic (V9)
    call_ref: str | None = None  # set by the runner: "assist-call:<request hash>"

    def __post_init__(self) -> None:
        if not isinstance(self.item_id, str) or not self.item_id:
            raise ValueError("item_id must be a non-empty string")
        state = ItemState(self.state)
        if state in (ItemState.ACCEPTED, ItemState.UNVERIFIABLE_TRANSCRIPTION) and self.drop_reason is not None:
            raise ValueError(f"{state.value} items carry no drop_reason")
        if state in (ItemState.DROPPED, ItemState.NOT_ATTEMPTED) and not is_reason_code(
            self.drop_reason
        ):
            raise ValueError(f"{state.value} item {self.item_id} needs a snake_case reason code")
        if self.drop_reason is not None and not is_reason_code(self.drop_reason):
            raise ValueError(f"invalid reason code {self.drop_reason!r}")
        object.__setattr__(self, "state", state)
        object.__setattr__(self, "payload", dict(self.payload or {}))
        object.__setattr__(self, "evidence_refs", tuple(str(ref) for ref in self.evidence_refs))
        object.__setattr__(self, "checks", tuple(str(name) for name in self.checks))
        object.__setattr__(self, "flags", tuple(str(flag) for flag in self.flags))
        if self.drop_reason is not None:
            object.__setattr__(self, "drop_reason", str(self.drop_reason))

    @classmethod
    def accepted(
        cls,
        item_id: str,
        payload: Mapping[str, Any],
        evidence_refs: Sequence[str],
        *,
        checks: Sequence[str] = (),
        subject_ref: str | None = None,
        fingerprint: str | None = None,
        flags: Sequence[str] = (),
    ) -> "AssistItemResult":
        return cls(
            item_id,
            ItemState.ACCEPTED,
            payload,
            tuple(evidence_refs),
            tuple(checks),
            None,
            subject_ref,
            fingerprint,
            tuple(flags),
        )

    @classmethod
    def unverifiable(
        cls,
        item_id: str,
        payload: Mapping[str, Any],
        evidence_refs: Sequence[str],
        *,
        checks: Sequence[str] = (),
        subject_ref: str | None = None,
        fingerprint: str | None = None,
        flags: Sequence[str] = (),
    ) -> "AssistItemResult":
        """A transcription read from an image (``evidence_refs``: the image refs) that
        no text can confirm. Not in ``AssistOutcome.accepted``; a reviewer must confirm it."""

        return cls(
            item_id,
            ItemState.UNVERIFIABLE_TRANSCRIPTION,
            payload,
            tuple(evidence_refs),
            tuple(checks),
            None,
            subject_ref,
            fingerprint,
            tuple(flags),
        )

    @classmethod
    def dropped(
        cls,
        item_id: str,
        reason: str,
        *,
        checks: Sequence[str] = (),
        subject_ref: str | None = None,
        fingerprint: str | None = None,
    ) -> "AssistItemResult":
        return cls(
            item_id,
            ItemState.DROPPED,
            {},
            (),
            tuple(checks),
            str(reason),
            subject_ref,
            fingerprint,
        )

    @classmethod
    def abstained(
        cls,
        item_id: str,
        reason: str | None = None,
        *,
        subject_ref: str | None = None,
        fingerprint: str | None = None,
    ) -> "AssistItemResult":
        return cls(
            item_id,
            ItemState.ABSTAINED,
            {},
            (),
            (),
            None if reason is None else str(reason),
            subject_ref,
            fingerprint,
        )

    @classmethod
    def not_attempted(
        cls,
        item_id: str,
        reason: str,
        *,
        subject_ref: str | None = None,
        fingerprint: str | None = None,
    ) -> "AssistItemResult":
        return cls(
            item_id,
            ItemState.NOT_ATTEMPTED,
            {},
            (),
            (),
            str(reason),
            subject_ref,
            fingerprint,
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "item_id": self.item_id,
            "state": str(self.state),
            "payload": plain(self.payload),
            "evidence_refs": list(self.evidence_refs),
            "checks": list(self.checks),
            "drop_reason": self.drop_reason,
            "subject_ref": self.subject_ref,
            "fingerprint": self.fingerprint,
            "flags": list(self.flags),
            "call_ref": self.call_ref,
        }


@dataclass(frozen=True, slots=True)
class AssistProposal:
    """One accepted (or unverifiable) item as a self-contained record (§3.8).

    ``record_id`` is "assist:" + the first 32 hex digits of the sha256 of the
    record without ``created_at``: the same item from the same call always
    gets the same id, so it can serve as the ``assist_ref`` of a proposal.
    ``fingerprint`` is the case fingerprint: the proposal is stale when the
    evidence that produced it changes. ``value_span`` is [start, end) in the
    original text of ``payload["value_ref"]`` (closed-choice verbatim values),
    in Python code points (``values.utf16_span`` converts it for a JavaScript
    overlay); ``value_ref_sha256`` is the sha256 of that text, so an overlay
    can check the span still points into the same text. The same fact found by
    another call or model gets another ``record_id`` but the same
    ``dedup_key``: "assist-dedup:" + 32 hex digits of the sha256 of task,
    subject, option, normalised value and fingerprint.
    """

    record_id: str
    task_id: str
    prompt_version: str
    rules_version: str | None
    model: str | None
    call_ref: str | None
    item_id: str
    state: str  # accepted | unverifiable_transcription
    subject_ref: str | None
    fingerprint: str | None
    payload: Mapping[str, Any]
    evidence_refs: tuple[str, ...]
    checks: tuple[str, ...]
    flags: tuple[str, ...]
    validator_refs: tuple[str, ...]
    value_span: tuple[int, int] | None
    created_at: str
    value_ref_sha256: str | None = None
    dedup_key: str = ""

    @property
    def verified(self) -> bool:
        return self.state == ItemState.ACCEPTED.value

    def to_record(self) -> dict[str, Any]:
        return {
            "record_type": PROPOSAL_RECORD_TYPE,
            "schema_version": PROPOSAL_SCHEMA_VERSION,
            "record_id": self.record_id,
            "task_id": self.task_id,
            "prompt_version": self.prompt_version,
            "rules_version": self.rules_version,
            "model": self.model,
            "call_ref": self.call_ref,
            "item_id": self.item_id,
            "state": self.state,
            "verified": self.verified,
            "subject_ref": self.subject_ref,
            "fingerprint": self.fingerprint,
            "payload": plain(self.payload),
            "evidence_refs": list(self.evidence_refs),
            "checks": list(self.checks),
            "flags": list(self.flags),
            "validator_refs": list(self.validator_refs),
            "value_span": None if self.value_span is None else list(self.value_span),
            "value_ref_sha256": self.value_ref_sha256,
            "dedup_key": self.dedup_key,
            "created_at": self.created_at,
        }


def _value_span(payload: Mapping[str, Any]) -> tuple[int, int] | None:
    span = payload.get("value_span")
    if (
        isinstance(span, (list, tuple))
        and len(span) == 2
        and all(isinstance(part, int) and not isinstance(part, bool) for part in span)
    ):
        return int(span[0]), int(span[1])
    return None


def _payload_text(payload: Mapping[str, Any], key: str) -> str | None:
    value = payload.get(key)
    return value if isinstance(value, str) else None


_CALL_LOCAL_PAYLOAD_KEYS = frozenset({"case_id", "item_id"})


def dedup_key(task_id: str, subject_ref: str | None, payload: Mapping[str, Any], fingerprint: str | None) -> str:
    """``AssistProposal.dedup_key``: the same for one fact whichever call or model found it.

    A payload without ``option_id`` (a schema task's verified content) is keyed on that
    content as well, less the per-call aliases: two parts of one clause share subject,
    fingerprint and often the value, and must not collapse into one."""

    value = _payload_text(payload, "value_text")
    option_id = _payload_text(payload, "option_id")
    content: dict[str, Any] = {
        "task_id": task_id,
        "subject_ref": subject_ref,
        "option_id": option_id,
        "value": None if value is None else normalise_value(value),
        "fingerprint": fingerprint,
    }
    if option_id is None:
        content["content"] = plain(
            {key: item for key, item in payload.items() if key not in _CALL_LOCAL_PAYLOAD_KEYS}
        )
    return "assist-dedup:" + hashlib.sha256(canonical_json(content).encode("utf-8")).hexdigest()[:32]


@dataclass(frozen=True, slots=True)
class AssistOutcome:
    status: str  # AssistStatus
    task_id: str
    prompt_version: str
    items: tuple[AssistItemResult, ...] = ()
    meta: Mapping[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        status = AssistStatus(self.status)
        items = tuple(self.items)
        if items and status not in (AssistStatus.COMPLETED, AssistStatus.PARTIAL):
            raise ValueError(f"a {status.value} outcome carries no items")
        object.__setattr__(self, "status", status)
        object.__setattr__(self, "items", items)
        object.__setattr__(self, "meta", dict(self.meta or {}))

    @property
    def accepted(self) -> tuple[AssistItemResult, ...]:
        """Verified items only (``unverifiable_transcription`` items are not)."""

        return tuple(item for item in self.items if item.state is ItemState.ACCEPTED)

    @property
    def unverifiable(self) -> tuple[AssistItemResult, ...]:
        return tuple(item for item in self.items if item.state is ItemState.UNVERIFIABLE_TRANSCRIPTION)

    @property
    def usable(self) -> bool:
        return self.status in (AssistStatus.COMPLETED, AssistStatus.PARTIAL)

    def counts(self) -> dict[str, int]:
        counts = {
            "requested": int(self.meta.get("requested") or len(self.items)),
            "accepted": 0,
            "abstained": 0,
            "dropped": 0,
            "not_attempted": 0,
            "unverifiable": 0,
        }
        for item in self.items:
            key = "unverifiable" if item.state is ItemState.UNVERIFIABLE_TRANSCRIPTION else str(item.state)
            counts[key] += 1
        return counts

    def proposals(
        self, *, created_at: str | None = None, include_unverifiable: bool = False
    ) -> tuple[AssistProposal, ...]:
        """``AssistProposal`` records of the accepted items (and, when asked, of the
        unverifiable transcriptions), in item order."""

        stamp = created_at or _utc_now()
        wanted = {ItemState.ACCEPTED}
        if include_unverifiable:
            wanted.add(ItemState.UNVERIFIABLE_TRANSCRIPTION)
        rules_version = self.meta.get("rules_version")
        model = self.meta.get("model")
        records = []
        for item in self.items:
            if item.state not in wanted:
                continue
            content = {
                "task_id": self.task_id,
                "prompt_version": self.prompt_version,
                "rules_version": rules_version,
                "model": model,
                "call_ref": item.call_ref,
                "item_id": item.item_id,
                "state": str(item.state),
                "subject_ref": item.subject_ref,
                "fingerprint": item.fingerprint,
                "payload": plain(item.payload),
                "evidence_refs": list(item.evidence_refs),
                "checks": list(item.checks),
                "flags": list(item.flags),
            }
            digest = hashlib.sha256(canonical_json(content).encode("utf-8")).hexdigest()
            records.append(
                AssistProposal(
                    record_id=ASSIST_REF_PREFIX + digest[:32],
                    task_id=self.task_id,
                    prompt_version=self.prompt_version,
                    rules_version=rules_version,
                    model=model,
                    call_ref=item.call_ref,
                    item_id=item.item_id,
                    state=str(item.state),
                    subject_ref=item.subject_ref,
                    fingerprint=item.fingerprint,
                    payload=dict(item.payload),
                    evidence_refs=item.evidence_refs,
                    checks=item.checks,
                    flags=item.flags,
                    validator_refs=self.validator_refs(item),
                    value_span=_value_span(item.payload),
                    created_at=stamp,
                    value_ref_sha256=_payload_text(item.payload, "value_ref_sha256"),
                    dedup_key=dedup_key(self.task_id, item.subject_ref, item.payload, item.fingerprint),
                )
            )
        return tuple(records)

    def dropped_reasons(self) -> dict[str, int]:
        reasons: dict[str, int] = {}
        for item in self.items:
            if item.state is ItemState.DROPPED and item.drop_reason:
                reasons[item.drop_reason] = reasons.get(item.drop_reason, 0) + 1
        return dict(sorted(reasons.items()))

    def validator_refs(self, item: AssistItemResult) -> tuple[str, ...]:
        """Workspace ``validator_refs`` for a proposal built from ``item`` (§3.8, §3.16).

        ``assist-rules:<version>`` follows the task ref when the task uses shared
        rules (``meta["rules_version"]``, e.g. the closed-choice rules).
        """

        refs = [f"assist:{self.task_id}@{self.prompt_version}"]
        rules_version = self.meta.get("rules_version")
        if rules_version:
            refs.append(f"assist-rules:{rules_version}")
        return (*refs, *item.checks)

    def summary(self) -> dict[str, Any]:
        """The ``data.assist`` block of producing tools (§3.9)."""

        cache = self.meta.get("cache") or {}
        return {
            "status": str(self.status),
            "task": self.task_id,
            "prompt_version": self.prompt_version,
            "model": self.meta.get("model"),
            "counts": self.counts(),
            "dropped_reasons": self.dropped_reasons(),
            "cache": {"hits": int(cache.get("hits", 0)), "misses": int(cache.get("misses", 0))},
            "call_refs": list(self.meta.get("call_refs") or ()),
        }

    def standard_llm_meta(self) -> dict[str, Any]:
        """Same shape as ``cdm_ir.llm.task_runner.standard_llm_meta``."""

        return {
            "task": self.task_id,
            "status": LEGACY_STATUS[self.status],
            "model": self.meta.get("model"),
            "reasoning_effort": self.meta.get("reasoning_effort"),
            "call_count": int(self.meta.get("calls") or 0),
            "errors": list(self.meta.get("errors") or ()),
        }

    def to_dict(self) -> dict[str, Any]:
        return {
            "status": str(self.status),
            "task_id": self.task_id,
            "prompt_version": self.prompt_version,
            "items": [item.to_dict() for item in self.items],
            "meta": plain(self.meta),
        }


@dataclass(frozen=True, slots=True)
class AssistRequest:
    """One model request as the provider sees it (§3.3)."""

    prompt: str
    output_schema: Mapping[str, Any]
    task_id: str
    prompt_version: str
    request_hash: str  # "sha256:…", the cache and replay key
    timeout_s: float  # min(per-call cap, time left before the run deadline)
    images: tuple[AssistImage, ...] = ()
    sample_index: int = 0  # always 0 (§3.10)
    thinking: str = "off"  # the task's level, sent with the request
    max_tokens: int | None = None  # output budget of the level, sent with the request
    identity: Mapping[str, Any] | None = None  # the provider's request identity in request_hash


@dataclass(frozen=True, slots=True)
class ProviderReply:
    """A provider's raw answer. Fields are coerced: ``text=None`` becomes ``""``
    (an empty response), ``usage=None`` becomes ``{}``; a non-string ``text`` is
    a ``TypeError``. What reaches metadata and the audit is bounded: usage keys
    must be identifiers of at most 40 characters (at most 16 keys, values
    clamped to 0..10¹²; others are dropped), ``model`` must look like a model
    name (else ``safe_name`` replaces it) and ``finish_reason`` like a
    lower-case code of at most 32 characters (else it reads "unrecognised")."""

    text: str  # raw response text; the runner parses and validates it
    model: str | None = None
    finish_reason: str = "stop"
    usage: Mapping[str, int] = field(default_factory=dict)
    latency_ms: int | None = None
    cache_hit: bool = False

    def __post_init__(self) -> None:
        text = "" if self.text is None else self.text
        if not isinstance(text, str):
            raise TypeError(f"ProviderReply.text must be a string, got {type(text).__name__}")
        usage: dict[str, int] = {}
        if isinstance(self.usage, Mapping):
            for key, value in self.usage.items():
                if len(usage) >= MAX_USAGE_KEYS:
                    break
                if isinstance(key, str) and _USAGE_KEY_RE.fullmatch(key) and _finite_number(value):
                    usage[key] = max(0, min(int(value), MAX_USAGE_VALUE))
        latency = self.latency_ms if _finite_number(self.latency_ms) else None
        finish = "" if self.finish_reason is None else str(self.finish_reason).strip().lower()
        if finish and not _FINISH_REASON_RE.fullmatch(finish):
            finish = UNRECOGNISED
        object.__setattr__(self, "text", text)
        object.__setattr__(self, "model", safe_name(self.model))
        object.__setattr__(self, "finish_reason", finish)
        object.__setattr__(self, "usage", usage)
        object.__setattr__(self, "latency_ms", None if latency is None else int(latency))
        object.__setattr__(self, "cache_hit", bool(self.cache_hit))


class AssistProvider(Protocol):
    """What the runner needs from a model backend.

    Optional members, read with ``getattr``: ``reasoning_effort`` (str, part of
    the cache key, default ``"none"``), ``request_params`` (mapping, part of
    the cache key, default ``{}``), ``base_url`` (str, part of the cache key
    when set), ``image_preparation`` (mapping, part of the cache key of
    requests with images), ``request_identity(*, task_id, prompt_version, thinking,
    max_tokens, images)`` (mapping or None: what decides an answer besides model and prompt,
    computed per request and part of the cache key; with it the reasoning effort
    of the key is the level's, ``"none"`` when off), ``available()`` (False when
    the backend cannot be used, e.g. no key). A provider cannot declare itself offline: only the
    shipped ``ReplayProvider`` and ``ScriptedProvider`` (and a
    ``RecordingProvider`` around one), with their own ``complete``, are offline
    (``runner.is_offline_provider``); only those run without an explicit
    ``AssistConfig`` and past ``CDM_IR_REAL_LLM_DISABLED``. ``complete`` must honour
    ``request.timeout_s`` (retries included) and must not retry beyond that;
    the runner itself never retries and abandons a request that runs past its
    timeout plus the budget's grace. Failures are raised as
    ``AssistProviderError``; any other exception (``AssertionError``
    included) counts as ``unavailable``; only ``AssistHarnessError``
    propagates out of ``run``.
    """

    model: str
    backend: str

    def complete(self, request: AssistRequest) -> ProviderReply: ...


class AssistTask(Protocol):
    """A task module (§3.4). ``verify`` may only use the ``verify.py`` primitives.

    Optional members, read with ``getattr`` (``SchemaTask`` provides defaults):
    ``task_label``, ``rules``, ``rules_version`` (version tag of shared rules
    the task uses; part of the prompt identity and of ``validator_refs``),
    ``answer_example``, ``enabled_by_default``, ``thinking`` (``off``, ``low``,
    ``high`` or ``max``, default ``max``: the level every request of the task
    runs at, with the budgets of ``budget.LEVEL_BUDGETS``),
    ``render_candidates(candidates)``, ``batches(candidates)``,
    ``halve(candidates)``, ``expected_items(candidates)``,
    ``allowed_refs(candidates)`` (the real refs accepted items may cite;
    default: ``AssistCandidates.refs`` values or the cases' evidence refs).

    ``verify`` may raise ``AssistAnswerRejected`` to void the whole answer; any
    other exception is a ``verify_error``. Item ids starting with ``stray:``
    are reserved for decisions that match no expected item; the runner makes
    them unique per call.
    """

    task_id: str
    prompt_version: str
    answer_schema: Mapping[str, Any]
    instructions: str

    def verify(
        self, answer: Mapping[str, Any], candidates: Any
    ) -> Sequence[AssistItemResult]: ...


class SchemaTask:
    """Base for tasks that bring their own answer schema (§3.4 style 1).

    Subclass, set the class attributes and implement ``verify``. ``candidates``
    is an ``AssistCandidates``; accepted items must cite at least one real ref
    from ``allowed_refs(candidates)`` (its ``refs`` values by default), or the
    runner drops them. A plain mapping is still rendered, but then nothing can
    be accepted unless ``allowed_refs`` is overridden. Override
    ``expected_items`` to list the items every answer must account for, and
    ``batches`` / ``halve`` to split large candidate sets.
    """

    task_id: str = ""
    prompt_version: str = ""
    answer_schema: Mapping[str, Any] = field(default_factory=lambda: MappingProxyType({}))
    instructions: str = ""
    task_label: str | None = None
    rules: tuple[str, ...] = ()
    rules_version: str | None = None
    answer_example: Mapping[str, Any] | None = None
    enabled_by_default: bool = False
    thinking: str = "max"

    def allowed_refs(self, candidates: Any) -> frozenset[str]:
        if isinstance(candidates, AssistCandidates):
            return frozenset(candidates.refs.values())
        return frozenset()

    def render_candidates(self, candidates: Any) -> Mapping[str, Any]:
        if isinstance(candidates, AssistCandidates):
            return candidates.view
        if isinstance(candidates, Mapping):
            return candidates
        raise AssistRequestError(
            f"{self.task_id}: candidates must be AssistCandidates or a mapping"
        )

    def batches(self, candidates: Any) -> Sequence[Any]:
        return (candidates,)

    def halve(self, candidates: Any) -> tuple[Any, Any] | None:
        return None

    def expected_items(self, candidates: Any) -> Sequence[ExpectedItem]:
        return ()

    def verify(
        self, answer: Mapping[str, Any], candidates: Any
    ) -> Sequence[AssistItemResult]:
        raise NotImplementedError(f"{type(self).__name__}.verify")


def plain(value: Any) -> Any:
    """JSON-ready copy: mappings → dict, sequences → list, enums → their value."""

    if isinstance(value, Enum):
        return value.value
    if isinstance(value, Mapping):
        return {str(key): plain(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [plain(item) for item in value]
    return value


__all__ = [
    "ABSTAIN_OPTION_ID",
    "ASSIST_REF_PREFIX",
    "AssistAnswerRejected",
    "AssistCandidates",
    "AssistCase",
    "AssistEvidence",
    "AssistHarnessError",
    "AssistImage",
    "AssistItemResult",
    "AssistOption",
    "AssistOutcome",
    "AssistProposal",
    "AssistProvider",
    "AssistProviderError",
    "AssistRequest",
    "AssistRequestError",
    "AssistStatus",
    "AssistTask",
    "CheckName",
    "EVIDENCE_ROLES",
    "ExpectedItem",
    "FORBIDDEN_KEYS",
    "ItemFlag",
    "ItemState",
    "LEGACY_STATUS",
    "OutcomeReason",
    "PROPOSAL_RECORD_TYPE",
    "ProviderErrorKind",
    "ProviderReply",
    "REF_PREFIXES",
    "ReasonCode",
    "SCHEMA_VERSION",
    "SchemaTask",
    "VALUE_POLICIES",
    "canonical_json",
    "case_fingerprint",
    "dedup_key",
    "is_alias",
    "is_real_ref",
    "is_reason_code",
    "normalise_value",
    "plain",
    "ref_segments",
    "safe_name",
    "sha256_ref",
]
