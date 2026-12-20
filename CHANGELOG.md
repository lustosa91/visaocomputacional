# Changelog

## [2.0.0] - 2026-12-19

### Adicionado
- **Login, Sessões no Servidor e Segurança (`ESPECIFICACAO_ADMIN_CAMERAS.md`)**:
  - Hash de senhas com **Argon2id** (`argon2-cffi`) e validação transparente com rehash automático de hashes **bcrypt** legados no login.
  - Sessões persistidas no servidor (`sessao`, cookie `sid` `HttpOnly`), duração configurável (`12h` ou `30d` deslizante), revogação automática ao trocar/redefinir senha, desativar ou mudar papel.
  - Proteção CSRF por token de sessão + *double-submit* no `/login`, validação estrita de `?next=` contra *open redirect*, política de senhas, troca obrigatória (`trocar_senha`), proteção contra enumeração por tempo e limite de tentativas calculado em `tentativa_login` (5/e-mail, 20/IP).
  - Tela **Minha conta** (`/conta`, `/conta/trocar-senha`) e script `scripts/reset_password.py`.
- **Múltiplas Câmeras e Drivers por Fabricante**:
  - 12 drivers em `app/cameras/drivers/` (`yoosee`, `intelbras`, `dahua`, `hikvision`, `ezviz`, `tapo`, `reolink`, `onvif`, `rtsp_personalizado`, `mjpeg_http`, `webcam`, `arquivo`), com codificação segura de credenciais na URL (`urllib.parse.quote(safe="")`) e cifra Fernet (`DATA_DIR/secrets/app.key`).
  - Diagnóstico de conexão em 5 etapas (`rtsp_probe.py` com Digest/Basic Auth e proteção SSRF), assistente em `/admin/cameras/nova`, descoberta ONVIF (WS-Discovery) + varredura RTSP (`/admin/cameras/descobrir`) e detecção de IP alterado.
  - `CameraManager`, `CaptureThread` por câmera (`open_capture` com lock global), `InferenceWorker` compartilhado com orçamento `MAX_ANALYSIS_FPS_TOTAL`, filtro de movimento por zona e editor visual de zonas em `<canvas>` (`zones-editor.js`).
  - Grade ao vivo multi-câmera em `/` com snapshots a cada 1 s e modal ampliado MJPEG (`/stream/{id}.mjpeg`), controle de acesso por câmera (`cameras_permitidas`, retornando 404 quando negado).
- **Área Administrativa (`/admin/*`)**:
  - Painel `/admin` com atualização HTMX a cada 15 s, `/admin/usuarios`, `/admin/sistema` (status `psutil`/`nvidia-ml-py`, logs mascarados e backups) e `/admin/auditoria`.
  - Redirecionamentos HTTP 301 das rotas antigas (`/rotular`, `/pessoas`, `/enviar`, `/desempenho`, `/config`) para `/admin/*`.
- **Migração `0002_admin_cameras`**:
  - Preserva integralmente a migração `0001_initial_schema` e dados existentes, migrando `VIDEO_SOURCE`/`CAMERA_NAME` e convertendo `evento.camera` para `evento.camera_id`.
- **Configuração de Debug no VS Code**: `.vscode/launch.json` e `.vscode/settings.json`.

## [1.0.0] - 2026-12-19
- Versão inicial MVC + Bootstrap 5.3 com câmera única, fontes de fotos, rotulagem, avaliação e alertas.
