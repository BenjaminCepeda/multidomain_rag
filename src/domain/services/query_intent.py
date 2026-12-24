# Spec anchor: [[spec-phase4-b-qa-routing-resilience]] · [[spec-contracts-schemas]]
"""Deterministic classification of non-documental (exempt) operator queries.

Exempt intents bypass the router, embedding, retrieval and generation budget.
Visual intent and uploaded images always take precedence (INV-B1), and
ambiguous phrasing falls back to the standard documental flow (§9). The
decision carries only closed category/reason labels (Zero-Log safe).
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass

EXEMPT_NONE = "none"
EXEMPT_META = "meta"
EXEMPT_AVAILABILITY = "availability"
EXEMPT_CAPABILITIES = "capabilities"
EXEMPT_CATEGORIES = frozenset({EXEMPT_NONE, EXEMPT_META, EXEMPT_AVAILABILITY, EXEMPT_CAPABILITIES})

_AVAILABILITY_PATTERN = re.compile(
    r"\b(?:"
    r"disponib(?:le|idad)|"
    r"estado del servicio|estado del sistema|salud del servicio|"
    r"modelos?(?:\s+\w+){0,2}\s+(?:cargados|residentes|activos|disponibles)|"
    r"residencia de modelos|"
    r"roles?\s+(?:de|del)\s+(?:texto|vision)|"
    r"service\s+status|health\s+check"
    r")\b",
    re.IGNORECASE,
)

_CAPABILITIES_PATTERN = re.compile(
    r"\b(?:"
    r"capacidades?|"
    r"que\s+puedes\s+hacer|que\s+puede\s+hacer|what\s+can\s+you\s+do|"
    r"formatos?\s+(?:admite|soporta|acepta|que\s+admite)|"
    r"modalidades?|tipos?\s+de\s+consulta|funcionalidades?"
    r")\b",
    re.IGNORECASE,
)

_META_PATTERN = re.compile(
    r"\b(?:"
    r"hola|buenos\s+dias|buenas\s+tardes|buenas\s+noches|hey|hi|hello|"
    r"gracias|muchas\s+gracias|ayuda|"
    r"como\s+te\s+uso|instrucciones\s+de\s+uso"
    r")\b",
    re.IGNORECASE,
)


@dataclass(frozen=True, slots=True)
class ExemptIntentDecision:
    """Immutable, Zero-Log-safe exemption category for one operator turn."""

    category: str
    reason: str

    def __post_init__(self) -> None:
        if self.category not in EXEMPT_CATEGORIES:
            raise ValueError("unknown exempt category")


def _normalize(text: str) -> str:
    decomposed = unicodedata.normalize("NFKD", text.casefold())
    return "".join(char for char in decomposed if not unicodedata.combining(char))


def classify_exempt_intent(
    query: str, *, has_image: bool, visual_intent: bool
) -> ExemptIntentDecision:
    """Return an exempt category only for unambiguous non-documental queries."""
    if has_image or visual_intent:
        return ExemptIntentDecision(EXEMPT_NONE, "visual_priority")
    normalized = _normalize(query)
    if not normalized.strip():
        return ExemptIntentDecision(EXEMPT_NONE, "empty")
    if _AVAILABILITY_PATTERN.search(normalized):
        return ExemptIntentDecision(EXEMPT_AVAILABILITY, "availability_pattern")
    if _CAPABILITIES_PATTERN.search(normalized):
        return ExemptIntentDecision(EXEMPT_CAPABILITIES, "capabilities_pattern")
    if _META_PATTERN.search(normalized):
        return ExemptIntentDecision(EXEMPT_META, "meta_pattern")
    return ExemptIntentDecision(EXEMPT_NONE, "documental")
