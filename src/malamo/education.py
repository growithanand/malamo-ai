import re
from datetime import date
from functools import cache
from pathlib import Path
from typing import Self
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, model_validator

_WORD = re.compile(r"[a-z0-9]+")
_FOLLOW_UP = re.compile(
    r"\b(?:it|that|those|they|them|this|these|either)\b"
    r"|\b(?:an example|more simply|in simple terms|say more|how so)\b",
    re.I,
)


class EducationSource(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    publisher: str
    title: str
    url: str


class Lesson(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    id: str
    title: str
    source: str
    additional_sources: list[str] = Field(default_factory=list)
    section: str
    aliases: list[str]
    match_groups: list[list[str]]
    explanation: str = Field(min_length=12, max_length=450)
    example: str | None
    related: list[str]
    research_question: str | None


class EducationLibrary(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    version: str = Field(pattern=r"^\d+\.\d+\.\d+$")
    reviewed_on: date
    sources: dict[str, EducationSource]
    topics: list[Lesson]

    @model_validator(mode="after")
    def check_references(self) -> Self:
        ids = {lesson.id for lesson in self.topics}
        if len(ids) != len(self.topics):
            raise ValueError("The educational library contains duplicate topic IDs.")
        for lesson in self.topics:
            if {lesson.source, *lesson.additional_sources} - self.sources.keys() or set(
                lesson.related
            ) - ids:
                raise ValueError(f"Unknown reference in educational topic {lesson.id}.")
        for source in self.sources.values():
            url = urlsplit(source.url)
            if url.scheme != "https" or url.netloc not in {
                "www.sec.gov",
                "www.investor.gov",
            }:
                raise ValueError(
                    "Educational sources must be SEC or Investor.gov URLs."
                )
        return self


@cache
def library() -> EducationLibrary:
    return EducationLibrary.model_validate_json(
        Path(__file__).with_name("education.json").read_bytes()
    )


def lessons_for_topics(topics: list[str]) -> list[Lesson]:
    by_id = {lesson.id: lesson for lesson in library().topics}
    return [by_id[topic] for topic in dict.fromkeys(topics) if topic in by_id][:3]


def _phrase(text: str) -> str:
    return " " + " ".join(_WORD.findall(text.casefold())) + " "


def find_lessons(question: str, prior_topics: list[str]) -> list[Lesson]:
    """Rank reviewed notes using beginner phrases and concept relationships."""
    query = _phrase(question)
    scored = []
    for lesson in library().topics:
        score = max(
            (
                2 + len(alias.split()) * 2
                for alias in lesson.aliases
                if _phrase(alias) in query
            ),
            default=0,
        )
        if lesson.match_groups and all(
            any(_phrase(alias) in query for alias in group)
            for group in lesson.match_groups
        ):
            score += 12
        if score:
            scored.append((score, lesson))
    if scored:
        scored.sort(key=lambda item: -item[0])
        strongest = scored[0][0]
        matched = [lesson for score, lesson in scored if score >= strongest / 2][:3]
        if len(matched) < 3 and _FOLLOW_UP.search(question):
            previous = next(
                (
                    lesson
                    for lesson in lessons_for_topics(prior_topics)
                    if lesson not in matched
                    and any(
                        lesson.id in entry.related or entry.id in lesson.related
                        for entry in matched
                    )
                ),
                None,
            )
            if previous is not None:
                matched.append(previous)
        return matched
    if _FOLLOW_UP.search(question):
        return lessons_for_topics(prior_topics)
    return []
