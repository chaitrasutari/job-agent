"""Shapes the AI must answer in. Every generated line cites the fact ids behind it."""
from typing import Literal

from pydantic import BaseModel


class ParsedRole(BaseModel):
    employer: str
    title: str
    location: str
    start: str
    end: str
    bullets: list[str]


class ParsedStudy(BaseModel):
    school: str
    degree: str
    start: str
    end: str


class ParsedResume(BaseModel):
    full_name: str
    email: str
    phone: str
    city: str
    country_code: str
    linkedin: str
    website: str
    github: str
    summary: str
    experience: list[ParsedRole]
    projects: list[str]
    skills: list[str]
    education: list[ParsedStudy]
    certifications: list[str]


class TitlePicks(BaseModel):
    yes: list[int]
    maybe: list[int]


class BestTitle(BaseModel):
    text: str
    numbers: list[int]


class BestTitles(BaseModel):
    best: list[BestTitle]


class JobScore(BaseModel):
    score: int
    reasons: list[str]
    gaps: list[str]


class Requirement(BaseModel):
    text: str
    kind: Literal["required", "preferred", "duty"]
    fact_ids: list[int]


class Line(BaseModel):
    text: str
    fact_ids: list[int]


class TailoredRole(BaseModel):
    experience_id: int
    bullets: list[Line]


class TailoredResume(BaseModel):
    requirements: list[Requirement]
    summary: Line
    roles: list[TailoredRole]
    projects: list[Line]
    skill_ids: list[int]


class WrittenAnswer(BaseModel):
    question_key: str
    lines: list[Line]


class Written(BaseModel):
    cover_letter: list[Line]
    answers: list[WrittenAnswer]


class QuestionMatch(BaseModel):
    question_key: str
    category: Literal["visa_authorized", "visa_sponsorship", "salary", "start_date", "relocation", "onsite",
                      "previous", "source", "ai_policy", "legal", "demographic", "open", "unknown"]


class QuestionMatches(BaseModel):
    matches: list[QuestionMatch]


