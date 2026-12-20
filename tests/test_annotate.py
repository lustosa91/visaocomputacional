"""Desenho das anotações: elipse em volta do rosto e rótulo legível em qualquer resolução."""

from __future__ import annotations

import numpy as np

from app.vision.annotate import draw_annotations
from app.vision.tracker import FrameAnnotation

VERDE = (46, 204, 113)


def _pixels_da_cor(img: np.ndarray, cor) -> int:
    return int(np.all(img == np.array(cor, dtype=np.uint8), axis=2).sum())


def test_elipse_e_rotulo_escalam_com_a_resolucao():
    contagens = []
    for w, h in ((640, 360), (2560, 1440)):
        frame = np.zeros((h, w, 3), dtype=np.uint8)
        s = w / 640
        ann = FrameAnnotation(bbox=[250 * s, 100 * s, 350 * s, 220 * s], label="Henrique", score=0.78, recognized=True)
        out = draw_annotations(frame, [ann])
        assert out.shape == frame.shape and not np.shares_memory(out, frame)
        # o centro do rosto não é pintado (é contorno, não caixa cheia)
        assert tuple(out[int(160 * s), int(300 * s)]) == (0, 0, 0)
        contagens.append(_pixels_da_cor(out, VERDE) / (w * h))
    # proporção de tinta parecida nas duas resoluções: o desenho acompanha o tamanho do quadro
    assert contagens[1] > 0.6 * contagens[0]


def test_rosto_no_topo_e_na_borda_nao_quebra():
    frame = np.zeros((360, 640, 3), dtype=np.uint8)
    anns = [
        FrameAnnotation(bbox=[0, 0, 80, 90], label="Desconhecido", score=0.0, recognized=False),
        FrameAnnotation(bbox=[600, 300, 660, 380], label="Henrique", score=0.9, recognized=True),
    ]
    out = draw_annotations(frame, anns, mode="noite")
    assert out.any()


def test_miniatura_ao_vivo_nao_corta_o_quadro(app_client):
    """Rótulo e selo ficam nas bordas do quadro: a miniatura não pode usar object-fit: cover."""
    client, _, _ = app_client
    client.cookies.clear()
    r = client.post(
        "/api/auth/login", json={"email": "admin@casa.local", "senha": "SenhaForte123!", "lembrar": False}
    )
    assert r.status_code == 200
    css = client.get("/static/css/app.css").text
    bloco = css.split(".camera-preview-img", 1)[1].split("}", 1)[0]
    assert "object-fit: contain" in bloco


def test_estaticos_com_versao_para_nao_ficar_em_cache(app_client):
    client, _, _ = app_client
    client.cookies.clear()
    r = client.post(
        "/api/auth/login", json={"email": "admin@casa.local", "senha": "SenhaForte123!", "lembrar": False}
    )
    assert r.status_code == 200
    html = client.get("/").text
    assert '/static/css/app.css?v=' in html and '/static/js/app.js?v=' in html
    assert '/static/js/camera-grid.js?v=' in html
    assert 'href="/static/css/app.css"' not in html
