# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Projeto

Sistema web de reconhecimento facial residencial (FastAPI + SQLModel/SQLite + InsightFace `buffalo_l`) para uma ou mais câmeras IP (RTSP/ONVIF), com modo noturno infravermelho, alertas em tempo real (WebSocket + Telegram) e avaliação de acurácia. Código, UI, comentários e commits estão em **português (pt-BR)**; mantenha esse idioma.

As fontes de verdade de requisitos são `ESPECIFICACAO_DESENVOLVIMENTO.md` (base) e `ESPECIFICACAO_ADMIN_CAMERAS.md` (autenticação, sessões, usuários, admin e multi-câmera — **prevalece** em caso de conflito). Os comentários no código citam seções delas (ex.: `§4.10`). `docs/PLANO_AJUSTES.md` mapeia a migração v1 → v2 (single-camera/bcrypt → multi-câmera/Argon2id).

## Comandos

O ambiente é Windows; o virtualenv e os dados ficam **fora** do projeto (OneDrive sincronizaria tudo): `C:\VisaoData\.venv` e `DATA_DIR=C:\VisaoData`.

```powershell
C:\VisaoData\.venv\Scripts\pip.exe install -r requirements.txt     # ou requirements-gpu.txt
copy .env.example .env                                              # defina SECRET_KEY (>=16 chars, não o valor de exemplo)
C:\VisaoData\.venv\Scripts\python.exe scripts\create_admin.py       # primeiro admin (--forcar relaxa a política de senha)
.\run.bat                                                           # = python -m app (uvicorn, workers=1)

C:\VisaoData\.venv\Scripts\pytest.exe -v
C:\VisaoData\.venv\Scripts\pytest.exe tests\test_tracker.py::test_nome -v   # um único teste
C:\VisaoData\.venv\Scripts\ruff.exe check app scripts tests
```

Ruff: line-length 100, regras `E,F,I,W` (E501 ignorado). Pytest usa `pythonpath=["."]` e o marker `slow` (testes com modelos/vídeos reais).

Migrações: `run_migrations()` roda `alembic upgrade head` automaticamente no startup do app e nas fixtures de teste. Para criar uma nova: `alembic revision -m "..."` (as migrações usam `render_as_batch=True` por causa do SQLite; `0002` desliga FKs temporariamente via PRAGMA).

Scripts CLI em `scripts/` (sync de fotos, clusters, rotulagem, avaliação, teste de stream, reconhecimento ao vivo) são descritos no README.

## Arquitetura

MVC sobre FastAPI, com regras de negócio em `app/services/`:

- **Model** — `app/models/entities.py` (entidades SQLModel, fonte única) e `schemas.py` (Pydantic). `app/db/models.py` é só um reexport para o Alembic. `app/db/session.py` mantém um cache de engines SQLite (WAL, FKs ON) por caminho; `get_session` é a dependência FastAPI e `session_scope` serve para threads/CLI.
- **Controller** — `app/controllers/api/*_controller.py` (JSON, WebSocket `/ws/eventos`, stream MJPEG `/stream/{id}.mjpeg`), `controllers/ui/` (parciais HTMX), `pages_controller.py` (login, conta, ao vivo, eventos, redirects 301 das rotas antigas) e `admin_pages_controller.py` (`/admin/*`). Todos os routers são registrados em `create_app()` em `app/main.py`.
- **View** — templates Jinja2 + Bootstrap 5.3/HTMX/Chart.js em `app/views/templates`, estáticos em `app/views/static` (único diretório montado em `/static`; **nunca montar `DATA_DIR`**).
- **Services** (`app/services/`) — auth, usuários, câmeras, eventos, pessoas, fontes, config, auditoria, sistema. Controllers devem delegar a eles.

### Ciclo de vida e threads (`app/main.py`)

`create_app()` devolve a app com um `lifespan` que: valida `SECRET_KEY` → cria pastas de `DATA_DIR` → roda migrações → cria câmera via `BOOTSTRAP_CAMERA_*` se a tabela estiver vazia → instancia `EventHub`, `EvaluationService`, `PhotoSyncService`, `DiscoveryManager` e `CameraManager` → agenda dois loops asyncio (sync periódico local/Drive; backup às 03:00 e retenção às 03:30). Tudo isso fica em `app.state`.

**A app exige 1 worker** (estado em memória: galerias, threads de captura, EventHub). Não use `--workers >1`.

Fluxo de reconhecimento: `CameraManager` (`app/cameras/manager.py`) mantém uma `CameraCaptureThread` por câmera (driver por fabricante em `app/cameras/drivers/`: rtsp_template, onvif, custom, local; detecção de movimento e zonas em `motion.py`/`zones.py`) e **um único** `InferenceWorker` compartilhado (`app/inference/worker.py`) que percorre as câmeras em rodízio respeitando `MAX_ANALYSIS_FPS_TOTAL`. O worker usa `app/vision/` (`face_engine` InsightFace, `gallery` dia/noite em memória, `tracker` com votação temporal e histerese de modo IR, `annotate`) e publica eventos via `EventHub.publish_from_thread` (ponte thread → loop asyncio → WebSocket/Telegram em `app/alerts/`). Alterações de câmera em runtime passam por `CameraManager.recarregar()`.

Fontes de fotos (`app/sources/`): `local`, `drive` (conta de serviço, opcional), `upload`; `sync.py` faz sincronização incremental com dedupe SHA-256 e `clustering.py` agrupa com DBSCAN. `app/evaluation/` faz avaliação leave-one-out e métricas de produção; é disparada com debounce após sync.

### Configuração em duas camadas

1. `app/config.py::Settings` (pydantic-settings, lê `.env`; sobrescreva em testes com `Settings(...)`).
2. Chaves **dinâmicas** editáveis pela UI, whitelist em `DYNAMIC_CONFIG_SPECS` (validadas por `validate_dynamic_config_value`) e gravadas na tabela `configuracao`; `services/config_service.get_effective_config()` mescla as duas (DB vence). Para tornar um parâmetro editável na UI, adicione-o a `DYNAMIC_CONFIG_SPECS` e leia-o via `get_effective_config`, não direto de `Settings`.

Flags `enable_vision_worker` / `enable_scheduler` desligam threads e loops (usadas nos testes).

### Segurança (`app/security/`)

Sessões no servidor (tabela `sessao`, cookie), Argon2id (`passwords.py`; hashes bcrypt legados são aceitos e re-hasheados no login), CSRF, rate limit de login, Fernet para segredos de câmera (`crypto.py`), e `deps.py` com `get_current_auth` / `cameras_permitidas` (RBAC por câmera). `app/config.mask_secret_url` mascara senhas RTSP e tokens em logs.

## Regras que não são óbvias

- **Proibido `cv2.imread`/`cv2.imwrite`**: o caminho do projeto tem acento ("Área") e falha no Windows. Use `read_image()` / `write_image()` de `app/imageio.py` (também lê HEIC).
- **Nada de dados na pasta do projeto**: fotos, recortes, banco, backups, logs e segredos vão para `DATA_DIR`. `Fotos/` e `*.json` estão no `.gitignore`; nunca commitar `.env`, chave JSON do Google, senha RTSP ou token do Telegram.
- Horários são guardados em UTC e convertidos com `app/timeutil.py` (`utc_now`, `to_local`).
- Os modelos `buffalo_l` do InsightFace são apenas para uso pessoal/não comercial.

## Testes

`tests/conftest.py` fornece `temp_settings` (DATA_DIR em `tmp_path`, migrações aplicadas, worker e scheduler desligados), `db_session`, `app_client` (TestClient com admin `admin@casa.local` e visualizador `vis@casa.local`, senha `SenhaForte123!`) e `FakeFaceEngine` (embeddings determinísticos a partir do pixel `bgr[0,0,2]`; use `create_synthetic_face_image(path, marker_r=...)` para controlar a identidade). Testes não precisam de modelo real nem de câmera.

## Documentação desatualizada

O `CHANGELOG.md` ainda cita `app/security.py` (agora é o pacote `app/security/`) e o README descreve `/stream/live.mjpeg` e uma única câmera Yoosee; a arquitetura atual é multi-câmera (`/stream/{id}.mjpeg`, `/admin/*`). Em caso de dúvida, prevalecem o código e `ESPECIFICACAO_ADMIN_CAMERAS.md`.
