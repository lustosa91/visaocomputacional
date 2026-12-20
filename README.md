# Sistema de Reconhecimento Facial Residencial — Visão Casa

Sistema web em arquitetura **MVC (Model-View-Controller)** com interface responsiva em **Bootstrap 5.3** para monitoramento e reconhecimento facial com **múltiplas câmeras** (drivers Yoosee, Intelbras, Dahua, Hikvision, EZVIZ, Tapo, Reolink, ONVIF, RTSP, HTTP/MJPEG, Webcam e Arquivo), visão noturna infravermelha, fontes de fotos (Google Drive opcional, pasta local e upload), avaliação de acurácia e alertas em tempo real (WebSocket + Telegram).

## Arquitetura (MVC + Bootstrap 5)

- **Model (`app/models/`, `app/db/`)**: Entidades SQLModel, SQLite em modo WAL (`PRAGMA foreign_keys=ON`) e migrações Alembic (`0001_initial_schema` e `0002_admin_cameras`, `render_as_batch=True`).
- **Segurança (`app/security/`)**: Argon2id (`argon2-cffi`) com rehash automático de hashes bcrypt legados, sessões persistidas no servidor (`sessao`, cookie `sid`), CSRF por sessão + *double-submit* no login, bloqueio por e-mail/IP em `tentativa_login`, cifra Fernet para senhas das câmeras (`DATA_DIR\secrets\app.key`) e controle de acesso por câmera (`cameras_permitidas`).
- **Câmeras e Inferência (`app/cameras/`, `app/inference/`)**: Drivers por fabricante, sonda RTSP (Digest/Basic) com proteção SSRF, `CameraManager`, `CameraCaptureThread` por câmera com filtro de movimento e zonas de interesse, e `InferenceWorker` compartilhado (ArcFace `buffalo_l` + k-NN `k=1` com rejeição por limiar).
- **Controller (`app/controllers/`)**: APIs JSON (`/api/*`), WebSocket (`/ws/eventos`), streams (`/stream/{id}.mjpeg`), parciais HTMX (`/ui/*`), páginas comuns (`/`, `/eventos`, `/conta`) e área administrativa (`/admin/*`).
- **View (`app/views/`)**: Bootstrap 5.3, HTMX, Chart.js, grade ao vivo com snapshots de 1 s + modal MJPEG e editor de zonas em `<canvas>`.

## Requisitos e Instalação (Windows 10/11 x64)

Os dados (`C:\VisaoData`) e o virtualenv (`C:\VisaoData\.venv`) ficam **fora** da pasta do projeto para evitar sincronização pelo OneDrive.

```powershell
New-Item -ItemType Directory -Force -Path C:\VisaoData
python -m venv C:\VisaoData\.venv
C:\VisaoData\.venv\Scripts\pip.exe install -r requirements.txt
# Para GPU NVIDIA: usar requirements-gpu.txt

copy .env.example .env
# Edite o .env e defina uma SECRET_KEY longa e aleatória.
```

## Como Rodar e Debugar

1. Crie o primeiro administrador:
   ```powershell
   C:\VisaoData\.venv\Scripts\python.exe scripts\create_admin.py
   ```
2. Inicie a aplicação (sempre com **1 worker**):
   ```powershell
   .\run.bat
   ```
   Ou pelo **VS Code** (`F5` com o perfil `"FastAPI — Visão Casa (Debug + Reload)"` configurado em `.vscode/launch.json`).
3. No primeiro acesso como administrador, o sistema abre `/primeiro-acesso` para cadastrar a primeira câmera (Yoosee pré-selecionada).
4. **Dica de rede**: reserve o IP da câmera no roteador (DHCP fixo). Para acessar pelo celular na rede local, libere a porta `8000/TCP` no Firewall do Windows **apenas para redes privadas**.

## Scripts CLI Úteis

- Validar stream (Fase 0): `python scripts/test_stream.py --camera 1` ou `--source rtsp://...`
- Cadastrar câmera via CLI: `python scripts/add_camera.py --nome Portão --driver yoosee --host 192.168.1.65`
- Redefinir senha de usuário: `python scripts/reset_password.py --email admin@casa.local`
- Sincronizar fotos / rotular / avaliar / reconhecer no terminal: `scripts/sync_fotos.py`, `scripts/review_clusters.py`, `scripts/label.py`, `scripts/evaluate.py`, `scripts/recognize_live.py`.

## Testes e Lint

```powershell
C:\VisaoData\.venv\Scripts\pytest.exe -v
C:\VisaoData\.venv\Scripts\ruff.exe check app scripts tests
```

## Notas e Padrões (Seção 17 / Seção 12)

- Senhas das câmeras nunca vão para `.env`, logs ou respostas de API: são digitadas no assistente e cifradas com `DATA_DIR\secrets\app.key` (faça backup desse arquivo junto com o banco).
- Os modelos `buffalo_l` do InsightFace são licenciados apenas para uso pessoal/não comercial.
- Se existir `VIDEO_SOURCE` legado no `.env` ao migrar da v1.0.0, a migração `0002` cria a câmera automaticamente; depois disso, remova `VIDEO_SOURCE`, `RTSP_TRANSPORT` e `CAMERA_NAME` do `.env`.
