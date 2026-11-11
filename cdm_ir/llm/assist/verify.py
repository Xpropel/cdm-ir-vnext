"""Deterministic verification (§3.6): primitives, closed-choice rules V2–V9, ClosedChoiceTask.

Every ``check_*`` primitive returns ``None`` when the check passes and a
``ReasonCode`` when it fails. Nothing here edits model output: an item that
fails a check is dropped with that reason. ``texts`` arguments take one
string or an iterable of strings.

Value checks compare ``normalise_value`` forms and classify both edges of
every occurrence of the value in the source text; the grammar (and the
``find_*`` helpers that also return where the value is in the original text)
lives in ``values``; ``values.value_matches`` documents the exact rule.
"""

from __future__ import annotations

import functools
import json
import re
from collections import Counter
from pathlib import Path
from typing import Any, Collection, Iterable, Iterator, Mapping, Sequence

from cdm_ir.llm.task_runner import closed_evidence_refs, enum_supported

from .contract import (
    ABSTAIN_OPTION_ID,
    FORBIDDEN_KEYS,
    AssistAnswerRejected,
    AssistCase,
    AssistEvidence,
    AssistItemResult,
    AssistOption,
    AssistRequestError,
    CheckName,
    ExpectedItem,
    ItemFlag,
    OutcomeReason,
    ReasonCode,
    SchemaTask,
    case_fingerprint,
    sha256_ref,
)
from .values import (
    AMBIGUOUS,
    ANY_TEXT,
    BAD,
    CLEAN,
    CONCRETE_GRADE_PATTERN,
    ELEVATION_PATTERN,
    IMPERMEABILITY_GRADE_PATTERN,
    LENGTH_MM_PATTERN,
    MARK_PATTERN,
    MAX_EVIDENCE_CHARS,
    QUALIFIED,
    RANGE,
    REBAR_PATTERN,
    VALUE_PATTERNS,
    Qualifier,
    ValueMatch,
    as_texts,
    axis_labels,
    axis_ranges,
    find_bounded,
    find_number,
    find_range_endpoint,
    find_verbatim,
    is_numeric_literal,
    normalise_value,
    operator_kind,
    pattern_matches,
    token_present,
    too_long,
    validate_value_pattern,
    value_matches,
    value_qualifier,
)


PROJECT_ROOT = Path(__file__).resolve().parents[3]
CLOSED_CHOICE_OUTPUT_SCHEMA_PATH = PROJECT_ROOT / "schemas" / "llm-assist-output.schema.json"
MAX_CASES_PER_CALL = 24
MAX_STRAY_ITEMS = 8  # dropped items kept per call for decisions that match no case
STRAY_PREFIX = "stray:"
# Real references stay in code; these keys must not reach the model inside candidates.
CANDIDATE_FORBIDDEN_KEYS = FORBIDDEN_KEYS | frozenset(
    {
        "ref",
        "refs",
        "reference",
        "references",
        "record_id",
        "fact_ref",
        "fact_refs",
        "subject_ref",
        "evidence_refs",
        "entity",
        "entities",
        "object_id",
        "objectid",
    }
)
# Bump CLOSED_CHOICE_RULES_VERSION whenever these rules or the output schema change.
CLOSED_CHOICE_RULES_VERSION = "ccr-4"
CLOSED_CHOICE_RULES = (
    '每个 case 最多给一条决定；option_id 只能取该 case 的 options 里的 option_id，无法判断时填 "unknown"。',
    "evidence_ids 只能取该 case 的 evidence 里的 evidence_id，至少一个。",
    "value_policy 为 verbatim 的选项必须给 value_text，并用 value_from 指明取自哪条被引证据；其他选项 value_text 填 null。",
    "value_text 原样抄写证据里完整的一项取值，连同正负号和字母前缀（如 \"-0.050\"、\"C30\"、\"P8\"），不要截取其中的数字片段。",
    "带比较符或限定词的数（如 \"≥25\"、\"不小于25mm\"、\"约0.050\"、\"300以上\"）和范围的一端（如 \"22.500~23.000\" 里的任一个数）都不是确定的取值：option_id 填 \"unknown\"。",
    "value_policy 为 label_in_evidence 的选项，其 label 必须出现在你引用的证据原文里。",
    "case 给了 value_pattern 时，value_text 必须整体符合它。",
    "note 不超过 40 字。",
)
_REF_SEARCH_RE = re.compile(
    r"(?<![A-Za-z0-9_-])(?:ground:[^\s@]+@\d+|ground\.[^\s:@]+:[^\s:@]+@\d+"
    r"|cad:[^:\s]+:[0-9A-Fa-f]+|plan-image:[0-9a-f]{16,}"
    r"|plan:[^:\s]+:[^:\s]+)"
)
_PATH_KEY_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,63}")
_KEY_WORD_RE = re.compile(r"[A-Z]+(?![a-z])|[A-Z]?[a-z]+|\d+")
_COORDINATE_LETTERS = frozenset(
    {"x", "y", "z", "u", "v", "xy", "xyz", "xmin", "xmax", "ymin", "ymax", "zmin", "zmax"}
)
_DECIMAL_STRING_RE = re.compile(r"\s*[-+]?\d+\.\d+\s*")
_COORDINATE_STRING_RE = re.compile(
    r"\s*[(\[]\s*[-+]?\d+(?:\.\d+)?(?:\s*,\s*[-+]?\d+(?:\.\d+)?){1,2}\s*[)\]]\s*"
)

# ---------------------------------------------------------------------------
# V7 and prompt hygiene
# ---------------------------------------------------------------------------


def _path_key(name: str) -> str:
    return name if _PATH_KEY_RE.fullmatch(name) else "?"


def _key_words(name: str) -> list[str]:
    return [word.lower() for word in _KEY_WORD_RE.findall(name)]


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _coordinate_array(node: Sequence[Any]) -> bool:
    if len(node) < 2 or not all(_is_number(item) for item in node):
        return False
    return len(node) <= 3 or any(isinstance(item, float) for item in node)


def _coordinate_string(text: str) -> bool:
    return "." in text and bool(_COORDINATE_STRING_RE.fullmatch(text))


def _carries_number(value: Any) -> bool:
    stack = [value]
    while stack:
        node = stack.pop()
        if _is_number(node):
            return True
        if isinstance(node, str):
            if _DECIMAL_STRING_RE.fullmatch(node) or _coordinate_string(node):
                return True
        elif isinstance(node, Mapping):
            stack.extend(node.values())
        elif isinstance(node, (list, tuple)):
            stack.extend(node)
    return False


def _forbidden_key(name: str, value: Any, keys: Collection[str]) -> bool:
    for word in (name.lower(), *_key_words(name)):
        if word in _COORDINATE_LETTERS:
            if _carries_number(value):
                return True
        elif word in keys:
            return True
    return False


def find_forbidden_content(payload: Any, *, keys: Collection[str] = FORBIDDEN_KEYS) -> str | None:
    """Path of the first coordinate-like content, else None (V7).

    Flags: a key equal to, or containing the word, one of ``keys``
    ("bbox", "entity_handle", "insertPoint"…); a single-letter coordinate key
    (x, y, z, u, v, xy, xmin…) whose value holds a number or a decimal
    string; an all-number array of 2–3 items, or of 2+ items with a float; a
    string that is a bracketed coordinate tuple like "(1203.5, 884.2)".
    Non-identifier keys show as "?" in the path. Iterative, so nesting depth
    cannot raise ``RecursionError``.
    """

    stack: list[tuple[Any, str]] = [(payload, "$")]
    while stack:
        node, path = stack.pop()
        if isinstance(node, Mapping):
            children = []
            for key, value in node.items():
                name = str(key)
                child = f"{path}.{_path_key(name)}"
                if _forbidden_key(name, value, keys):
                    return child
                children.append((value, child))
            stack.extend(reversed(children))
        elif isinstance(node, (list, tuple)):
            if _coordinate_array(node):
                return f"{path}: coordinate_array"
            stack.extend(reversed([(item, f"{path}[{index}]") for index, item in enumerate(node)]))
        elif isinstance(node, str) and _coordinate_string(node):
            return f"{path}: coordinate_string"
    return None


def _strings(payload: Any) -> Iterator[tuple[str, str]]:
    stack: list[tuple[Any, str]] = [(payload, "$")]
    while stack:
        node, path = stack.pop()
        if isinstance(node, str):
            yield path, node
        elif isinstance(node, Mapping):
            children = []
            for key, value in node.items():
                child = f"{path}.{_path_key(str(key))}"
                children.append((str(key), child + " (key)"))
                children.append((value, child))
            stack.extend(reversed(children))
        elif isinstance(node, (list, tuple)):
            stack.extend(reversed([(item, f"{path}[{index}]") for index, item in enumerate(node)]))


def find_prompt_leak(view: Any) -> str | None:
    """Coordinates, handle/ref keys or real references (also inside longer strings)
    in what the model would see."""

    found = find_forbidden_content(view, keys=CANDIDATE_FORBIDDEN_KEYS)
    if found is not None:
        return found
    for path, text in _strings(view):
        if _REF_SEARCH_RE.search(text):
            return f"{path}: real reference"
    return None


# ---------------------------------------------------------------------------
# Value edges (V5)
# ---------------------------------------------------------------------------


def value_edges(value: Any, texts: str | Iterable[str]) -> list[tuple[str, str]]:
    """(left, right) edge states — ``clean``, ``range``, ``ambiguous``,
    ``qualified`` or ``bad`` — of every occurrence of the value
    (``values.value_matches`` gives the rule and the positions; ValueError for a
    text longer than ``MAX_EVIDENCE_CHARS``)."""

    return [match.edges for match in value_matches(value, texts)]


# ---------------------------------------------------------------------------
# Primitives
# ---------------------------------------------------------------------------


def check_closed_ids(
    cited: Any,
    allowed: Collection[str],
    *,
    reason: ReasonCode | str = ReasonCode.UNKNOWN_ID,
    allow_empty: bool = False,
) -> ReasonCode | str | None:
    """Candidate closure: ``cited`` is a list of strings, all in ``allowed``."""

    if not isinstance(cited, (list, tuple)) or not all(isinstance(item, str) for item in cited):
        return reason
    if not cited and not allow_empty:
        return reason
    return None if len(closed_evidence_refs(cited, allowed)) == len(cited) else reason


def check_enum(
    value: Any,
    allowed: Collection[str],
    *,
    reason: ReasonCode | str = ReasonCode.OPTION_NOT_IN_CLOSED_SET,
) -> ReasonCode | str | None:
    return None if isinstance(value, str) and enum_supported(value, allowed) else reason


def _searched(texts: str | Iterable[str]) -> tuple[tuple[str, ...], ReasonCode | None]:
    """The texts as a tuple, and ``EVIDENCE_TOO_LONG`` when one is longer than
    ``MAX_EVIDENCE_CHARS``: the text checks return that reason, whatever ``reason`` says."""

    found = as_texts(texts)
    return found, ReasonCode.EVIDENCE_TOO_LONG if too_long(found) else None


def check_verbatim(
    value: Any,
    texts: str | Iterable[str],
    *,
    reason: ReasonCode | str = ReasonCode.VALUE_NOT_VERBATIM,
) -> ReasonCode | str | None:
    """V5: ``value`` is written whole in one of ``texts``, nothing attached that
    changes it: an occurrence with two ``clean`` edges (``values.value_matches``).

    Refused: fragments ("30" of "C30", "200" of "1,200" or "Φ8@ 200", "12" of
    "①②"), a sign the text does not write as a sign ("0.050" of "H-0.050",
    "-8.400" of "基础顶-8.400", "-1" of "详图-1"), range ends ("23.000" of
    "22.500~23.000", "7.750" of "基础顶面至标高7.750m"), bounds ("1000" of
    "La≥1000", "25" of "不小于25mm", "300" of "300以上"), numbers inside axis
    expressions. Not checked: what the value means (a list number "6." or a
    page number is accepted), CJK word boundaries ("顶面" is in "基础顶面"),
    and which of several occurrences the model meant. A single character that
    is not a digit is never a value. A text longer than ``MAX_EVIDENCE_CHARS``
    gives ``evidence_too_long`` (every text check does).
    """

    texts, too_long_reason = _searched(texts)
    if too_long_reason is not None:
        return too_long_reason
    return None if find_verbatim(value, texts) is not None else reason


def check_text_substring(
    value: Any,
    texts: str | Iterable[str],
    *,
    reason: ReasonCode | str = ReasonCode.VALUE_NOT_VERBATIM,
) -> ReasonCode | str | None:
    """Text verbatim, same rule as ``check_verbatim`` (names, room labels)."""

    return check_verbatim(value, texts, reason=reason)


def check_number_verbatim(
    value: Any,
    texts: str | Iterable[str],
    *,
    reason: ReasonCode | str = ReasonCode.VALUE_NOT_VERBATIM,
) -> ReasonCode | str | None:
    """``check_verbatim`` for a numeric literal (``is_numeric_literal``): "-0.050",
    "120", "±0.000"; "C30" or "600mm" are not numeric literals."""

    texts, too_long_reason = _searched(texts)
    if too_long_reason is not None:
        return too_long_reason
    return None if find_number(value, texts) is not None else reason


def check_range_endpoint(
    value: Any,
    texts: str | Iterable[str],
    *,
    reason: ReasonCode | str = ReasonCode.VALUE_NOT_VERBATIM,
) -> ReasonCode | str | None:
    """A numeric literal written as one end of a range ("22.450" of "22.450-楼梯屋面",
    "23.000" of "22.500~23.000", "-0.050" of "基础顶面 - (-0.050)"; "8.400" of
    "基础顶-8.400", unsigned only): one ``range`` edge (or ``ambiguous`` on the
    left), the other ``clean``. Parts of dates and standard numbers
    ("2026-11-10", "GB50010-2010"), middle terms and section marks ("4-4") are
    refused.

    Use only where the task asks for range endpoints; it does not say which
    end the value is or what the other end is.
    """

    texts, too_long_reason = _searched(texts)
    if too_long_reason is not None:
        return too_long_reason
    return None if find_range_endpoint(value, texts) is not None else reason


def check_bounded_value(
    value: Any,
    operator: str,
    texts: str | Iterable[str],
    *,
    reason: ReasonCode | str = ReasonCode.VALUE_NOT_VERBATIM,
) -> ReasonCode | str | None:
    """``value`` written with one comparison operator or qualifier of ``operator``'s
    kind ("≥", ">=", "ge", "≤", "<", "约"/"approx", "≠"; see ``operator_kind``)
    and nothing else attached: "1000" with "≥" in "La≥1000", "25" with "≥" in
    "不小于25mm", "300" with "≥" in "300以上". Negations are read: "禁止超过2m" is
    "≤", "未达到75%" is "<"; another negation in the same clause ("严禁混凝土温度低于5℃")
    makes the value no bound at all. A task that accepts bounds must record the
    operator with the value (``value_qualifier`` gives it)."""

    texts, too_long_reason = _searched(texts)
    if too_long_reason is not None:
        return too_long_reason
    try:
        found = find_bounded(value, operator, texts)
    except ValueError:
        return reason
    return None if found is not None else reason


def check_token(
    value: Any,
    texts: str | Iterable[str],
    *,
    reason: ReasonCode | str = ReasonCode.VALUE_NOT_VERBATIM,
) -> ReasonCode | str | None:
    """Whole-token presence: ``value`` occurs where neither neighbour continues
    a letter/digit/'.' run. Single letters and digits are allowed.

    Purely lexical ("1" is a token of "KZ-1", "-0.050" of "约-0.050"): pair it
    with ``check_enum`` against a closed list. For values use ``check_verbatim``.
    """

    texts, too_long_reason = _searched(texts)
    if too_long_reason is not None:
        return too_long_reason
    return None if token_present(value, texts) else reason


def check_axis_label(
    label: Any,
    texts: str | Iterable[str],
    *,
    reason: ReasonCode | str = ReasonCode.AXIS_NOT_IN_EVIDENCE,
) -> ReasonCode | str | None:
    """``label`` is one of the ``axis_labels`` of a text (written next to 轴 or in an
    axis list/range ending in 轴; ``values.axis_expressions`` has the grammar).
    Check membership in the project axes separately with ``check_enum``."""

    texts, too_long_reason = _searched(texts)
    if too_long_reason is not None:
        return too_long_reason
    if not isinstance(label, str):
        return reason
    needle = normalise_value(label)
    if not needle:
        return reason
    return None if any(needle in axis_labels(text) for text in texts) else reason


def check_axis_range(
    axis_from: Any,
    axis_to: Any,
    texts: str | Iterable[str],
    *,
    reason: ReasonCode | str = ReasonCode.AXIS_NOT_IN_EVIDENCE,
) -> ReasonCode | str | None:
    """The text writes the axis range ``axis_from``–``axis_to`` ("1-2轴", "A~C轴",
    "9至10轴", "1轴~3轴"; either order; both ends of the same kind). Equal ends
    need that axis written (``check_axis_label``); a list ("1、2轴") is not a range."""

    texts, too_long_reason = _searched(texts)
    if too_long_reason is not None:
        return too_long_reason
    if not (isinstance(axis_from, str) and isinstance(axis_to, str)):
        return reason
    first, second = normalise_value(axis_from), normalise_value(axis_to)
    if not first or not second:
        return reason
    if first == second:
        return check_axis_label(first, texts, reason=reason)
    pair = frozenset((first, second))
    return None if any(pair in axis_ranges(text) for text in texts) else reason


def check_pattern(
    value: Any,
    pattern: str | None,
    *,
    reason: ReasonCode | str = ReasonCode.VALUE_PATTERN_MISMATCH,
) -> ReasonCode | str | None:
    """V6: the normalised value matches ``pattern`` as a whole (``ANY_TEXT``: any
    non-empty value). A pattern that ``validate_value_pattern`` refuses fails."""

    if pattern is None:
        return None
    try:
        return None if pattern_matches(value, pattern) else reason
    except ValueError:
        return reason


def check_label_in_evidence(
    label: str,
    texts: str | Iterable[str],
    *,
    reason: ReasonCode | str = ReasonCode.LABEL_NOT_IN_EVIDENCE,
) -> ReasonCode | str | None:
    """V8: the option label occurs in the cited evidence with clean edges
    (``check_verbatim``'s rule; a single character is allowed as a label)."""

    texts, too_long_reason = _searched(texts)
    if too_long_reason is not None:
        return too_long_reason
    return None if find_verbatim(label, texts, single_char=True) is not None else reason


def check_no_forbidden_content(
    payload: Any, *, reason: ReasonCode | str = ReasonCode.FORBIDDEN_CONTENT
) -> ReasonCode | str | None:
    return None if find_forbidden_content(payload) is None else reason


def find_duplicates(values: Iterable[Any]) -> frozenset[str]:
    counts = Counter(str(value) for value in values)
    return frozenset(value for value, count in counts.items() if count > 1)


def resolve_refs(aliases: Iterable[str], refs: Mapping[str, str]) -> tuple[str, ...]:
    """Real references of already-verified aliases (order kept, duplicates removed)."""

    return tuple(dict.fromkeys(refs[str(alias)] for alias in aliases))


class Checks:
    """Ordered checks of one answer item; the first failure becomes the drop reason.

    ``checks.run(CheckName.CLOSED_IDS, check_closed_ids(...)) and checks.run(...)``
    stops at the first failure; ``checks.result(...)`` then builds the item.
    """

    __slots__ = ("item_id", "passed", "reason")

    def __init__(self, item_id: str) -> None:
        self.item_id = str(item_id)
        self.passed: list[str] = []
        self.reason: str | None = None

    def run(self, name: CheckName | str, reason: ReasonCode | str | None) -> bool:
        if self.reason is not None:
            return False
        if reason is None:
            self.passed.append(str(name))
            return True
        self.reason = str(reason)
        return False

    @property
    def ok(self) -> bool:
        return self.reason is None

    def result(
        self,
        *,
        payload: Mapping[str, Any] | None = None,
        evidence_refs: Sequence[str] = (),
        subject_ref: str | None = None,
        fingerprint: str | None = None,
        flags: Sequence[str] = (),
    ) -> AssistItemResult:
        if self.reason is None:
            return AssistItemResult.accepted(
                self.item_id,
                payload or {},
                evidence_refs,
                checks=self.passed,
                subject_ref=subject_ref,
                fingerprint=fingerprint,
                flags=flags,
            )
        return AssistItemResult.dropped(
            self.item_id,
            self.reason,
            checks=self.passed,
            subject_ref=subject_ref,
            fingerprint=fingerprint,
        )


# ---------------------------------------------------------------------------
# Closed-choice rules (V2–V9)
# ---------------------------------------------------------------------------


@functools.lru_cache(maxsize=1)
def _closed_choice_schema_text() -> str:
    return CLOSED_CHOICE_OUTPUT_SCHEMA_PATH.read_text(encoding="utf-8")


def closed_choice_output_schema() -> dict[str, Any]:
    """``schemas/llm-assist-output.schema.json`` (§3.5), a fresh copy per call."""

    return json.loads(_closed_choice_schema_text())


def verify_closed_choice(
    answer: Mapping[str, Any], cases: Sequence[AssistCase]
) -> list[AssistItemResult]:
    """One item per case (in case order), then up to ``MAX_STRAY_ITEMS`` dropped
    ``stray:<n>`` items for decisions that match no case or are not objects."""

    by_id = {case.case_id: case for case in cases}
    decisions = answer.get("decisions") if isinstance(answer, Mapping) else None
    if not isinstance(decisions, list):
        decisions = []
    seen = Counter(
        decision.get("case_id")
        for decision in decisions
        if isinstance(decision, Mapping) and isinstance(decision.get("case_id"), str)
    )
    per_case: dict[str, AssistItemResult] = {}
    stray: list[AssistItemResult] = []
    for decision in decisions:
        case = None
        if isinstance(decision, Mapping):
            raw_id = decision.get("case_id")
            case = by_id.get(raw_id) if isinstance(raw_id, str) else None
        if case is None:
            if len(stray) < MAX_STRAY_ITEMS:
                reason = ReasonCode.UNKNOWN_CASE if isinstance(decision, Mapping) else ReasonCode.MALFORMED_ITEM
                stray.append(AssistItemResult.dropped(f"{STRAY_PREFIX}{len(stray) + 1}", reason))
            continue
        if seen[case.case_id] > 1:
            per_case[case.case_id] = AssistItemResult.dropped(
                case.case_id,
                ReasonCode.DUPLICATE_CASE,
                subject_ref=case.subject_ref,
                fingerprint=case.fingerprint,
            )
            continue
        per_case[case.case_id] = _verify_decision(decision, case)
    items = [
        per_case.get(case.case_id)
        or AssistItemResult.abstained(
            case.case_id,
            ReasonCode.NO_DECISION,
            subject_ref=case.subject_ref,
            fingerprint=case.fingerprint,
        )
        for case in cases
    ]
    return items + stray


def _verify_decision(decision: Mapping[str, Any], case: AssistCase) -> AssistItemResult:
    identity = {"subject_ref": case.subject_ref, "fingerprint": case.fingerprint}
    option_id = decision.get("option_id")
    if option_id == ABSTAIN_OPTION_ID:
        return AssistItemResult.abstained(case.case_id, **identity)
    checks = Checks(case.case_id)
    checks.run(CheckName.CLOSED_IDS, None)
    options: dict[str, AssistOption] = {item.option_id: item for item in case.options}
    evidence: dict[str, AssistEvidence] = {item.evidence_id: item for item in case.evidence}
    cited = decision.get("evidence_ids")
    if not (
        checks.run(CheckName.CLOSED_OPTION, check_enum(option_id, options))
        and checks.run(
            CheckName.CLOSED_EVIDENCE,
            check_closed_ids(cited, evidence, reason=ReasonCode.EVIDENCE_NOT_IN_CLOSED_SET),
        )
    ):
        return checks.result(**identity)
    option = options[option_id]
    cited_ids = list(dict.fromkeys(cited))
    cited_texts = [evidence[item].text for item in cited_ids]
    value_text = decision.get("value_text")
    if value_text is not None and not isinstance(value_text, str):
        checks.run(CheckName.VALUE_POLICY, ReasonCode.VALUE_NOT_ALLOWED)
        return checks.result(**identity)
    value = normalise_value(value_text) if value_text is not None else ""
    value_ref: str | None = None
    value_span: list[int] | None = None
    value_ref_sha256: str | None = None
    if option.value_policy == "verbatim":
        value_from = decision.get("value_from")
        if not value:
            policy_reason: ReasonCode | None = ReasonCode.VALUE_MISSING
        elif not (isinstance(value_from, str) and value_from in evidence):
            policy_reason = ReasonCode.EVIDENCE_NOT_IN_CLOSED_SET
        elif value_from not in cited_ids:
            policy_reason = ReasonCode.VALUE_SOURCE_INVALID
        else:
            policy_reason = None
        if not checks.run(CheckName.VALUE_POLICY, policy_reason):
            return checks.result(**identity)
        match = find_verbatim(value, evidence[value_from].text)
        if not (
            checks.run(CheckName.VERBATIM, None if match is not None else ReasonCode.VALUE_NOT_VERBATIM)
            and checks.run(CheckName.VALUE_PATTERN, check_pattern(value, case.value_pattern))
        ):
            return checks.result(**identity)
        value_ref = evidence[value_from].ref
        value_span = [match.start, match.end]
        value_ref_sha256 = sha256_ref(evidence[value_from].text)
    else:
        if not checks.run(
            CheckName.VALUE_POLICY, ReasonCode.VALUE_NOT_ALLOWED if value else None
        ):
            return checks.result(**identity)
        if option.value_policy == "label_in_evidence" and not checks.run(
            CheckName.LABEL_IN_EVIDENCE, check_label_in_evidence(option.label, cited_texts)
        ):
            return checks.result(**identity)
    payload: dict[str, Any] = {
        "case_id": case.case_id,
        "subject_ref": case.subject_ref,
        "option_id": option.option_id,
        "label": option.label,
        "value_text": value or None,
        "value_ref": value_ref,
        "value_span": value_span,  # [start, end) in code points of the original text of value_ref
        "value_ref_sha256": value_ref_sha256,  # sha256 of that text
    }
    flags: tuple[str, ...] = ()
    if value and case.deterministic_value is not None and value != normalise_value(case.deterministic_value):
        flags = (ItemFlag.CONFLICTS_WITH_DETERMINISTIC,)
        payload["deterministic_value"] = case.deterministic_value
    return checks.result(
        payload=payload,
        evidence_refs=[evidence[item].ref for item in cited_ids],
        flags=flags,
        **identity,
    )


class ClosedChoiceTask(SchemaTask):
    """Closed-choice task (§3.4 style 2): shared case shape, output schema and V2–V9.

    Use directly (``ClosedChoiceTask("drawing.candidate_resolve", "dcr-1", "…")``)
    or subclass with class attributes; task modules only build cases with
    ``make_case`` and pass them as the candidates of ``AssistRunner.run``.
    The shared rules are versioned by ``rules_version``
    (``CLOSED_CHOICE_RULES_VERSION``), which is part of every case fingerprint.
    """

    rules = CLOSED_CHOICE_RULES
    rules_version = CLOSED_CHOICE_RULES_VERSION
    max_cases_per_call: int = MAX_CASES_PER_CALL

    def __init__(
        self,
        task_id: str | None = None,
        prompt_version: str | None = None,
        instructions: str | None = None,
        *,
        task_label: str | None = None,
        max_cases_per_call: int | None = None,
        enabled_by_default: bool | None = None,
        answer_example: Mapping[str, Any] | None = None,
        thinking: str | None = None,
    ) -> None:
        overrides = {
            "task_id": task_id,
            "prompt_version": prompt_version,
            "instructions": instructions,
            "task_label": task_label,
            "max_cases_per_call": max_cases_per_call,
            "enabled_by_default": enabled_by_default,
            "answer_example": answer_example,
            "thinking": thinking,
        }
        for name, value in overrides.items():
            if value is not None:
                setattr(self, name, value)
        if int(self.max_cases_per_call) < 1:
            raise ValueError("max_cases_per_call must be >= 1")

    @property
    def answer_schema(self) -> Mapping[str, Any]:  # type: ignore[override]
        return closed_choice_output_schema()

    def make_case(
        self,
        case_id: str,
        subject_ref: str,
        question: str,
        options: Sequence[AssistOption],
        evidence: Sequence[AssistEvidence],
        *,
        value_pattern: str | None = None,
        deterministic_value: str | None = None,
    ) -> AssistCase:
        evidence = tuple(evidence)
        return AssistCase(
            case_id=case_id,
            subject_ref=subject_ref,
            question=question,
            options=tuple(options),
            evidence=evidence,
            value_pattern=value_pattern,
            fingerprint=self._fingerprint(subject_ref, evidence),
            deterministic_value=deterministic_value,
        )

    def render_candidates(self, candidates: Any) -> Mapping[str, Any]:
        return {"cases": [_render_case(case) for case in self._cases(candidates)]}

    def batches(self, candidates: Any) -> Sequence[Any]:
        cases = self._cases(candidates)
        duplicates = find_duplicates(case.case_id for case in cases)
        if duplicates:
            raise AssistRequestError(f"{self.task_id}: duplicate case ids {sorted(duplicates)}")
        for case in cases:
            if case.fingerprint != self._fingerprint(case.subject_ref, case.evidence):
                raise AssistRequestError(
                    f"{self.task_id}: case {case.case_id} was not built by this task, prompt "
                    "version and rules version (use make_case)"
                )
        size = int(self.max_cases_per_call)
        return tuple(cases[start : start + size] for start in range(0, len(cases), size))

    def halve(self, candidates: Any) -> tuple[Any, Any] | None:
        cases = self._cases(candidates)
        if len(cases) < 2:
            return None
        middle = (len(cases) + 1) // 2
        return cases[:middle], cases[middle:]

    def expected_items(self, candidates: Any) -> Sequence[ExpectedItem]:
        return tuple(
            ExpectedItem(case.case_id, case.subject_ref, case.fingerprint)
            for case in self._cases(candidates)
        )

    def allowed_refs(self, candidates: Any) -> frozenset[str]:
        return frozenset(item.ref for case in self._cases(candidates) for item in case.evidence)

    def verify(self, answer: Mapping[str, Any], candidates: Any) -> list[AssistItemResult]:
        if not isinstance(answer, Mapping) or answer.get("task") != self.task_id:
            raise AssistAnswerRejected(
                OutcomeReason.TASK_MISMATCH, f"answer is not for task {self.task_id}"
            )
        return verify_closed_choice(answer, self._cases(candidates))

    def _fingerprint(self, subject_ref: str, evidence: Iterable[AssistEvidence]) -> str:
        return case_fingerprint(
            self.task_id, self.prompt_version, subject_ref, evidence, self.rules_version
        )

    def _cases(self, candidates: Any) -> tuple[AssistCase, ...]:
        if isinstance(candidates, (str, bytes, Mapping)) or not isinstance(candidates, Sequence):
            raise AssistRequestError(f"{self.task_id}: candidates must be a sequence of AssistCase")
        cases = tuple(candidates)
        if not all(isinstance(case, AssistCase) for case in cases):
            raise AssistRequestError(f"{self.task_id}: candidates must be AssistCase instances")
        return cases


def _render_case(case: AssistCase) -> dict[str, Any]:
    rendered: dict[str, Any] = {
        "case_id": case.case_id,
        "question": case.question,
        "options": [
            {"option_id": item.option_id, "label": item.label, "value_policy": item.value_policy}
            for item in case.options
        ],
        "evidence": [_render_evidence(item) for item in case.evidence],
    }
    if case.value_pattern is not None and case.value_pattern != ANY_TEXT:
        rendered["value_pattern"] = case.value_pattern
    return rendered


def _render_evidence(item: AssistEvidence) -> dict[str, Any]:
    rendered: dict[str, Any] = {
        "evidence_id": item.evidence_id,
        "role": item.role,
        "text": normalise_value(item.text),
    }
    if item.meta:
        rendered["meta"] = dict(item.meta)
    return rendered


__all__ = [
    "AMBIGUOUS",
    "ANY_TEXT",
    "BAD",
    "CANDIDATE_FORBIDDEN_KEYS",
    "CLEAN",
    "CLOSED_CHOICE_OUTPUT_SCHEMA_PATH",
    "CLOSED_CHOICE_RULES",
    "CLOSED_CHOICE_RULES_VERSION",
    "CONCRETE_GRADE_PATTERN",
    "Checks",
    "ClosedChoiceTask",
    "ELEVATION_PATTERN",
    "FORBIDDEN_KEYS",
    "IMPERMEABILITY_GRADE_PATTERN",
    "LENGTH_MM_PATTERN",
    "MARK_PATTERN",
    "MAX_CASES_PER_CALL",
    "MAX_EVIDENCE_CHARS",
    "MAX_STRAY_ITEMS",
    "QUALIFIED",
    "Qualifier",
    "RANGE",
    "REBAR_PATTERN",
    "STRAY_PREFIX",
    "VALUE_PATTERNS",
    "ValueMatch",
    "axis_labels",
    "axis_ranges",
    "check_axis_label",
    "check_axis_range",
    "check_bounded_value",
    "check_closed_ids",
    "check_enum",
    "check_label_in_evidence",
    "check_no_forbidden_content",
    "check_number_verbatim",
    "check_pattern",
    "check_range_endpoint",
    "check_text_substring",
    "check_token",
    "check_verbatim",
    "closed_choice_output_schema",
    "closed_evidence_refs",
    "enum_supported",
    "find_bounded",
    "find_duplicates",
    "find_forbidden_content",
    "find_number",
    "find_prompt_leak",
    "find_range_endpoint",
    "find_verbatim",
    "is_numeric_literal",
    "normalise_value",
    "operator_kind",
    "resolve_refs",
    "validate_value_pattern",
    "value_edges",
    "value_matches",
    "value_qualifier",
    "verify_closed_choice",
]
