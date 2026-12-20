"""Cadastro guiado de rosto pelo celular (spec docs/superpowers/specs/2026-12-20-cadastro-guiado-rosto-design.md).

- `analisar_quadro`: analisa um quadro ao vivo e diz se o ângulo pedido foi atingido. Não grava nada.
- `concluir_cadastro`: revalida as fotos capturadas, descarta as que parecem de outra pessoa e grava
  o restante como fotos da fonte "upload" com rostos já rotulados (sem passar por /admin/rotular).
"""

from __future__ import annotations

import hashlib
import json
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

import cv2
import numpy as np
from sqlmodel import Session, select

from app.config import Settings
from app.imageio import compute_color_diff, crop_with_margin, encode_jpeg, write_image
from app.models.entities import (
    FonteFotos,
    Foto,
    Pessoa,
    Rosto,
    bytes_to_embedding,
    embedding_to_bytes,
)
from app.services.audit_service import log_audit
from app.services.config_service import increment_gallery_version
from app.sources.upload import process_uploaded_bytes
from app.timeutil import utc_now
from app.vision.face_engine import DetectedFace, FaceEngineProtocol
from app.vision.pose import ALVOS, avaliar_alvo, medir_pose

MIN_FOTOS_ACEITAS = 5
LIMIAR_MESMA_PESSOA = 0.45
MAX_FOTOS = 20

DICAS_QUALIDADE = {
    "tamanho_pequeno": "Aproxime o celular do rosto",
    "baixa_confianca": "Rosto pouco visível: melhore a luz ou o enquadramento",
    "borrado": "Imagem tremida: segure o celular firme",
    "pose_invalida": "Virou demais: volte um pouco",
}


# Com câmera fixa (IP) quem se mexe é a pessoa, não o aparelho.
DICAS_CAMERA_FIXA = {
    "Aproxime o celular do rosto": "Peça para a pessoa chegar mais perto da câmera",
    "Imagem tremida: segure o celular firme": "Imagem borrada: peça para a pessoa ficar parada um instante",
    "Enquadre o rosto da pessoa na moldura": "Peça para a pessoa ficar de frente para a câmera",
}

# Foto enviada ao cadastro a partir de câmera IP: lado maior limitado (cabe no limite de upload).
LADO_MAX_FOTO_CAMERA = 1920


class QuadroInvalidoError(ValueError):
    """Bytes vazios ou que não decodificam como imagem."""


def _decodificar(data: bytes) -> np.ndarray:
    if not data:
        raise QuadroInvalidoError("Quadro vazio.")
    try:
        import io

        from PIL import Image

        with Image.open(io.BytesIO(data)) as img:
            w, h = img.size
            if w <= 0 or h <= 0 or w > 8000 or h > 8000 or (w * h) > 40_000_000:
                raise QuadroInvalidoError("Dimensões da imagem fora do limite permitido.")
    except QuadroInvalidoError:
        raise
    except Exception as exc:
        raise QuadroInvalidoError("O quadro enviado não é uma imagem válida.") from exc
    bgr = cv2.imdecode(np.frombuffer(data, dtype=np.uint8), cv2.IMREAD_COLOR)
    if bgr is None or bgr.size == 0:
        raise QuadroInvalidoError("O quadro enviado não é uma imagem válida.")
    return bgr


def _dica_qualidade(motivos: list[str]) -> str:
    for m in motivos:
        if m in DICAS_QUALIDADE:
            return DICAS_QUALIDADE[m]
    return "Rosto fora do padrão de qualidade"


def analisar_quadro(
    face_engine: FaceEngineProtocol,
    settings: Settings,
    data: bytes,
    alvo: str,
    ref_pitch: Optional[float],
) -> dict[str, Any]:
    return analisar_bgr(face_engine, _decodificar(data), alvo, ref_pitch)


def analisar_bgr(
    face_engine: FaceEngineProtocol,
    bgr: np.ndarray,
    alvo: str,
    ref_pitch: Optional[float],
    camera_fixa: bool = False,
) -> dict[str, Any]:
    """Analisa um quadro já decodificado. `camera_fixa` adapta as dicas para câmera IP."""
    res = _analisar(face_engine, bgr, alvo, ref_pitch)
    if camera_fixa and res.get("dica"):
        res["dica"] = DICAS_CAMERA_FIXA.get(res["dica"], res["dica"])
    return res


def foto_de_camera_para_cadastro(bgr: np.ndarray) -> bytes:
    """JPEG do quadro da câmera IP para guardar como foto do cadastro (lado maior ≤ 1920 px)."""
    h, w = bgr.shape[:2]
    escala = min(1.0, LADO_MAX_FOTO_CAMERA / float(max(h, w)))
    if escala < 1.0:
        bgr = cv2.resize(bgr, (int(round(w * escala)), int(round(h * escala))), interpolation=cv2.INTER_AREA)
    return encode_jpeg(bgr, quality=90)


def _analisar(
    face_engine: FaceEngineProtocol,
    bgr: np.ndarray,
    alvo: str,
    ref_pitch: Optional[float],
) -> dict[str, Any]:
    if alvo not in ALVOS:
        raise ValueError(f"Ângulo desconhecido: {alvo!r}.")
    h, w = bgr.shape[:2]
    faces = face_engine.detect_faces(bgr, mode="dia")

    res: dict[str, Any] = {
        "largura": w,
        "altura": h,
        "rostos": len(faces),
        "bbox": None,
        "yaw_ratio": None,
        "pitch_ratio": None,
        "valido": False,
        "motivos": [],
        "capturavel": False,
        "dica": None,
    }
    if not faces:
        res["dica"] = "Enquadre o rosto da pessoa na moldura"
        return res

    principal = max(faces, key=lambda f: (f.bbox[2] - f.bbox[0]) * (f.bbox[3] - f.bbox[1]))
    x1, y1, x2, y2 = principal.bbox
    yaw, pitch = medir_pose(principal.kps)
    res.update(
        bbox=[max(0.0, x1 / w), max(0.0, y1 / h), min(1.0, x2 / w), min(1.0, y2 / h)],
        yaw_ratio=round(yaw, 3),
        pitch_ratio=round(pitch, 3),
        valido=bool(principal.is_valid),
        motivos=list(principal.invalid_reasons),
    )

    if len(faces) > 1:
        res["dica"] = "Só a pessoa deve aparecer no quadro"
        return res
    atingiu, dica_pose = avaliar_alvo(alvo, yaw, pitch, ref_pitch)
    if not atingiu:
        res["dica"] = dica_pose
        return res
    if not principal.is_valid:
        res["dica"] = _dica_qualidade(principal.invalid_reasons)
        return res
    res["capturavel"] = True
    return res


def _unit(v: np.ndarray) -> np.ndarray:
    n = float(np.linalg.norm(v))
    return v / n if n > 0 else v


def preparar_fotos_cadastro(
    settings: Settings,
    face_engine: FaceEngineProtocol,
    fotos: list[tuple[str, bytes]],
) -> tuple[
    list[tuple[int, str, bytes, np.ndarray, str, DetectedFace]],
    list[dict[str, Any]],
    Optional[np.ndarray],
    str,
]:
    """Executa decodificação e inferência ONNX fora da transação SQLite (O-02)."""
    if len(fotos) > MAX_FOTOS:
        raise ValueError(f"Máximo de {MAX_FOTOS} fotos por cadastro.")

    descartadas: list[dict[str, Any]] = []
    candidatas: list[tuple[int, str, bytes, np.ndarray, str, DetectedFace]] = []
    for idx, (angulo, data) in enumerate(fotos):
        try:
            bgr = _decodificar(data)
        except QuadroInvalidoError as exc:
            descartadas.append({"indice": idx, "angulo": angulo, "motivo": str(exc)})
            continue
        modo = "noite" if compute_color_diff(bgr) < settings.ir_color_diff_max else "dia"
        faces = face_engine.detect_faces(bgr, mode=modo, extract_gray_embedding=True)
        if len(faces) != 1:
            motivo = "nenhum rosto" if not faces else "mais de um rosto na foto"
            descartadas.append({"indice": idx, "angulo": angulo, "motivo": motivo})
            continue
        if not faces[0].is_valid:
            descartadas.append(
                {"indice": idx, "angulo": angulo, "motivo": _dica_qualidade(faces[0].invalid_reasons)}
            )
            continue
        candidatas.append((idx, angulo, data, bgr, modo, faces[0]))

    aceitas = candidatas
    ref: Optional[np.ndarray] = None
    if candidatas:
        base = [c for c in candidatas if c[1] == "frente"] or candidatas
        ref = _unit(np.mean([_unit(c[5].embedding) for c in base], axis=0))
        aceitas = []
        for c in candidatas:
            sim = float(np.dot(_unit(c[5].embedding), ref))
            if sim < LIMIAR_MESMA_PESSOA:
                descartadas.append(
                    {"indice": c[0], "angulo": c[1], "motivo": f"parece outra pessoa (similaridade {sim:.2f})"}
                )
            else:
                aceitas.append(c)

    descartadas.sort(key=lambda d: d["indice"])
    return aceitas, descartadas, ref, face_engine.model_name


def concluir_cadastro(
    session: Session,
    settings: Settings,
    face_engine: Optional[FaceEngineProtocol],
    pessoa_id: int,
    admin_id: Optional[int],
    fotos: list[tuple[str, bytes]],
    preparadas: Optional[
        tuple[
            list[tuple[int, str, bytes, np.ndarray, str, DetectedFace]],
            list[dict[str, Any]],
            Optional[np.ndarray],
            str,
        ]
    ] = None,
) -> dict[str, Any]:
    """Grava as fotos aprovadas com rostos rotulados. Lança LookupError se a pessoa não existe."""
    pessoa = session.get(Pessoa, pessoa_id)
    if pessoa is None or not pessoa.ativo:
        raise LookupError("Pessoa não encontrada.")
    if len(fotos) > MAX_FOTOS:
        raise ValueError(f"Máximo de {MAX_FOTOS} fotos por cadastro.")

    if preparadas is None:
        assert face_engine is not None
        aceitas, descartadas, ref, model_name = preparar_fotos_cadastro(settings, face_engine, fotos)
    else:
        aceitas, descartadas, ref, model_name = preparadas

    if len(aceitas) < MIN_FOTOS_ACEITAS:
        return {"ok": False, "aceitas": 0, "descartadas": descartadas, "minimo": MIN_FOTOS_ACEITAS}

    # Compara o lote com o centroide existente da própria pessoa e com os demais moradores ativos.
    if ref is not None:
        existing_rows = session.exec(
            select(Rosto.pessoa_id, Pessoa.nome, Rosto.embedding)
            .join(Pessoa, Rosto.pessoa_id == Pessoa.id)
            .where(
                Rosto.status == "rotulado",
                Pessoa.ativo.is_(True),
                Rosto.embedding_model == model_name,
            )
        ).all()
        by_pid: dict[int, list[np.ndarray]] = {}
        names_by_pid: dict[int, str] = {}
        for pid_row, pname_row, blob in existing_rows:
            if pid_row is None:
                continue
            by_pid.setdefault(int(pid_row), []).append(_unit(bytes_to_embedding(blob)))
            names_by_pid[int(pid_row)] = pname_row

        if pessoa_id in by_pid:
            own_centroid = _unit(np.mean(by_pid[pessoa_id], axis=0))
            if float(np.dot(ref, own_centroid)) < LIMIAR_MESMA_PESSOA:
                return {
                    "ok": False,
                    "aceitas": 0,
                    "descartadas": descartadas,
                    "minimo": MIN_FOTOS_ACEITAS,
                    "erro": "O rosto capturado não corresponde aos rostos já cadastrados para esta pessoa.",
                }

        for other_pid, embs in by_pid.items():
            if other_pid == pessoa_id:
                continue
            other_centroid = _unit(np.mean(embs, axis=0))
            if float(np.dot(ref, other_centroid)) >= LIMIAR_MESMA_PESSOA:
                return {
                    "ok": False,
                    "aceitas": 0,
                    "descartadas": descartadas,
                    "minimo": MIN_FOTOS_ACEITAS,
                    "erro": f"O rosto capturado parece pertencer a outra pessoa cadastrada ({names_by_pid[other_pid]}).",
                }

    fonte = session.exec(select(FonteFotos).where(FonteFotos.tipo == "upload")).first()
    if fonte is None:
        raise RuntimeError("Fonte padrão de upload não encontrada.")

    nomes = [f"cadastro_{c[0]:02d}.jpg" for c in aceitas]
    salvo = process_uploaded_bytes(
        [(n, c[2]) for n, c in zip(nomes, aceitas)], settings, session,
        min_accepted=MIN_FOTOS_ACEITAS,
    )
    caminho_por_nome = dict(zip(salvo["accepted_names"], salvo["accepted_paths"]))
    rejeitadas = {item["arquivo"]: item["motivo"] for item in salvo["rejected"]}
    valid_names = set(salvo["valid_names"])
    for nome, c in zip(nomes, aceitas):
        if nome not in valid_names:
            descartadas.append({
                "indice": c[0], "angulo": c[1], "motivo": rejeitadas.get(nome, "foto repetida")
            })
    if len(caminho_por_nome) < MIN_FOTOS_ACEITAS:
        descartadas.sort(key=lambda d: d["indice"])
        return {"ok": False, "aceitas": 0, "descartadas": descartadas, "minimo": MIN_FOTOS_ACEITAS}

    # Mesmo id_externo que LocalPhotoSource gera, para a próxima sincronização reconhecer as fotos.
    raiz = Path(fonte.caminho_local or settings.uploads_dir).resolve()
    agora = utc_now()
    gravadas = 0
    for nome, (idx, angulo, data, bgr, modo, face) in zip(nomes, aceitas):
        salvo_em = caminho_por_nome.get(nome)
        if salvo_em is None:
            continue
        caminho = Path(salvo_em).resolve()
        st = caminho.stat()
        rel_pai = caminho.parent.relative_to(raiz).as_posix()
        foto = Foto(
            fonte_id=fonte.id,
            id_externo=caminho.relative_to(raiz).as_posix(),
            nome_arquivo=caminho.name,
            caminho_relativo="" if rel_pai == "." else rel_pai,
            sha256=hashlib.sha256(data).hexdigest(),
            tamanho_bytes=st.st_size,
            modificado_em=datetime.fromtimestamp(st.st_mtime, tz=timezone.utc),
            modo=modo,
            status="ok",
            sincronizada_em=agora,
        )
        session.add(foto)
        session.flush()

        rosto_uuid = str(uuid.uuid4())
        recorte = settings.faces_dir / f"{rosto_uuid}.jpg"
        write_image(recorte, crop_with_margin(bgr, face.bbox, margin=0.20), quality=90)
        emb_cinza = face.embedding_cinza if face.embedding_cinza is not None else face.embedding
        session.add(
            Rosto(
                uuid=rosto_uuid,
                origem="fonte",
                foto_id=foto.id,
                bbox=json.dumps([round(float(v), 2) for v in face.bbox]),
                recorte_path=str(recorte),
                embedding=embedding_to_bytes(face.embedding),
                embedding_model=model_name,
                embedding_cinza=embedding_to_bytes(emb_cinza),
                modo=modo,
                preprocessamento="clahe" if settings.night_clahe else "",
                det_score=float(face.det_score),
                quality_score=float(face.quality_score),
                pessoa_id=pessoa.id,
                pessoa_sugerida_id=pessoa.id,
                origem_sugestao="envio",
                status="rotulado",
                rotulado_por=admin_id,
                rotulado_em=agora,
                criado_em=agora,
            )
        )
        gravadas += 1

    increment_gallery_version(session)
    log_audit(
        session,
        acao="cadastro_guiado",
        usuario_id=admin_id,
        detalhe={"pessoa_id": pessoa.id, "aceitas": gravadas, "descartadas": len(descartadas)},
    )
    session.commit()
    descartadas.sort(key=lambda d: d["indice"])
    return {"ok": True, "aceitas": gravadas, "descartadas": descartadas, "minimo": MIN_FOTOS_ACEITAS}
