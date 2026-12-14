import math
import re
from functools import lru_cache
from typing import Literal

MIN_MAX_TOKENS = 50


@lru_cache(maxsize=1)
def _get_encoder():
    try:
        import tiktoken

        return tiktoken.get_encoding("o200k_base")
    except Exception:  # noqa: BLE001 - any tiktoken load failure falls back to estimation
        return None


def get_tokenizer_mode() -> Literal["tiktoken", "estimated"]:
    return "tiktoken" if _get_encoder() is not None else "estimated"


def validate_max_tokens(max_tokens: int) -> None:
    if max_tokens < MIN_MAX_TOKENS:
        raise ValueError("max_tokens must be at least 50")


def count_tokens(text: str) -> int:
    if not text:
        return 0
    enc = _get_encoder()
    if enc is not None:
        return len(enc.encode(text))
    # 无词表时的保守估算（兼顾中英文）
    return max(1, math.ceil(len(text) / 3.5))


def _footer(kept_tokens: int, total_tokens: int) -> str:
    return f"\n\n[truncated: kept {kept_tokens}/{total_tokens} tokens]"


def _fits(candidate: str, total_tokens: int, max_tokens: int) -> bool:
    footer = _footer(count_tokens(candidate), total_tokens)
    return count_tokens(f"{candidate}{footer}") <= max_tokens


def _binary_search_prefix(base: str, total_tokens: int, max_tokens: int) -> str:
    """二分查找最长字符前缀，使 candidate+真实 footer 严格 <= max_tokens。"""
    lo, hi = 0, len(base)
    while lo < hi:
        mid = (lo + hi + 1) // 2
        candidate = base[:mid].rstrip()
        if _fits(candidate, total_tokens, max_tokens):
            lo = mid
        else:
            hi = mid - 1
    candidate = base[:lo].rstrip()
    # 安全兜底：计数非严格单调时逐字回退，保证硬上限
    while candidate and not _fits(candidate, total_tokens, max_tokens):
        candidate = candidate[:-1].rstrip()
    return candidate


def trim_to_budget(text: str, max_tokens: int) -> tuple[str, int, bool]:
    """按空行分段做确定性裁剪，返回 (裁剪后文本, 输出token数, 是否触发截断)。

    输出 token 数严格 <= max_tokens（中英文、有无 tiktoken 词表均成立）。
    """
    validate_max_tokens(max_tokens)
    cleaned = re.sub(r"\n{3,}", "\n\n", text.strip())
    total_tokens = count_tokens(cleaned)
    if total_tokens <= max_tokens:
        return cleaned, total_tokens, False

    # 预留真实 footer 的 token 数（kept 位数按 total 的位数估算，只多不少）
    footer_reserve = count_tokens(_footer(total_tokens, total_tokens))
    usable_budget = max(1, max_tokens - footer_reserve)

    blocks = [b.strip() for b in cleaned.split("\n\n") if b.strip()]
    kept: list[str] = []
    used = 0
    for block in blocks:
        block_tokens = count_tokens(block)
        sep_tokens = count_tokens("\n\n") if kept else 0
        if used + sep_tokens + block_tokens <= usable_budget:
            kept.append(block)
            used += sep_tokens + block_tokens
        else:
            # 大块塞不下但剩余空间充足时，二分截断该块填满预算，
            # 避免预算大量闲置（如 RSS 单条正文远超预算时只输出标题）。
            remaining = usable_budget - used - sep_tokens
            if remaining > 50:
                base = "\n\n".join([*kept, block]) if kept else block
                kept = [_binary_search_prefix(base, total_tokens, max_tokens)]
            break

    body = "\n\n".join(kept)
    if not body or not _fits(body, total_tokens, max_tokens):
        # 首段本身超限，或已选段落加 footer 仍超限：字符级二分回退
        base = body if body else (blocks[0] if blocks else cleaned)
        body = _binary_search_prefix(base, total_tokens, max_tokens)

    footer = _footer(count_tokens(body), total_tokens)
    final_text = f"{body}{footer}"
    return final_text, count_tokens(final_text), True


def calc_saved_pct(raw_tokens: int, output_tokens: int) -> float:
    if raw_tokens <= 0:
        return 0.0
    saved = max(0, raw_tokens - output_tokens)
    return round((saved / raw_tokens) * 100, 1)
