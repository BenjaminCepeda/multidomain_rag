import io
from pathlib import Path

import fitz
from PIL import Image

from src.domain.services.file_fingerprint import compute_file_sha256
from src.infrastructure.adapters.pymupdf_adapter import PyMuPDFAdapter
from src.infrastructure.config.settings import Settings

REQUIRED_VISUAL_KEYS = {
    "document_name",
    "document_title",
    "document_context_summary",
    "page_number",
    "image_title",
    "theme_summary",
    "surrounding_text_context",
    "image_path",
}


def _make_pdf(path: Path, title: str) -> None:
    doc = fitz.open()
    page = doc.new_page()
    page.insert_text((72, 72), "Inferencia en el borde", fontsize=16)
    page.insert_text(
        (72, 100),
        "Este capitulo describe como se realiza la inferencia en el borde con modelos TinyML.",
        fontsize=11,
    )
    page.insert_text((72, 150), "Figura 1: Flujo de inferencia en el borde", fontsize=10)

    pixmap = fitz.Pixmap(fitz.csRGB, fitz.IRect(0, 0, 24, 24), False)
    pixmap.set_rect(pixmap.irect, (200, 30, 30))
    page.insert_image(fitz.Rect(72, 170, 180, 260), pixmap=pixmap)

    doc.set_metadata({"title": title})
    doc.save(str(path))
    doc.close()


def _make_cmyk_pdf(path: Path) -> None:
    doc = fitz.open()
    page = doc.new_page()
    page.insert_text((72, 72), "Figura 1: conversion de color CMYK", fontsize=12)
    pixmap = fitz.Pixmap(fitz.csCMYK, fitz.IRect(0, 0, 24, 24), False)
    pixmap.set_rect(pixmap.irect, (0, 255, 255, 0))
    page.insert_image(fitz.Rect(72, 100, 180, 208), pixmap=pixmap)
    doc.save(str(path))
    doc.close()


def _settings(tmp_path: Path) -> Settings:
    return Settings(
        _env_file=None,
        data_files_path=str(tmp_path / "data"),
        raw_files_path="raw",
        extracted_images_path="extracted_images",
    )


def test_visual_chunks_carry_macro_and_micro_context(tmp_path: Path) -> None:
    pdf_path = tmp_path / "TinyML_en_el_borde.pdf"
    _make_pdf(pdf_path, "TinyML en el borde")
    settings = _settings(tmp_path)

    chunks = PyMuPDFAdapter(settings).extract_chunks(str(pdf_path))
    visuals = [chunk for chunk in chunks if chunk.is_visual]

    assert len(visuals) == 1
    metadata = visuals[0].metadata
    assert REQUIRED_VISUAL_KEYS.issubset(metadata)
    assert metadata["document_name"] == "TinyML_en_el_borde.pdf"
    assert metadata["document_title"] == "TinyML en el borde"
    assert metadata["page_number"] == 1
    assert "inferencia" in str(metadata["image_title"]).lower()
    assert "inferencia" in str(metadata["theme_summary"]).lower()
    assert "inferencia" in str(metadata["surrounding_text_context"]).lower()
    assert "TinyML en el borde" in visuals[0].content

    embedding_text = visuals[0].embedding_text
    assert embedding_text is not None
    assert len(embedding_text) <= 400
    assert "TinyML en el borde" in embedding_text
    assert "inferencia" in embedding_text.lower()
    assert "Flujo de inferencia" in embedding_text
    assert "Contexto:" in embedding_text
    assert "Contexto del documento" in visuals[0].content
    assert embedding_text != visuals[0].content

    image_path = Path(str(metadata["image_path"]))
    assert image_path.is_file()
    assert image_path.is_relative_to(settings.extracted_images_dir.resolve())
    assert metadata["file_hash"] == compute_file_sha256(pdf_path)


def test_text_chunks_reference_document_context(tmp_path: Path) -> None:
    pdf_path = tmp_path / "EdgeAI_manual.pdf"
    _make_pdf(pdf_path, "")
    settings = _settings(tmp_path)

    chunks = PyMuPDFAdapter(settings).extract_chunks(str(pdf_path))
    text_chunks = [chunk for chunk in chunks if not chunk.is_visual]

    assert text_chunks
    assert all(chunk.metadata["document_title"] == "EdgeAI manual" for chunk in text_chunks)
    assert all(chunk.metadata["page_number"] == 1 for chunk in text_chunks)
    assert all(chunk.embedding_text is None for chunk in text_chunks)


def test_visual_chunk_ids_do_not_collide_with_text_chunks(tmp_path: Path) -> None:
    pdf_path = tmp_path / "EdgeAI_manual.pdf"
    _make_pdf(pdf_path, "EdgeAI manual")
    settings = _settings(tmp_path)

    chunks = PyMuPDFAdapter(settings).extract_chunks(str(pdf_path))
    chunk_ids = [str(chunk.chunk_id) for chunk in chunks]

    assert len(chunk_ids) == len(set(chunk_ids))


def test_visual_surrounding_context_uses_short_near_window(tmp_path: Path) -> None:
    """Spec 8.1: context is short/near (immediate previous paragraph + nearby caption)."""
    doc = fitz.open()
    page = doc.new_page()
    page.insert_text((72, 72), "Seccion 1: Arquitectura", fontsize=14)
    page.insert_text(
        (72, 110),
        "Parrafo lejano que describe historia general del documento y no es el inmediato anterior.",
        fontsize=10,
    )
    page.insert_text(
        (72, 160),
        "Parrafo previo inmediato con detalle clave de la figura.",
        fontsize=10,
    )
    page.insert_text((72, 200), "Figura 2: Diagrama de bloques", fontsize=10)
    pixmap = fitz.Pixmap(fitz.csRGB, fitz.IRect(0, 0, 24, 24), False)
    pixmap.set_rect(pixmap.irect, (200, 30, 30))
    page.insert_image(fitz.Rect(72, 220, 180, 310), pixmap=pixmap)
    pdf_path = tmp_path / "context_window.pdf"
    doc.save(str(pdf_path))
    doc.close()

    settings = _settings(tmp_path)
    chunks = PyMuPDFAdapter(settings).extract_chunks(str(pdf_path))
    visuals = [chunk for chunk in chunks if chunk.is_visual]
    assert len(visuals) == 1

    metadata = visuals[0].metadata
    ctx = str(metadata["surrounding_text_context"])
    assert "Parrafo previo inmediato" in ctx
    assert "Parrafo lejano" not in ctx
    assert len(ctx) <= 280
    # traceability remains
    assert metadata["source"] == "context_window.pdf"
    assert metadata["document_title"]
    assert metadata["page"] == 1
    assert metadata["file_hash"] == compute_file_sha256(pdf_path)
    assert metadata.get("image_sha256")


def test_cmyk_images_are_normalized_to_rgb_png(tmp_path: Path) -> None:
    pdf_path = tmp_path / "cmyk_manual.pdf"
    _make_cmyk_pdf(pdf_path)
    settings = _settings(tmp_path)

    chunks = PyMuPDFAdapter(settings).extract_chunks(str(pdf_path))
    visuals = [chunk for chunk in chunks if chunk.is_visual]

    assert len(visuals) == 1
    image_path = Path(str(visuals[0].metadata["image_path"]))
    assert image_path.suffix == ".png"

    pixmap = fitz.Pixmap(str(image_path))
    assert pixmap.colorspace is not None
    assert pixmap.colorspace.name == "DeviceRGB"
    assert pixmap.n == 3
    red, green, blue = pixmap.pixel(0, 0)[:3]
    assert red > 150
    assert green < 100
    assert blue < 100


def test_text_chunks_carry_the_source_file_hash(tmp_path: Path) -> None:
    pdf_path = tmp_path / "EdgeAI_manual.pdf"
    _make_pdf(pdf_path, "EdgeAI manual")
    settings = _settings(tmp_path)

    chunks = PyMuPDFAdapter(settings).extract_chunks(str(pdf_path))
    text_chunks = [chunk for chunk in chunks if not chunk.is_visual]

    assert text_chunks
    assert all(
        chunk.metadata["file_hash"] == compute_file_sha256(pdf_path) for chunk in text_chunks
    )


def test_ingestion_generates_vision_derivative_and_thumbnail(tmp_path: Path) -> None:
    pdf_path = tmp_path / "EdgeAI_manual.pdf"
    _make_pdf(pdf_path, "EdgeAI manual")
    settings = _settings(tmp_path)

    chunks = PyMuPDFAdapter(settings).extract_chunks(str(pdf_path))
    visuals = [chunk for chunk in chunks if chunk.is_visual]

    assert len(visuals) == 1
    metadata = visuals[0].metadata
    assert "vision_path" in metadata
    assert "thumb_path" in metadata
    assert "image_sha256" in metadata

    vision_path = Path(str(metadata["vision_path"]))
    thumb_path = Path(str(metadata["thumb_path"]))
    assert vision_path.is_file()
    assert thumb_path.is_file()
    assert vision_path.is_relative_to(settings.extracted_images_dir.resolve())
    assert thumb_path.is_relative_to(settings.extracted_images_dir.resolve())
    assert int(metadata["vision_bytes"]) <= settings.vision_max_bytes_per_image
    assert max(int(metadata["vision_width"]), int(metadata["vision_height"])) <= (
        settings.vision_max_long_edge_px
    )
    with Image.open(thumb_path) as thumb:
        assert max(thumb.size) <= settings.vision_thumbnail_long_edge_px


def test_large_photo_derivative_is_downscaled_and_bounded(tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    settings.extracted_images_dir.mkdir(parents=True)
    adapter = PyMuPDFAdapter(settings)
    buffer = io.BytesIO()
    Image.new("RGB", (3200, 2000), (30, 120, 200)).save(buffer, format="JPEG", quality=95)

    derivative = adapter._build_derivatives(
        buffer.getvalue(), "jpg", settings.extracted_images_dir, "abc", 1, 0
    )

    assert derivative is not None
    assert derivative.vision_format == "jpg"
    assert max(derivative.vision_width, derivative.vision_height) <= (
        settings.vision_max_long_edge_px
    )
    assert derivative.vision_bytes <= settings.vision_max_bytes_per_image
    assert Path(derivative.vision_path).is_file()
    with Image.open(derivative.thumb_path) as thumb:
        assert max(thumb.size) <= settings.vision_thumbnail_long_edge_px


def test_visual_table_chunk_contains_traceable_representation(tmp_path: Path) -> None:
    doc = fitz.open()
    page = doc.new_page()
    page.insert_text((72, 72), "Tabla 1: Parametros electricos", fontsize=12)
    page.insert_text((72, 100), "Valores nominales del sistema.", fontsize=10)
    pixmap = fitz.Pixmap(fitz.csRGB, fitz.IRect(0, 0, 20, 20), False)
    pixmap.set_rect(pixmap.irect, (10, 20, 30))
    page.insert_image(fitz.Rect(72, 130, 200, 220), pixmap=pixmap)
    pdf_path = tmp_path / "tabla.pdf"
    doc.save(str(pdf_path))
    doc.close()

    chunks = PyMuPDFAdapter(_settings(tmp_path)).extract_chunks(str(pdf_path))
    visual = next(chunk for chunk in chunks if chunk.is_visual)

    assert visual.metadata["visual_kind"] == "table"
    assert "table_markdown" in visual.metadata
    assert "degradation_reason" in visual.metadata


def test_visual_formula_chunk_contains_structured_metadata(tmp_path: Path) -> None:
    doc = fitz.open()
    page = doc.new_page()
    page.insert_text((72, 72), "Ecuacion 1: Ley de Ohm", fontsize=12)
    page.insert_text((72, 100), "Donde V es voltaje [V] e I es corriente [A].", fontsize=10)
    page.insert_text((72, 120), "V = I * R", fontsize=10)
    pixmap = fitz.Pixmap(fitz.csRGB, fitz.IRect(0, 0, 20, 20), False)
    pixmap.set_rect(pixmap.irect, (10, 20, 30))
    page.insert_image(fitz.Rect(72, 140, 200, 220), pixmap=pixmap)
    pdf_path = tmp_path / "formula.pdf"
    doc.save(str(pdf_path))
    doc.close()

    chunks = PyMuPDFAdapter(_settings(tmp_path)).extract_chunks(str(pdf_path))
    visual = next(chunk for chunk in chunks if chunk.is_visual)

    assert visual.metadata["visual_kind"] == "formula"
    assert "latex" in visual.metadata


def test_chunks_carry_document_page_count_and_visual_geometry(tmp_path: Path) -> None:
    pdf_path = tmp_path / "geometry.pdf"
    _make_pdf(pdf_path, "Geometry")
    settings = _settings(tmp_path)

    chunks = PyMuPDFAdapter(settings).extract_chunks(str(pdf_path))
    visuals = [chunk for chunk in chunks if chunk.is_visual]
    texts = [chunk for chunk in chunks if not chunk.is_visual]

    assert len(visuals) == 1
    visual_metadata = visuals[0].metadata
    assert visual_metadata["document_page_count"] == 1
    assert float(visual_metadata["page_height"]) > 0.0
    assert float(visual_metadata["image_bottom"]) > float(visual_metadata["image_top"])
    assert all(chunk.metadata["document_page_count"] == 1 for chunk in texts)
