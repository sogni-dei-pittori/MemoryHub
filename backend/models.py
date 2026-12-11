"""Pydantic models for API requests/responses."""
from __future__ import annotations

from typing import Optional

from pydantic import BaseModel, Field, field_validator, model_validator

_CONTROL = {chr(i) for i in range(0x00, 0x09)} | {chr(i) for i in range(0x0B, 0x20)} | {"\x7f"}


def _clean(value: str) -> str:
    return "".join(ch for ch in value if ch not in _CONTROL)


class NoteCreate(BaseModel):
    title: str = Field(default="", max_length=500)
    content: str = Field(default="", max_length=100_000)
    summary: str = Field(default="", max_length=2000)
    category: str = Field(default="inbox", max_length=100)
    tags: list[str] = Field(default_factory=list, max_length=20)
    source: str = Field(default="manual", max_length=50)

    @field_validator("title", "content", "summary")
    @classmethod
    def strip_control(cls, v: str) -> str:
        return _clean(v)

    @field_validator("tags")
    @classmethod
    def validate_tags(cls, v: list[str]) -> list[str]:
        return [_clean(t).strip()[:50] for t in v if t.strip()][:20]

    @field_validator("category")
    @classmethod
    def validate_category(cls, v: str) -> str:
        return _clean(v).strip() or "inbox"

    @model_validator(mode="after")
    def require_body(self):
        if not self.title.strip() and not self.content.strip():
            raise ValueError("标题和正文不能同时为空")
        return self


class NoteUpdate(BaseModel):
    title: Optional[str] = Field(default=None, max_length=500)
    content: Optional[str] = Field(default=None, max_length=100_000)
    summary: Optional[str] = Field(default=None, max_length=2000)
    category: Optional[str] = Field(default=None, max_length=100)
    tags: Optional[list[str]] = Field(default=None, max_length=20)
    source: Optional[str] = Field(default=None, max_length=50)

    @field_validator("title", "content", "summary")
    @classmethod
    def strip_control(cls, v):
        return _clean(v) if isinstance(v, str) else v

    @field_validator("tags")
    @classmethod
    def validate_tags(cls, v):
        if v is None:
            return v
        return [_clean(t).strip()[:50] for t in v if t.strip()][:20]

    @field_validator("category")
    @classmethod
    def validate_category(cls, v):
        return _clean(v).strip() if isinstance(v, str) else v


class SearchRequest(BaseModel):
    q: str = Field(..., min_length=1, max_length=500)
    top_k: int = Field(default=10, ge=1, le=50)
    category: Optional[str] = Field(default=None, max_length=100)
    tag: Optional[str] = Field(default=None, max_length=100)

    @field_validator("q")
    @classmethod
    def clean_query(cls, v: str) -> str:
        cleaned = _clean(v).strip()
        if not cleaned:
            raise ValueError("搜索词不能为空")
        return cleaned


class IngestRequest(BaseModel):
    text: str = Field(..., min_length=1, max_length=100_000)
    title: Optional[str] = Field(default=None, max_length=500)
    category: Optional[str] = Field(default=None, max_length=100)
    tags: Optional[list[str]] = Field(default=None, max_length=20)

    @field_validator("text")
    @classmethod
    def strip_control(cls, v: str) -> str:
        cleaned = _clean(v)
        if not cleaned.strip():
            raise ValueError("内容不能为空")
        return cleaned
