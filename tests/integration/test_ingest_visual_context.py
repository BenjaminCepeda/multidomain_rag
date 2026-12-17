"""Integration test (acotado): PDF extraction preserves short visual context and traceability.

Spec anchors: SAD-04 §8.1, SAD-03 §10.2.
Uses real PyMuPDFAdapter + real filesystem; no Qdrant/LLM/model downloads.
"""

from pathlib import Path

import fitz

from src.domain.services.file_fingerprint import compute_file_sha256
from src.infrastructure.adapters.pymupdf_adapter import PyMuPDFAdapter
from src.infrastructure.config.settings import Settings


def test_extract_visual_chunk_keeps_near_context_and_traceability(tmp_path: Path) -> None:
    doc = fitz.open()
    page = doc.new_page()
    page.insert_text((72, 72), "Seccion: Sensores", fontsize=14)
    page.insert_text(
        (72, 120),
        "Parrafo lejano sobre historia general que no debe entrar en la ventana cercana.",
        fontsize=10,
    )
    page.insert_text(
        (72, 170),
        "Parrafo inmediato previo que explica el sensor de temperatura.",
        fontsize=10,
    )
    page.insert_text((72, 210), "Figura 3: Sensor de temperatura", fontsize=10)
    pixmap = fitz.Pixmap(fitz.csRGB, fitz.IRect(0, 0, 24, 24), False)
    pixmap.set_rect(pixmap.irect, (30, 30, 200))
    page.insert_image(fitz.Rect(72, 230, 180, 320), pixmap=pixmap)

    pdf_path = tmp_path / "sensor_manual.pdf"
    doc.save(str(pdf_path))
    doc.close()

    settings = Settings(
        _env_file=None,
        data_files_path=str(tmp_path / "data"),
        raw_files_path="raw",
        extracted_images_path="extracted_images",
    )

    chunks = PyMuPDFAdapter(settings).extract_chunks(str(pdf_path))
    visuals = [chunk for chunk in chunks if chunk.is_visual]

    assert len(visuals) == 1
    visual = visuals[0]
    metadata = visual.metadata

    # Near/short context window (SAD-04 §8.1)
    context = str(metadata["surrounding_text_context"])
    assert "Parrafo inmediato previo" in context
    assert "Parrafo lejano" not in context
    assert len(context) <= 280

    # Traceability (SAD-03 §10.2)
    assert metadata["source"] == "sensor_manual.pdf"
    assert metadata["document_title"]
    assert metadata["page"] == 1
    assert metadata["file_hash"] == compute_file_sha256(pdf_path)
    assert metadata.get("image_sha256")
    assert metadata.get("image_path")
    assert metadata.get("vision_path") or metadata.get("thumb_path") or metadata.get("image_path")

    # Embedding text remains bounded
    assert visual.embedding_text is not None
    assert len(visual.embedding_text) <= 400
