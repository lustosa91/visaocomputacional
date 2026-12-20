"""Cálculo puro NumPy de métricas de reconhecimento facial (§7A.2–7A.5)."""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any

import numpy as np

MIN_SUGGESTED_THRESHOLD = 0.35
MIN_IMPOSTOR_QUERIES = 30


@dataclass
class EvalFaceSample:
    rosto_id: int
    pessoa_id: int
    pessoa_nome: str
    embedding: np.ndarray  # normalizado L2 (512,)


def wilson_ci(successes: int, total: int, z: float = 1.959963984540054) -> tuple[float, float] | None:
    """Calcula intervalo de confiança de Wilson (95%)."""
    if total <= 0:
        return None
    p = successes / total
    denom = 1.0 + (z * z) / total
    center = (p + (z * z) / (2.0 * total)) / denom
    margin = (z * math.sqrt((p * (1.0 - p) + (z * z) / (4.0 * total)) / total)) / denom
    return max(0.0, center - margin), min(1.0, center + margin)


def group_near_duplicates(embeddings: np.ndarray, threshold: float = 0.95) -> list[int]:
    """Agrupa embeddings da mesma pessoa com similaridade >= 0,95 em componentes conexos (§7A.2)."""
    n = embeddings.shape[0]
    if n == 0:
        return []
    if n == 1:
        return [0]

    sim = embeddings @ embeddings.T
    adj = sim >= threshold
    group_ids = [-1] * n
    current_group = 0

    for i in range(n):
        if group_ids[i] != -1:
            continue
        stack = [i]
        group_ids[i] = current_group
        while stack:
            u = stack.pop()
            neighbors = np.where(adj[u])[0]
            for v in neighbors:
                vi = int(v)
                if group_ids[vi] == -1:
                    group_ids[vi] = current_group
                    stack.append(vi)
        current_group += 1

    return group_ids


def _format_pct(val: float | None) -> str:
    if val is None:
        return "—"
    return f"{val * 100:.1f}%"


def evaluate_embeddings(
    samples: list[EvalFaceSample],
    real_impostor_embeddings: list[np.ndarray],
    limiar_atual: float,
    target_far: float = 0.01,
    min_faces_per_person: int = 5,
    near_dup_threshold: float = 0.95,
    gallery_extra_samples: list[EvalFaceSample] | None = None,
    min_impostor_queries: int = MIN_IMPOSTOR_QUERIES,
) -> dict[str, Any]:
    """Executa avaliação completa leave-one-out, pessoa ausente, impostores e varredura de limiar."""
    # Agrupar por pessoa
    by_person: dict[int, list[EvalFaceSample]] = {}
    person_names: dict[int, str] = {}
    for s in samples:
        by_person.setdefault(s.pessoa_id, []).append(s)
        person_names[s.pessoa_id] = s.pessoa_nome

    extra_by_person: dict[int, list[EvalFaceSample]] = {}
    for s in gallery_extra_samples or []:
        extra_by_person.setdefault(s.pessoa_id, []).append(s)
        person_names.setdefault(s.pessoa_id, s.pessoa_nome)

    eligible_pids = sorted(pid for pid, lst in by_person.items() if len(lst) >= min_faces_per_person)
    insufficient_people = [
        {
            "pessoa_id": pid,
            "nome": person_names[pid],
            "total_rostos": len(lst),
            "motivo": f"Menos de {min_faces_per_person} rostos rotulados",
        }
        for pid, lst in sorted(by_person.items())
        if len(lst) < min_faces_per_person
    ]

    if not eligible_pids:
        return {
            "status": "insuficiente",
            "limiar_usado": limiar_atual,
            "n_pessoas": len(by_person),
            "n_genuinos": 0,
            "n_consultas_impostor": len(real_impostor_embeddings),
            "acuracia": None,
            "frr": None,
            "erro_identidade": None,
            "far": None,
            "eer": None,
            "limiar_sugerido": None,
            "detalhes": {
                "motivo": f"Nenhuma pessoa ativa possui pelo menos {min_faces_per_person} rostos rotulados neste modo.",
                "pessoas_insuficientes": insufficient_people,
                "por_pessoa": [],
                "matriz_confusao": {"labels": [], "matrix": []},
                "falhas": [],
                "curva": [],
                "frases": {},
                "intervalos": {},
            },
        }

    # Montar matriz da galeria completa para consultas
    gallery_samples: list[EvalFaceSample] = []
    for pid in eligible_pids:
        gallery_samples.extend(by_person[pid])
        gallery_samples.extend(extra_by_person.get(pid, []))

    # Atribuir grupos de quase duplicados por pessoa dentro dos samples testáveis
    dup_groups_by_rosto: dict[int, tuple[int, int]] = {}
    for pid in eligible_pids:
        plist = by_person[pid]
        mat = np.vstack([p.embedding for p in plist]).astype(np.float32)
        gids = group_near_duplicates(mat, threshold=near_dup_threshold)
        for sample_obj, gid in zip(plist, gids):
            dup_groups_by_rosto[sample_obj.rosto_id] = (pid, gid)

    gal_embs = np.vstack([g.embedding for g in gallery_samples]).astype(np.float32)
    gal_pids = np.array([g.pessoa_id for g in gallery_samples], dtype=np.int64)
    gal_groups = [dup_groups_by_rosto.get(g.rosto_id) for g in gallery_samples]

    # 1. Identificação leave-one-out: para cada genuíno, guardar (true_pid, best_pred_pid, best_score)
    genuine_records: list[dict[str, Any]] = []
    for pid in eligible_pids:
        for sample_obj in by_person[pid]:
            my_group = dup_groups_by_rosto[sample_obj.rosto_id]
            # Excluir próprio rosto e seu grupo de quase duplicados
            keep_mask = np.array([grp != my_group for grp in gal_groups], dtype=bool)
            # Se a pessoa ficou sem nenhum outro rosto na galeria, não entra no teste (§7A.3.1)
            if not np.any(gal_pids[keep_mask] == pid):
                continue

            sub_embs = gal_embs[keep_mask]
            sub_pids = gal_pids[keep_mask]
            sims = sub_embs @ sample_obj.embedding

            best_pred_pid = -1
            best_score = -1.0
            for cand_pid in eligible_pids:
                cmask = sub_pids == cand_pid
                if not np.any(cmask):
                    continue
                cscore = float(np.max(sims[cmask]))
                if cscore > best_score:
                    best_score = cscore
                    best_pred_pid = cand_pid

            genuine_records.append(
                {
                    "rosto_id": sample_obj.rosto_id,
                    "true_pid": pid,
                    "best_pred_pid": best_pred_pid,
                    "best_score": best_score,
                }
            )

    if not genuine_records:
        return {
            "status": "insuficiente",
            "limiar_usado": limiar_atual,
            "n_pessoas": len(eligible_pids),
            "n_genuinos": 0,
            "n_consultas_impostor": len(real_impostor_embeddings),
            "acuracia": None,
            "frr": None,
            "erro_identidade": None,
            "far": None,
            "eer": None,
            "limiar_sugerido": None,
            "detalhes": {
                "motivo": "Todos os rostos de uma pessoa são quase duplicados entre si, impossibilitando leave-one-out.",
                "pessoas_insuficientes": insufficient_people,
                "por_pessoa": [],
                "matriz_confusao": {"labels": [], "matrix": []},
                "falhas": [],
                "curva": [],
                "frases": {},
                "intervalos": {},
            },
        }

    # 2. Consultas de impostores (pessoa ausente + impostores reais)
    impostor_scores: list[float] = []
    if len(eligible_pids) >= 2:
        for absent_pid in eligible_pids:
            keep_mask = gal_pids != absent_pid
            sub_embs = gal_embs[keep_mask]
            for sample_obj in by_person[absent_pid]:
                sims = sub_embs @ sample_obj.embedding
                impostor_scores.append(float(np.max(sims)))

    for imp_emb in real_impostor_embeddings:
        emb = np.asarray(imp_emb, dtype=np.float32).reshape(-1)
        norm = float(np.linalg.norm(emb))
        if norm > 0.0:
            emb = emb / norm
        sims = gal_embs @ emb
        impostor_scores.append(float(np.max(sims)))

    n_gen = len(genuine_records)
    n_imp = len(impostor_scores)

    def _compute_at_threshold(thr: float) -> tuple[float, float, float, float | None, int, int, int, int]:
        hits = 0
        false_rej = 0
        id_err = 0
        for rec in genuine_records:
            if rec["best_score"] < thr:
                false_rej += 1
            elif rec["best_pred_pid"] == rec["true_pid"]:
                hits += 1
            else:
                id_err += 1

        acc = hits / n_gen
        frr_val = false_rej / n_gen
        err_val = id_err / n_gen

        if n_imp > 0:
            false_acc = sum(1 for s in impostor_scores if s >= thr)
            far_val: float | None = false_acc / n_imp
        else:
            false_acc = 0
            far_val = None

        return acc, frr_val, err_val, far_val, hits, false_rej, id_err, false_acc

    acc, frr, id_err, far, hits, false_rej, id_err_cnt, false_acc = _compute_at_threshold(limiar_atual)

    # 3. Varredura de limiar 0.20..0.80 passo 0.01
    curve: list[dict[str, Any]] = []
    eer_val: float | None = None
    suggested_thr: float | None = None
    min_eer_diff = 999.0
    eer_thr = limiar_atual

    valid_far_candidates: list[tuple[float, float]] = []  # (frr, thr)
    for step in range(20, 81):
        thr = round(step * 0.01, 2)
        c_acc, c_frr, c_err, c_far, _, _, _, c_false_acc = _compute_at_threshold(thr)
        curve.append(
            {
                "limiar": thr,
                "acuracia": round(c_acc, 4),
                "frr": round(c_frr, 4),
                "far": round(c_far, 4) if c_far is not None else None,
            }
        )
        if c_far is not None:
            diff = abs(c_far - c_frr)
            if diff < min_eer_diff:
                min_eer_diff = diff
                eer_val = (c_far + c_frr) / 2.0
                eer_thr = thr
            if thr >= MIN_SUGGESTED_THRESHOLD and n_imp >= min_impostor_queries:
                far_check = c_far
                if n_imp < 200:
                    ci = wilson_ci(c_false_acc, n_imp)
                    if ci is not None:
                        far_check = ci[1]
                if far_check <= target_far:
                    valid_far_candidates.append((c_frr, thr))

    warning_msg: str | None = None
    if n_imp == 0:
        warning_msg = "não estimável — cadastre mais uma pessoa ou revise eventos de desconhecidos"
        suggested_thr = None
    elif n_imp < min_impostor_queries:
        warning_msg = (
            f"Poucas consultas de impostores ({n_imp}/{min_impostor_queries}) "
            "para sugerir limiar com segurança."
        )
        suggested_thr = None
    elif valid_far_candidates:
        min_frr = min(frr_c for frr_c, _ in valid_far_candidates)
        plateau = sorted(t for frr_c, t in valid_far_candidates if abs(frr_c - min_frr) <= 1e-9)
        mid = round((plateau[0] + plateau[-1]) / 2.0, 2)
        suggested_thr = max(MIN_SUGGESTED_THRESHOLD, mid)
    else:
        suggested_thr = max(MIN_SUGGESTED_THRESHOLD, eer_thr)
        warning_msg = f"Nenhum limiar atingiu FAR <= {target_far*100:.1f}%; sugerido o ponto EER."

    # 4. Por pessoa, matriz de confusão e falhas no limiar atual
    pid_to_idx = {pid: idx for idx, pid in enumerate(eligible_pids)}
    unknown_idx = len(eligible_pids)
    labels = [person_names[pid] for pid in eligible_pids] + ["Desconhecido"]
    matrix = [[0 for _ in range(len(labels))] for _ in range(len(eligible_pids))]

    per_person_stats: dict[int, dict[str, Any]] = {
        pid: {
            "pessoa_id": pid,
            "nome": person_names[pid],
            "total": 0,
            "acertos": 0,
            "falsas_rejeicoes": 0,
            "erros_identidade": 0,
            "confusoes": {},
        }
        for pid in eligible_pids
    }
    failed_faces: list[dict[str, Any]] = []

    for rec in genuine_records:
        tpid = rec["true_pid"]
        row_idx = pid_to_idx[tpid]
        st = per_person_stats[tpid]
        st["total"] += 1

        if rec["best_score"] < limiar_atual:
            matrix[row_idx][unknown_idx] += 1
            st["falsas_rejeicoes"] += 1
            failed_faces.append(
                {
                    "rosto_id": rec["rosto_id"],
                    "pessoa_id": tpid,
                    "pessoa_nome": person_names[tpid],
                    "previsto": "Desconhecido",
                    "score": round(rec["best_score"], 3),
                }
            )
        elif rec["best_pred_pid"] == tpid:
            matrix[row_idx][row_idx] += 1
            st["acertos"] += 1
        else:
            pred_pid = rec["best_pred_pid"]
            col_idx = pid_to_idx[pred_pid]
            matrix[row_idx][col_idx] += 1
            st["erros_identidade"] += 1
            pred_name = person_names[pred_pid]
            st["confusoes"][pred_name] = st["confusoes"].get(pred_name, 0) + 1
            failed_faces.append(
                {
                    "rosto_id": rec["rosto_id"],
                    "pessoa_id": tpid,
                    "pessoa_nome": person_names[tpid],
                    "previsto": pred_name,
                    "score": round(rec["best_score"], 3),
                }
            )

    por_pessoa: list[dict[str, Any]] = []
    for pid in eligible_pids:
        st = per_person_stats[pid]
        tot = st["total"]
        top_conf = (
            max(st["confusoes"].items(), key=lambda kv: kv[1])[0]
            if st["confusoes"]
            else None
        )
        por_pessoa.append(
            {
                "pessoa_id": pid,
                "nome": st["nome"],
                "rostos_testados": tot,
                "acuracia": round(st["acertos"] / tot, 4) if tot > 0 else None,
                "frr": round(st["falsas_rejeicoes"] / tot, 4) if tot > 0 else None,
                "confundida_com": top_conf,
            }
        )

    intervals: dict[str, Any] = {}
    if n_gen < 200:
        ci_acc = wilson_ci(hits, n_gen)
        ci_frr = wilson_ci(false_rej, n_gen)
        intervals["acuracia"] = [round(ci_acc[0], 4), round(ci_acc[1], 4)] if ci_acc else None
        intervals["frr"] = [round(ci_frr[0], 4), round(ci_frr[1], 4)] if ci_frr else None
    if 0 < n_imp < 200:
        ci_far = wilson_ci(false_acc, n_imp)
        intervals["far"] = [round(ci_far[0], 4), round(ci_far[1], 4)] if ci_far else None

    frases = {
        "acuracia": f"De cada 100 aparições de moradores, {round(acc * 100)} são reconhecidas corretamente.",
        "frr": f"Chance de alarme falso quando um morador passa: {_format_pct(frr)}.",
        "erro_identidade": f"Chance de confundir um morador com outro: {_format_pct(id_err)}.",
        "far": (
            f"Chance de um estranho passar como morador: {_format_pct(far)}."
            if far is not None
            else "Não estimável — cadastre mais uma pessoa ou revise eventos de desconhecidos."
        ),
    }

    return {
        "status": "ok",
        "limiar_usado": limiar_atual,
        "n_pessoas": len(eligible_pids),
        "n_genuinos": n_gen,
        "n_consultas_impostor": n_imp,
        "acuracia": round(acc, 4),
        "frr": round(frr, 4),
        "erro_identidade": round(id_err, 4),
        "far": round(far, 4) if far is not None else None,
        "eer": round(eer_val, 4) if eer_val is not None else None,
        "limiar_sugerido": suggested_thr,
        "detalhes": {
            "motivo": warning_msg,
            "pessoas_insuficientes": insufficient_people,
            "por_pessoa": por_pessoa,
            "matriz_confusao": {"labels": labels, "matrix": matrix},
            "falhas": failed_faces,
            "curva": curve,
            "frases": frases,
            "intervalos": intervals,
        },
    }
