"""Reading notes: how the codes read a kind of clause, handed to the model with the page that has one.

A model reading plan text compares the values it reads on its own. For some kinds of clause
the codes set a value by the case the clause names (the curing method, what a temperature is
of), so values that look alike are not one quantity. A topic says which words mark such a
clause and the note that goes with it; plan.read attaches the note to a page whose paragraphs
are in the topic, once per session.
"""

from __future__ import annotations

import re
import threading
from collections import OrderedDict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass

NOTED_SESSIONS_MAX = 256
# A code or standard named in a list (《混凝土防冻剂》) is not a clause about the work.
_BOOK_TITLE = re.compile(r"《[^》]*》")
_DEGREES = r"\d+(?:\.\d+)?\s*(?:°C|℃|°|度)"
# Below zero: -15°C, —15℃, 零下15度; not the dash of a range (10-15°C, 5°C—10°C).
BELOW_ZERO = rf"(?<![\d.°A-Za-z℃度])[-—–−]\s*{_DEGREES}|(?:零下|负)\s*{_DEGREES}"


@dataclass(frozen=True)
class ReadingTopic:
    """``terms`` put a paragraph in the topic; ``paired_terms`` do only with one of ``cues`` in the
    paragraph or its section heading. All three are regular expressions without groups."""

    topic: str
    terms: str
    paired_terms: str
    cues: str
    note: str

    def words(self, text: str, heading: str = "") -> list[str]:
        """The words that put ``text``, a paragraph under ``heading``, in this topic; none when it is not."""

        body = _BOOK_TITLE.sub("", text)
        found = re.findall(self.terms, body)
        paired = re.findall(self.paired_terms, body)
        if paired and re.search(self.cues, f"{body}\n{_BOOK_TITLE.sub('', heading)}"):
            found += paired
        return list(dict.fromkeys(found))


# JGJ/T 104-2011 (建筑工程冬期施工规程) §6.1.1. A bare 环境温度 is not a paired term: winter
# welding and cold drawing of rebar are bounded by it too.
READING_TOPICS: tuple[ReadingTopic, ...] = (
    ReadingTopic(
        topic="winter_concrete",
        terms=r"临界强度|[受抗防]冻临界|暖棚|综合蓄热|蓄热法|蓄热养护|负温养护|加热法|[防抗]冻(?:早强)?剂",
        paired_terms=(
            r"出[机罐](?:时的?)?温度|入[模泵](?:时的?)?温度|浇[筑灌]温度|拌[合和]物的?温度|养护(?:环境)?温度"
            r"|(?:混凝土|砼)的?(?:表面|内部|中心)?温度"
        ),
        cues=rf"冬期|冬季|冬施|负温|严寒|寒冷季节|{BELOW_ZERO}",
        note=(
            "冬期施工口径（JGJ/T 104）：①写成负值的气温或环境温度下限（如不低于-15℃），是养护方法或防冻剂的适用气温条件，"
            "不是暖棚内温度，也不是出机、入模温度要求；②暖棚、围挡、棚内温度是棚内控制目标；"
            "③出机、出罐、入模温度和测温记录的是混凝土自身温度。三类不互比；"
            "同一类温度（如两处出罐温度、两处入模温度）取值不同，仍按方案内部矛盾核对。"
            "受冻临界强度按养护方法取值：综合蓄热法、负温养护法，室外最低气温不低于-15℃时不小于4.0MPa，"
            "不低于-30℃时（负温养护法）不小于5.0MPa；蓄热法、暖棚法、加热法，硅酸盐或普通硅酸盐水泥配制的"
            "不小于设计强度等级值的30%，其他通用硅酸盐水泥配制的不小于40%；暖棚法掺早强剂的可按综合蓄热法取值；"
            "有抗渗要求的不宜小于50%，有抗冻耐久性要求的不宜小于70%。方案没写清用哪种养护方法时记需复核，不直接判偏低。"
        ),
    ),
)


class NotedTopics:
    """The topics each session has had a note for, kept for the ``sessions`` sessions noted most recently."""

    def __init__(self, sessions: int = NOTED_SESSIONS_MAX) -> None:
        self._noted: OrderedDict[str, set[str]] = OrderedDict()
        self._lock = threading.Lock()
        self._sessions = sessions

    def first_time(self, session_ref: str, topics: Sequence[str]) -> list[str]:
        """Those of ``topics`` ``session_ref`` has had no note for, now counted as noted. Without a
        session nothing is remembered and every topic is new."""

        if not session_ref or not topics:
            return list(topics)
        with self._lock:
            noted = self._noted.setdefault(session_ref, set())
            self._noted.move_to_end(session_ref)
            fresh = [topic for topic in topics if topic not in noted]
            noted.update(fresh)
            while len(self._noted) > self._sessions:
                self._noted.popitem(last=False)
        return fresh


def reading_notes(
    rows: Iterable[tuple[str, str]], *, session_ref: str = "", noted: NotedTopics | None = None,
) -> list[dict[str, str]]:
    """``{"topic", "note"}`` for each topic one of ``rows`` (paragraph text, section heading) is in,
    leaving out the topics ``noted`` has already given ``session_ref``."""

    rows = list(rows)
    hit = [topic for topic in READING_TOPICS if any(topic.words(text, heading) for text, heading in rows)]
    names = [topic.topic for topic in hit]
    fresh = set(noted.first_time(session_ref, names) if noted is not None else names)
    return [{"topic": topic.topic, "note": topic.note} for topic in hit if topic.topic in fresh]


__all__ = ["BELOW_ZERO", "NOTED_SESSIONS_MAX", "READING_TOPICS", "NotedTopics", "ReadingTopic", "reading_notes"]
