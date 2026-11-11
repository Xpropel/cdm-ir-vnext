"""Shared LLM assist core (docs/llm-assisted-tools-architecture.md §3).

A tool hands ``AssistRunner.run`` a task and a closed candidate set shown to
the model under short ids; the model answers in JSON citing those ids; code
verifies every item and drops (never repairs) what it cannot verify. The
package knows nothing of capabilities or the Workspace store, and importing it
registers no task.

Switches: assist is per-project opt-in. ``CDM_IR_ASSIST=1`` alone enables
nothing; the project's ``assist`` block must say ``"enabled": true``. A runner
without an ``AssistConfig`` runs only the shipped replay and scripted
providers (``is_offline_provider``).

Value checks: safe by default
-----------------------------

Every check returns None (passed) or a ``ReasonCode``; ``normalise_value`` is
applied to both sides, and AutoCAD codes in the texts are decoded first
("%%c" → Φ, "%%d" → °, "%%p" → ±, "%%130"–"%%133" → A–D, "%%140…%%141" →
superscript; an unknown code glues). Offsets (``ValueMatch.start``/``end``,
the ``value_span`` of a closed-choice item) point into the ORIGINAL text, in
Python code points (``utf16_span`` gives the offsets a JavaScript overlay
uses). Texts longer than ``MAX_EVIDENCE_CHARS`` are never searched:
``AssistEvidence`` and ``value_matches`` raise ``ValueError``, the checks
return ``evidence_too_long``. The rule is ``values.value_matches``. When a
reading is ambiguous the checks refuse; a refusal costs an abstention, an
accept of the wrong value costs a wrong fact.

* A value copied from a sentence (elevation, thickness, grade, rebar, mark,
  room name): ``check_verbatim`` (``check_number_verbatim`` when it must be a
  number). Nothing attached on either edge: no letter, digit, glue or symbol
  unit ("30" of "C30", "200" of "Φ8@200" or "1,200", "0.45m" of
  "0.45m%%1402%%141", which is m², "25%" of "25%%dC", which is 25°C); a value
  is never found when it starts or ends with glue or holds an unbalanced
  bracket ("/4", "WKL12(2"), nor out of a bracket glued to a word ("P50" of
  "2019(P50)"). A number may be followed by its unit, also after one space
  ("1.0" of "1.0 KN"). The sign as written ("-0.050" of "标高-0.050" or
  "H-0.050", never "0.050"; '-' after another CJK word is ambiguous, so
  "基础顶-8.400" gives neither "-8.400" nor "8.400"). Not a range end, also with
  a space or a unit before the separator ("23.000" of "22.500~23.000", "7.750"
  of "基础顶面至标高7.750m", "40" of "40 mm - 60 mm"); no comparison or
  qualifier, also across a space, a unit or a line break ("1000" of
  "La≥1000", "25" of "不小于 25mm", "300" of "300 mm以上", "50" of
  "不应小于\\n50mm"); nothing after a target verb ("100" of "增至100"); no number
  inside an axis expression. NOT protected: what the value means (a list
  number or a page number is a value), CJK word boundaries ("顶面" is in
  "基础顶面"), which of several occurrences the model meant, and whether the
  cited sentence is the right one. Pair it with a ``check_pattern`` for the
  expected shape.
* One end of a written range, only where the task asks for one:
  ``check_range_endpoint`` ("22.450" of "22.450-楼梯屋面", "-0.050" of
  "基础顶面 - (-0.050)", "8.400" of "基础顶-8.400", unsigned only; "60" of
  "40 mm - 60 mm"). It refuses middle terms, dates, standard numbers, section
  marks ("4-4") and targets ("100" of "增至100", "23.30" of "降水至标高23.30m").
  NOT protected: which end the value is, or what the other end is.
* A bound: ``check_bounded_value(value, operator, texts)`` accepts only an
  occurrence with exactly one comparison, of that direction ("≥", "不小于",
  "以上" → ge; "约", "左右" → approx). A negated comparison is read inverted
  ("不得大于", "不应超过" → le; "不得低于" → ge); a comparison stacked on another
  one or on a negation it does not consume gives no bound ("不得≥25",
  "不大于不小于25"). ``value_qualifier`` says which. A task that accepts bounds
  must store the operator with the value.
* Axis labels and ranges named in a sentence: ``check_axis_label`` /
  ``check_axis_range`` (written as an axis: "A-C轴", "1~3轴", "1/A轴"), plus
  ``check_enum`` against the project axes. Never use the value checks for
  axes. A list after a label of letters and digits is a mark shorthand and
  gives no axis ("KZ1、2轴", "A1、2轴"). NOT protected: whether a label exists
  in the project.
* Closed vocabularies and ids: ``check_enum`` / ``check_closed_ids``;
  ``check_token`` is lexical only (it accepts "1" in "KZ-1").

Value patterns are vetted (``validate_value_pattern``): no nested or
alternated repeats, no backreferences, at most three unbounded quantifiers,
and at most ``MAX_PATTERN_PATHS`` (10⁵) ways to split one value, counted as
the product of the ranges of all quantifiers; values longer than
``MAX_PATTERN_VALUE_CHARS`` (64) never match a pattern, which bounds one
match. ``ANY_TEXT`` explicitly allows any non-empty value; ``VALUE_PATTERNS``
has ready ones.

Outcomes: ``AssistOutcome.proposals()`` turns accepted items into
self-contained ``AssistProposal`` records (task, rules, value, value span and
the sha256 of the text it indexes, evidence refs, fingerprint, and a
``dedup_key`` shared by the same fact from another call or model). Image
transcriptions that cannot be checked against text are
``unverifiable_transcription`` items, kept apart from accepted ones and only
proposed when asked (``include_unverifiable=True``).

Thinking levels: a task declares ``thinking`` (``max`` by default, ``high``,
``low``, ``off``). Every request carries the level, its output budget and its
timeout explicitly (``LEVEL_BUDGETS``), and its request identity is the
backend's for exactly that request, so no ``CDM_IR_LLM_HTTP_*`` variable
changes what is sent or how it is cached. A run whose window is shorter than
the level's floor sends nothing (``budget_too_small_for_level``); runs at
``max`` go to background jobs (``jobs``), whose budget gives every request the
level's whole cap (``AssistBudget.for_job``).

Budgets: one ``AssistBudget`` per run; a ``SessionQuota`` shares seconds and
calls across the runs of one tool call (see ``budget`` for a multi-drawing
loop and for tool timeouts too short for any request). Abandoned provider
calls hold their process slot until they return (``requests_in_flight``,
``requests_abandoned``).
"""

from .audit import AssistAuditLog, AssistCallContext, scrub_secrets
from .budget import (
    INTERNAL_DEADLINE_FRACTION,
    JOB_MAX_CALLS,
    LEVEL_BUDGETS,
    SESSION_MAX_WAIT_S,
    THINKING_LEVELS,
    AssistBudget,
    LevelBudget,
    SessionQuota,
    SessionQuotaBook,
    SessionQuotaHook,
    level_budget,
    level_session_quota,
)
from .config import (
    ASSIST_ENV,
    MAX_CONCURRENCY_ENV,
    REAL_LLM_DISABLED_ENV,
    RECORD_ENV,
    TRACE_ENV,
    AssistConfig,
    ProjectAssistSettings,
    read_project_assist_block,
    resolve_assist_config,
)
from .contract import (
    ABSTAIN_OPTION_ID,
    FORBIDDEN_KEYS,
    PROPOSAL_RECORD_TYPE,
    AssistAnswerRejected,
    AssistCandidates,
    AssistCase,
    AssistEvidence,
    AssistHarnessError,
    AssistImage,
    AssistItemResult,
    AssistOption,
    AssistOutcome,
    AssistProposal,
    AssistProvider,
    AssistProviderError,
    AssistRequest,
    AssistRequestError,
    AssistStatus,
    AssistTask,
    CheckName,
    ExpectedItem,
    ItemFlag,
    ItemState,
    OutcomeReason,
    ProviderErrorKind,
    ProviderReply,
    ReasonCode,
    SchemaTask,
    case_fingerprint,
    dedup_key,
    normalise_value,
    safe_name,
)
from .jobs import (
    AssistJobs,
    JobControl,
    JobResult,
    JobsClosed,
    JobView,
    close_all_jobs,
    key_status,
    open_jobs,
    release_jobs,
)
from .registry import AssistRegistry, RegisteredTask, validate_task
from .replay import (
    RecordingProvider,
    ReplayMiss,
    ReplayProvider,
    ScriptExhausted,
    ScriptedProvider,
    is_offline_provider,
    replay_provider,
    sample_path,
)
from .runner import (
    AssistRunner,
    LLMProviderAdapter,
    VisionSelfCheck,
    backend_request_identity,
    build_assist_prompt,
    classify_provider_error,
    prompt_frame_hash,
    requests_abandoned,
    requests_in_flight,
    task_thinking,
)
from .values import (
    ANY_TEXT,
    MAX_EVIDENCE_CHARS,
    MAX_PATTERN_PATHS,
    MAX_PATTERN_VALUE_CHARS,
    VALUE_PATTERNS,
    Qualifier,
    ValueMatch,
    axis_ranges,
    find_range_endpoint,
    find_verbatim,
    is_numeric_literal,
    too_long,
    utf16_span,
    validate_value_pattern,
    value_matches,
    value_qualifier,
)
from .verify import (
    CLOSED_CHOICE_RULES_VERSION,
    Checks,
    ClosedChoiceTask,
    axis_labels,
    check_axis_label,
    check_axis_range,
    check_bounded_value,
    check_closed_ids,
    check_enum,
    check_label_in_evidence,
    check_no_forbidden_content,
    check_number_verbatim,
    check_pattern,
    check_range_endpoint,
    check_text_substring,
    check_token,
    check_verbatim,
    find_duplicates,
    find_forbidden_content,
    resolve_refs,
)


__all__ = [
    "ABSTAIN_OPTION_ID",
    "ANY_TEXT",
    "ASSIST_ENV",
    "AssistAnswerRejected",
    "AssistAuditLog",
    "AssistBudget",
    "AssistCallContext",
    "AssistCandidates",
    "AssistCase",
    "AssistConfig",
    "AssistEvidence",
    "AssistHarnessError",
    "AssistImage",
    "AssistItemResult",
    "AssistJobs",
    "AssistOption",
    "AssistOutcome",
    "AssistProposal",
    "AssistProvider",
    "AssistProviderError",
    "AssistRegistry",
    "AssistRequest",
    "AssistRequestError",
    "AssistRunner",
    "AssistStatus",
    "AssistTask",
    "CLOSED_CHOICE_RULES_VERSION",
    "CheckName",
    "Checks",
    "ClosedChoiceTask",
    "ExpectedItem",
    "FORBIDDEN_KEYS",
    "INTERNAL_DEADLINE_FRACTION",
    "ItemFlag",
    "ItemState",
    "JOB_MAX_CALLS",
    "JobControl",
    "JobResult",
    "JobView",
    "JobsClosed",
    "LEVEL_BUDGETS",
    "LLMProviderAdapter",
    "LevelBudget",
    "MAX_CONCURRENCY_ENV",
    "MAX_EVIDENCE_CHARS",
    "MAX_PATTERN_PATHS",
    "MAX_PATTERN_VALUE_CHARS",
    "OutcomeReason",
    "PROPOSAL_RECORD_TYPE",
    "ProjectAssistSettings",
    "ProviderErrorKind",
    "ProviderReply",
    "Qualifier",
    "REAL_LLM_DISABLED_ENV",
    "RECORD_ENV",
    "ReasonCode",
    "RecordingProvider",
    "RegisteredTask",
    "ReplayMiss",
    "ReplayProvider",
    "SESSION_MAX_WAIT_S",
    "SchemaTask",
    "ScriptExhausted",
    "ScriptedProvider",
    "SessionQuota",
    "SessionQuotaBook",
    "SessionQuotaHook",
    "THINKING_LEVELS",
    "TRACE_ENV",
    "VALUE_PATTERNS",
    "ValueMatch",
    "VisionSelfCheck",
    "axis_labels",
    "axis_ranges",
    "backend_request_identity",
    "build_assist_prompt",
    "case_fingerprint",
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
    "classify_provider_error",
    "close_all_jobs",
    "dedup_key",
    "find_duplicates",
    "find_forbidden_content",
    "find_range_endpoint",
    "find_verbatim",
    "is_numeric_literal",
    "is_offline_provider",
    "key_status",
    "level_budget",
    "level_session_quota",
    "normalise_value",
    "open_jobs",
    "prompt_frame_hash",
    "read_project_assist_block",
    "release_jobs",
    "replay_provider",
    "requests_abandoned",
    "requests_in_flight",
    "resolve_assist_config",
    "resolve_refs",
    "safe_name",
    "sample_path",
    "scrub_secrets",
    "task_thinking",
    "too_long",
    "utf16_span",
    "validate_task",
    "validate_value_pattern",
    "value_matches",
    "value_qualifier",
]
