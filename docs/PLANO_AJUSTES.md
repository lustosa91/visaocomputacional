# Plano de Ajustes — Alinhamento v2.0.0 (MVC + Bootstrap 5.3)

## (a) Diferenças entre o código v1.0.0 e a versão atual de `ESPECIFICACAO_DESENVOLVIMENTO.md`

1. **Seção 0, item 8**: Passa a referenciar `ESPECIFICACAO_ADMIN_CAMERAS.md` como documento complementar que prevalece em autenticação, sessões, usuários, administração e múltiplas câmeras.
2. **Seção 1 e Fase 5**: Múltiplas câmeras deixam de estar fora do escopo da v1 e passam a integrar o escopo principal via `ESPECIFICACAO_ADMIN_CAMERAS.md`.
3. **Seção 5.0 (Abordagem de ML)**: Extrator ArcFace pré-treinado (`buffalo_l`) + k-NN (`k=1`) com rejeição por limiar, sem classificador próprio na v1. Já está conforme no código v1.0.0 (`app/vision/face_engine.py` e `app/vision/gallery.py`) e será preservado integralmente.
4. **Rotas, Autenticação e `.env` substituídos**:
   - `SessionMiddleware` e `passlib[bcrypt]` substituídos por sessões no servidor (`sessao`) + Argon2id (`argon2-cffi`).
   - `/stream/live.mjpeg` e `/api/camera/status` substituídos por `/stream/{id}.mjpeg` e `/api/cameras/{id}/*`.
   - Telas administrativas (`/rotular`, `/pessoas`, `/enviar`, `/desempenho`, `/config`) movidas para `/admin/*` com redirecionamento HTTP 301 das rotas antigas.
   - `VIDEO_SOURCE`, `RTSP_TRANSPORT` e `CAMERA_NAME` removidos do `.env.example` (câmeras passam a residir no banco), mantendo compatibilidade automática de migração caso ainda existam no `.env`.

## (b) Mapeamento de `ESPECIFICACAO_ADMIN_CAMERAS.md` na arquitetura MVC + Bootstrap 5.3

- **Model (`app/models/`, `app/db/`)**:
  - `app/models/entities.py`: atualização de `Usuario` (`trocar_senha`, `desbloqueado_em`, `acesso_todas_cameras`, `atualizado_em`, `senha_alterada_em`) e `Evento` (`camera_id` FK), além das novas tabelas `Sessao`, `TentativaLogin`, `Camera` e `UsuarioCamera`.
  - `alembic/versions/0002_admin_cameras.py`: nova migração preservando `0001_initial_schema.py` e dados existentes.
- **Segurança (`app/security/`)**: substitui `app/security.py` por `crypto.py` (Fernet), `passwords.py` (Argon2id + verificação legada bcrypt com rehash transparente), `sessions.py`, `csrf.py`, `ratelimit.py` e `deps.py` (incluindo `cameras_permitidas`).
- **Câmeras e Inferência (`app/cameras/`, `app/inference/`)**:
  - `app/cameras/drivers/`: `base.py`, `rtsp_template.py`, `onvif.py`, `custom.py`, `local.py`, `__init__.py`.
  - `app/cameras/`: `rtsp_probe.py`, `tester.py`, `zones.py`, `motion.py`, `capture.py` (substitui `vision/capture.py`), `manager.py`, `discovery.py`.
  - `app/inference/worker.py`: `InferenceWorker` compartilhado (substitui `vision/worker.py`).
- **Services (`app/services/`)**: `auth_service.py`, `users_service.py`, `cameras_service.py`, `events_service.py`, `system_service.py`.
- **Controllers (`app/controllers/`)**: `api/` (`auth_controller.py`, `users_controller.py`, `cameras_controller.py`, `system_controller.py`, `events_controller.py`, `ws_controller.py`), `ui/ui_controller.py`, `pages_controller.py`, `admin_pages_controller.py`.
- **Views (`app/views/`)**: Bootstrap 5.3 preservado em `templates/base.html`, `templates/auth/`, `templates/account/`, `templates/admin/`, `templates/pages/`, `templates/partials/` e `static/js/` (`app.js`, `camera-grid.js`, `zones-editor.js`).

## (c) Decisões Tomadas

1. **Preservação de dados na migração 0002**: Mantida a migração `0001_initial_schema.py` intacta. A `0002_admin_cameras.py` converte `usuario` e `evento` com `render_as_batch=True` e `PRAGMA foreign_keys=OFF` temporário.
2. **Transição bcrypt → Argon2id**: Mantido `bcrypt==4.0.1` apenas para validar hashes legados no login e regravar em Argon2id; `passlib` removido.
3. **Bootstrap 5.3**: Mantido como framework visual em todas as telas novas (`/login`, `/conta`, `/admin/*`, grade multi-câmera, assistente e editor de zonas).
4. **Setup inicial solicitado**: `scripts/create_admin.py` mantém a política forte por padrão e aceita `--forcar` para permitir criação explícita de credencial de desenvolvimento (`admin`/`admin`) solicitada pelo usuário.
