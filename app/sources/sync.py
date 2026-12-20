"""Sincronização incremental unificada para Drive, pasta local e upload (§6.4)."""

from __future__ import annotations

import hashlib
import json
import logging
import threading
import uuid
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Callable, Iterator, Optional

from sqlalchemy.engine import Engine
from sqlmodel import Session, select

from app.config import Settings
from app.imageio import compute_color_diff, crop_with_margin, read_image, write_image
from app.models.entities import (
    FonteFotos,
    Foto,
    Pessoa,
    Rosto,
    SyncExecucao,
    embedding_to_bytes,
    normalize_person_name,
)
from app.services.config_service import increment_gallery_version
from app.sources.base import PhotoSource, SourceFile
from app.sources.clustering import run_clustering_and_suggestions
from app.sources.drive import DrivePhotoSource
from app.sources.local import LocalPhotoSource
from app.timeutil import ensure_utc, utc_now
from app.vision.face_engine import FaceEngineProtocol, InsightFaceEngine

logger = logging.getLogger(__name__)


class SyncInProgressError(RuntimeError):
    """Já existe uma sincronização em andamento (HTTP 409)."""

    def __init__(self, execucao_id: int) -> None:
        super().__init__(f"Sincronização já em andamento (execucao_id={execucao_id}).")
        self.execucao_id = execucao_id


def compute_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        while True:
            chunk = fh.read(1024 * 1024)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


class PhotoSyncService:
    """Orquestra sincronização incremental com lock global e instância própria de FaceEngine."""

    def __init__(
        self,
        settings: Settings,
        engine: Engine,
        face_engine_factory: Optional[Callable[[Settings], FaceEngineProtocol]] = None,
        on_sync_finished: Optional[Callable[[dict[str, Any]], None]] = None,
        on_schedule_eval: Optional[Callable[[], None]] = None,
    ) -> None:
        self.settings = settings
        self.engine = engine
        self._face_engine_factory = face_engine_factory or InsightFaceEngine
        self.on_sync_finished = on_sync_finished
        self.on_schedule_eval = on_schedule_eval

        self._lock = threading.Lock()
        self._active_execucao_id: Optional[int] = None

    def get_active_execucao_id(self) -> Optional[int]:
        return self._active_execucao_id

    def _build_source_adapter(self, fonte: FonteFotos) -> PhotoSource:
        if fonte.tipo == "local":
            if not fonte.caminho_local:
                raise ValueError("Fonte local sem caminho configurado.")
            return LocalPhotoSource(fonte.caminho_local)
        if fonte.tipo == "upload":
            return LocalPhotoSource(fonte.caminho_local or self.settings.uploads_dir)
        if fonte.tipo == "drive":
            if not fonte.folder_id:
                raise ValueError("Fonte Drive sem folder_id configurado.")
            return DrivePhotoSource(
                folder_id=fonte.folder_id,
                sa_path=self.settings.gdrive_service_account_file,
                cache_dir=self.settings.drive_cache_dir,
            )
        raise ValueError(f"Tipo de fonte desconhecido: {fonte.tipo}")

    def create_execution(
        self,
        fonte_id: Optional[int],
        disparo: str = "manual",
    ) -> SyncExecucao:
        """Reserva o lock global e cria o registro SyncExecucao."""
        if not self._lock.acquire(blocking=False):
            raise SyncInProgressError(self._active_execucao_id or 0)

        try:
            with Session(self.engine) as session:
                exec_row = SyncExecucao(
                    fonte_id=fonte_id,
                    disparo=disparo,
                    iniciado_em=utc_now(),
                    status="rodando",
                )
                session.add(exec_row)
                session.commit()
                session.refresh(exec_row)
                self._active_execucao_id = exec_row.id
                return exec_row
        except Exception:
            self._active_execucao_id = None
            self._lock.release()
            raise

    def cancel_execution(self, execucao_id: int) -> None:
        """Libera reserva de execução quando o envio é abortado antes de iniciar sync."""
        try:
            with Session(self.engine) as session:
                row = session.get(SyncExecucao, execucao_id)
                if row is not None and row.status == "rodando":
                    row.status = "erro"
                    row.erro = "Execução cancelada antes do processamento."
                    row.finalizado_em = utc_now()
                    session.add(row)
                    session.commit()
        finally:
            self._active_execucao_id = None
            if self._lock.locked():
                self._lock.release()

    @contextmanager
    def exclusive_write_lock(self, blocking: bool = False) -> Iterator[None]:
        """Serializa escrita de fotos/rostos entre sync e cadastro guiado."""
        if not self._lock.acquire(blocking=blocking):
            raise SyncInProgressError(self._active_execucao_id or 0)
        try:
            yield
        finally:
            self._lock.release()

    def run_sync(
        self,
        fonte_id: Optional[int] = None,
        disparo: str = "manual",
        upload_person_hints: Optional[dict[str, int]] = None,
        existing_execucao_id: Optional[int] = None,
        source_overrides: Optional[dict[int, PhotoSource]] = None,
    ) -> SyncExecucao:
        """Executa sincronização de uma fonte (ou de todas ativas) de forma síncrona."""
        if existing_execucao_id is None:
            exec_row = self.create_execution(fonte_id=fonte_id, disparo=disparo)
            exec_id = exec_row.id
        else:
            exec_id = existing_execucao_id

        labeled_removed = False
        face_engine: Optional[FaceEngineProtocol] = None
        upload_person_hints = upload_person_hints or {}
        source_overrides = source_overrides or {}

        try:
            with Session(self.engine) as session:
                if fonte_id is not None:
                    fontes = session.exec(
                        select(FonteFotos).where(FonteFotos.id == fonte_id)
                    ).all()
                else:
                    fontes = session.exec(
                        select(FonteFotos).where(FonteFotos.ativo.is_(True))
                    ).all()

                # Mapa de nomes normalizados para sugestão por subpasta (§6.4)
                people = session.exec(select(Pessoa).where(Pessoa.ativo.is_(True))).all()
                norm_to_person = {p.nome_normalizado: p.id for p in people}

                exec_db = session.get(SyncExecucao, exec_id)
                assert exec_db is not None

                for fonte in fontes:
                    adapter = source_overrides.get(fonte.id) or self._build_source_adapter(fonte)
                    try:
                        remote_files = adapter.list_files()
                    except Exception as exc:
                        # Falha de listagem: registra erro e aborta esta fonte SEM remover nada (§6.4.1)
                        fonte.ultimo_erro = str(exc)
                        exec_db.erros += 1
                        session.add(fonte)
                        session.add(exec_db)
                        session.commit()
                        logger.error("Erro ao listar fonte %s (%s): %s", fonte.id, fonte.nome, exc)
                        continue

                    fonte.ultimo_erro = None
                    session.add(fonte)
                    exec_db.fotos_total += len(remote_files)
                    session.add(exec_db)
                    session.commit()

                    existing_photos = session.exec(
                        select(Foto).where(Foto.fonte_id == fonte.id)
                    ).all()
                    by_ext_id = {p.id_externo: p for p in existing_photos}
                    remote_ext_ids = {item.id_externo for item in remote_files}
                    missing_by_id: dict[int, Foto] = {
                        p.id: p
                        for ext_id, p in by_ext_id.items()
                        if ext_id not in remote_ext_ids and p.status != "removida" and p.id is not None
                    }
                    missing_by_sha: dict[str, list[Foto]] = {}
                    for mp in missing_by_id.values():
                        if mp.sha256:
                            missing_by_sha.setdefault(mp.sha256, []).append(mp)

                    files_to_unlink: list[str] = []

                    for item in remote_files:
                        existing = by_ext_id.get(item.id_externo)

                        if existing is not None and existing.status != "removida":
                            if not self._has_file_changed(fonte.tipo, existing, item, adapter):
                                exec_db.fotos_processadas += 1
                                session.add(exec_db)
                                session.commit()
                                continue

                        # Se é foto nova (ou removida anteriormente), tentar download + sha256 antes de abrir escrita
                        if face_engine is None:
                            face_engine = self._face_engine_factory(self.settings)

                        new_faces_count, had_err, migrated_old_id, item_labeled_removed = self._sync_single_item(
                            session=session,
                            fonte=fonte,
                            existing=existing,
                            item=item,
                            adapter=adapter,
                            face_engine=face_engine,
                            norm_to_person=norm_to_person,
                            upload_person_id=upload_person_hints.get(item.id_externo),
                            missing_by_id=missing_by_id,
                            missing_by_sha=missing_by_sha,
                            files_to_unlink=files_to_unlink,
                            exec_db=exec_db,
                        )
                        if item_labeled_removed:
                            labeled_removed = True
                        if migrated_old_id is not None:
                            missing_by_id.pop(migrated_old_id, None)
                        if existing is None and migrated_old_id is None and not had_err:
                            exec_db.fotos_novas += 1
                        elif existing is not None and not had_err:
                            exec_db.fotos_alteradas += 1
                        exec_db.rostos_novos += new_faces_count
                        if had_err:
                            exec_db.erros += 1
                        exec_db.fotos_processadas += 1
                        session.add(exec_db)
                        session.commit()

                    # Arquivos que sumiram da fonte e não foram renomeados → removida + rostos removidos
                    removed_shas: set[str] = set()
                    for old_photo in missing_by_id.values():
                        old_photo.status = "removida"
                        old_photo.sincronizada_em = utc_now()
                        session.add(old_photo)
                        exec_db.fotos_removidas += 1
                        if old_photo.sha256:
                            removed_shas.add(old_photo.sha256)
                        old_faces = session.exec(
                            select(Rosto).where(
                                Rosto.foto_id == old_photo.id,
                                Rosto.status != "removido",
                            )
                        ).all()
                        for rf in old_faces:
                            if rf.status == "rotulado":
                                labeled_removed = True
                            if rf.recorte_path:
                                files_to_unlink.append(rf.recorte_path)
                            rf.status = "removido"
                            rf.pessoa_id = None
                            rf.cluster_id = None
                            session.add(rf)

                    # Reabilita fotos 'duplicada' cujo original foi removido para reprocessamento no próximo ciclo
                    if removed_shas:
                        dup_photos = session.exec(
                            select(Foto).where(
                                Foto.sha256.in_(removed_shas),
                                Foto.status == "duplicada",
                            )
                        ).all()
                        for dp in dup_photos:
                            dp.erro = "original_removido"
                            session.add(dp)

                    fonte.ultima_sync_em = utc_now()
                    session.add(fonte)
                    session.add(exec_db)
                    session.commit()

                    for path_str in files_to_unlink:
                        try:
                            Path(path_str).unlink(missing_ok=True)
                        except OSError:
                            pass

                # Clustering e sugestões ao final (§6.4.6)
                run_clustering_and_suggestions(session, self.settings)

                if labeled_removed:
                    increment_gallery_version(session)

                exec_db.status = "ok"
                exec_db.finalizado_em = utc_now()
                session.add(exec_db)
                session.commit()
                session.refresh(exec_db)
                result = exec_db

        except Exception as exc:
            logger.exception("Erro fatal na sincronização (execucao_id=%s): %s", exec_id, exc)
            with Session(self.engine) as session:
                exec_db = session.get(SyncExecucao, exec_id)
                if exec_db is not None:
                    exec_db.status = "erro"
                    exec_db.erro = str(exc)
                    exec_db.finalizado_em = utc_now()
                    session.add(exec_db)
                    session.commit()
                    session.refresh(exec_db)
                    result = exec_db
                else:
                    raise
        finally:
            # Instância do FaceEngine de sync é liberada ao terminar (§4.2)
            face_engine = None
            self._active_execucao_id = None
            self._lock.release()

        if self.on_sync_finished is not None:
            self.on_sync_finished(
                {
                    "type": "sync",
                    "execucao_id": result.id,
                    "status": result.status,
                    "rostos_novos": result.rostos_novos,
                }
            )
        if self.on_schedule_eval is not None:
            self.on_schedule_eval()

        return result

    def _has_file_changed(
        self,
        fonte_tipo: str,
        existing: Foto,
        item: SourceFile,
        adapter: PhotoSource,
    ) -> bool:
        if existing.status == "erro" or existing.erro is not None:
            return True

        if fonte_tipo == "drive":
            if item.md5_drive and existing.md5_drive:
                return item.md5_drive != existing.md5_drive
            return True

        # Local / Upload: mudança barata por tamanho ou mtime; só recalcula sha256 se mudar (§6.6)
        same_size = item.tamanho_bytes == existing.tamanho_bytes
        existing_mtime = ensure_utc(existing.modificado_em) if existing.modificado_em else None
        item_mtime = ensure_utc(item.modificado_em) if item.modificado_em else None
        same_mtime = existing_mtime == item_mtime

        if same_size and same_mtime:
            return False

        # mtime ou tamanho mudou → verificar sha256 antes de reprocessar (§6.4.2)
        if existing.sha256:
            try:
                local_path = adapter.materialize_file(item)
                new_sha = compute_sha256(local_path)
                if new_sha == existing.sha256:
                    existing.tamanho_bytes = item.tamanho_bytes
                    existing.modificado_em = item.modificado_em
                    return False
            except Exception:
                return True
        return True

    def _sync_single_item(
        self,
        *,
        session: Session,
        fonte: FonteFotos,
        existing: Optional[Foto],
        item: SourceFile,
        adapter: PhotoSource,
        face_engine: FaceEngineProtocol,
        norm_to_person: dict[str, int],
        upload_person_id: Optional[int],
        missing_by_id: dict[int, Foto],
        missing_by_sha: dict[str, list[Foto]],
        files_to_unlink: list[str],
        exec_db: SyncExecucao,
    ) -> tuple[int, bool, Optional[int], bool]:
        """Executa download/sha/inferência fora da escrita e aplica no banco atomicamente."""
        item_labeled_removed = False
        # 1. I/O e inferência ANTES de alterar registros existentes no banco
        try:
            local_path = adapter.materialize_file(item)
            digest = compute_sha256(local_path)
        except Exception as exc:
            logger.warning("Erro ao baixar/ler foto %s: %s", item.nome_arquivo, exc)
            if existing is None:
                photo = Foto(
                    fonte_id=fonte.id,
                    id_externo=item.id_externo,
                    nome_arquivo=item.nome_arquivo,
                    caminho_relativo=item.caminho_relativo,
                    md5_drive=item.md5_drive,
                    tamanho_bytes=item.tamanho_bytes,
                    modificado_em=item.modificado_em,
                    status="erro",
                    erro=str(exc),
                    sincronizada_em=utc_now(),
                )
                session.add(photo)
            else:
                # Preserva rostos/rótulos antigos e marca erro para retry na próxima sync
                existing.erro = str(exc)
                if existing.status == "removida":
                    existing.status = "erro"
                existing.sincronizada_em = utc_now()
                session.add(existing)
            return 0, True, None, False

        # 2. Foto movida/renomeada dentro da fonte (mesmo sha256 de foto sumida) → migra em lugar
        if existing is None and digest in missing_by_sha and missing_by_sha[digest]:
            old_photo = missing_by_sha[digest].pop(0)
            old_photo.id_externo = item.id_externo
            old_photo.nome_arquivo = item.nome_arquivo
            old_photo.caminho_relativo = item.caminho_relativo
            old_photo.md5_drive = item.md5_drive
            old_photo.tamanho_bytes = item.tamanho_bytes
            old_photo.modificado_em = item.modificado_em
            if fonte.tipo == "drive":
                old_photo.caminho_cache = str(local_path)
            old_photo.erro = None
            old_photo.sincronizada_em = utc_now()
            session.add(old_photo)
            return 0, False, old_photo.id, False

        # 3. Duplicada de outra foto ativa (excluindo as que sumiram desta fonte)
        dup_stmt = select(Foto).where(
            Foto.sha256 == digest,
            Foto.status != "removida",
        )
        if existing is not None and existing.id is not None:
            dup_stmt = dup_stmt.where(Foto.id != existing.id)
        if missing_by_id:
            dup_stmt = dup_stmt.where(Foto.id.not_in(list(missing_by_id.keys())))
        dup = session.exec(dup_stmt).first()
        if dup is not None:
            photo = existing or Foto(
                fonte_id=fonte.id,
                id_externo=item.id_externo,
                nome_arquivo=item.nome_arquivo,
                caminho_relativo=item.caminho_relativo,
                status="duplicada",
            )
            photo.nome_arquivo = item.nome_arquivo
            photo.caminho_relativo = item.caminho_relativo
            photo.md5_drive = item.md5_drive
            photo.tamanho_bytes = item.tamanho_bytes
            photo.modificado_em = item.modificado_em
            photo.sha256 = digest
            if fonte.tipo == "drive":
                photo.caminho_cache = str(local_path)
            photo.status = "duplicada"
            photo.erro = None
            photo.sincronizada_em = utc_now()
            session.add(photo)
            return 0, False, None, False

        # 4. Leitura e detecção de rostos antes de tocar nos rostos antigos
        try:
            bgr = read_image(local_path)
            d_val = compute_color_diff(bgr)
            photo_mode = "noite" if d_val < self.settings.ir_color_diff_max else "dia"
            detected = face_engine.detect_faces(
                bgr,
                mode=photo_mode,
                extract_gray_embedding=True,
            )
        except Exception as exc:
            logger.warning("Erro ao processar foto %s: %s", item.nome_arquivo, exc)
            if existing is None:
                photo = Foto(
                    fonte_id=fonte.id,
                    id_externo=item.id_externo,
                    nome_arquivo=item.nome_arquivo,
                    caminho_relativo=item.caminho_relativo,
                    md5_drive=item.md5_drive,
                    sha256=digest,
                    tamanho_bytes=item.tamanho_bytes,
                    modificado_em=item.modificado_em,
                    status="erro",
                    erro=str(exc),
                    sincronizada_em=utc_now(),
                )
                session.add(photo)
            else:
                existing.erro = str(exc)
                existing.sincronizada_em = utc_now()
                session.add(existing)
            return 0, True, None, False

        # 5. Tudo pronto: criar/atualizar Foto e só agora marcar rostos antigos como removidos
        if existing is None:
            photo = Foto(
                fonte_id=fonte.id,
                id_externo=item.id_externo,
                nome_arquivo=item.nome_arquivo,
                caminho_relativo=item.caminho_relativo,
                md5_drive=item.md5_drive,
                sha256=digest,
                tamanho_bytes=item.tamanho_bytes,
                modificado_em=item.modificado_em,
                caminho_cache=str(local_path) if fonte.tipo == "drive" else None,
                modo=photo_mode,
                status="ok" if detected else "sem_rosto",
                erro=None,
                sincronizada_em=utc_now(),
            )
            session.add(photo)
            session.flush()
        else:
            old_faces = session.exec(
                select(Rosto).where(
                    Rosto.foto_id == existing.id,
                    Rosto.status != "removido",
                )
            ).all()
            for rf in old_faces:
                if rf.status == "rotulado":
                    item_labeled_removed = True
                if rf.recorte_path:
                    files_to_unlink.append(rf.recorte_path)
                rf.status = "removido"
                rf.pessoa_id = None
                rf.cluster_id = None
                session.add(rf)

            photo = existing
            photo.nome_arquivo = item.nome_arquivo
            photo.caminho_relativo = item.caminho_relativo
            photo.md5_drive = item.md5_drive
            photo.sha256 = digest
            photo.tamanho_bytes = item.tamanho_bytes
            photo.modificado_em = item.modificado_em
            if fonte.tipo == "drive":
                photo.caminho_cache = str(local_path)
            photo.modo = photo_mode
            photo.status = "ok" if detected else "sem_rosto"
            photo.erro = None
            photo.sincronizada_em = utc_now()
            session.add(photo)

        if not detected:
            return 0, False, None, item_labeled_removed

        valid_faces = [f for f in detected if f.is_valid]
        suggested_pid: Optional[int] = None
        suggested_origin: Optional[str] = None
        if len(valid_faces) == 1:
            if upload_person_id is not None:
                suggested_pid = upload_person_id
                suggested_origin = "envio"
            elif item.caminho_relativo:
                segments = [
                    normalize_person_name(seg)
                    for seg in item.caminho_relativo.split("/")
                    if seg.strip()
                ]
                for seg in segments:
                    if seg in norm_to_person:
                        suggested_pid = norm_to_person[seg]
                        suggested_origin = "pasta"
                        break

        prep_label = "clahe" if self.settings.night_clahe else ""
        created_count = 0
        for face in detected:
            rosto_uuid = str(uuid.uuid4())
            crop_path = self.settings.faces_dir / f"{rosto_uuid}.jpg"
            crop_img = crop_with_margin(bgr, face.bbox, margin=0.20)
            write_image(crop_path, crop_img, quality=90)

            emb_gray = face.embedding_cinza if face.embedding_cinza is not None else face.embedding
            rosto_status = "pendente" if face.is_valid else "baixa_qualidade"

            rosto = Rosto(
                uuid=rosto_uuid,
                origem="fonte",
                foto_id=photo.id,
                evento_id=None,
                bbox=json.dumps([round(float(v), 2) for v in face.bbox]),
                recorte_path=str(crop_path),
                embedding=embedding_to_bytes(face.embedding),
                embedding_model=face_engine.model_name,
                embedding_cinza=embedding_to_bytes(emb_gray),
                modo=photo_mode,
                preprocessamento=prep_label,
                det_score=float(face.det_score),
                quality_score=float(face.quality_score),
                pessoa_sugerida_id=suggested_pid if face.is_valid else None,
                origem_sugestao=suggested_origin if (face.is_valid and suggested_pid is not None) else None,
                status=rosto_status,
                criado_em=utc_now(),
            )
            session.add(rosto)
            created_count += 1

        return created_count, False, None, item_labeled_removed


def recalculate_night_embeddings(
    settings: Settings,
    engine: Engine,
    face_engine_factory: Optional[Callable[[Settings], FaceEngineProtocol]] = None,
    sync_service: Any = None,
) -> int:
    """Recalcula embedding_cinza para rostos de fontes quando NIGHT_CLAHE muda (§8.5)."""
    factory = face_engine_factory or InsightFaceEngine
    face_engine = factory(settings)
    prep_label = "clahe" if settings.night_clahe else ""

    with Session(engine) as session:
        rows = session.exec(
            select(Rosto.id, Rosto.modo, Rosto.bbox, Foto, FonteFotos)
            .join(Foto, Rosto.foto_id == Foto.id)
            .join(FonteFotos, Foto.fonte_id == FonteFotos.id)
            .where(
                Rosto.origem == "fonte",
                Rosto.status != "removido",
                Rosto.preprocessamento != prep_label,
            )
        ).all()

        candidates: list[tuple[int, str, str, Path]] = []
        for rosto_id, modo, bbox_json, photo, fonte in rows:
            if rosto_id is None:
                continue
            if fonte.tipo == "drive" and photo.caminho_cache:
                img_path = Path(photo.caminho_cache)
            elif fonte.caminho_local:
                img_path = Path(fonte.caminho_local) / photo.id_externo
            else:
                continue
            if img_path.exists():
                candidates.append((int(rosto_id), modo, bbox_json, img_path))

    updates: list[tuple[int, bytes]] = []
    for rosto_id, modo, bbox_json, img_path in candidates:
        try:
            bgr = read_image(img_path)
            detected = face_engine.detect_faces(
                bgr,
                mode=modo,
                extract_gray_embedding=True,
            )
            if not detected:
                continue
            target_bbox = json.loads(bbox_json)
            best = min(
                detected,
                key=lambda d: sum(abs(a - b) for a, b in zip(d.bbox, target_bbox)),
            )
            if best.embedding_cinza is not None:
                updates.append((rosto_id, embedding_to_bytes(best.embedding_cinza)))
        except Exception as exc:
            logger.warning("Erro ao recalcular embedding_cinza do rosto %s: %s", rosto_id, exc)

    if not updates:
        return 0

    def _apply_updates() -> int:
        updated = 0
        with Session(engine) as session:
            for rosto_id, emb_bytes in updates:
                rosto = session.get(Rosto, rosto_id)
                if rosto is None:
                    continue
                rosto.embedding_cinza = emb_bytes
                rosto.preprocessamento = prep_label
                session.add(rosto)
                updated += 1
            if updated > 0:
                increment_gallery_version(session)
            session.commit()
        return updated

    if sync_service is not None:
        with sync_service.exclusive_write_lock():
            return _apply_updates()
    return _apply_updates()
