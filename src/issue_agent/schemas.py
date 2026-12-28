"""Validated data contracts shared by the graph and approval workflow."""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator


class TriageDraft(BaseModel):
    """The model's proposed response. It is never posted directly."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    labels: list[str] = Field(default_factory=list, max_length=10)
    reply: str = Field(min_length=1, max_length=8000)
    evidence: list[str] = Field(default_factory=list, max_length=10)
    confidence: float = Field(ge=0.0, le=1.0)
    needs_more_info: bool

    @field_validator("labels", "evidence")
    @classmethod
    def unique_nonempty_values(cls, values: list[str]) -> list[str]:
        cleaned = [value.strip() for value in values]
        if any(not value for value in cleaned):
            raise ValueError("Values must not be empty.")
        if len(set(cleaned)) != len(cleaned):
            raise ValueError("Values must be unique.")
        return cleaned


class ApprovalDecision(BaseModel):
    """Human decision returned to the graph when its interrupt is resumed."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    action: Literal["approve", "edit", "reject"]
    labels: list[str] | None = Field(default=None, max_length=10)
    reply: str | None = Field(default=None, max_length=8000)
