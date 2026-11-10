"""Reference-oriented access API for one materialized L8 context package."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

from .models import SCHEMA_VERSION


class ContextAccess:
    """Read compact cards and their bounded evidence without raw expansion."""

    def __init__(self, context_dir: str | Path) -> None:
        self.context_dir = Path(context_dir).expanduser().resolve()
        self.manifest = _read_json(self.context_dir / "manifest.json")
        self.summary = _read_json(self.context_dir / "summary.json")
        self.cards = list(_read_jsonl(self.context_dir / "cards.jsonl"))
        self.by_card_id = {
            str(item["card_id"]): item for item in self.cards if item.get("card_id")
        }
        self.by_subject_ref = {
            str(item["subject_ref"]): item
            for item in self.cards
            if item.get("subject_ref")
        }
        self.evidence_by_id = {
            str(item["evidence_id"]): item
            for item in _read_jsonl(self.context_dir / "evidence_cards.jsonl")
            if item.get("evidence_id")
        }

    def get_card(self, card_or_subject_ref: str) -> dict[str, Any] | None:
        card = self.by_card_id.get(card_or_subject_ref)
        if card is None:
            card = self.by_subject_ref.get(card_or_subject_ref)
        return dict(card) if card is not None else None

    def list_table_cards(
        self,
        *,
        drawing_number: str | None = None,
        title: str | None = None,
        table_type: str | None = None,
        information_status: str | None = None,
        offset: int = 0,
        limit: int = 100,
    ) -> dict[str, Any]:
        return self._list_cards(
            "TableCard",
            drawing_number=drawing_number,
            title=title,
            fact_name="table_type",
            fact_value=table_type,
            information_status=information_status,
            offset=offset,
            limit=limit,
        )

    def list_region_cards(
        self,
        *,
        drawing_number: str | None = None,
        region_type: str | None = None,
        contains_object_type: str | None = None,
        information_status: str | None = None,
        offset: int = 0,
        limit: int = 100,
    ) -> dict[str, Any]:
        records = self._select_type("RegionCard")
        records = _filter_drawing(records, drawing_number)
        records = _filter_fact(records, "region_type", region_type)
        if contains_object_type:
            records = [
                item
                for item in records
                if int(
                    ((item.get("facts") or {}).get("contained_object_counts") or {}).get(
                        contains_object_type, 0
                    )
                    or 0
                )
                > 0
            ]
        records = _filter_status(records, information_status)
        return _page(
            "RegionCardList",
            records,
            offset=offset,
            limit=limit,
            filters={
                "drawing_number": drawing_number,
                "region_type": region_type,
                "contains_object_type": contains_object_type,
                "information_status": information_status,
            },
        )

    def list_pile_cards(
        self,
        *,
        identifier: str | None = None,
        type_ref: str | None = None,
        drawing_number: str | None = None,
        missing_only: bool = False,
        conflicts_only: bool = False,
        offset: int = 0,
        limit: int = 100,
    ) -> dict[str, Any]:
        return self._list_foundation_cards(
            "PileObjectCard",
            identifier=identifier,
            type_ref=type_ref,
            drawing_number=drawing_number,
            missing_only=missing_only,
            conflicts_only=conflicts_only,
            offset=offset,
            limit=limit,
        )

    def list_pile_cap_cards(
        self,
        *,
        identifier: str | None = None,
        type_ref: str | None = None,
        drawing_number: str | None = None,
        missing_only: bool = False,
        conflicts_only: bool = False,
        offset: int = 0,
        limit: int = 100,
    ) -> dict[str, Any]:
        return self._list_foundation_cards(
            "PileCapObjectCard",
            identifier=identifier,
            type_ref=type_ref,
            drawing_number=drawing_number,
            missing_only=missing_only,
            conflicts_only=conflicts_only,
            offset=offset,
            limit=limit,
        )

    def evidence_for_card(
        self,
        card_or_subject_ref: str,
        *,
        limit: int = 32,
    ) -> dict[str, Any] | None:
        card = self.get_card(card_or_subject_ref)
        if card is None:
            return None
        evidence_refs = _strings(card.get("evidence_refs") or ())
        selected_refs = evidence_refs[: max(0, int(limit))]
        return {
            "schema_version": SCHEMA_VERSION,
            "object_type": "CardEvidenceQueryResult",
            "card_ref": card.get("card_id"),
            "subject_ref": card.get("subject_ref"),
            "information_status": card.get("information_status"),
            "evidence_refs": list(selected_refs),
            "evidence": [
                dict(self.evidence_by_id[reference])
                for reference in selected_refs
                if reference in self.evidence_by_id
            ],
            "unavailable_evidence_refs": [
                reference
                for reference in selected_refs
                if reference not in self.evidence_by_id
            ],
            "omitted_evidence_count": max(0, len(evidence_refs) - len(selected_refs)),
        }

    def _list_cards(
        self,
        card_type: str,
        *,
        drawing_number: str | None,
        title: str | None,
        fact_name: str,
        fact_value: str | None,
        information_status: str | None,
        offset: int,
        limit: int,
    ) -> dict[str, Any]:
        records = self._select_type(card_type)
        records = _filter_drawing(records, drawing_number)
        if title:
            requested = title.casefold()
            records = [
                item
                for item in records
                if requested in str(item.get("title") or "").casefold()
            ]
        records = _filter_fact(records, fact_name, fact_value)
        records = _filter_status(records, information_status)
        return _page(
            card_type + "List",
            records,
            offset=offset,
            limit=limit,
            filters={
                "drawing_number": drawing_number,
                "title": title,
                fact_name: fact_value,
                "information_status": information_status,
            },
        )

    def _list_foundation_cards(
        self,
        card_type: str,
        *,
        identifier: str | None,
        type_ref: str | None,
        drawing_number: str | None,
        missing_only: bool,
        conflicts_only: bool,
        offset: int,
        limit: int,
    ) -> dict[str, Any]:
        records = _filter_drawing(self._select_type(card_type), drawing_number)
        if identifier:
            requested = identifier.casefold()
            records = [
                item
                for item in records
                if requested in _card_identifiers(item)
            ]
        records = _filter_fact(records, "type_ref", type_ref)
        if missing_only:
            records = [item for item in records if _has_missing_information(item)]
        if conflicts_only:
            records = [
                item
                for item in records
                if bool((item.get("facts") or {}).get("conflict_refs"))
            ]
        return _page(
            card_type + "List",
            records,
            offset=offset,
            limit=limit,
            filters={
                "identifier": identifier,
                "type_ref": type_ref,
                "drawing_number": drawing_number,
                "missing_only": missing_only,
                "conflicts_only": conflicts_only,
            },
        )

    def _select_type(self, card_type: str) -> list[dict[str, Any]]:
        return sorted(
            (
                item
                for item in self.cards
                if str(item.get("object_type") or "") == card_type
            ),
            key=lambda item: (
                str((item.get("facts") or {}).get("drawing_number") or ""),
                str(item.get("title") or ""),
                str(item.get("card_id") or ""),
            ),
        )


def _filter_drawing(
    records: Sequence[dict[str, Any]], drawing_number: str | None
) -> list[dict[str, Any]]:
    if not drawing_number:
        return list(records)
    requested = drawing_number.upper()
    return [
        item
        for item in records
        if requested
        in {
            str((item.get("facts") or {}).get("drawing_number") or "").upper(),
            *(
                str(sheet.get("drawing_number") or "").upper()
                for sheet in (item.get("facts") or {}).get("source_sheets") or []
                if isinstance(sheet, Mapping)
            ),
        }
    ]


def _filter_fact(
    records: Sequence[dict[str, Any]], fact_name: str, fact_value: str | None
) -> list[dict[str, Any]]:
    if fact_value is None:
        return list(records)
    requested = fact_value.casefold()
    return [
        item
        for item in records
        if str((item.get("facts") or {}).get(fact_name) or "").casefold()
        == requested
    ]


def _filter_status(
    records: Sequence[dict[str, Any]], information_status: str | None
) -> list[dict[str, Any]]:
    if information_status is None:
        return list(records)
    requested = information_status.casefold()
    return [
        item
        for item in records
        if str(item.get("information_status") or "").casefold() == requested
    ]


def _card_identifiers(card: Mapping[str, Any]) -> set[str]:
    facts = card.get("facts") or {}
    values = {
        str(card.get("title") or "").casefold(),
        str(facts.get("type_ref") or "").casefold(),
    }
    values.update(str(value).casefold() for value in facts.get("member_marks") or [])
    values.update(str(value).casefold() for value in facts.get("designations") or [])
    return values


def _has_missing_information(card: Mapping[str, Any]) -> bool:
    facts = card.get("facts") or {}
    if facts.get("missing_parameters"):
        return True
    return str(card.get("information_status") or "").casefold() in {
        "incomplete",
        "missing",
        "parameters_incomplete",
        "partial",
        "unknown",
    }


def _page(
    object_type: str,
    records: Sequence[dict[str, Any]],
    *,
    offset: int,
    limit: int,
    filters: Mapping[str, Any],
) -> dict[str, Any]:
    start = max(0, int(offset))
    size = max(0, int(limit))
    return {
        "schema_version": SCHEMA_VERSION,
        "object_type": object_type,
        "filters": {key: value for key, value in filters.items() if value not in (None, False)},
        "total": len(records),
        "offset": start,
        "limit": size,
        "items": [dict(item) for item in records[start : start + size]],
    }


def _strings(values: Iterable[Any]) -> tuple[str, ...]:
    return tuple(sorted({str(value) for value in values if value not in (None, "")}))


def _read_json(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {}
    return json.loads(path.read_text(encoding="utf-8"))


from cdm_ir.core.io import iter_jsonl as _read_jsonl  # noqa: E402（IO 收敛到 core）
