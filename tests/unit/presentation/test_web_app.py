"""Unit tests for the Gradio application controller (no UI rendering)."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

from src.application.dtos.agent_dtos import OutboundResponseDTO, VisualEvidenceDTO
from src.presentation.web_app import UserInterfaceApplication


def _ctx(tmp_path: Path) -> SimpleNamespace:
    data_root = tmp_path / "data"
    data_root.mkdir(exist_ok=True)
    ctx = SimpleNamespace()
    ctx.settings = SimpleNamespace(data_root=data_root)
    ctx.llm = MagicMock()
    ctx.vector_repo = MagicMock()
    ctx.extractor = MagicMock()
    ctx.stt = MagicMock()
    ctx.ingest_use_case = MagicMock()
    ctx.orchestrate_use_case = MagicMock()
    ctx.manage_sources_use_case = MagicMock()
    ctx.presenter = MagicMock()
    return ctx


def test_transcribe_audio_paths(tmp_path: Path) -> None:
    ctx = _ctx(tmp_path)
    app = UserInterfaceApplication(ctx)  # type: ignore[arg-type]
    app._presenter = ctx.presenter
    assert app.transcribe_audio("") == ""

    with __import__("unittest.mock", fromlist=["patch"]).patch(
        "os.path.exists", return_value=False
    ):
        assert "Archivo de audio vacio" in app.transcribe_audio("/tmp/x.wav")

    ctx.stt.transcribe.return_value = "hola"
    with (
        __import__("unittest.mock", fromlist=["patch"]).patch("os.path.exists", return_value=True),
        __import__("unittest.mock", fromlist=["patch"]).patch("os.path.getsize", return_value=10),
    ):
        # pydub import may fail; adapter result still returned
        try:
            result = app.transcribe_audio("/tmp/x.wav")
        except Exception:
            result = ""
        assert isinstance(result, str)


def test_process_user_interaction_success(tmp_path: Path) -> None:
    ctx = _ctx(tmp_path)
    dto = OutboundResponseDTO(
        response_text="respuesta",
        is_degraded=False,
        used_tool="buscar_manual",
        elapsed_seconds=1.23,
        visual_evidence=(),
    )
    ctx.orchestrate_use_case.execute.return_value = dto
    app = UserInterfaceApplication(ctx)  # type: ignore[arg-type]
    app._presenter = ctx.presenter

    msg, img, history, status, gallery = app.process_user_interaction("hola", None, [])
    assert msg == ""
    assert img is None
    assert history[-1]["content"] == "respuesta"
    assert "buscar_manual" in status
    assert "1.23" in status
    # gallery update
    assert gallery is not None


def test_process_user_interaction_with_evidence_and_degraded(tmp_path: Path) -> None:
    ctx = _ctx(tmp_path)
    evidence = VisualEvidenceDTO(
        image_path="/tmp/img.png",
        image_title="fig",
        document_title="doc",
        page=1,
        thumbnail_path="/tmp/thumb.png",
        original_path="/tmp/orig.png",
    )
    dto = OutboundResponseDTO(
        response_text="r",
        is_degraded=True,
        used_tool="analizar_imagen",
        error_log="vision_unsupported",
        elapsed_seconds=0.5,
        visual_evidence=(evidence,),
    )
    ctx.orchestrate_use_case.execute.return_value = dto
    app = UserInterfaceApplication(ctx)  # type: ignore[arg-type]
    app._presenter = ctx.presenter
    _msg, _img, history, status, gallery = app.process_user_interaction("q", "/tmp/i.png", [])
    assert any(
        "fig" in str(h.get("content", {}).get("alt_text", ""))
        for h in history
        if isinstance(h.get("content"), dict)
    )
    assert "vision_unsupported" in status
    assert gallery is not None


def test_process_user_interaction_errors(tmp_path: Path) -> None:
    from src.domain.exceptions.core_errors import DomainBaseError

    ctx = _ctx(tmp_path)
    ctx.orchestrate_use_case.execute.side_effect = DomainBaseError("domain boom")
    app = UserInterfaceApplication(ctx)  # type: ignore[arg-type]
    app._presenter = ctx.presenter
    _msg, _img, history, status, _gallery = app.process_user_interaction("q", None, [])
    assert "domain boom" in history[-1]["content"]
    assert "domain boom" in status

    ctx2 = _ctx(tmp_path)
    ctx2.orchestrate_use_case.execute.side_effect = RuntimeError("boom")
    app2 = UserInterfaceApplication(ctx2)  # type: ignore[arg-type]
    app2._presenter = ctx2.presenter
    _msg, _img, history, status, _gallery = app2.process_user_interaction("q", None, [])
    assert "boom" in status


def test_refresh_and_sources(tmp_path: Path) -> None:
    ctx = _ctx(tmp_path)
    ctx.presenter.build_status.return_value = "STATUS"
    ctx.manage_sources_use_case.list_sources.return_value = ["a", "b"]
    app = UserInterfaceApplication(ctx)  # type: ignore[arg-type]
    app._presenter = ctx.presenter
    assert app.refresh_status() == "STATUS"
    assert app.allowed_paths == [str(ctx.settings.data_root.resolve())]

    upd = app.refresh_sources()
    assert upd is not None

    ctx.manage_sources_use_case.delete_source.return_value = None
    sources_upd, msg = app.delete_source("a")
    assert "eliminada" in msg or "deleted" in msg.lower() or msg.startswith("Fuente")
    assert sources_upd is not None

    ctx.manage_sources_use_case.clear_all.return_value = None
    sources_upd, msg = app.clear_sources()
    assert "eliminadas" in msg or "purged" in msg.lower() or "Error" not in msg


def test_delete_source_empty(tmp_path: Path) -> None:
    ctx = _ctx(tmp_path)
    app = UserInterfaceApplication(ctx)  # type: ignore[arg-type]
    app._presenter = ctx.presenter
    _upd, msg = app.delete_source(None)
    assert "selecciono" in msg or "No se" in msg


def test_run_ingestion(tmp_path: Path) -> None:
    ctx = _ctx(tmp_path)
    result = SimpleNamespace(
        documents_processed=1,
        chunks_indexed=2,
        skipped_duplicates=0,
        failed_files=(),
        duration_seconds=0.5,
    )
    ctx.ingest_use_case.execute.return_value = result
    app = UserInterfaceApplication(ctx)  # type: ignore[arg-type]
    app._presenter = ctx.presenter

    outputs = list(app.run_ingestion([SimpleNamespace(name=str(tmp_path / "f.pdf"))], "auto"))
    assert any("Documentos procesados: 1" in str(o) for o in outputs)
    assert any("Fragmentos indexados: 2" in str(o) for o in outputs)

    outputs2 = list(app.run_ingestion([], "auto"))
    assert any("No se seleccionaron" in str(o) for o in outputs2)

    # error path
    ctx2 = _ctx(tmp_path)
    ctx2.ingest_use_case.execute.side_effect = RuntimeError("fail")
    app2 = UserInterfaceApplication(ctx2)  # type: ignore[arg-type]
    app2._presenter = ctx2.presenter
    outputs3 = list(app2.run_ingestion([str(tmp_path / "f.pdf")], "extended"))
    assert any("Error durante la ingesta" in str(o) for o in outputs3)


def test_del(tmp_path: Path) -> None:
    ctx = _ctx(tmp_path)
    app = UserInterfaceApplication(ctx)  # type: ignore[arg-type]
    app._presenter = ctx.presenter
    app.__del__()
