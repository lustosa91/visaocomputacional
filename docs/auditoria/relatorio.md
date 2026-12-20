# Relatório de Auditoria Técnica Completa — `ProjetoVisaoComputacional`

- **Branch:** `auditoria/revisao-geral` (base: `main` @ `d5b0877`)
- **Data:** 2026-12-20
- **Backup pré-auditoria:** `C:\VisaoData\backups\visao-pre-auditoria.sqlite3` (471.040 bytes)

---

## 0. Linha de Base (Fase 0)

| Verificação | Resultado Baseline |
|---|---|
| `pytest -q -m "not slow"` | **159 passed** (0 falhas, 280 warnings — Starlette `httpx2` + SQLite Python 3.12 datetime adapter) |
| `ruff check app scripts tests` | **All checks passed!** (0 erros) |
| `mypy app --ignore-missing-imports --no-error-summary` | **186** mensagens/erros de tipagem |
| `bandit -r app scripts -q -ll` | 4 High (`B324` MD5 em `rtsp_probe.py` para Digest Auth RFC) + 1 Medium (`B104` `host="0.0.0.0"` em `config.py`) — falsos positivos conhecidos |
| `pip-audit -r requirements.txt` | **No known vulnerabilities found** |
| Histórico Git (segredos) | Limpo (sem `.env`, `.key`, `.pem`, `*sa.json`) |
| Latência HTTP (mediana de 5) | `/health` 3,81 ms · `/login` 9,95 ms · `/` 10,91 ms · `/eventos` 12,61 ms · `/admin` 11,14 ms · `/admin/desempenho` 11,24 ms · `/admin/cameras` 8,78 ms · `/admin/usuarios` 10,15 ms · `/admin/config` 12,47 ms |
| Captura + Inferência (15 s, MP4 sintético + `FakeFaceEngine`) | RSS 236,5 MB → 248,3 MB (estável) · CPU ~2,0% |

---

## 1. Resumo Executivo

### Notas por Área (0 a 10)

| Área | Nota | Síntese |
|---|---:|---|
| 1. Bugs e Robustez | **6,0 / 10** | Base resiliente com backoff em threads, mas há quebra no driver ONVIF, regressão no status `bloqueado`, bloqueio de WS pelo Telegram e locks sem `try/except` no commit. |
| 2. Visão Computacional e Captura | **6,5 / 10** | Pipeline BGR/ArcFace/cosseno e histerese dia/noite corretos; falta `BUFFERSIZE=1`, resize ocorre após Pillow em full-res, ping-pong `erro_credencial`↔`offline` e telemetria FPS não zera. |
| 3. Acurácia e Métricas | **5,0 / 10** | Bug matemático em `limiar_sugerido` (Wilson `30..199` cai sempre para `0,35`), vazamento intra-sessão no cadastro guiado e promoção automática de `baixa_qualidade` na revisão de eventos. |
| 4. ORM e Banco | **6,8 / 10** | WAL, FK ON e CHECK constraints fortes, `list_events` paginado em SQL; porém `list_faces`/`auditoria`/`sync`/`avaliacao` paginam em memória carregando BLOBs e faltam índices. |
| 5. Arquitetura | **6,5 / 10** | MVC claro, mas contrato `import-linter` (`app.db` → `app.services`) quebrado, queries/commits em controllers, `HTTPException` em serviços e API sem Bearer/CORS para app nativo. |
| 6. Tecnologias e Modelos | **7,2 / 10** | Stack Python 3.12 / FastAPI / SQLAlchemy 2.1 / ONNXRuntime 1.32 moderna; `buffalo_l` tem peso alto em CPU e licença não-comercial, e `requirements-gpu.txt` não tem pins. |
| 7. Segurança e Privacidade (OWASP + LGPD) | **7,0 / 10** | Argon2id, sessões SHA-256, CSRF, RBAC e CA local sólidos; restam senhas ONVIF em claro em `urls_resolvidas`, bypass SSRF em drivers custom e DOM XSS em `upload.html`. |
| 8. UX / UI | **6,8 / 10** | Pausa rápida de alertas, filtro por dia e cadastro guiado muito bons; Jornada 5 leva 4 toques, há >45 `<label>` sem `for=`, alvos <44 px fora de `.app-main` e badges de câmera não atualizam no topo. |

### 5 Riscos Mais Graves
1. **`C-01` (Crítico):** `OnvifDriver.resolver()` fecha o cliente HTTP antes de chamar `GetStreamUri` e engole o erro — toda câmera ONVIF falha ao resolver/conectar.
2. **`C-02` (Crítico — requer aprovação):** Bug matemático em `limiar_sugerido` faz toda residência com `30..199` consultas de impostor receber sugestão `0,35` mesmo com `FAR = 0%`, degradando a segurança se aplicado.
3. **`S-01` (Alto):** Credenciais ONVIF são gravadas em texto claro em `camera.urls_resolvidas` no SQLite e retornadas na resposta JSON de `/api/cameras/testar`.
4. **`S-02` (Alto):** Bypass de proteção anti-SSRF em `mjpeg_http` (quando `host` está preenchido) e `rtsp_personalizado` (via `caminho_personalizado`), além de permitir `file://` e `169.254.0.0/16` (link-local).
5. **`B-01` / `B-02` (Alto):** Regressão impede que contas bloqueadas exibam o botão "Desbloquear" em `/admin/usuarios`, e retries de rede do Telegram congelam o broadcast WebSocket de todas as câmeras no `EventHub`.

---

## 2. Tabela Completa de Achados

| ID | Sev. | Área | Arquivo:linha / Tela | Problema | Cenário de falha / evidência | Correção proposta | Precisa aprovação? |
|---|---|---|---|---|---|---|---|
| `C-01` | Crítico | Bugs / Visão | `app/cameras/drivers/onvif.py:82-136` | `camera.close()` roda antes de `GetStreamUri` e `except` engole erro | Toda câmera `onvif` falha com `OnvifError` | Mover `finally: await camera.close()` para após `GetStreamUri` e logar erro | Não |
| `C-02` | Crítico | Acurácia | `app/evaluation/metrics.py:253-286` | Limite superior de Wilson com `30..199` impostores > `0.01`, caindo para mínimo `0.35` | `evaluate_embeddings` com `far=0` e 42 impostores sugere `0.35` | Usar centro do platô no EER e revisar critério estatístico para `< 200` impostores | **Sim (`A-01`)** |
| `S-01` | Alto | Segurança | `app/cameras/drivers/onvif.py:155`, `tester.py:87-91`, `cameras_controller.py:258` | Senha ONVIF em texto claro em `camera.urls_resolvidas` e JSON do tester | Backup SQLite e API expõem senha sem Fernet | Sanitizar credenciais antes de salvar/retornar `urls_resolvidas` | Não |
| `S-02` | Alto | Segurança | `app/services/cameras_service.py:160`, `custom.py:53,113`, `rtsp_probe.py:32` | Bypass SSRF em `mjpeg_http`/`rtsp_personalizado`, esquemas arbitrários e link-local | `host=127.0.0.1` + `http://8.8.8.8/...`, `file://`, `169.254.x.x` passam | Validar host efetivo das URLs montadas, restringir esquemas e bloquear link-local/`0.0.0.0` | Não |
| `B-01` | Alto | Bugs | `app/services/users_service.py:59`, `ratelimit.py:72` | `list_users_detailed` passa `ip="__admin_check__"` ao lockout por `(email, IP)` | Conta bloqueada nunca exibe badge nem botão "Desbloquear" | Criar `is_account_locked_any_ip` em lote e usar em `list_users_detailed` | Não |
| `B-02` | Alto | Bugs / Arq. | `app/alerts/hub.py:37,76-143` | Telegram bloqueia `_dispatch_loop`, fila ilimitada e DB síncrono no event loop | Oscilação de rede trava WebSockets por ~50–90s | Fila dedicada ao Telegram, `maxsize` na fila principal e `to_thread` no broadcast | Não |
| `B-03` | Alto | Bugs | `app/controllers/api/cameras_controller.py:391`, `sources_controller.py:160` | Lock global sem `try/except` até criação da task em background | Falha no `commit()` de auditoria trava endpoints em HTTP 409 até reiniciar | Envolver até `create_task` em `try/except` liberando o lock | Não |
| `B-04` | Alto | Segurança / Bugs | `sources_controller.py:153`, `enrollment_controller.py:127`, `upload.py:88`, `browser_camera_service.py:79` | Leitura total em RAM antes de validar quantidade/tamanho; `cv2.imdecode` sem limite de pixels; fallback extensão Pillow | Upload de 300 fotos grandes ou BMP renomeado para `.jpg` ou decompression bomb | Validar contagem antes, ler em chunks, checar dimensões via Pillow e remover fallback | Não |
| `V-01` | Alto | Visão / Perf. | `app/cameras/opener.py:24-35`, `capture.py:224-243` | Sem `BUFFERSIZE=1`, timeout hardcoded 8s, anotação Pillow roda em resolução nativa antes do resize | Atraso acumulado RTSP e uso elevado de CPU por câmera | `BUFFERSIZE=1`, `rtsp_timeout_seconds` dinâmico e resize antes de `draw_annotations` | Não |
| `O-01` | Alto | ORM / Perf. | `faces_service.py:37`, `system_service.py:126,263`, `sources_service.py:222`, `evaluation_controller.py:73`, `upload.py:57`, `maintenance.py:80` | Paginação em memória carregando BLOBs/tabelas inteiras, `SELECT` de todos `sha256` e N+1 | Alto consumo de RAM/I/O conforme base cresce | `COUNT`/`LIMIT`/`OFFSET` em SQL sem BLOBs, `sha256.in_()` e query única de rostos | Não |
| `O-02` | Alto | ORM / Arq. | `enrollment_controller.py:140`, `sync.py:649`, `maintenance.py:16` | Write lock longo durante inferência ONNX e violação do contrato `import-linter` (`app.db`→`app.services`) | `database is locked` durante cadastro guiado/recálculo noturno | Inferência antes da transação de escrita, lock em `recalculate_night_embeddings` e leitura direta de `Configuracao` em `maintenance.py` | Não |
| `A-01` | Alto | Acurácia | `app/evaluation/metrics.py:128-214`, `evaluator.py:157` | Vazamento intra-sessão no LOO (cadastro guiado) e inflação de `n_consultas_impostor` | 2 moradores com 15 fotos cada geram 30 consultas impostor e ~100% LOO artificial | Leave-one-session-out e separação de impostores reais vs sintéticos | **Sim (`A-01`)** |
| `A-02` | Alto | Acurácia / UX | `app/services/events_service.py:173,238`, `worker.py:151` | Revisão de evento promove rostos `baixa_qualidade` direto para galeria sem aviso | Rosto borrado/perfil entra na galeria oficial do morador | Exigir confirmação / opção de revisar sem incluir na galeria | **Sim (`A-02`)** |
| `S-03` | Médio | Segurança | `config.py:224`, `deps.py:41`, `sessions.py:155`, `events_service.py:139`, `cameras_service.py:78` | Regex `_password=` falha no iCSee; XFF leftmost forjável; cookie `Secure` ignora `X-Forwarded-Proto`; API expõe `snapshot_path` e dados de rede para visualizador | Visualizador vê IP/usuário RTSP e caminho `C:\VisaoData\...` | Corrigir regex, XFF rightmost, `X-Forwarded-Proto`, omitir `snapshot_path` e filtrar campos para visualizador | Não |
| `S-04` | Médio | Segurança | `upload.html:97`, `camera_wizard.html:135`, `users.html:124`, `ws_controller.py:53`, `drive.py:300`, `rtsp_probe.py:72` | DOM XSS em `upload.html`; revalidação WS ignorada se cliente envia texto <5s; Drive cache sem regex/extensão segura; CRLF no RTSP probe | Script via erro em upload ou nome de arquivo malicioso no Drive | `textContent`, `|tojson`, checagem por `time.monotonic()`, sanitização de `id_externo`/extensão e bloqueio de `\r\n` | Não |
| `S-06` | Médio | Segurança | `app/alerts/hub.py:106-112` | Eventos `type="sync"` (sem `camera_id`) são enviados via WS para visualizadores | Visualizador recebe metadados de sync administrativo | Restringir mensagens sem `camera_id` a `admin` | Não |
| `B-05` | Médio | Bugs | `cameras_controller.py:351`, `faces_controller.py:101`, `discovery.py:125` | Operações síncronas (JPEG, NumPy, SQLite) dentro de rotas `async def` | Contenção de DB ou vários streams congelam event loop | `asyncio.to_thread` em MJPEG/discovery e `def` + `BackgroundTasks` em `faces_controller` | Não |
| `B-06` | Médio | Bugs | `system_service.py:102`, `admin_pages_controller.py:416`, `telegram.py:48` | Fuso horário incorreto em backups (dupla conversão -3h), gráfico (UTC) e legenda Telegram | Horários exibidos errados em 3h | `tz=timezone.utc` no `fromtimestamp`, `to_local` no gráfico e `ocorrido_em` na legenda | Não |
| `V-02` | Médio | Visão | `capture.py:199,201,322`, `worker.py:55,378`, `imageio.py:39`, `motion.py:57` | Ping-pong `erro_credencial`↔`offline`; ONVIF sem timeout; FPS não zera ao cair; dicts crescem; frames 1/4 canais quebram `cv2.split`/`cvtColor` | Falso alerta offline, travamento na parada da thread, crash em frame GRAY/BGRA | Preservar `erro_credencial`, `wait_for` no ONVIF, zerar FPS, podar dicts e normalizar BGR | Não |
| `B-07` | Médio | Bugs / Manut. | `system_service.py:72`, `logging_config.py:132`, `people_controller.py:52`, `clustering.py:20`, `zones.py:26` | `nvmlInit` sem `nvmlShutdown`; `FileHandler` não fechado; excluir pessoa não reagenda avaliação; clustering mistura `embedding_model` | Leak NVML, `ResourceWarning`, `/admin/desempenho` desatualizado | `nvmlShutdown` no `finally`, `handler.close()`, `schedule_debounced`, filtro `embedding_model` | Não |
| `U-01` | Médio | UX | `base.html:24,120`, `live.html:83`, `app.js:70`, `config.html:3,155,258` | Topbar/sidebar `X/Y online` não atualizam via WS; `ultimo_quadro_em` em ISO UTC; toast sem foto/hora; `config.html` aba Usuários com "Senha (6+)" e redirect errado | Usuário vê status desatualizado, data UTC crua e redirect perde aba | Atualizar badges via WS, formatar data local, foto+hora no toast, corrigir `config.html` e branding | Não |
| `U-02` | Médio | UX / A11y | `app.css`, templates | >45 `<label>` sem `for=`, alvos <44 px fora de `.app-main`, contraste AA pontual, falta paginação em Auditoria/Rotular, falta Desfazer em Rotular, falta feedback em Recalcular/Backup/Copiar | Dificuldade em toque mobile e leitores de tela | CSS 44 px + AA, `for=`/`id`, paginação, Desfazer, loading nos botões e estados vazios | Não |
| `A-03` | Médio | Acurácia | `app/evaluation/production.py:13-63` | Mistura falsa aceitação com troca de morador e omite recall de desconhecidos | Métrica de produção mistura gravidades diferentes | Separar campos e calcular recall de desconhecidos | **Sim (`A-03`)** |
| `A-04` | Médio | UX | `event_detail.html`, `events.html`, `base.html`, `config.html` | Jornada 5 exige 4 toques; 7 filtros abertos no mobile; abas duplicadas; `/admin/enviar` fora do menu | Fluxo mais longo no celular | Chips 1-toque no detalhe do evento, colapsar filtros e reorganizar menus | **Sim (`A-04`)** |
| `A-05` | Médio | Visão | `app/inference/worker.py:279`, `enrollment_service.py:39` | Orçamento FPS inclui câmeras sem movimento; cadastro guiado usa limiar hardcoded `0.45` sem modo noite | Câmera ativa sofre throttle desnecessário | Escalar apenas câmeras ativas com movimento e usar limiar/modo dinâmico | **Sim (`A-05`)** |
| `A-06` | Médio/Baixo | Arq. / ORM / Tec. | `entities.py`, `requirements.txt`, `main.py`, `pages/login.html` | Índices SQLite ausentes + retenção de logs; Bearer/CORS para app nativo; `matplotlib`/dev deps no runtime; modelo `buffalo_l` (não-comercial) | Crescimento de tabelas auxiliares e bloqueio para app mobile nativo | Migração `0004`, auth Bearer + CORS, `requirements-dev.txt` ou troca de modelo | **Sim (`A-06`)** |
| `B-08` | Baixo | Segurança / Higiene | `crypto.py:21`, `gerar_certificado.py:121`, `drive.py:130`, `config.py:112`, `.gitignore` | Chaves sem `chmod 0600` em POSIX; Drive sem timeout HTTP; caminho `rick2` hardcoded; `.gitignore` sem `*.pem`/`*.key` | Hardening de arquivo e portabilidade | `os.chmod(0o600)` em POSIX, `httplib2.Http(timeout=30)`, `Path.home() / "Pictures"`, atualizar `.gitignore` | Não |

---

## 3. Comparativo de Modelos e Arquitetura (Mermaid)

### 3.1 Comparativo de Modelos de Reconhecimento Facial

| Modelo / Stack | Precisão (CCTV / Ângulos / Blur) | Velocidade CPU Comum | Desempenho Noturno / IR | Licença dos Pesos | Manutenção no Projeto |
|---|---|---|---|---|---|
| **Atual: `buffalo_l`** (SCRFD-10GF + ArcFace R50, 512d) | Alta em frente/semi-perfil; cai em rosto pequeno (`det_size=640`) | Média/Baixa (~120–250 ms; ~4–8 FPS) | Bom (`embedding_cinza` + CLAHE) | Não comercial (WebFace600K) | Já integrado |
| **Alt. 1: `buffalo_s` / `buffalo_sc`** (SCRFD-500MF + MobileFaceNet, 512d) | Média-Alta (~2–4% abaixo do R50) | Alta (~35–70 ms; 3–4× mais rápido) | Regular a Bom | Não comercial (WebFace600K) | Muito fácil (troca por config + re-embedding) |
| **Alt. 2: YuNet + SFace** (OpenCV Zoo, 128d) | Média (melhor frontal, cai em perfil/IR) | Muito Alta (~15–35 ms) | Regular | **Comercialmente permissiva** (MIT / Apache 2.0) | Média (exige alterar `EMBEDDING_DIM=512` fixo) |
| **Alt. 3: SCRFD-2.5GF + AdaFace IR-50** (ONNX, 512d) | Muito Alta em blur/baixa resolução | Média (~90–200 ms) | Excelente | Não comercial (WebFace4M/12M) | Média (empacotar ONNX manualmente) |

### 3.2 Diagrama de Arquitetura (Atual vs. Proposta)

```mermaid
flowchart TD
    subgraph Atual["Arquitetura Atual (d5b0877)"]
        C1["Web / Mobile Browser"] --> API1["Controllers (alguns com queries/commits diretos)"]
        API1 --> Svc1["Services (acoplados a HTTPException)"]
        Svc1 --> DB1[("SQLite WAL (DEFERRED)")]
        Cap1["CaptureThread x N"] --> Inf1["InferenceWorker (FaceEngine #1)"]
        Inf1 --> Hub1["EventHub (Queue única: WS + Telegram sequencial)"]
        Maint1["db/maintenance.py"] -. "violação import-linter" .-> Svc1
    end
```

```mermaid
flowchart LR
    subgraph Proposta["Arquitetura Proposta"]
        Web["Browser (Cookie+CSRF)"] --> Auth["Auth Dual + Controllers Finos"]
        App["App Mobile (Bearer + CORS)"] --> Auth
        Auth --> UC["Use Cases puros (Exceções de Domínio)"]
        UC --> Repo["Repositories (SQL COUNT/LIMIT, UoW BEGIN IMMEDIATE)"]
        Repo --> DB2[("SQLite WAL")]
        Cap2["CaptureThread x N"] --> Inf2["InferenceWorker"]
        Inf2 --> Bus["EventBus Fan-out"]
        Bus --> WS2["WebSockets"]
        Bus --> TG2["Worker Telegram Desacoplado"]
    end
```

---

## 4. Linha de Base das 10 Jornadas de UX (`d5b0877`)

| # | Jornada | Meta | Mobile (390×844) | Desktop (1440×900) | Status | Gargalo |
|---|---|---|---|---|---|---|
| 1 | Último alerta de desconhecido (foto + horário) | ≤ 2 toques | 1 toque | 1 clique | **PASSOU** | Sem miniatura do rosto direto em `/` |
| 2 | Ver quem está/passou agora pela câmera | ≤ 1 toque | 0–1 toque | 0–1 clique | **PASSOU** | Falta último evento por card de câmera |
| 3 | Cadastrar novo morador com fotos | ≤ 5 passos | 4 passos | 3 passos | **PASSOU** | Upload de arquivos fora dos menus |
| 4 | Corrigir identificação errada | ≤ 3 toques | 1–3 toques | 1–3 cliques | **PASSOU** | 4 toques se partir da lista `/eventos` |
| 5 | Marcar desconhecido como conhecido | ≤ 3 toques | **4 toques** | **4 cliques** | **NÃO PASSOU** | Select + botão em `/eventos/{id}` |
| 6 | Ver acurácia do reconhecimento | ≤ 2 toques | 1 toque | 1 clique | **PASSOU** | Faltam Wilson CI, falhas e dados Noite |
| 7 | Trocar pasta de fotos (Drive ↔ local) | ≤ 4 passos | 3 (ou 5+ nova) | 2 (ou 4 nova) | **PARCIAL** | Estoura mobile ao cadastrar nova pasta |
| 8 | Silenciar alertas temporariamente | ≤ 2 toques | 2 toques | 2 cliques | **PASSOU** | Botão fica ativo mesmo sem galeria mínima |
| 9 | Ver histórico de um dia específico | ≤ 3 toques | 3 toques | 3 cliques | **PASSOU** | 7 filtros consomem 1ª dobra mobile |
| 10 | Saber se a câmera está offline | 0 toques | 0 toques | 0 cliques | **PASSOU** | Badges topo/sidebar não atualizam via WS |

---

## 5. Suspeitas Não Confirmadas e Pontos Fortes

- **Suspeitas descartadas:** `list_events` N+1/paginação em memória (já paginado em SQL); SQL injection (100% parametrizado); vazamento de `Session` (sempre em `with Session`); lógica/queries em templates Jinja2 (zero); inversão BGR↔RGB (consistente em todo pipeline); mistura euclidiana vs cosseno (100% cosseno normalizado L2); `except:` nu (zero); vazamento de `VideoCapture` (`finally: release()`); filtro `dia` em `/eventos` (conversão correta de fuso).
- **O que está bem feito:** Argon2id com rehash transparente de bcrypt; sessões por hash SHA-256; CSRF; `validate_next_url`; Fernet para senhas de câmera; `scripts/gerar_certificado.py` com CA efêmera; exclusão de disco apenas após `commit`; `PhotoSyncService` preservando rótulos em rename e erro; cooldown separado para rosto borrado vs nítido no Telegram; modais padronizados com `textContent` e prévia de impacto antes de excluir.

---

## 6. Plano de Correção em Ondas

- **Onda 1 (Imediata — Críticos/Altos):** `C-01`, `S-01`, `S-02`, `B-01`, `B-03`, `B-04`.
- **Onda 2 (Imediata — Altos):** `B-02`, `V-01`, `O-01`, `O-02`, `S-03`, `S-04`, `S-06`.
- **Onda 3 (Imediata — Médios e UX incremental):** `B-05`, `B-06`, `V-02`, `B-07`, `U-01`, `U-02`.
- **Onda 4 (Imediata — Baixos):** `B-08`.
- **Aguardando aprovação do usuário (não executados):** `A-01` (`C-02` + LOO intra-sessão), `A-02` (promoção de `baixa_qualidade` na revisão), `A-03` (contrato JSON de produção), `A-04` (chips 1-toque e reorganização de menus/filtros), `A-05` (orçamento FPS dinâmico e limiar no cadastro guiado) e `A-06` (migração `0004`, Bearer+CORS, deps dev/runtime e troca de modelo).
