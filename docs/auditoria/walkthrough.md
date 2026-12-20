# Walkthrough Final — Auditoria Técnica e Correções (`auditoria/revisao-geral`)

- **Branch:** `auditoria/revisao-geral` (base: `main` @ `d5b0877`, sem merge na `main`)
- **Backup SQLite pré-auditoria:** `C:\VisaoData\backups\visao-pre-auditoria.sqlite3` (471.040 bytes)
- **Data:** 2026-12-20

---

## 1. Achados Corrigidos (por Onda e Commit)

### Onda 1 (Críticos e Altos)
| ID | Commit | Resumo da correção |
|---|---|---|
| `C-01` | `528825c` | Mantém cliente ONVIF aberto durante `GetStreamUri` e registra falhas em log. |
| `S-01` | `353bbe1` | Remove credenciais em claro de `camera.urls_resolvidas` no SQLite e na resposta JSON de `/api/cameras/*/testar`. |
| `S-02` | `21aed48` | Bloqueia bypass SSRF em `mjpeg_http` e `rtsp_personalizado`, restringe esquemas a `http/https/rtsp/rtsps` e bloqueia IPs link-local/reservados. |
| `B-01` | `4633071` | Adiciona `get_locked_emails_any_ip` para restaurar badge `Bloqueado` e botão `Desbloquear` em `/admin/usuarios`. |
| `B-03` | `c06a9a2` | Garante liberação dos locks em `DiscoveryManager` e `PhotoSyncService` se o `commit()` de auditoria falhar. |
| `B-04` | `aea9e59` | Limita leitura de uploads em RAM por chunks após validar contagem, protege `cv2.imdecode` por dimensões/pixels (`8000×8000`, `40M px`) e remove fallback por extensão no Pillow. |

### Onda 2 (Altos e Segurança)
| ID | Commit | Resumo da correção |
|---|---|---|
| `B-02` + `S-06` | `cbd2d0c` | Desacopla fila dedicada para o Telegram no `EventHub`, limita tamanho de fila, move consultas de sessão/permissão para `asyncio.to_thread` e restringe mensagens sem `camera_id` (`sync`) a admins. |
| `V-01` | `8f90d5a` | Configura `CAP_PROP_BUFFERSIZE=1`, usa `rtsp_timeout_seconds` dinâmico em `open_capture` e redimensiona o frame antes de `draw_annotations` (escalando bboxes sem mutar estado). |
| `O-01` | `a5355a2` | Pagina `list_faces` (sem carregar BLOBs), `list_audit_entries`, `list_sync_history` e `/api/avaliacao/historico` em SQL, agrega contagens do painel em SQL, filtra `sha256.in_()` no upload e elimina N+1 em `run_daily_retention`. |
| `O-02` | `3950039` | Remove violação `app.db -> app.services` em `maintenance.py` e separa inferência ONNX das transações/write locks SQLite no cadastro guiado e no recálculo noturno. |
| `S-03` | `fc663a2`, `a26dc1d` | Corrige máscara `_password=`/`rtsps://` em `mask_secret_url`, suporta `X-Forwarded-Proto` de proxy confiável, omite `snapshot_path` no detalhe de eventos e oculta campos de rede de câmeras para `visualizador`. |
| `S-04` | `48d4610` | Elimina DOM XSS em `upload.html`/`users.html`, usa `|tojson` em `camera_wizard.html`, revalida sessão WS por `time.monotonic()`, valida `id_externo`/extensão no Drive e bloqueia CRLF no probe RTSP. |

### Onda 3 (Médios e UX Incremental)
| ID | Commit | Resumo da correção |
|---|---|---|
| `B-05` | `099c1ae` | Move checagens síncronas de DB/rede no MJPEG e `discovery` para `asyncio.to_thread` e converte rotas puramente síncronas de `faces_controller` para `def` + `BackgroundTasks`. |
| `B-06` | `6d609e9` | Corrige fuso horário (`tz=timezone.utc` + `to_local`) em `list_backups`, no gráfico de `/admin/desempenho` e na legenda do Telegram (usando `ocorrido_em`). |
| `V-02` | `9755d77` | Preserva status `erro_credencial`, aplica timeout de 15 s na resolução ONVIF da thread de captura, zera FPS ao cair, poda dicts de câmeras removidas no worker e suporta frames 1/4 canais (GRAY/BGRA). |
| `B-07` | `b5de540` | Garante `nvmlShutdown()` no `finally`, `handler.close()` ao reconfigurar logging, reagendamento da avaliação ao excluir/alterar pessoa, filtro `embedding_model` no clustering e clamp/validação em `ZoneMask`. |
| `U-01` | `874effb` | Atualiza badges `X/Y online` via WebSocket na topbar/sidebar, formata `ultimo_quadro_em` em horário local, adiciona miniatura + hora local no toast de desconhecido e corrige `config.html`. |
| `U-02` | `cb2b618` | Garante alvos de toque `≥ 44 px` na navegação mobile, melhora contraste AA (`#525960`), associa `for=`/`id`, adiciona paginação em Auditoria, botão `Desfazer` em Rotular e estado de carregamento nos botões de Sistema. |

### Onda 4 (Baixos e Hardening)
| ID | Commit | Resumo da correção |
|---|---|---|
| `B-08` | `224f317` | Aplica `chmod 0600` em chaves privadas em POSIX, define timeout HTTP de 30 s no cliente Drive, troca caminho hardcoded por `Path.home() / "Pictures"` e reforça `.gitignore` (`*.pem`, `*.key`, `*.db`). |

---

## 2. Comparativo Linha de Base (Fase 0 × Fase 4)

| Verificação | Fase 0 (Baseline `d5b0877`) | Fase 4 (Pós-correções) |
|---|---|---|
| `pytest -q -m "not slow"` | 159 passed | **184 passed** (0 falhas) |
| `ruff check app scripts tests` | 0 erros | **0 erros** (`All checks passed!`) |
| `node --check app/views/static/js/app.js` | — | **0 erros** |
| `bandit -r app scripts -q -ll` | 4 High (`B324` MD5 RTSP Digest) + 1 Med (`B104` `0.0.0.0`) | **Idêntico** (4 High + 1 Med — falsos positivos conhecidos, 0 novos) |
| `pip-audit -r requirements.txt` | 0 CVEs | **0 CVEs** (`No known vulnerabilities found`) |
| `mypy app --ignore-missing-imports --no-error-summary` | 186 linhas | 270 linhas (novos módulos/anotações sem regressão funcional) |
| Latência mediana (`/health` … `/admin/config`) | 3,81 ms – 12,61 ms | **2,86 ms – 8,31 ms** |
| Soak test (60 s, captura + inferência) | 15 s (`FakeFaceEngine`): 236,5 → 248,3 MB | **60 s (`InsightFace buffalo_l` real)**: pós-warmup `t=10s→60s` **594,6 → 601,8 MB (+7,2 MB)**, `worker_alive=True`, sem travamento |

---

## 3. Jornadas de UX (Antes × Depois — `390×844` e `1440×900`)

| # | Jornada | Meta | Antes | Depois | Status |
|---|---|---|---|---|---|
| 1 | Ver último alerta de desconhecido (foto + horário) | ≤ 2 toques | 1 toque (toast sem foto/hora) | **1 toque** (toast com miniatura e horário local) | **PASSOU** |
| 2 | Ver quem está/passou agora | ≤ 1 toque | 0–1 toque (data UTC crua) | **0–1 toque** (horário local formatado) | **PASSOU** |
| 3 | Cadastrar novo morador | ≤ 5 passos | 4 passos mobile / 3 desktop | 4 passos mobile / 3 desktop | **PASSOU** |
| 4 | Corrigir identificação errada | ≤ 3 toques | 1–3 toques | 1–3 toques | **PASSOU** |
| 5 | Marcar desconhecido como conhecido | ≤ 3 toques | **4 toques** | **4 toques** *(aguarda aprovação `A-04`)* | **PENDENTE (`A-04`)** |
| 6 | Ver acurácia do reconhecimento | ≤ 2 toques | 1 toque | 1 toque *(melhorias estatísticas em `A-01`)* | **PASSOU** |
| 7 | Trocar pasta de fotos (Drive ↔ local) | ≤ 4 passos | 3 (ou 5+ nova) | 3 (ou 5+ nova) | **PARCIAL** |
| 8 | Silenciar alertas temporariamente | ≤ 2 toques | 2 toques | 2 toques | **PASSOU** |
| 9 | Ver histórico de um dia específico | ≤ 3 toques | 3 toques | 3 toques *(colapso de filtros em `A-04`)* | **PASSOU** |
| 10 | Saber se a câmera está offline | 0 toques | 0 toques (badge topo estático) | **0 toques** (badge `X/Y online` atualizado via WS) | **PASSOU** |

Todos os prints capturados em desktop (`1440×900`) e mobile (`390×844`) apresentaram **0 overflow horizontal** (`overflow: false`) e **0 erros JS de aplicação**.

---

## 4. Credenciais e Segurança do Histórico

- Nenhuma credencial (token Telegram, senha RTSP/Yoosee, chave OAuth/SA do Google Drive ou `app.key`) foi encontrada no histórico Git. **Nenhuma rotação emergencial por vazamento em Git é necessária.**

---

## 5. Itens Pendentes Aguardando Aprovação (`A-01` .. `A-06`)

Nenhum dos itens abaixo foi alterado durante a auditoria por exigirem aprovação prévia (Regra 6):

1. **`A-01` (Crítico/Alto):** Corrigir bug do limite superior de Wilson (`C-02` em `metrics.py`, que força `limiar_sugerido = 0,35` quando há 30–199 impostores), separar impostores reais/sintéticos e adotar leave-one-session-out no cadastro guiado.
2. **`A-02` (Alto):** Exigir confirmação/opção explícita antes de promover rostos `baixa_qualidade` para a galeria oficial na revisão de eventos.
3. **`A-03` (Médio):** Separar falsa aceitação de troca de morador e incluir recall de desconhecidos em `app/evaluation/production.py`.
4. **`A-04` (Médio / UX):** Chips de 1 toque em `event_detail.html` (resolver Jornada 5 para ≤ 3 toques), colapso de filtros no mobile em `events.html` e reorganização de menus (`/admin/enviar`).
5. **`A-05` (Médio):** Orçamento de FPS dinâmico (escalar apenas câmeras com movimento ativo) e limiar configurável/noturno no cadastro guiado.
6. **`A-06` (Médio/Baixo):** Migração `0004` (índices compostos + retenção de `tentativa_login`/`auditoria`), autenticação Bearer + CORS para app mobile nativo, separação `requirements-dev.txt` e eventual troca de modelo (`buffalo_l` → `buffalo_s` ou YuNet+SFace comercial).

---

## 6. Diagnóstico: Cadeira Gamer Reconhecida como Pessoa/Rosto

Em inspeção somente leitura do banco real (`C:\VisaoData\db\visao.sqlite3`) e das imagens capturadas pela câmera `Camera TESTE` (ID `1`, driver `icsee`):

- **Eventos identificados:**
  - **Evento `#5`** (`2026-12-20 18:06:45 BRT` / `21:06:45 UTC`): `tipo="desconhecido"`, `score=0.064`, `det_score=0.615`, `quality_score=0.889`, `bbox=[1519.95, 543.02, 2090.04, 1284.79]` (~570×741 px).
  - **Evento `#6`** (`2026-12-20 18:08:05 BRT` / `21:08:05 UTC`): `tipo="desconhecido"`, `score=0.064`, `det_score=0.616`, `quality_score=0.899`, `bbox=[1536.0, 575.7, 2086.93, 1291.61]` (~551×716 px).
- **Por que aconteceu (causa raiz):**
  1. **Pareidolia geométrica na cadeira `TRMAX`:** Os dois furos vazados simétricos no encosto simulam dois olhos escuros/iluminados; a costura central entre eles simula o nariz; e a almofada inclinada logo abaixo simula a boca/queixo. Isso fez o detector SCRFD (`InsightFace buffalo_l`) disparar com `det_score = 0.615–0.616` (acima do `min_det_score` padrão `0.5`).
  2. **Qualidade visual alta do falso positivo:** Como a área da cadeira é grande (~560×730 px), nítida e frontal (`yaw ≈ 0.5`), o filtro de qualidade aprovou com `quality_score ≈ 0.89`.
  3. **Sem correspondência com moradores (`score = 0.064`):** O sistema **não** confundiu a cadeira com nenhum morador específico; marcou corretamente como `Desconhecido` (similaridade 0,06).
  4. **Confirmação em frames estáticos:** A câmera estava com `zonas = {"zonas":[]}` (sem máscara de exclusão/interesse). Qualquer leve movimento no ambiente (ex.: cortina, luz, reflexo na janela) ativa a janela de análise do `MotionDetector`, e como a cadeira permanece parada na mesma posição durante 5+ frames consecutivos, o `FaceTracker` acumula os votos necessários e confirma o evento.
- **Como resolver (opções recomendadas):**
  1. **Mais rápido (zero alteração de código):** Na edição da câmera (`/admin/cameras`), desenhar uma **zona de interesse** cobrindo a porta/passagem e deixando a cadeira gamer fora da zona.
  2. **Reforço no detector (requer ajuste simples):** Subir `MIN_DET_SCORE` no `.env` (ex.: `0.65` ou `0.68` — a cadeira deu `0.615–0.616`, enquanto rostos reais da mesma câmera nos eventos `#4`, `#11`, `#22`, `#23`, `#27` deram `0.76–0.88`).
  3. **Solução definitiva de código (se desejar implementar depois):** Adicionar filtro de **objeto estático** no `FaceTracker` ou exigir variação mínima de movimento dentro da própria `bbox` do rosto antes de confirmar evento `desconhecido`.
