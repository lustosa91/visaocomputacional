"""Pose da cabeça a partir dos 5 pontos do InsightFace, para o cadastro guiado.

Os quadros vêm crus do `getUserMedia` (nunca espelhados, mesmo na câmera frontal; só a prévia
na tela é espelhada). Por isso a DIREITA da pessoa aparece sempre no lado esquerdo da imagem:
quando ela vira para a direita dela, o nariz se aproxima do olho da esquerda da imagem e o
`yaw_ratio` diminui.

As faixas ficam dentro do filtro de qualidade (yaw_ratio 0,25–0,75, `Settings.yaw_ratio_*`)
para que toda captura seja aproveitada pela galeria. Valores iniciais: calibrar em teste real.
"""

from __future__ import annotations

from typing import Optional, Sequence

ALVOS = ("frente", "direita", "esquerda", "cima", "baixo")

YAW_FRENTE = (0.42, 0.58)
YAW_DIREITA = (0.27, 0.37)  # direita da pessoa = nariz para o lado esquerdo da imagem
YAW_ESQUERDA = (0.63, 0.73)
PITCH_REF_PADRAO = 0.55
PITCH_DELTA = 0.10


def medir_pose(kps: Sequence[Sequence[float]]) -> tuple[float, float]:
    """Retorna (yaw_ratio, pitch_ratio).

    yaw_ratio = (nariz.x − olho_esq.x) / (olho_dir.x − olho_esq.x)  (0,5 = de frente)
    pitch_ratio = (nariz.y − média_olhos.y) / (média_boca.y − média_olhos.y)
    (menor = queixo levantado; maior = queixo abaixado).
    """
    (lx, ly), (rx, ry), (nx, ny), (mlx, mly), (mrx, mry) = [(float(p[0]), float(p[1])) for p in kps[:5]]
    den_yaw = rx - lx
    yaw = (nx - lx) / den_yaw if den_yaw > 0 else 0.0
    olhos_y = (ly + ry) / 2.0
    den_pitch = (mly + mry) / 2.0 - olhos_y
    pitch = (ny - olhos_y) / den_pitch if den_pitch > 0 else 0.0
    return float(yaw), float(pitch)


def _dentro(v: float, faixa: tuple[float, float]) -> bool:
    return faixa[0] <= v <= faixa[1]


def avaliar_alvo(
    alvo: str,
    yaw: float,
    pitch: float,
    ref_pitch: Optional[float],
) -> tuple[bool, Optional[str]]:
    """(atingiu, dica). A dica fala com o admin, que repassa à pessoa."""
    if alvo not in ALVOS:
        raise ValueError(f"Ângulo desconhecido: {alvo!r}.")

    if alvo == "frente":
        if _dentro(yaw, YAW_FRENTE):
            return True, None
        return False, "Peça para olhar direto para o celular"

    if alvo in ("direita", "esquerda"):
        faixa = YAW_DIREITA if alvo == "direita" else YAW_ESQUERDA
        if _dentro(yaw, faixa):
            return True, None
        lado_certo = yaw < 0.5 if alvo == "direita" else yaw > 0.5
        if not lado_certo:
            return False, f"Vire para o outro lado: a {alvo.upper()} dela"
        # ainda entre o centro e a faixa → "mais"; além da faixa → "demais"
        pouco = yaw > faixa[1] if alvo == "direita" else yaw < faixa[0]
        if pouco:
            return False, f"Vire um pouco mais para a {alvo}"
        return False, "Virou demais: volte um pouco"

    # cima / baixo: exige o rosto de frente no eixo horizontal
    if not _dentro(yaw, YAW_FRENTE):
        return False, "Mantenha o rosto de frente, só mexendo o queixo"
    ref = PITCH_REF_PADRAO if ref_pitch is None else float(ref_pitch)
    if alvo == "cima":
        if pitch <= ref - PITCH_DELTA:
            return True, None
        return False, "Levante um pouco mais o queixo"
    if pitch >= ref + PITCH_DELTA:
        return True, None
    return False, "Abaixe um pouco mais o queixo"
