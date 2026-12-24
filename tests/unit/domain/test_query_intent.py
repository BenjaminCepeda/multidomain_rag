"""TDD: SAD-17 deterministic exempt query categories with visual priority."""

from __future__ import annotations

import pytest

from src.domain.services.query_intent import (
    EXEMPT_AVAILABILITY,
    EXEMPT_CAPABILITIES,
    EXEMPT_META,
    EXEMPT_NONE,
    classify_exempt_intent,
)
from src.domain.services.visual_intent import detect_visual_intent


@pytest.mark.parametrize(
    ("query", "expected"),
    [
        ("hola", EXEMPT_META),
        ("muchas gracias por tu ayuda", EXEMPT_META),
        ("como te uso?", EXEMPT_META),
        ("ayuda con los comandos", EXEMPT_META),
        ("esta disponible el servicio?", EXEMPT_AVAILABILITY),
        ("que modelos estan cargados", EXEMPT_AVAILABILITY),
        ("estado del servicio y residencia de modelos", EXEMPT_AVAILABILITY),
        ("que puedes hacer", EXEMPT_CAPABILITIES),
        ("que formatos y modalidades admite el sistema", EXEMPT_CAPABILITIES),
        ("cuales son tus capacidades", EXEMPT_CAPABILITIES),
        ("explica el proceso de tratamiento de aguas", EXEMPT_NONE),
        ("que es un reactor biologico", EXEMPT_NONE),
        ("", EXEMPT_NONE),
    ],
)
def test_exempt_categories(query: str, expected: str) -> None:
    decision = classify_exempt_intent(
        query, has_image=False, visual_intent=detect_visual_intent(query).is_visual
    )

    assert decision.category == expected


@pytest.mark.parametrize(
    "query",
    [
        "muestra el diagrama de disponibilidad del servicio",
        "ensename la imagen de las capacidades",
        "muestrame el esquema de ayuda",
    ],
)
def test_explicit_visual_intent_overrides_exemption(query: str) -> None:
    visual = detect_visual_intent(query)

    decision = classify_exempt_intent(query, has_image=False, visual_intent=visual.is_visual)

    assert visual.is_visual is True
    assert decision.category == EXEMPT_NONE
    assert decision.reason == "visual_priority"


def test_uploaded_image_overrides_exemption() -> None:
    decision = classify_exempt_intent("hola", has_image=True, visual_intent=False)

    assert decision.category == EXEMPT_NONE
    assert decision.reason == "visual_priority"
