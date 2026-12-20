"""Realce clássico do recorte do rosto enviado no alerta do Telegram (sem IA generativa)."""

from __future__ import annotations

import asyncio

import cv2
import httpx
import numpy as np

from app.imageio import write_image
from app.vision.realce import LADO_MAIOR_ALVO, realcar_rosto, recorte_realcado_jpeg


def _rosto_pequeno(h=120, w=90) -> np.ndarray:
    rng = np.random.default_rng(0)
    img = np.full((h, w, 3), 110, np.uint8)
    cv2.circle(img, (w // 2, h // 2), min(h, w) // 3, (150, 170, 200), -1)
    return cv2.add(img, rng.integers(0, 20, img.shape, dtype=np.uint8))


def test_amplia_ate_o_alvo_no_maximo_4x_e_nao_altera_original():
    pequeno = _rosto_pequeno(120, 90)
    copia = pequeno.copy()
    out = realcar_rosto(pequeno)
    assert out.shape[:2] == (480, 360)  # 120*4: limitado a 4x
    assert np.array_equal(pequeno, copia)

    medio = _rosto_pequeno(400, 300)
    assert max(realcar_rosto(medio).shape[:2]) == LADO_MAIOR_ALVO

    grande = _rosto_pequeno(900, 500)
    assert realcar_rosto(grande).shape[:2] == (900, 500)  # nunca reduz


def test_realce_aumenta_nitidez():
    img = cv2.GaussianBlur(_rosto_pequeno(300, 240), (0, 0), 2)
    out = realcar_rosto(img)
    nitidez = lambda x: cv2.Laplacian(cv2.cvtColor(x, cv2.COLOR_BGR2GRAY), cv2.CV_64F).var()  # noqa: E731
    base = cv2.resize(img, out.shape[1::-1], interpolation=cv2.INTER_LANCZOS4)
    assert nitidez(out) > nitidez(base)


def test_arquivo_invalido_devolve_none(tmp_path):
    ruim = tmp_path / "ruim.jpg"
    ruim.write_bytes(b"nao e imagem")
    assert recorte_realcado_jpeg(ruim) is None


def _enviar(settings, snap, rosto):
    from app.alerts import telegram as tg

    enviados: list[tuple[str, bytes]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        corpo = request.read()
        enviados.append((request.url.path.rsplit("/", 1)[-1], corpo))
        return httpx.Response(200, json={"ok": True})

    transporte = httpx.MockTransport(handler)
    real = httpx.AsyncClient

    class Cliente(real):  # type: ignore[misc, valid-type]
        def __init__(self, *a, **k):  # noqa: ANN002, ANN003
            super().__init__(*a, transport=transporte, **k)

    original = tg.httpx.AsyncClient
    tg.httpx.AsyncClient = Cliente  # type: ignore[misc]
    try:
        ok = asyncio.run(
            tg.TelegramNotifier(settings).send_unknown_event(
                {"id": 1, "snapshot_path": str(snap), "recorte_path": str(rosto)}
            )
        )
    finally:
        tg.httpx.AsyncClient = original  # type: ignore[misc]
    return ok, enviados


def test_telegram_envia_rosto_realcado_e_mantem_arquivo(temp_settings, tmp_path):
    snap = tmp_path / "snap.jpg"
    rosto = tmp_path / "rosto.jpg"
    write_image(snap, np.zeros((360, 640, 3), np.uint8))
    write_image(rosto, _rosto_pequeno(120, 90))
    antes = rosto.read_bytes()
    s = temp_settings.model_copy(update={"telegram_bot_token": "T", "telegram_chat_id": "1"})

    ok, enviados = _enviar(s, snap, rosto)
    assert ok is True
    assert [m for m, _ in enviados] == ["sendPhoto", "sendPhoto"]
    corpo_rosto = enviados[1][1]
    assert "ampliado e realçado".encode() in corpo_rosto
    inicio = corpo_rosto.index(b"\xff\xd8")
    img = cv2.imdecode(np.frombuffer(corpo_rosto[inicio:], np.uint8), cv2.IMREAD_COLOR)
    assert img is not None and img.shape[:2] == (480, 360)
    assert rosto.read_bytes() == antes  # o recorte do evento fica como a câmera captou


def test_telegram_manda_original_se_realce_falhar(temp_settings, tmp_path):
    snap = tmp_path / "snap.jpg"
    rosto = tmp_path / "rosto.jpg"
    snap.write_bytes(b"\xff\xd8snap")
    rosto.write_bytes(b"\xff\xd8rosto-original")
    s = temp_settings.model_copy(update={"telegram_bot_token": "T", "telegram_chat_id": "1"})
    ok, enviados = _enviar(s, snap, rosto)
    assert ok is True and len(enviados) == 2
    assert b"rosto-original" in enviados[1][1]
    assert "ampliado e realçado".encode() not in enviados[1][1]


def _std_lum(img: np.ndarray) -> float:
    return float(cv2.cvtColor(img, cv2.COLOR_BGR2LAB)[:, :, 0].std())


def test_nao_aumenta_contraste_de_imagem_ja_contrastada():
    forte = np.full((300, 240, 3), 40, np.uint8)
    forte[:, 120:] = 210
    cv2.circle(forte, (120, 150), 70, (90, 120, 170), -1)
    forte = cv2.GaussianBlur(forte, (0, 0), 3)
    assert _std_lum(forte) >= 40
    out = realcar_rosto(forte)
    base = cv2.resize(forte, out.shape[1::-1], interpolation=cv2.INTER_LANCZOS4)
    assert _std_lum(out) <= _std_lum(base) * 1.08  # só a nitidez suave mexe


def test_corrige_contraste_de_imagem_apagada():
    escura = (_rosto_pequeno(200, 160) // 4 + 20).astype(np.uint8)
    assert _std_lum(escura) < 40
    out = realcar_rosto(escura)
    base = cv2.resize(escura, out.shape[1::-1], interpolation=cv2.INTER_LANCZOS4)
    assert _std_lum(out) > _std_lum(base)
