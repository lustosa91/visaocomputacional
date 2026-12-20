"""Resiliência do worker de inferência, da captura e da validação de agendas (revisão, ordem 1)."""

from __future__ import annotations

import threading
import time
from types import SimpleNamespace

import numpy as np
import pytest
from pydantic import ValidationError

from app.db.session import get_engine
from app.inference.worker import InferenceWorker
from app.models.schemas import CameraPayload, CameraUpdatePayload
from app.timeutil import is_within_alert_schedule
from tests.conftest import FakeFaceEngine


class _MascaraSemZona:
    def contains_bbox_center(self, bbox, w, h) -> bool:  # noqa: ANN001
        return True


class _CapFalsa:
    """Captura mínima compatível com o que o worker consome."""

    camera_id = 1
    camera_name = "Falsa"
    analisar_rostos = True
    analise_fps = 10.0
    agenda_alertas = None
    alertas_ativos = True
    _zone_mask = _MascaraSemZona()

    def __init__(self) -> None:
        self.analises = 0

    def get_latest_for_inference(self):
        return np.zeros((200, 200, 3), dtype=np.uint8), time.monotonic(), "dia", True

    def set_annotations(self, anns, ts) -> None:  # noqa: ANN001
        self.analises += 1


class _EngineQueFalhaUmaVez(FakeFaceEngine):
    def __init__(self) -> None:
        super().__init__()
        self.chamadas = 0

    def detect_faces(self, bgr, mode="dia", extract_gray_embedding=False):  # noqa: ANN001
        self.chamadas += 1
        if self.chamadas == 1:
            raise RuntimeError("erro simulado do ONNX")
        return super().detect_faces(bgr, mode, extract_gray_embedding)


def _esperar(cond, timeout=5.0) -> bool:  # noqa: ANN001
    fim = time.monotonic() + timeout
    while time.monotonic() < fim:
        if cond():
            return True
        time.sleep(0.02)
    return False


def test_erro_na_deteccao_nao_derruba_o_worker(temp_settings):
    cap = _CapFalsa()
    engine_falso = _EngineQueFalhaUmaVez()
    worker = InferenceWorker(
        temp_settings,
        get_engine(temp_settings),
        get_captures=lambda: {1: cap},  # type: ignore[dict-item]
        face_engine_factory=lambda _s: engine_falso,
    )
    worker.start()
    try:
        assert _esperar(lambda: cap.analises >= 2), "worker parou de analisar após a exceção"
        assert worker.is_alive()
        assert worker.ultimo_erro and "RuntimeError" in worker.ultimo_erro
    finally:
        worker.stop()
        worker.join(timeout=5)


def test_falha_ao_iniciar_engine_tenta_de_novo(temp_settings):
    tentativas = {"n": 0}

    def fabrica(_s):  # noqa: ANN001
        tentativas["n"] += 1
        if tentativas["n"] == 1:
            raise RuntimeError("modelo ainda indisponível")
        return FakeFaceEngine()

    cap = _CapFalsa()
    worker = InferenceWorker(
        temp_settings,
        get_engine(temp_settings),
        lambda: {1: cap},  # type: ignore[dict-item]
        face_engine_factory=fabrica,
    )
    worker.start()
    try:
        assert _esperar(lambda: cap.analises >= 1, timeout=10.0)
        assert worker.reinicios >= 1
    finally:
        worker.stop()
        worker.join(timeout=5)


def test_agenda_invalida_por_camera_e_rejeitada_no_schema():
    with pytest.raises(ValidationError):
        CameraUpdatePayload(agenda_alertas="22-06")
    with pytest.raises(ValidationError):
        CameraUpdatePayload(agenda_alertas="22:00 às 06:00")
    ok = CameraUpdatePayload(agenda_alertas="22:00-06:00, 12:00-13:00")
    assert ok.agenda_alertas == "22:00-06:00, 12:00-13:00"
    # vazio e None continuam permitidos (= 24 h)
    assert CameraUpdatePayload(agenda_alertas="").agenda_alertas == ""
    assert CameraUpdatePayload().agenda_alertas is None
    with pytest.raises(ValidationError):
        CameraPayload(nome="X", driver="rtsp_template", host="192.168.1.5", agenda_alertas="22-06")


def test_agenda_corrompida_no_banco_nao_levanta_excecao():
    # Dado antigo/corrompido: deve alertar sempre, em vez de lançar ValueError.
    assert is_within_alert_schedule("22-06") is True
    assert is_within_alert_schedule("abc") is True


def test_captura_reinicia_apos_excecao_inesperada():
    from app.cameras.capture import CameraCaptureThread

    chamadas = {"n": 0}
    parar = threading.Event()

    def run_loop_falso() -> None:
        chamadas["n"] += 1
        if chamadas["n"] == 1:
            raise RuntimeError("callback quebrou")
        parar.set()

    falsa = SimpleNamespace(
        _stop_event=threading.Event(),
        _consecutive_failures=0,
        camera_id=1,
        camera_name="X",
        _run_loop=run_loop_falso,
    )
    t = threading.Thread(target=CameraCaptureThread.run, args=(falsa,), daemon=True)
    t.start()
    assert parar.wait(timeout=10.0), "a captura não foi reiniciada após a exceção"
    t.join(timeout=5)
    assert chamadas["n"] == 2
    assert falsa._consecutive_failures == 1


class _CapQuadroParado(_CapFalsa):
    """Câmera 'travada': devolve sempre o mesmo quadro, com o mesmo timestamp."""

    def __init__(self, idade_s: float = 0.0) -> None:
        super().__init__()
        self._ts = time.monotonic() - idade_s

    def get_latest_for_inference(self):
        return np.zeros((200, 200, 3), dtype=np.uint8), self._ts, "dia", True


def test_mesmo_quadro_nao_e_analisado_duas_vezes(temp_settings):
    cap = _CapQuadroParado()
    worker = InferenceWorker(
        temp_settings,
        get_engine(temp_settings),
        get_captures=lambda: {1: cap},  # type: ignore[dict-item]
        face_engine_factory=lambda _s: FakeFaceEngine(),
    )
    worker.start()
    try:
        assert _esperar(lambda: cap.analises >= 1)
        time.sleep(0.5)  # daria vários ciclos a 10 fps se repetisse o quadro
        assert cap.analises == 1
    finally:
        worker.stop()
        worker.join(timeout=5)


def test_quadro_velho_nao_e_analisado(temp_settings):
    cap = _CapQuadroParado(idade_s=30.0)
    worker = InferenceWorker(
        temp_settings,
        get_engine(temp_settings),
        get_captures=lambda: {1: cap},  # type: ignore[dict-item]
        face_engine_factory=lambda _s: FakeFaceEngine(),
    )
    worker.start()
    try:
        time.sleep(0.6)
        assert cap.analises == 0
    finally:
        worker.stop()
        worker.join(timeout=5)


def test_telegram_tenta_novamente_ate_entregar(temp_settings, monkeypatch):
    import asyncio

    from app.alerts.telegram import TelegramNotifier

    resultados = [False, False, True]
    chamadas = []

    async def uma_vez(self, payload):  # noqa: ANN001
        chamadas.append(1)
        return resultados[len(chamadas) - 1]

    async def sem_espera(_s):  # noqa: ANN001
        return None

    monkeypatch.setattr(TelegramNotifier, "_send_unknown_event_once", uma_vez)
    monkeypatch.setattr("app.alerts.telegram.asyncio.sleep", sem_espera)

    ok = asyncio.run(TelegramNotifier(temp_settings).send_unknown_event({"id": 1}))
    assert ok is True and len(chamadas) == 3


def test_telegram_desiste_apos_tentativas(temp_settings, monkeypatch):
    import asyncio

    from app.alerts.telegram import TelegramNotifier

    chamadas = []

    async def falha(self, payload):  # noqa: ANN001
        chamadas.append(1)
        return False

    async def sem_espera(_s):  # noqa: ANN001
        return None

    monkeypatch.setattr(TelegramNotifier, "_send_unknown_event_once", falha)
    monkeypatch.setattr("app.alerts.telegram.asyncio.sleep", sem_espera)
    assert asyncio.run(TelegramNotifier(temp_settings).send_unknown_event({"id": 1})) is False
    assert len(chamadas) == 3


def test_telegram_envia_foto_do_quadro_e_o_rosto(temp_settings, tmp_path):
    import asyncio

    import httpx

    from app.alerts.telegram import TelegramNotifier

    snap = tmp_path / "snap.jpg"
    rosto = tmp_path / "rosto.jpg"
    snap.write_bytes(b"\xff\xd8snap")
    rosto.write_bytes(b"\xff\xd8rosto")
    s = temp_settings.model_copy(update={"telegram_bot_token": "T", "telegram_chat_id": "1"})
    chamadas: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        chamadas.append(request.url.path.rsplit("/", 1)[-1])
        return httpx.Response(200, json={"ok": True})

    transporte = httpx.MockTransport(handler)
    real = httpx.AsyncClient

    class Cliente(real):  # type: ignore[misc, valid-type]
        def __init__(self, *a, **k):  # noqa: ANN002, ANN003
            super().__init__(*a, transport=transporte, **k)

    import app.alerts.telegram as tg

    original = tg.httpx.AsyncClient
    tg.httpx.AsyncClient = Cliente  # type: ignore[misc]
    try:
        ok = asyncio.run(
            TelegramNotifier(s).send_unknown_event(
                {"id": 1, "snapshot_path": str(snap), "recorte_path": str(rosto)}
            )
        )
    finally:
        tg.httpx.AsyncClient = original  # type: ignore[misc]
    assert ok is True
    assert chamadas == ["sendPhoto", "sendPhoto"]
