"""Serviço de avaliação no banco + agendamento com debounce (§7A.1)."""

from __future__ import annotations

import json
import logging
import threading
import uuid
from typing import Optional

from sqlalchemy.engine import Engine
from sqlmodel import Session, select

from app.config import Settings
from app.evaluation.metrics import EvalFaceSample, evaluate_embeddings
from app.models.entities import Avaliacao, Evento, Pessoa, Rosto, bytes_to_embedding
from app.services.config_service import get_effective_config
from app.timeutil import utc_now

logger = logging.getLogger(__name__)


class EvaluationInProgressError(RuntimeError):
    """Já existe uma avaliação em andamento (HTTP 409)."""


class EvaluationService:
    """Executa avaliação dia/noite a partir dos embeddings gravados no SQLite."""

    def __init__(self, settings: Settings, engine: Engine) -> None:
        self.settings = settings
        self.engine = engine
        self._lock = threading.Lock()
        self._debounce_lock = threading.Lock()
        self._debounce_timer: Optional[threading.Timer] = None

    def schedule_debounced(self, delay_seconds: Optional[int] = None) -> None:
        """Agenda avaliação após N segundos sem novas alterações de rótulos (§7A.1)."""
        delay = (
            delay_seconds
            if delay_seconds is not None
            else self.settings.eval_debounce_seconds
        )
        with self._debounce_lock:
            if self._debounce_timer is not None:
                self._debounce_timer.cancel()
            timer = threading.Timer(delay, self._run_debounced_safe)
            timer.daemon = True
            self._debounce_timer = timer
            timer.start()

    def cancel_pending(self) -> None:
        with self._debounce_lock:
            if self._debounce_timer is not None:
                self._debounce_timer.cancel()
                self._debounce_timer = None

    def _run_debounced_safe(self) -> None:
        try:
            self.run_evaluation(disparo="automatico")
        except EvaluationInProgressError:
            pass
        except Exception as exc:
            logger.exception("Erro na avaliação automática agendada: %s", exc)

    def run_evaluation(self, disparo: str = "manual") -> list[Avaliacao]:
        if not self._lock.acquire(blocking=False):
            raise EvaluationInProgressError("Avaliação já em andamento.")

        try:
            with Session(self.engine) as session:
                dyn_cfg = get_effective_config(session, self.settings)
                thr_day = float(dyn_cfg["recognition_threshold"])
                thr_night = float(dyn_cfg["recognition_threshold_night"])
                target_far = float(dyn_cfg["target_far"])

                rows = session.exec(
                    select(Rosto, Pessoa)
                    .join(Pessoa, Rosto.pessoa_id == Pessoa.id)
                    .where(
                        Rosto.status == "rotulado",
                        Pessoa.ativo.is_(True),
                        Rosto.embedding_model == self.settings.face_model,
                    )
                ).all()

                # Impostores reais: rostos ignorados vindos de eventos revisados
                imp_rows = session.exec(
                    select(Rosto, Evento)
                    .join(Evento, Rosto.evento_id == Evento.id)
                    .where(
                        Rosto.origem == "evento",
                        Rosto.status == "ignorado",
                        Evento.revisado.is_(True),
                        Rosto.embedding_model == self.settings.face_model,
                    )
                ).all()

                day_samples: list[EvalFaceSample] = []
                day_gray_samples: list[EvalFaceSample] = []
                night_real_samples: list[EvalFaceSample] = []

                for rosto, pessoa in rows:
                    if rosto.modo == "dia":
                        day_samples.append(
                            EvalFaceSample(
                                rosto_id=rosto.id,
                                pessoa_id=pessoa.id,
                                pessoa_nome=pessoa.nome,
                                embedding=bytes_to_embedding(rosto.embedding),
                            )
                        )
                        if rosto.embedding_cinza is not None:
                            day_gray_samples.append(
                                EvalFaceSample(
                                    rosto_id=rosto.id,
                                    pessoa_id=pessoa.id,
                                    pessoa_nome=pessoa.nome,
                                    embedding=bytes_to_embedding(rosto.embedding_cinza),
                                )
                            )
                    else:
                        night_real_samples.append(
                            EvalFaceSample(
                                rosto_id=rosto.id,
                                pessoa_id=pessoa.id,
                                pessoa_nome=pessoa.nome,
                                embedding=bytes_to_embedding(rosto.embedding),
                            )
                        )

                day_impostors = [
                    bytes_to_embedding(r.embedding)
                    for r, ev in imp_rows
                    if ev.modo == "dia"
                ]
                night_impostors = [
                    bytes_to_embedding(r.embedding)
                    for r, ev in imp_rows
                    if ev.modo == "noite"
                ]

                exec_uuid = str(uuid.uuid4())
                now = utc_now()

                # Avaliação DIA
                day_res = evaluate_embeddings(
                    samples=day_samples,
                    real_impostor_embeddings=day_impostors,
                    limiar_atual=thr_day,
                    target_far=target_far,
                )

                # Avaliação NOITE: real se houver >= 5 rostos reais em pelo menos 1 pessoa;
                # caso contrário, noite simulada usando embedding_cinza (§7A.3.4)
                night_counts: dict[int, int] = {}
                for s in night_real_samples:
                    night_counts[s.pessoa_id] = night_counts.get(s.pessoa_id, 0) + 1
                has_real_night = any(cnt >= 5 for cnt in night_counts.values())

                if has_real_night:
                    simulada = False
                    night_res = evaluate_embeddings(
                        samples=night_real_samples,
                        real_impostor_embeddings=night_impostors,
                        limiar_atual=thr_night,
                        target_far=target_far,
                        gallery_extra_samples=day_gray_samples,
                    )
                else:
                    simulada = True
                    night_res = evaluate_embeddings(
                        samples=day_gray_samples,
                        real_impostor_embeddings=night_impostors,
                        limiar_atual=thr_night,
                        target_far=target_far,
                    )

                eval_day = Avaliacao(
                    execucao_uuid=exec_uuid,
                    criado_em=now,
                    disparo=disparo,
                    embedding_model=self.settings.face_model,
                    modo="dia",
                    simulada=False,
                    status=day_res["status"],
                    limiar_usado=day_res["limiar_usado"],
                    n_pessoas=day_res["n_pessoas"],
                    n_genuinos=day_res["n_genuinos"],
                    n_consultas_impostor=day_res["n_consultas_impostor"],
                    acuracia=day_res["acuracia"],
                    frr=day_res["frr"],
                    erro_identidade=day_res["erro_identidade"],
                    far=day_res["far"],
                    eer=day_res["eer"],
                    limiar_sugerido=day_res["limiar_sugerido"],
                    detalhes=json.dumps(day_res["detalhes"], ensure_ascii=False),
                )
                eval_night = Avaliacao(
                    execucao_uuid=exec_uuid,
                    criado_em=now,
                    disparo=disparo,
                    embedding_model=self.settings.face_model,
                    modo="noite",
                    simulada=simulada,
                    status=night_res["status"],
                    limiar_usado=night_res["limiar_usado"],
                    n_pessoas=night_res["n_pessoas"],
                    n_genuinos=night_res["n_genuinos"],
                    n_consultas_impostor=night_res["n_consultas_impostor"],
                    acuracia=night_res["acuracia"],
                    frr=night_res["frr"],
                    erro_identidade=night_res["erro_identidade"],
                    far=night_res["far"],
                    eer=night_res["eer"],
                    limiar_sugerido=night_res["limiar_sugerido"],
                    detalhes=json.dumps(night_res["detalhes"], ensure_ascii=False),
                )

                session.add(eval_day)
                session.add(eval_night)
                session.commit()
                session.refresh(eval_day)
                session.refresh(eval_night)
                return [eval_day, eval_night]
        finally:
            self._lock.release()
