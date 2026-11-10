"""LLM 语义任务公共框架（LLMTaskRunner，架构审查 P1-3 / S1 落地）。

固化 9 个 LLM 调用点重复手写的五件事：

①证据束输入契约——``TaskBatch``：一批带 evidence_refs 的候选 + 该批 prompt
  （候选收集本身仍是各任务的确定性代码）；
②prompt 信封组装——``build_prompt_envelope``：统一"受控任务说明 +
  json.dumps(prompt_input)"结构，逐字节稳定以保持持久缓存命中；
③N 次采样与错误处理——``LLMTaskRunner.run``（complete_many 并行、
  sample_index 显式传递、逐 (batch, sample) 捕获异常留痕）、
  ``run_single``（单批单采样，datums 形态）、``retry_samples``
  （逐次重试直到任务判定可接受，schedules 形态）；
④可插拔防伪校验器——number/text（复用 cdm_ir.core.antiforgery 防伪原语）、
  enum、candidate-closure（证据引用封闭性）四种现成实现，
  任务可自行追加专用校验（如 rebar 的反向重组校验）；
⑤统一 llm 元数据与状态命名——``standard_llm_meta`` /
  ``LLMTaskRunner.call_record`` 输出 task/status/model/call_count/
  cache_hit/errors 的标准信封。

**合并策略不内置**：双采样合并语义各任务不同（scope_binding 按
subject_kinds 一致、rebar 有反向重组校验、levels 按值一致），框架只
提供 ``merge_attempt_maps`` 注入点，合并回调由任务提供，绝不写死。
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import (
    Any,
    Callable,
    Collection,
    Container,
    Iterable,
    Iterator,
    Mapping,
    Sequence,
)

from .provider import LLMProvider, LLMProviderError, LLMRequest, LLMResponse
from .proposals import SEMANTIC_PROPOSAL_OUTPUT_SCHEMA, decode_semantic_proposal


ERROR_TEXT_LIMIT = 400

# ⑤ 统一状态命名（标准信封与逐调用记录共用的规范值）。
STATUS_COMPLETED = "completed"
STATUS_NOT_REQUESTED = "not_requested"
STATUS_PROVIDER_UNAVAILABLE = "provider_unavailable"


# ---------------------------------------------------------------------------
# ② prompt 信封
# ---------------------------------------------------------------------------


def build_prompt_envelope(task_label: str, prompt_input: Mapping[str, Any]) -> str:
    """统一 prompt 信封：受控任务说明 + JSON 载荷。

    逐字节稳定（ensure_ascii=False, indent=2），与迁移前各任务手写的
    信封完全一致，保证持久缓存键不漂移。
    """

    return (
        f"请执行下面的受控{task_label}任务，并严格按输出Schema返回JSON：\n"
        + json.dumps(prompt_input, ensure_ascii=False, indent=2)
    )


# ---------------------------------------------------------------------------
# ① 证据束输入契约
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class TaskBatch:
    """一个证据束批次：候选（各自带 evidence_refs）与该批的 prompt。"""

    index: int
    items: tuple[Mapping[str, Any], ...]
    prompt: str


def make_batches(
    items: Sequence[Mapping[str, Any]],
    *,
    batch_size: int,
    prompt_builder: Callable[[Sequence[Mapping[str, Any]], int], str],
) -> list[TaskBatch]:
    """按固定批次大小切分候选并构造各批 prompt。"""

    if batch_size < 1:
        raise ValueError("batch_size must be >= 1")
    batches: list[TaskBatch] = []
    for start in range(0, len(items), batch_size):
        chunk = tuple(items[start : start + batch_size])
        batches.append(
            TaskBatch(
                index=len(batches),
                items=chunk,
                prompt=prompt_builder(chunk, len(batches)),
            )
        )
    return batches


# ---------------------------------------------------------------------------
# ③ N 次采样与错误处理
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class SampleOutcome:
    """一次 (batch, sample_index) 调用的结果：response 与 error 二选一。"""

    batch: TaskBatch
    sample_index: int
    response: LLMResponse | None = None
    error: str | None = None

    @property
    def ok(self) -> bool:
        return self.response is not None

    @property
    def model(self) -> str | None:
        return self.response.model if self.response else None

    @property
    def reasoning_effort(self) -> str | None:
        return self.response.reasoning_effort if self.response else None

    @property
    def cache_hit(self) -> bool:
        return bool(self.response.cache_hit) if self.response else False

    def decoded(self) -> dict[str, Any] | None:
        """结构化输出经 SemanticProposal 信封解码（value_json → value）。"""

        if self.response is None:
            return None
        return decode_semantic_proposal(self.response.data)

    def proposals_by_field(self) -> dict[str, Mapping[str, Any]]:
        """按 field 索引 proposal（同 field 多条时保留最后一条）。"""

        decoded = self.decoded() or {}
        return {
            str(item.get("field")): item
            for item in decoded.get("proposals") or []
            if isinstance(item, Mapping)
        }


class LLMTaskRunner:
    """一个语义任务的调用执行器：采样下发、错误留痕、元数据信封。"""

    def __init__(
        self,
        provider: LLMProvider,
        *,
        task: str,
        output_schema: str | Path | Mapping[str, Any] | None = (
            SEMANTIC_PROPOSAL_OUTPUT_SCHEMA
        ),
        sampling_attempts: int = 1,
    ) -> None:
        if sampling_attempts < 1:
            raise ValueError("sampling_attempts must be >= 1")
        self.provider = provider
        self.task = task
        self.output_schema = output_schema
        self.sampling_attempts = sampling_attempts

    def run(
        self,
        batches: Sequence[TaskBatch],
        *,
        order: str = "attempt_major",
    ) -> list[SampleOutcome]:
        """并行下发全部 (batch × sampling_attempts) 请求。

        ``order`` 决定请求与结果的枚举顺序（影响 llm_calls 落盘顺序）：
        attempt_major 先遍历采样轮次（scope_binding 形态），batch_major
        先遍历批次（rebar 形态）。sample_index 显式传递，双采样在持久
        缓存中保持两份独立答案。逐项异常被捕获为 ``SampleOutcome.error``
        （截断到 400 字符），一个批次失败不拖垮整个任务。
        """

        if order == "attempt_major":
            pairs = [
                (attempt, batch)
                for attempt in range(self.sampling_attempts)
                for batch in batches
            ]
        elif order == "batch_major":
            pairs = [
                (attempt, batch)
                for batch in batches
                for attempt in range(self.sampling_attempts)
            ]
        else:
            raise ValueError(f"unknown order: {order!r}")

        requests = [
            LLMRequest(
                prompt=batch.prompt,
                output_schema=self.output_schema,
                sample_index=attempt,
                tag=(attempt, batch.index),
            )
            for attempt, batch in pairs
        ]
        outcomes: list[SampleOutcome] = []
        for (attempt, batch), result in zip(
            pairs, self.provider.complete_many(requests)
        ):
            if isinstance(result, BaseException):
                outcomes.append(
                    SampleOutcome(
                        batch=batch,
                        sample_index=attempt,
                        error=str(result)[:ERROR_TEXT_LIMIT],
                    )
                )
            else:
                outcomes.append(
                    SampleOutcome(
                        batch=batch, sample_index=attempt, response=result
                    )
                )
        return outcomes

    def run_single(
        self,
        batch: TaskBatch,
        *,
        sample_index: int = 0,
    ) -> SampleOutcome:
        """单批单采样调用（datums 形态；provider 错误捕获为 error）。"""

        try:
            response = self.provider.complete(
                batch.prompt,
                output_schema=self.output_schema,
                sample_index=sample_index,
            )
        except LLMProviderError as error:
            return SampleOutcome(
                batch=batch,
                sample_index=sample_index,
                error=str(error)[:ERROR_TEXT_LIMIT],
            )
        return SampleOutcome(
            batch=batch, sample_index=sample_index, response=response
        )

    def retry_samples(
        self,
        batch: TaskBatch,
        *,
        max_attempts: int,
    ) -> Iterator[SampleOutcome]:
        """逐次重试同一批次（schedules 形态）。

        每次产出一个 ``SampleOutcome``（sample_index 递增，独立缓存键）；
        任务侧判定结果可接受后停止迭代即可，未消费的重试不会发出。
        """

        for attempt in range(max_attempts):
            yield self.run_single(batch, sample_index=attempt)

    def call_record(
        self,
        outcome: SampleOutcome,
        *,
        include_attempt: bool | None = None,
        **counts: Any,
    ) -> dict[str, Any]:
        """⑤ 一次调用的标准留痕记录（llm_calls 列表元素）。

        成功：{[attempt,] batch, status, model, **counts, cache_hit}；
        失败：{[attempt,] batch, status=provider_unavailable, error}。
        ``include_attempt`` 缺省时按 sampling_attempts>1 决定。
        """

        if include_attempt is None:
            include_attempt = self.sampling_attempts > 1
        record: dict[str, Any] = {}
        if include_attempt:
            record["attempt"] = outcome.sample_index
        record["batch"] = outcome.batch.index
        if not outcome.ok:
            record["status"] = STATUS_PROVIDER_UNAVAILABLE
            record["error"] = outcome.error
            return record
        record["status"] = STATUS_COMPLETED
        record["model"] = outcome.model
        record.update(counts)
        record["cache_hit"] = outcome.cache_hit
        return record


def standard_llm_meta(
    task: str,
    *,
    status: str,
    model: str | None = None,
    reasoning_effort: str | None = None,
    call_count: int = 0,
    errors: Sequence[str] | None = None,
) -> dict[str, Any]:
    """⑤ 任务级 llm 元数据标准信封（task/status/model/call_count/errors）。"""

    return {
        "task": task,
        "status": status,
        "model": model,
        "reasoning_effort": reasoning_effort,
        "call_count": call_count,
        "errors": list(errors or []),
    }


# ---------------------------------------------------------------------------
# ④ 可插拔防伪校验器
# ---------------------------------------------------------------------------


def number_verbatim_supported(value: float, texts: Iterable[str]) -> bool:
    """数值防伪：数值必须逐字出现在被引用证据文本中（含符号归一化）。"""

    from cdm_ir.core.antiforgery import number_supported_by_texts

    return number_supported_by_texts(value, texts)


def text_verbatim_supported(value: str, texts: Iterable[str]) -> bool:
    """文本防伪：结论文本（去空白后）必须是某条证据文本的子串。"""

    from cdm_ir.core.antiforgery import text_supported_by_texts

    return text_supported_by_texts(value, texts)


def enum_supported(value: Any, allowed: Collection[str]) -> bool:
    """枚举防伪：值必须落在任务声明的封闭枚举里。"""

    return str(value) in allowed


def closed_evidence_refs(
    cited: Iterable[Any] | None,
    allowed: Container[str],
) -> list[str]:
    """候选封闭性防伪：只保留属于候选自身证据集的引用（保持顺序）。"""

    return [str(ref) for ref in cited or () if str(ref) in allowed]


# ---------------------------------------------------------------------------
# 采样合并注入点（合并策略由任务回调决定，框架不内置）
# ---------------------------------------------------------------------------


def merge_attempt_maps(
    sample_sets: Sequence[Mapping[str, Any]],
    keys: Iterable[str],
    merge: Callable[[str, list[Any]], Any],
) -> dict[str, Any]:
    """按 key 聚合各采样轮的结果并调用任务注入的合并回调。

    ``sample_sets`` 是每轮采样的 key→结果映射；对每个 key 收集其在各轮
    的结果列表（缺轮自动跳过），交给 ``merge(key, samples)``。一致性
    语义（按哪些字段比一致、分歧如何留痕）完全由回调定义。
    """

    return {
        key: merge(
            key,
            [samples[key] for samples in sample_sets if key in samples],
        )
        for key in keys
    }
