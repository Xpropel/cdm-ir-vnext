"""``plan.read_images``: what a plan's embedded pictures say, read by a vision model
(docs/llm-assisted-tools-architecture.md U1, §3.9, §4.1; WP1-1). With ``assist.resolve``
the only capability that reaches a model; it writes no Ground.

Input ``{inbox_entry_id, image_ids: [1..8]}``, the ids of plan.read's image blocks.
Read or submit, per picture (by its content):

- a transcript stored by the current prompt version from the picture prepared the current
  way (``MODEL_IMAGE_VERSION``), its two reads compared by the current rules
  (``CHECK_VERSION``): returned at once, no model;
- a job reading it, here or in another process of the project: waited for;
- its last job sent requests and failed less than ``FAILURE_COOLDOWN_S`` ago:
  ``unavailable`` (``failed_recently``) until then;
- otherwise a background job of ``plan.image_transcribe`` on the project's job table: one
  request at thinking ``max`` (minutes), and for a picture with text a second, independent
  one, compared with the first (``assist_tasks.cross_checked``).

The call waits for its jobs within its window (75 % of the 60 s timeout, and the
session's waiting seconds, as ``assist.resolve``); pictures still being read come back
``running`` with ``poll_after_s``: call again with the same arguments, meanwhile go on.
Once the session may wait no more, the hint says not to call again; the jobs go on and
their transcripts reach plan.read and plan.search.

Budget: every request of these jobs, the vision self-check included, counts against
``PLAN_IMAGE_MAX_CALLS`` per plan document version and transcription version (ledger
``plan-images:<sha256>:<prompt>:<image>:<check>``, in the job table's budget journal); a
job starts only with ``READS`` requests left. The drawings' project budget of
``assist.resolve`` is not touched. The call that submits a job counts once against the
session's tool calls. A second read that does not come back (budget, timeout, 429) fails
the job and stores nothing; the picture is read again once the failure has cooled, the
first read then from the runner's cache.

Each transcript is a ``Claim`` in ``workspace/assist.jsonl`` (``TranscriptWriter``),
labelled 图片转写·待核对: a model's reading of a picture, checked against nothing; the
tool never says 已核对. Switched off, not wired or over a budget: ``empty`` with a
recovery hint (go on without the pictures' content, do not retry).

``prewarm_plan_images`` submits the same jobs for every picture still to read, from a
daemon thread: at the project's prewarm and after a plan intake. It submits one job at a
time and waits for it, one project's prewarm after another: the job table's workers are
shared with the drawings' assist jobs, which the pictures must not crowd out.
"""

from __future__ import annotations

import hashlib
import logging
import math
import re
import threading
import time
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from functools import partial
from typing import Any

from cdm_ir.kernel.contracts import canonical_hash
from cdm_ir.llm.assist import (
    AssistBudget,
    AssistCallContext,
    AssistImage,
    AssistRequestError,
    JobControl,
    JobResult,
    JobsClosed,
    JobView,
    task_thinking,
)
from cdm_ir.llm.assist.budget import INTERNAL_DEADLINE_FRACTION
from cdm_ir.llm.assist.jobs import COMPLETED, FAILED, INTERRUPTED, RUNNING_ELSEWHERE
from cdm_ir.plan.assist_tasks import IMAGE_ALIAS, cross_checked, needs_second_read, transcription_candidates
from cdm_ir.plan.image_transcripts import (
    DISABLED,
    MAX_IMAGE_IDS,
    NOT_RUN,
    OMITTED,
    READ_IMAGES_ID,
    RUNNING,
    TASK_UNAVAILABLE,
    TRANSCRIBE_TASK_ID,
    TRANSCRIPT_LABEL,
    TRANSCRIPTS_WARNING,
    UNAVAILABLE,
    PlanImageReads,
    StoredTranscript,
    TranscriptWriter,
)
from cdm_ir.plan.images import (
    ELIGIBLE,
    IMAGE_REF_PREFIX,
    MODEL_IMAGE_VERSION,
    PlanImageAnchor,
    anchor_block,
    model_image,
    read_image_part,
    unique_images,
)
from cdm_ir.plan.inbox import InboxDocument, PlanInboxPort, parse_inbox_document_cached

from .assist_background import FAILURE_COOLDOWN_S, SWITCH_CHECK_S, TYPICAL_CALL_S, redacted
from .assist_tools import POLL_MAX_S, POLL_MIN_S, RESPONSE_BUDGET, STOP, SWITCH_REASONS
from .envelope import envelope_output_schema, host_rendered_bytes, wrap_empty, wrap_error, wrap_ok, wrap_truncated
from .models import SCOPE_FIELDS, CapabilitySpec
from .paging import page_policy


logger = logging.getLogger(__name__)

PLAN_READ_IMAGES_ID = READ_IMAGES_ID
PLAN_READ_IMAGES_VERSION = "1.0.0"
PLAN_READ_IMAGES_TIMEOUT_S = 60
PLAN_IMAGE_MAX_CALLS = 60  # model requests per plan document version, the vision self-check included
READS = 2  # requests a picture with text takes: the read and the one that checks it
PLAN_IMAGE_BUDGET = "plan_image_budget"
SECOND_READ_FAILED = "second_read_failed"
ORIGIN_TOOL = PLAN_READ_IMAGES_ID
ORIGIN_PREWARM = "plan.images_prewarm"
PREWARM_JOB_WAIT_S = 900.0  # the prewarm submits the next picture after this, the last job ended or not
ELSEWHERE_CHECK_S = 0.5
IMAGE_ID_PATTERN = r"^img:[0-9a-f]{16}$"
_IMAGE_ID = re.compile(IMAGE_ID_PATTERN)
_GONE_REASONS = frozenset({"plan_missing", "plan_changed", "image_missing", "image_changed"})

PLAN_READ_IMAGES_PURPOSE = (
    "方案图片转写：读方案里嵌入图片（表格、示意图、组织图等）的内容，image_ids 抄自 plan.read 的 "
    "data.images（至多 8 个）；已转写的直接返回，没转写的提交后台模型任务，没跑完时返回 running，"
    "稍后用同样的参数再调；结果标注“图片转写·待核对”，是模型读图的转写，不是方案原文，也没有经过核对；"
    "未开启或额度用完时返回 empty"
)

PLAN_READ_IMAGES_INPUT_SCHEMA: dict[str, Any] = {
    "$schema": "https://json-schema.org/draft/2020-12/schema",
    "type": "object",
    "additionalProperties": False,
    "required": ["inbox_entry_id", "image_ids"],
    "properties": {
        "inbox_entry_id": {
            "type": "string",
            "minLength": 1,
            "maxLength": 200,
            "description": "方案的 inbox_entry_id，抄自 plan.list 或 plan.read",
        },
        "image_ids": {
            "type": "array",
            "items": {"type": "string", "pattern": IMAGE_ID_PATTERN},
            "minItems": 1,
            "maxItems": MAX_IMAGE_IDS,
            "uniqueItems": True,
            "description": "要读的图片 image_id，抄自 plan.read 的 data.images，至多 8 个",
        },
    },
}

_OBJECTS = {"type": "array", "items": {"type": "object"}}
PLAN_READ_IMAGES_OUTPUT_SCHEMA = envelope_output_schema({
    "inbox_entry_id": {"type": "string"},
    "images": _OBJECTS,
    "assist": {"type": "object"},
    "recovery_hint": {"type": "string"},
})

_REASON_TEXTS = {
    "real_llm_disabled": "真实模型调用未开启",
    "assist_off": "模型辅助总开关未开启",
    "config_missing": "缺少模型辅助配置，模型辅助未开启",
    "project_disabled": "本项目未开启模型辅助",
    "project_settings_invalid": "本项目的模型辅助设置无法读取，按未开启处理",
    "task_disabled": "方案图片转写未开启",
    "vision_disabled": "图片类模型辅助未开启",
    TASK_UNAVAILABLE: "方案图片转写任务没有加载",
    "assist_not_wired": "本项目未接入模型辅助",
    "session_quota": "本会话的模型辅助额度已用完",
    PLAN_IMAGE_BUDGET: f"这份方案的图片转写已用满 {PLAN_IMAGE_MAX_CALLS} 次模型请求，方案重新入库或转写版本更新后才重置",
    "no_background": "后台任务不可用，图片转写不在工具调用内同步运行",
    "failed_recently": "这张图片最近一次转写失败，半小时内不再重试",
    SECOND_READ_FAILED: "核对用的第二遍读图没有完成，这次转写未保存",
    "store_failed": "转写已完成，但未能存入工作区",
    "stopped": "转写被中断",
    "task_error": "转写任务出错",
}


def plan_read_images_spec() -> CapabilitySpec:
    return CapabilitySpec(
        capability_id=PLAN_READ_IMAGES_ID,
        version=PLAN_READ_IMAGES_VERSION,
        category="workspace",
        discipline="common",
        purpose=PLAN_READ_IMAGES_PURPOSE,
        input_schema=PLAN_READ_IMAGES_INPUT_SCHEMA,
        output_schema=PLAN_READ_IMAGES_OUTPUT_SCHEMA,
        scopes=tuple(sorted(SCOPE_FIELDS)),
        prerequisites=(),
        consumes=("inbox_reference",),
        emits=("Claim",),
        read_only=False,
        deterministic=False,
        idempotent=False,
        concurrency_safe=False,
        risk="medium",
        timeout_seconds=PLAN_READ_IMAGES_TIMEOUT_S,
        validators=("input_schema", "output_schema"),
        invalidation=("capability", "schema"),
        failure_modes=(
            "invalid_args", "not_found", "precondition_missing", "assist_off", "session_quota",
            PLAN_IMAGE_BUDGET, "provider_unavailable", "timeout",
        ),
        evidence_requirements=("permission_header", "scope", "closed_evidence_refs"),
        derivation_outputs=("none",),
        result_size_policy=page_policy(MAX_IMAGE_IDS),
    )


def plan_image_reads(assist: Any | None) -> PlanImageReads | None:
    """What plan.read and plan.search get of the transcripts: read only (no runner, jobs or writer)."""

    return None if assist is None else PlanImageReads(assist.reads, offline=assist.offline)


def plan_image_executors(
    assist: Any | None = None, *, plan_inbox: PlanInboxPort | None = None,
) -> dict[str, Callable[..., Any]]:
    return {PLAN_READ_IMAGES_ID: PlanReadImagesExecutor(assist, plan_inbox)}


# --------------------------------------------------------------------------- jobs


class PlanImageTranscriber:
    """Transcription jobs of one project's services (``AssistServices``) on the pictures
    of the plans in ``inbox``: their state, submitting them, and the job itself."""

    def __init__(self, services: Any, inbox: PlanInboxPort) -> None:
        self.services = services
        self.inbox = inbox
        self.writer = TranscriptWriter(services.reads.proposals.path, project_ref=services.project_ref)

    def entry(self) -> Any | None:
        try:
            return self.services.registry().find(TRANSCRIBE_TASK_ID)
        except Exception:  # noqa: BLE001 - a registry that does not load: the task is unavailable
            logger.warning("plan image transcription: the assist task registry did not load", exc_info=True)
            return None

    def switched_off(self, entry: Any, config: Any = None, *, reading: bool = False) -> str | None:
        """Why ``entry`` may not run now (None: it may). ``reading``: why stored transcripts
        may not be shown, which takes no model (``real_llm_disabled`` does not apply)."""

        if entry is None:
            return TASK_UNAVAILABLE
        config = config if config is not None else self.services.config()
        reason = config.disabled_reason(
            entry.task_id, enabled_by_default=entry.enabled_by_default,
            offline_provider=reading or self.services.offline, needs_vision=True,
        )
        return None if reason is None else str(reason.value)

    def stored(self, entry: Any, sha256: str) -> StoredTranscript | None:
        return self.writer.reader.current_for(entry, sha256)

    @staticmethod
    def version(entry: Any) -> str:
        """The transcription version: the prompt, how the picture is prepared and the rules
        two reads are compared by; a transcript of another version is read again."""

        check = getattr(entry.task, "check_version", None) or "-"
        return f"{entry.prompt_version}:{MODEL_IMAGE_VERSION}:{check}"

    @classmethod
    def key(cls, entry: Any, sha256: str) -> str:
        identity = {
            "task": entry.task_id,
            "version": cls.version(entry),
            "rules_version": getattr(entry.task, "rules_version", None),
            "sha256": sha256,
        }
        return f"{entry.task_id}:image:{canonical_hash(identity)[:24]}"

    @classmethod
    def ledger(cls, entry: Any, document_sha256: str) -> str:
        return f"plan-images:{document_sha256[:24]}:{cls.version(entry)}"

    def calls_left(self, entry: Any, document_sha256: str) -> int:
        jobs = self.services.jobs
        if jobs is None:
            return PLAN_IMAGE_MAX_CALLS
        return max(0, PLAN_IMAGE_MAX_CALLS - jobs.charged(self.ledger(entry, document_sha256)))

    def status(self, entry: Any, sha256: str) -> tuple[str, JobView | None]:
        """``answered`` (a transcript is stored), ``active`` (a job here), ``elsewhere``
        (another process holds the picture's job), ``cooling`` (its last job sent requests
        and failed less than ``FAILURE_COOLDOWN_S`` ago) or ``new``; with its last job."""

        jobs = self.services.jobs
        key = self.key(entry, sha256)
        last = jobs.latest(key) if jobs is not None else None
        if self.stored(entry, sha256) is not None:
            return "answered", last
        if last is not None and last.active:
            return "active", last
        if last is not None and last.reason == RUNNING_ELSEWHERE:
            if jobs is not None and jobs.held_elsewhere(key):
                return "elsewhere", last
        elif (
            last is not None and last.basis == sha256 and last.state not in (INTERRUPTED, COMPLETED)
            and last.calls > 0 and not self._cooled(last)
        ):
            return "cooling", last
        return "new", last

    def _cooled(self, view: JobView) -> bool:
        if view.ended_ts is None:
            return True
        return self.services.wall_clock() - view.ended_ts >= FAILURE_COOLDOWN_S

    def submit(
        self,
        entry: Any,
        document: InboxDocument,
        document_sha256: str,
        anchor: PlanImageAnchor,
        *,
        origin: str,
        session_ref: str | None = None,
    ) -> tuple[JobView, bool]:
        """``(job, joined)``; raises ``JobsClosed`` without a background."""

        jobs = self.services.jobs
        if jobs is None:
            raise JobsClosed("no background jobs in this process")
        level = task_thinking(entry.task)
        work = partial(self._work, entry, document.entry_id, document_sha256, anchor, origin, session_ref)
        return jobs.submit(
            self.key(entry, anchor.sha256), work,
            task_id=entry.task_id,
            scope={"kind": "plan_image", "inbox_entry_id": document.entry_id, "image_id": anchor.image_id},
            origin=origin,
            total=READS,
            typical_s=READS * TYPICAL_CALL_S.get(level, TYPICAL_CALL_S["max"]),
            basis=anchor.sha256,
        )

    def _work(
        self,
        entry: Any,
        entry_id: str,
        document_sha256: str,
        anchor: PlanImageAnchor,
        origin: str,
        session_ref: str | None,
        control: JobControl,
    ) -> JobResult:
        """One picture: the switches and the plan's budget as they are now (``READS`` requests
        left, or it does not start), then a run of the task on it and, when it read text, a
        second run that checks it; the transcript stored in the assist stream, nothing else
        written. A second read that does not come back (the budget, an error) fails the job
        and stores nothing: once it has cooled, the picture is read again, the first read
        from the runner's cache."""

        services = self.services
        sha = anchor.sha256
        detail: dict[str, Any] = {"prompt_version": entry.prompt_version, "image_id": anchor.image_id}
        config = services.config()
        blocked = self.switched_off(entry, config)
        if blocked is not None:
            return JobResult(FAILED, blocked, basis=sha, detail={**detail, "status": "disabled"})
        if self.stored(entry, sha) is not None:
            return JobResult(COMPLETED, "answered_before", basis=sha, detail={**detail, "status": "completed"})
        charges = _PlanImageCharges(control, self.ledger(entry, document_sha256))
        if PLAN_IMAGE_MAX_CALLS - charges.spent() < READS:
            return JobResult(
                FAILED, PLAN_IMAGE_BUDGET, basis=sha, detail={**detail, "status": "budget_exhausted", **charges.detail()},
            )
        try:
            image = self._image(entry_id, document_sha256, anchor)
        except _PictureGone as error:
            return JobResult(FAILED, error.reason, basis=sha, detail={**detail, "status": "error"})
        vision = vision_config(config)
        stop = _JobStop(self, entry, control)
        context = AssistCallContext(
            project_ref=services.project_ref,
            session_ref=session_ref or "assist:background",
            action_id=control.job_id,
            capability_id=origin,
        )
        read_once = partial(
            self._read, entry, sha, image, vision=vision, context=context, stop=stop, charges=charges, control=control,
        )
        try:
            outcome, item, calls = read_once(1)
        except AssistRequestError as error:
            return JobResult(FAILED, "task_error", basis=sha, detail={**detail, "status": "error", "note": redacted(error)})
        call_refs = list(outcome.meta.get("call_refs") or ())
        detail.update(status=_text(outcome.status), model=outcome.meta.get("model"), call_refs=call_refs[:4])
        if stop.reason is not None:
            return JobResult(INTERRUPTED, stop.reason, calls=calls, basis=sha, detail={**detail, "status": "disabled"})
        if charges.refused:
            detail.update(charges.detail())
        if item is None:
            reason = PLAN_IMAGE_BUDGET if charges.refused else _text(outcome.meta.get("reason") or outcome.status)
            return JobResult(FAILED, reason, calls=calls, basis=sha, detail=detail)
        payload, flags, read_check = item.payload, list(item.flags), None
        if needs_second_read(payload):
            try:
                checking, second, more = read_once(2)
            except AssistRequestError as error:
                return JobResult(
                    FAILED, SECOND_READ_FAILED, calls=calls, basis=sha,
                    detail={**detail, "status": "error", "second_read_note": redacted(error)},
                )
            calls += more
            call_refs += list(checking.meta.get("call_refs") or ())
            detail["call_refs"] = call_refs[:4]
            if stop.reason is not None:
                return JobResult(INTERRUPTED, stop.reason, calls=calls, basis=sha, detail={**detail, "status": "disabled"})
            if charges.refused:
                detail.update(charges.detail())
            if second is None:
                reason = PLAN_IMAGE_BUDGET if charges.refused else SECOND_READ_FAILED
                detail["second_read_note"] = _text(checking.meta.get("reason") or checking.status)
                return JobResult(FAILED, reason, calls=calls, basis=sha, detail={**detail, "status": "error"})
            payload, read_check = cross_checked(payload, second.payload)
            read_check["call_ref"] = second.call_ref
        try:
            stored = self.writer.save(
                sha, payload,
                prompt_version=entry.prompt_version,
                model=outcome.meta.get("model"),
                thinking=task_thinking(entry.task),
                call_ref=item.call_ref,
                flags=flags,
                validator_refs=outcome.validator_refs(item),
                rules_version=outcome.meta.get("rules_version"),
                image={
                    "part_name": anchor.part_name, "media_type": anchor.media_type,
                    "width": anchor.width, "height": anchor.height,
                },
                image_version=MODEL_IMAGE_VERSION,
                read_check=read_check,
            )
        except Exception as error:  # noqa: BLE001 - read, but not stored: the job says so
            return JobResult(
                FAILED, "store_failed", calls=calls, basis=sha, detail={**detail, "note": "store_failed: " + redacted(error)},
            )
        detail["proposal_ref"] = stored.record_id
        return JobResult(COMPLETED, None, calls=calls, basis=sha, detail=detail, payload=stored)

    def _read(
        self,
        entry: Any,
        sha256: str,
        image: AssistImage,
        read: int,
        *,
        vision: Any,
        context: AssistCallContext,
        stop: Any,
        charges: _PlanImageCharges,
        control: JobControl,
    ) -> tuple[Any, Any, int]:
        """Read ``read`` (1, or 2 to check the first) of the picture, on a budget of its own:
        (outcome, its transcript item or None, requests sent)."""

        services = self.services
        budget = AssistBudget.for_job(
            task_thinking(entry.task), planned=1, clock=services.clock, stop=stop, session=charges,
        )
        outcome = services.runner(vision).run(
            entry.task, transcription_candidates(sha256, read=read), budget, (image,),
            context=context, config=vision,
            progress=lambda done, _planned: control.progress(read - 1 + done, READS),
        )
        item = outcome.unverifiable[0] if outcome.usable and outcome.unverifiable else None
        return outcome, item, int(outcome.meta.get("calls") or 0)

    def _image(self, entry_id: str, document_sha256: str, anchor: PlanImageAnchor) -> AssistImage:
        """The picture as the model takes it, from the plan as stored now."""

        document = self.inbox.get_document(entry_id)
        if document is None:
            raise _PictureGone("plan_missing")
        if hashlib.sha256(document.data).hexdigest() != document_sha256:
            raise _PictureGone("plan_changed")
        try:
            data = read_image_part(document.data, anchor.part_name)
        except KeyError:
            raise _PictureGone("image_missing") from None
        if hashlib.sha256(data).hexdigest() != anchor.sha256:
            raise _PictureGone("image_changed")
        try:
            payload, media_type = model_image(anchor, data)
        except Exception:  # noqa: BLE001 - a picture that does not convert is not sent
            raise _PictureGone("image_changed") from None
        return AssistImage(IMAGE_ALIAS, payload, media_type, ref=IMAGE_REF_PREFIX + anchor.sha256)


def vision_config(config: Any) -> Any:
    """``config`` with the project's vision model as the model its runner calls."""

    if config.vision_model == config.text_model:
        return config
    return replace(config, project=replace(config.project, text_model=config.vision_model))


class _PictureGone(Exception):
    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class _JobStop:
    """A transcription job's stop signal: its table closing, or the task switched off
    (read at most every ``SWITCH_CHECK_S``). ``reason``: why it stopped (None: the table
    closed, or it runs on)."""

    def __init__(self, transcriber: PlanImageTranscriber, entry: Any, control: JobControl) -> None:
        self.reason: str | None = None
        self._transcriber = transcriber
        self._entry = entry
        self._control = control
        self._next = 0.0

    def __call__(self) -> bool:
        if self.reason is not None or self._control.stopped():
            return True
        now = time.monotonic()
        if now < self._next:
            return False
        self._next = now + SWITCH_CHECK_S
        self.reason = self._transcriber.switched_off(self._entry)
        return self.reason is not None


class _PlanImageCharges:
    """A job budget's request hook (``SessionQuotaHook``): each request is counted against
    the plan's ledger when admitted, none once ``PLAN_IMAGE_MAX_CALLS`` are counted.
    Seconds are not limited."""

    def __init__(self, control: JobControl, ledger: str) -> None:
        self.ledger = ledger
        self.refused = False
        self._control = control

    def spent(self) -> int:
        return self._control.charged(self.ledger)

    def detail(self) -> dict[str, Any]:
        return {"plan_image_calls": self.spent(), "plan_image_limit": PLAN_IMAGE_MAX_CALLS}

    def admit_request(self) -> bool:
        if self.spent() < PLAN_IMAGE_MAX_CALLS:
            return True
        self.refused = True
        return False

    def remaining_seconds(self) -> float | None:
        return None

    def reserve(self, seconds: float, *, min_seconds: float = 0.0) -> float | None:
        if self._control.charge(self.ledger, PLAN_IMAGE_MAX_CALLS):
            return float(seconds)
        self.refused = True
        return None

    def settle(self, granted: float, used: float) -> None:
        """A request counts once admitted, whatever it used."""

    def charge(self, seconds: float) -> None:
        """Seconds are not limited."""


# --------------------------------------------------------------------------- the tool


class InvalidImages(ValueError):
    pass


def parse_images_request(parameters: Any) -> tuple[str, list[str]]:
    """``(inbox_entry_id, image_ids)``; ``InvalidImages`` with the reason in Chinese."""

    if not isinstance(parameters, Mapping):
        raise InvalidImages("参数必须是对象。")
    unknown = sorted(set(parameters) - {"inbox_entry_id", "image_ids"})
    if unknown:
        raise InvalidImages("plan.read_images 包含未知字段：" + "、".join(unknown) + "。")
    entry_id = str(parameters.get("inbox_entry_id") or "").strip()
    if not entry_id:
        raise InvalidImages("缺少 inbox_entry_id。")
    raw = parameters.get("image_ids")
    if not isinstance(raw, (list, tuple)) or not raw:
        raise InvalidImages("image_ids 必须是非空数组。")
    ids: list[str] = []
    for item in raw:
        text = str(item or "").strip()
        if not _IMAGE_ID.fullmatch(text):
            raise InvalidImages(f"image_id 格式不对：{text[:40]}（应形如 img:0123456789abcdef）。")
        ids.append(text)
    ids = list(dict.fromkeys(ids))
    if len(ids) > MAX_IMAGE_IDS:
        raise InvalidImages(f"image_ids 至多 {MAX_IMAGE_IDS} 个，请分批读。")
    return entry_id, ids


class PlanReadImagesExecutor:
    """``plan.read_images``; ``assist`` is the project's ``AssistServices`` (None: not wired)."""

    capability_id = PLAN_READ_IMAGES_ID
    enabled = True

    def __init__(self, assist: Any | None = None, inbox: PlanInboxPort | None = None) -> None:
        self.assist = assist
        self.inbox = inbox if inbox is not None else PlanInboxPort()
        self._transcriber: PlanImageTranscriber | None = None
        self._lock = threading.Lock()

    def transcriber(self) -> PlanImageTranscriber:
        with self._lock:
            if self._transcriber is None:
                self._transcriber = PlanImageTranscriber(self.assist, self.inbox)
            return self._transcriber

    def __call__(self, parameters: Mapping[str, Any], context: Any = None) -> dict[str, Any]:
        try:
            entry_id, image_ids = parse_images_request(parameters)
        except InvalidImages as error:
            return _refused("invalid_args", str(error), "image_ids 抄自 plan.read 返回的 data.images，一次至多 8 个。")
        if self.assist is None:
            return wrap_empty(
                PLAN_READ_IMAGES_ID, "方案图片转写：模型辅助未接入，未运行。",
                {"assist": {"status": UNAVAILABLE, "reason": "assist_not_wired"}},
                next_hints=[], recovery_hint=_stop_text("assist_not_wired"),
            )
        document = self.inbox.get_document(entry_id)
        if document is None:
            return _refused("not_found", f"未知 inbox_entry_id：{entry_id}。", "先用 plan.list 取方案的 inbox_entry_id，原样传入。")
        try:
            parsed = parse_inbox_document_cached(document)
        except Exception as error:  # noqa: BLE001 - an unreadable plan is reported, not raised
            return _refused(
                "precondition_missing", "原始方案文档无法读取。", "如实说明方案原文不可读。",
                details={"reason": redacted(error)},
            )
        anchors = {anchor.image_id: anchor for anchor in unique_images(getattr(parsed, "image_anchors", None) or ())}
        unknown = [image_id for image_id in image_ids if image_id not in anchors]
        if unknown:
            return _refused(
                "not_found", "这份方案里没有这些 image_id：" + "、".join(unknown) + "。",
                "image_id 抄自同一份方案 plan.read 的 data.images；方案重新入库后要重新取。",
                details={"unknown": unknown},
            )
        labels: dict[str, str] = {}
        for section in getattr(parsed, "sections", None) or ():
            labels.setdefault(section.path, section.label or section.path)
        pictures = [_Picture(anchors[image_id], labels.get(anchors[image_id].section_path, "")) for image_id in image_ids]
        return _ImagesCall(self.assist, self.transcriber(), document, pictures, context).respond()


@dataclass(eq=False)
class _Picture:
    anchor: PlanImageAnchor
    section: str
    status: str = NOT_RUN  # completed | running | disabled | unavailable | budget_exhausted | not_run
    reason: str | None = None
    transcript: StoredTranscript | None = None
    job: JobView | None = None
    elsewhere: bool = False  # another process of the project is reading it
    calls: int = 0
    omitted: bool = False  # transcribed, left out of the response for size

    @property
    def shown(self) -> bool:
        return self.status == "completed" and self.transcript is not None and not self.omitted

    def block(self) -> dict[str, Any]:
        block = anchor_block(self.anchor, self.section)
        if self.anchor.status != ELIGIBLE:
            block.update(transcript=None, transcript_status=self.anchor.status, reason=self.anchor.reason)
        elif self.shown:
            assert self.transcript is not None
            block["transcript"] = self.transcript.block()
        else:
            block.update(transcript=None, transcript_status=self._transcript_status())
            reason = "response_size" if self.omitted else self.reason
            if reason:
                block["reason"] = reason
            if self.status == "running":
                block["job"] = self.job.block() if self.job is not None else {"state": "running", "reason": RUNNING_ELSEWHERE}
        return block

    def _transcript_status(self) -> str:
        if self.omitted:
            return OMITTED
        if self.status == "running":
            return RUNNING
        if self.status == "disabled":
            return DISABLED
        if self.status == NOT_RUN:
            return NOT_RUN
        return UNAVAILABLE


class _ImagesCall:
    def __init__(
        self, services: Any, transcriber: PlanImageTranscriber, document: InboxDocument,
        pictures: list[_Picture], context: Any,
    ) -> None:
        self.services = services
        self.transcriber = transcriber
        self.document = document
        self.document_sha256 = hashlib.sha256(document.data).hexdigest()
        self.pictures = pictures
        self.started = services.clock()
        action = getattr(context, "action", None)
        self.session_ref = str(
            getattr(context, "session_ref", None) or getattr(action, "session_ref", None) or "session:anonymous"
        )
        self.jobs = services.jobs
        self.quota = services.session_waits(self.session_ref)
        self.entry = transcriber.entry()
        self.watched: list[_Picture] = []
        self.planned = 0
        self._admitted: bool | None = None
        self._can_wait: bool | None = None

    def respond(self) -> dict[str, Any]:
        config = self.services.config()
        hidden = self.transcriber.switched_off(self.entry, config, reading=True)
        blocked = hidden or self.transcriber.switched_off(self.entry, config)
        for picture in self.pictures:
            if picture.anchor.status != ELIGIBLE:
                continue
            if hidden is not None:
                picture.status, picture.reason = "disabled", hidden
                continue
            self.handle(picture, blocked)
        self.wait()
        return self.response()

    # -- reading, joining, submitting ---------------------------------------

    def handle(self, picture: _Picture, blocked: str | None) -> None:
        sha = picture.anchor.sha256
        state, last = self.transcriber.status(self.entry, sha)
        if state == "answered":
            picture.status, picture.transcript = "completed", self.transcriber.stored(self.entry, sha)
        elif blocked is not None:
            picture.status, picture.reason = "disabled", blocked
        elif state == "active":
            picture.status, picture.job = "running", last
            self.watched.append(picture)
        elif state == "elsewhere":
            picture.status, picture.elsewhere = "running", True
            self.watched.append(picture)
        elif state == "cooling":
            picture.status, picture.reason = UNAVAILABLE, "failed_recently"
        else:
            self.submit(picture)

    def submit(self, picture: _Picture) -> None:
        if self.jobs is None:
            picture.status, picture.reason = UNAVAILABLE, "no_background"
            return
        if self.transcriber.calls_left(self.entry, self.document_sha256) - self.planned < READS:
            picture.status, picture.reason = "budget_exhausted", PLAN_IMAGE_BUDGET
            return
        if not self.admitted():
            picture.status, picture.reason = "budget_exhausted", "session_quota"
            return
        try:
            view, _joined = self.transcriber.submit(
                self.entry, self.document, self.document_sha256, picture.anchor,
                origin=ORIGIN_TOOL, session_ref=self.session_ref,
            )
        except JobsClosed:
            picture.status, picture.reason = UNAVAILABLE, "no_background"
            return
        self.planned += READS
        picture.status, picture.job = "running", view
        self.watched.append(picture)

    def admitted(self) -> bool:
        """Counts this call against the session's calls that start model work (once, at its
        first new job); False when over. Reading and waiting are not counted."""

        if self._admitted is None:
            self._admitted = self.quota.begin_tool_call()
        return self._admitted

    def remaining(self) -> float:
        window = PLAN_READ_IMAGES_TIMEOUT_S * INTERNAL_DEADLINE_FRACTION
        return self.started + window - self.services.clock()

    def wait(self) -> None:
        """Waits for the watched jobs, and the pictures other processes are reading, within
        the window and the session's waiting quota."""

        jobs = self.jobs
        if not self.watched or jobs is None:
            return
        window = self.remaining()
        if self.services.wait_cap_s is not None:
            window = min(window, float(self.services.wait_cap_s))
        granted = self.quota.reserve(window) if window > 0 else None
        began = time.monotonic()
        ids = [picture.job.job_id for picture in self.watched if picture.job is not None]
        keys = [self.transcriber.key(self.entry, picture.anchor.sha256) for picture in self.watched if picture.job is None]
        views = {view.job_id: view for view in _wait_for(jobs, ids, keys, granted or 0.0)}
        if granted is not None:
            self.quota.settle(granted, time.monotonic() - began)
        for picture in self.watched:
            sha = picture.anchor.sha256
            if picture.job is None:  # another process's: read back once it is done there
                stored = self.transcriber.stored(self.entry, sha)
                if stored is not None:
                    picture.status, picture.transcript, picture.elsewhere = "completed", stored, False
                elif not jobs.held_elsewhere(self.transcriber.key(self.entry, sha)):
                    picture.status, picture.reason, picture.elsewhere = UNAVAILABLE, "stopped", False
                continue
            view = views.get(picture.job.job_id, picture.job)
            picture.job = view
            if view.active:
                continue
            picture.calls = view.calls
            self.finish(picture, view)

    def finish(self, picture: _Picture, view: JobView) -> None:
        stored = view.payload if isinstance(view.payload, StoredTranscript) else None
        stored = stored or self.transcriber.stored(self.entry, picture.anchor.sha256)
        if view.state == COMPLETED and stored is not None:
            picture.status, picture.transcript, picture.reason = "completed", stored, None
        elif view.state == COMPLETED:
            picture.status, picture.reason = UNAVAILABLE, "store_failed"
        elif view.state == INTERRUPTED and view.reason == RUNNING_ELSEWHERE:
            picture.status, picture.elsewhere, picture.job = "running", True, None
        elif view.state == INTERRUPTED:
            picture.status = "disabled" if view.reason in SWITCH_REASONS else UNAVAILABLE
            picture.reason = view.reason if view.reason in SWITCH_REASONS else "stopped"
        elif view.reason in (PLAN_IMAGE_BUDGET, "session_quota"):
            picture.status, picture.reason = "budget_exhausted", view.reason
        elif view.reason in SWITCH_REASONS or view.reason == TASK_UNAVAILABLE:
            picture.status, picture.reason = "disabled", view.reason
        else:
            picture.status, picture.reason = UNAVAILABLE, view.reason or "failed"

    # -- the envelope --------------------------------------------------------

    def running(self) -> list[_Picture]:
        return [picture for picture in self.pictures if picture.status == "running"]

    def can_wait(self) -> bool:
        """The session may still wait; read once, after ``wait``, so one response says one thing."""

        if self._can_wait is None:
            self._can_wait = self.quota.admit_request()
        return self._can_wait

    def poll_after_s(self) -> int | None:
        running = self.running()
        if not running or not self.can_wait():
            return None
        etas = [picture.job.eta_s for picture in running if picture.job is not None and picture.job.eta_s is not None]
        return min(POLL_MAX_S, max(POLL_MIN_S, math.ceil(max(etas) if etas else 60.0)))

    def response(self) -> dict[str, Any]:
        envelope = self._envelope()
        shown = [picture for picture in self.pictures if picture.shown]
        while host_rendered_bytes(envelope) > RESPONSE_BUDGET and shown:
            shown.pop().omitted = True
            envelope = self._envelope()
        return envelope

    def _envelope(self) -> dict[str, Any]:
        shown = [picture for picture in self.pictures if picture.shown]
        omitted = [picture for picture in self.pictures if picture.omitted]
        data: dict[str, Any] = {
            "inbox_entry_id": self.document.entry_id,
            "images": [picture.block() for picture in self.pictures],
            "assist": self._assist_block(),
        }
        hints = self._hints()
        warnings: list[str] = []
        if shown:
            warnings.append(TRANSCRIPTS_WARNING)
        running_hint = self._running_hint()
        if running_hint and shown:
            warnings.append(running_hint)
        if omitted:
            warnings.append(
                f"{len(omitted)} 张图片的转写因篇幅未列出（已存入工作区）；请少传几个 image_ids 再读，不再请求模型。"
            )
        summary = self._summary(len(shown))
        if not shown:
            return wrap_empty(
                PLAN_READ_IMAGES_ID, summary, data, total=len(self.pictures),
                warnings=warnings or None, next_hints=hints,
                recovery_hint=running_hint or self._recovery_hint(),
            )
        refs = {"drafts": list(dict.fromkeys(picture.transcript.record_id for picture in shown if picture.transcript))}
        counts = {"total": len(self.pictures), "returned": len(shown), "truncated": bool(omitted)}
        wrap = wrap_truncated if omitted else wrap_ok
        return wrap(
            PLAN_READ_IMAGES_ID, summary, data, counts=counts, refs=refs, warnings=warnings, next_hints=hints,
        )

    def _assist_block(self) -> dict[str, Any]:
        eligible = [picture for picture in self.pictures if picture.anchor.status == ELIGIBLE]
        done = [picture for picture in eligible if picture.status == "completed"]
        running = self.running()
        reason: str | None = None
        if running:
            status = "running"
        elif eligible and len(done) == len(eligible):
            status = "completed"
        elif done:
            status = "partial"
            reason = next((picture.reason for picture in eligible if picture.reason and picture.status != "completed"), None)
        elif not eligible:
            status, reason = "completed", "nothing_to_read"
        else:
            head = next(picture for picture in eligible if picture.status != "completed")
            status = head.status if head.status in ("disabled", "budget_exhausted") else UNAVAILABLE
            reason = head.reason
        block: dict[str, Any] = {
            "status": status,
            "task": TRANSCRIBE_TASK_ID,
            "label": TRANSCRIPT_LABEL,
            "requested": len(self.pictures),
            "transcribed": len(done),
        }
        if reason:
            block["reason"] = reason
        if running:
            block["job"] = _job_block(running)
        refs = [picture.transcript.record_id for picture in done if picture.transcript is not None]
        if refs:
            block["proposal_refs"] = list(dict.fromkeys(refs))
        block["model_calls"] = sum(picture.calls for picture in self.pictures)
        poll = self.poll_after_s()
        if poll is not None:
            block["poll_after_s"] = poll
        return block

    def _summary(self, shown: int) -> str:
        parts = []
        if shown:
            parts.append(f"{shown} 张图片附模型转写（{TRANSCRIPT_LABEL}：模型读图结果，不是方案原文，未经核对）")
        doubtful = sum(
            1 for picture in self.pictures
            if picture.shown and picture.transcript is not None and (picture.transcript.read_check or {}).get("all_uncertain")
        )
        if doubtful:
            parts.append(f"其中 {doubtful} 张两遍读图出入大，整张列为看不清")
        running = self.running()
        if running:
            parts.append(f"{len(running)} 张正在后台转写")
        skipped = sum(1 for picture in self.pictures if picture.anchor.status != ELIGIBLE)
        if skipped:
            parts.append(f"{skipped} 张是装饰性或格式不支持的图片，不转写")
        others = [
            picture for picture in self.pictures
            if picture.anchor.status == ELIGIBLE and picture.status not in ("completed", "running")
        ]
        if others:
            why = _reason_text(others[0].reason) or "未能转写"
            parts.append(f"{len(others)} 张未转写（{why}）")
        return "方案图片转写：" + ("；".join(parts) or "没有可读的图片") + "。"

    def _hints(self) -> list[dict[str, Any]]:
        """Calls of this tool worth making next; none once the session may wait no more."""

        hints: list[dict[str, Any]] = []
        if not self.can_wait():
            return hints
        poll = self.poll_after_s()
        if poll is not None:
            hints.append({
                "tool": PLAN_READ_IMAGES_ID,
                "why": f"后台转写未完成，约 {poll} 秒后用同样的参数再调取回结果",
                "args": self._arguments([picture.anchor.image_id for picture in self.pictures]),
            })
        omitted = [picture.anchor.image_id for picture in self.pictures if picture.omitted]
        if omitted:
            hints.append({
                "tool": PLAN_READ_IMAGES_ID,
                "why": "读因篇幅未列出的转写（已存，不再请求模型）",
                "args": self._arguments(omitted[: max(1, len(omitted) // 2)]),
            })
        return hints

    def _arguments(self, image_ids: Sequence[str]) -> dict[str, Any]:
        return {"inbox_entry_id": self.document.entry_id, "image_ids": list(image_ids)}

    def _running_hint(self) -> str | None:
        running = self.running()
        if not running:
            return None
        progress = _progress(running)
        poll = self.poll_after_s()
        if poll is None:
            return (
                f"图片转写仍在后台进行（{progress}），本会话的等待额度已用完：转写完成后会出现在 plan.read 和 "
                "plan.search 里，不要再调本工具；先按方案文字继续，并说明图片内容尚未转写。"
            )
        return (
            f"图片转写正在后台进行（{progress}，建议约 {poll} 秒后再取）；"
            "稍后用同样的参数再调取回结果，期间可以先做别的。"
        )

    def _recovery_hint(self) -> str:
        eligible = [picture for picture in self.pictures if picture.anchor.status == ELIGIBLE]
        if not eligible:
            return "这些图片是装饰性或格式不支持的图片（见 transcript_status），没有可转写的内容；" + STOP
        head = next((picture for picture in eligible if picture.status != "completed"), eligible[0])
        return _stop_text(head.reason)


# --------------------------------------------------------------------------- prewarm


def prewarm_plan_images(
    services: Any, inbox: PlanInboxPort, *, entry_ids: Iterable[str] | None = None,
) -> threading.Thread | None:
    """Starts ``prewarm_images_now`` on a daemon thread while the task may run (None
    otherwise); never raises. The switches are read before ``services.jobs``, which opens
    the project's job table."""

    try:
        transcriber = PlanImageTranscriber(services, inbox)
        if transcriber.switched_off(transcriber.entry()) is not None or services.jobs is None:
            return None
        wanted = None if entry_ids is None else [str(entry) for entry in entry_ids if str(entry)]
        thread = threading.Thread(
            target=_prewarm_safely, args=(transcriber, wanted), name="plan-images-prewarm", daemon=True,
        )
        thread.start()
        return thread
    except Exception:  # noqa: BLE001 - prewarming never fails its caller
        logger.warning("plan image prewarm did not start", exc_info=True)
        return None


_PREWARM_LOCKS: dict[str, threading.Lock] = {}
_PREWARM_LOCKS_GUARD = threading.Lock()


def _prewarm_lock(project_ref: str) -> threading.Lock:
    with _PREWARM_LOCKS_GUARD:
        return _PREWARM_LOCKS.setdefault(project_ref, threading.Lock())


def _prewarm_safely(transcriber: PlanImageTranscriber, entry_ids: list[str] | None) -> None:
    try:
        with _prewarm_lock(str(transcriber.services.project_ref)):
            prewarm_images_now(transcriber, entry_ids)
    except Exception:  # noqa: BLE001 - prewarming never fails its caller
        logger.warning("plan image prewarm failed", exc_info=True)


def prewarm_images_now(transcriber: PlanImageTranscriber, entry_ids: Sequence[str] | None = None) -> list[JobView]:
    """Submits a job for every picture of the plans (all, or ``entry_ids``) the task may
    read that has no transcript, no job and no recent failure, while the plan's budget
    lasts, one at a time: the next once the last has ended (or after ``PREWARM_JOB_WAIT_S``).
    The jobs submitted, as they ended."""

    entry = transcriber.entry()
    if transcriber.switched_off(entry) is not None:
        return []
    documents = transcriber.inbox.list_documents()
    if entry_ids is not None:
        documents = [document for document in documents if document.entry_id in set(entry_ids)]
    submitted: list[JobView] = []
    for document in documents:
        if document.suffix != ".docx":
            continue
        try:
            parsed = parse_inbox_document_cached(document)
        except Exception:  # noqa: BLE001 - an unreadable plan has no pictures to read
            logger.warning("plan image prewarm skipped %s", document.entry_id, exc_info=True)
            continue
        document_sha256 = hashlib.sha256(document.data).hexdigest()
        planned = 0
        for anchor in unique_images(getattr(parsed, "image_anchors", None) or ()):
            if anchor.status != ELIGIBLE:
                continue
            state, _last = transcriber.status(entry, anchor.sha256)
            if state != "new":
                continue
            if transcriber.calls_left(entry, document_sha256) - planned < READS:
                logger.info(
                    "plan image prewarm stopped for %s: its budget of %d model requests is spent",
                    document.entry_id, PLAN_IMAGE_MAX_CALLS,
                )
                break
            try:
                view, joined = transcriber.submit(entry, document, document_sha256, anchor, origin=ORIGIN_PREWARM)
            except JobsClosed:
                return submitted
            ended = transcriber.services.jobs.wait([view.job_id], PREWARM_JOB_WAIT_S)
            if any(seen.active for seen in ended):  # still reading: its requests are not all counted yet
                planned += READS
            if not joined:
                submitted.extend(ended or [view])
    return submitted


# --------------------------------------------------------------------------- helpers


def _wait_for(jobs: Any, ids: list[str], keys: list[str], timeout: float) -> list[JobView]:
    """``jobs.wait(ids, timeout)``, and until no key of ``keys`` is held by another process
    any more (looked at every ``ELSEWHERE_CHECK_S``)."""

    if not keys:
        return jobs.wait(ids, timeout)
    end = time.monotonic() + max(0.0, timeout)
    while True:
        step = min(ELSEWHERE_CHECK_S, max(0.0, end - time.monotonic()))
        began = time.monotonic()
        views = jobs.wait(ids, step)
        if time.monotonic() >= end or not (
            any(view.active for view in views) or any(jobs.held_elsewhere(key) for key in keys)
        ):
            return views
        time.sleep(max(0.0, step - (time.monotonic() - began)))


def _job_block(running: Sequence[_Picture]) -> dict[str, Any]:
    jobs = [picture.job for picture in running if picture.job is not None]
    if len(running) == 1 and jobs:
        return jobs[0].block()
    etas = [job.eta_s for job in jobs if job.eta_s is not None]
    block: dict[str, Any] = {
        "jobs": len(running),
        "state": "running" if len(jobs) < len(running) or any(job.state == "running" for job in jobs) else "queued",
        "done": sum(job.done for job in jobs),
        "total": sum(job.total for job in jobs),
    }
    if len(jobs) < len(running):
        block[RUNNING_ELSEWHERE] = len(running) - len(jobs)
    if etas:
        block["eta_s"] = int(round(max(etas)))
    return block


def _progress(running: Sequence[_Picture]) -> str:
    jobs = [picture.job for picture in running if picture.job is not None]
    parts = []
    if jobs:
        etas = [job.eta_s for job in jobs if job.eta_s is not None]
        text = f"{len(jobs)} 张图片"
        if etas:
            text += f"，预计还需约 {int(round(max(etas)))} 秒"
        parts.append(text)
    if len(jobs) < len(running):
        parts.append(f"{len(running) - len(jobs)} 张由本项目的另一进程在转写")
    return "；".join(parts)


def _reason_text(reason: str | None) -> str:
    if not reason:
        return ""
    if reason in _REASON_TEXTS:
        return _REASON_TEXTS[reason]
    if reason in _GONE_REASONS:
        return "方案文件已变化，请重新用 plan.read 取 image_id"
    if reason in ("call_timeout", "timeout", "deadline"):
        return "模型转写超时"
    if reason in ("invalid_output", "schema_mismatch"):
        return "模型的回答格式不对，已丢弃"
    return "模型服务暂不可用"


def _stop_text(reason: str | None) -> str:
    why = _reason_text(reason) or "未能转写"
    return f"{why}；图片内容按未核对处理，" + STOP


def _text(value: Any) -> str:
    return str(getattr(value, "value", value))


def _refused(code: str, message: str, hint: str, *, details: Mapping[str, Any] | None = None) -> dict[str, Any]:
    return wrap_error(
        PLAN_READ_IMAGES_ID, code, message, recovery_hint=hint, details=dict(details or {}) or None,
        summary=f"方案图片转写失败：{message}",
    )


__all__ = [
    "ORIGIN_PREWARM",
    "ORIGIN_TOOL",
    "PLAN_IMAGE_BUDGET",
    "PLAN_IMAGE_MAX_CALLS",
    "PLAN_READ_IMAGES_ID",
    "PLAN_READ_IMAGES_INPUT_SCHEMA",
    "PLAN_READ_IMAGES_OUTPUT_SCHEMA",
    "PLAN_READ_IMAGES_TIMEOUT_S",
    "PlanImageTranscriber",
    "PlanReadImagesExecutor",
    "SECOND_READ_FAILED",
    "parse_images_request",
    "plan_image_executors",
    "plan_image_reads",
    "plan_read_images_spec",
    "prewarm_images_now",
    "prewarm_plan_images",
    "vision_config",
]
