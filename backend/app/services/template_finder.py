"""Which template was this contract made from?

A filled contract holds the words of its blank form, plus the answers. So the
score is the share of the template's words the contract has.

Companies often use the same agreement with only the name changed, and then
another company's template scores 0.99. The score therefore only suggests. The
answer is certain when EVERY word of the template is in the contract (another
company's name would be missing) and no other template can say the same --
unless that one is only a shorter form of the same text. Anything else is "not
sure" and a person chooses: a contract signed for the wrong company is far
worse than one extra click.
"""
from __future__ import annotations

import re
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass
from functools import lru_cache
from uuid import UUID

from app.services.pdf_engine import toolkit
from app.services.storage import storage

MIN_SCORE = 0.85  # below this it is another document
MIN_WORDS = 20  # fewer words: a scan, or not a contract

_WORD = re.compile(r"[^\W_]{2,}", re.UNICODE)


@dataclass(frozen=True)
class Match:
    template_id: UUID
    name: str
    score: float
    # Words of the template that are nowhere in the contract.
    absent: tuple[str, ...]


def words(text: str) -> Counter:
    return Counter(_WORD.findall(text.lower()))


def _coverage(wanted: Counter, found: Counter) -> float:
    total = sum(wanted.values())
    return sum((wanted & found).values()) / total if total else 0.0


@lru_cache(maxsize=128)
def _template_words(file_path: str, file_hash: str) -> Counter:
    """The hash is part of the key: a replaced file is read again."""
    return words(toolkit.document_text(toolkit.Source("template", storage.get_bytes(file_path))))


def _kinds(counted: Counter) -> set[str]:
    """Its words, once each. Numbers and two-letter bits (page numbers, "of")
    move around when a form is filled in and prove nothing."""
    return {word for word in counted if len(word) > 2 and word.isalpha()}


def find(contract_words: Counter, templates: Iterable) -> tuple[list[Match], bool]:
    """Templates that fit, best first, and whether the first one is certain."""
    held = _kinds(contract_words)
    matches: list[tuple[Match, set[str]]] = []
    for template in templates:
        try:
            own = _template_words(template.file_path, template.file_hash or "")
        except Exception:  # noqa: BLE001 - one unreadable template must not stop the rest
            continue
        score = _coverage(own, contract_words)
        if score >= MIN_SCORE:
            kinds = _kinds(own)
            matches.append((Match(template.id, template.name, score, tuple(sorted(kinds - held))), kinds))
    # Complete ones first, the most specific of them before its shorter forms.
    matches.sort(key=lambda item: (not item[0].absent, len(item[1]) if not item[0].absent else 0, item[0].score),
                 reverse=True)
    complete = [kinds for match, kinds in matches if not match.absent]
    certain = bool(complete) and all(complete[0] > other for other in complete[1:])
    return [match for match, _ in matches], certain
