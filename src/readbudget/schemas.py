from typing import Literal

from pydantic import BaseModel


class TokenStats(BaseModel):
    raw_tokens: int
    output_tokens: int
    saved_pct: float
    truncated: bool
    tokenizer: Literal["tiktoken", "estimated"]


class ExtractedDocument(BaseModel):
    title: str
    source_url: str
    source_type: str  # "web" | "rss" | "bluesky"
    content: str
    stats: TokenStats
