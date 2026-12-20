# Especificação de desenvolvimento — Sistema de reconhecimento facial residencial

> Documento de handoff para o agente de desenvolvimento.
> Projeto: `ProjetoVisaoComputacional` · Dono: Henrique
> Código, nomes de variáveis e commits: inglês · Interface, mensagens ao usuário e documentação: português (Brasil)
> Versão do documento: 1.2 (2026-12-19) — inclui fontes locais/upload, avaliação de acurácia e visão noturna

---

## 0. Instruções para o agente

1. Leia este documento inteiro antes de escrever código.
2. Desenvolva **por fases** (seção 15). Só avance quando o critério de pronto da fase atual estiver cumprido e com testes passando.
3. Antes de corrigir qualquer código, **verifique se o problema já não foi corrigido**.
4. Ambiente alvo: **Windows 10/11 x64**, **Python 3.11**.
5. A pasta do projeto fica em `C:\Users\rick2\OneDrive\Área de Trabalho\ProjetoVisaoComputacional`. Isso traz três consequências obrigatórias:
   - **Dados fora do projeto.** Fotos, recortes, embeddings, banco SQLite, backups, logs e chaves vão para `DATA_DIR` (padrão `C:\VisaoData`), nunca para a pasta do projeto (o OneDrive sincronizaria tudo para a nuvem).
   - **Virtualenv fora do projeto.** Crie o venv em `C:\VisaoData\.venv` (ou `%USERPROFILE%\.venvs\visao`). Documente no README.
   - **Caminho com acento ("Área").** `cv2.imread` e `cv2.imwrite` falham em caminhos não ASCII no Windows. **Proibido usar `cv2.imread` e `cv2.imwrite`.** Use as funções `read_image()` e `write_image()` da seção 5.6.
6. **Nunca** commite segredos: `.env`, chave `.json` da conta de serviço Google, senha RTSP, token do Telegram.
7. Pontos em aberto estão na seção 17. Implemente o padrão indicado e registre a decisão no `README.md`.
8. **Leia também `ESPECIFICACAO_ADMIN_CAMERAS.md`** (login, sessões, usuários, administração e várias câmeras com drivers por fabricante). Em caso de conflito, ela prevalece nos temas listados na seção 0 dela.
9. Ao terminar cada fase, atualize o `README.md` (instalação, configuração, como rodar, como testar) e o `CHANGELOG.md`.

---

## 1. Objetivo

Sistema web, rodando no PC do Henrique, que:

1. Lê o vídeo de uma câmera IP **Yoosee** (`192.168.1.65`) via RTSP.
2. Detecta rostos e reconhece os moradores da casa.
3. **Alerta** quando uma pessoa **não reconhecida** passa pela câmera.
4. Permite que um **admin** escolha de onde vêm as fotos da família — uma pasta do **Google Drive**, uma **pasta local do PC** ou **envio pelo navegador** — e **marque quem é cada pessoa**, para o sistema aprender. O Google Drive é **opcional**: sem ele, o sistema funciona por completo com pasta local e envio.
5. **Mostra a acurácia** do reconhecimento depois de cada rodada de cadastro (seção 7A) e acompanha o desempenho real a partir da revisão dos eventos.
6. Funciona **de dia e à noite**. A câmera tem **visão noturna infravermelha** (imagem em tons de cinza), tratada como um modo próprio, com galeria, limiar e métricas separados (seção 5.9).
7. Tem interface **responsiva** (desktop primeiro, celular em seguida), com evolução para PWA e acesso remoto.

### Fora do escopo da versão 1
- Gravação contínua de vídeo (NVR).
- Controle PTZ da câmera.
- ~~Mais de uma câmera~~ → **agora no escopo**: ver `ESPECIFICACAO_ADMIN_CAMERAS.md`.
- Reconhecimento de pessoas sem rosto visível (Fase 5).

---

## 2. Glossário

| Termo | Significado |
|---|---|
| Embedding | Vetor de 512 números (float32, normalizado L2) que representa um rosto. Rostos da mesma pessoa têm vetores próximos. |
| Similaridade | Produto escalar entre dois embeddings normalizados (= cosseno). Vai de -1 a 1; maior = mais parecido. |
| Galeria | Conjunto de embeddings **rotulados** (com pessoa) usados para comparação. |
| Track | Sequência de detecções do mesmo rosto em quadros consecutivos. |
| Análise válida | Detecção que passou no filtro de qualidade (seção 5.2). |
| Rotular | Associar um rosto a uma pessoa. É assim que o sistema "aprende" — **não há retreino de rede neural**. |
| Fonte de fotos | Origem das fotos de cadastro: Google Drive, pasta local ou envio pelo navegador (upload). |
| Modo dia / modo noite | Modo da imagem. Noite = câmera com infravermelho ligado (imagem sem cor). Cada rosto e cada evento guardam o modo. |
| Acurácia de identificação | Percentual de rostos de moradores reconhecidos como a pessoa certa. |
| FRR (falsa rejeição) | Morador tratado como desconhecido → gera **alarme falso**. |
| FAR (falsa aceitação) | Estranho reconhecido como morador → **alerta não dispara** (erro mais grave). |
| Limiar | Similaridade mínima para considerar "é esta pessoa". Subir o limiar reduz FAR e aumenta FRR. |

---

## 3. Stack e dependências

| Camada | Tecnologia |
|---|---|
| Backend | FastAPI, Uvicorn (**sempre com 1 worker**) |
| Banco de dados | **SQLite** (modo WAL) via **SQLModel** + **Alembic** |
| Visão | OpenCV (`opencv-python`), **InsightFace** (`buffalo_l`), **onnxruntime** |
| Imagens | Pillow, `pillow-heif` (fotos HEIC de iPhone) |
| Agrupamento | scikit-learn (DBSCAN) |
| Google Drive | `google-api-python-client`, `google-auth` |
| Frontend | Jinja2 + **HTMX** + Pico.css (CDN) + Chart.js (CDN, gráficos da tela Desempenho) + JS mínimo, sem build |
| Tempo real | WebSocket do FastAPI |
| Alertas externos | Telegram Bot API via `httpx` |
| Autenticação | `SessionMiddleware` do Starlette (cookie assinado com `itsdangerous`) + `passlib[bcrypt]` |
| Config | `pydantic-settings` |
| Testes | `pytest`, `pytest-asyncio`, `httpx` |

`requirements.txt` (fixar versões exatas depois do primeiro `pip install` que funcionar, com `pip freeze`):
```
fastapi
uvicorn[standard]
sqlmodel
alembic
pydantic-settings
jinja2
python-multipart
itsdangerous
passlib[bcrypt]
opencv-python
numpy
pillow
pillow-heif
onnxruntime
insightface
scikit-learn
google-api-python-client
google-auth
httpx
pytest
pytest-asyncio
```
`requirements-gpu.txt`: igual, trocando `onnxruntime` por `onnxruntime-gpu`.

### Observações de instalação (documentar no README)
- `insightface` costuma precisar compilar extensões no Windows: instalar **Microsoft C++ Build Tools** (carga "Desenvolvimento para desktop com C++") antes do `pip install`.
- Se aparecer erro de compatibilidade binária do NumPy ao importar `insightface`, fixar `numpy<2`.
- Na primeira execução, o InsightFace baixa o pacote `buffalo_l` (~280 MB) para `%USERPROFILE%\.insightface\models\`. Usar o parâmetro `root=` para baixar em `DATA_DIR\models\` em vez disso.
- Os modelos `buffalo_l` são licenciados para uso não comercial; o projeto é pessoal, o que é compatível. Registrar no README.
- Seleção de hardware em tempo de execução: usar `CUDAExecutionProvider` se `onnxruntime.get_available_providers()` o contiver, senão `CPUExecutionProvider`. Logar qual foi usado e expor em `/api/camera/status`.

---

## 4. Arquitetura

```
Câmera Yoosee (RTSP, UDP)
        │
        ▼
[CaptureThread] ── último quadro ──► [VisionWorker (thread)]
  lê continuamente, reconecta           │  detecta + reconhece (~5 fps)
                                        │  compara com Gallery (em memória)
                                        ▼
                              [Tracker + regras de alerta]
                                        │ evento confirmado
                                        ▼
                     grava no SQLite ──► EventHub ──► WebSocket (painel)
                                                 └──► Telegram

[Scheduler (asyncio)] ─► PhotoSync (thread pool) ─► detecção ─► DBSCAN ─► tela Rotular ─► Gallery (dia | noite)
   fontes: Google Drive | pasta local | upload                                   │
                                                                                 └─► Evaluator ─► tela Desempenho
```

### 4.1 Processo único
- A aplicação roda em **um único processo Uvicorn** (`--workers 1`). Mais de um worker abriria várias conexões com a câmera e duplicaria alertas. Documentar e validar na inicialização (logar aviso se `WEB_CONCURRENCY` > 1).
- Em desenvolvimento, `--reload` é permitido (o lifespan roda no processo filho; o worker reinicia a cada reload).

### 4.2 Threads e comunicação
| Componente | Onde roda | Como se comunica |
|---|---|---|
| `CaptureThread` | thread daemon | guarda o último quadro BGR + timestamp, protegido por `threading.Lock` |
| `VisionWorker` | thread daemon | lê o último quadro; publica o quadro anotado (JPEG já codificado) para o MJPEG; grava eventos no SQLite; publica eventos no `EventHub` |
| `EventHub` | event loop do FastAPI | recebe da thread via `loop.call_soon_threadsafe(queue.put_nowait, msg)`; distribui para os WebSockets conectados e dispara o Telegram |
| `PhotoSync` | `asyncio.to_thread` | sincroniza as fontes de fotos; grava no SQLite; ao terminar, incrementa `gallery_version` e agenda o `Evaluator` |
| `Evaluator` | `asyncio.to_thread` | calcula a acurácia (seção 7A) a partir dos embeddings gravados; grava em `avaliacao` |
| `Scheduler` | tarefas `asyncio` criadas no lifespan | sync das fontes, avaliação com debounce, backup diário, limpeza de retenção |

- O loop do FastAPI é capturado no lifespan (`asyncio.get_running_loop()`) e passado ao worker.
- **Instâncias de modelo separadas:** o `VisionWorker` e o `PhotoSync` usam cada um a sua instância de `FaceEngine` (o sync carrega a dele sob demanda e a libera ao terminar). Não compartilhar entre threads.
- Parada limpa: no shutdown do lifespan, sinalizar `threading.Event` de parada, dar `join(timeout=5)` nas threads e liberar o `VideoCapture`.

### 4.3 Recarga da galeria
- Chave `gallery_version` na tabela `configuracao` (inteiro, criada com valor 0 na migração inicial). Toda operação que muda rótulos (rotular, ignorar, desfazer, ativar/desativar pessoa, sync que remove fotos) incrementa a versão **na mesma transação**.
- O `VisionWorker` verifica a versão a cada 5 s e recarrega a galeria se mudou. Funciona igual se o worker virar um processo separado no futuro.

---

## 5. Visão computacional

### 5.0 Abordagem de ML (decisão de projeto — não alterar sem aprovação)
O sistema é de **visão computacional**, com **reconhecimento facial por embeddings** e busca do vizinho mais próximo com limiar. Ele **não** treina um classificador com uma classe por morador. Motivos:

| | Classificador (softmax / CNN treinada com N classes) | Embeddings + limiar (adotado) |
|---|---|---|
| Pessoa desconhecida | Sempre escolhe uma das N classes; não sabe dizer "ninguém da casa" com confiança | Similaridade abaixo do limiar = desconhecido (problema de **conjunto aberto**) |
| Morador novo | Exige retreinar o modelo | Basta rotular fotos; vale na hora |
| Poucas fotos por pessoa | Sobreajusta com 10–30 fotos | Funciona com 5–15 fotos |
| Custo | Treino com GPU, versionamento de modelo | Nenhum treino; modelo ArcFace pré-treinado |

Em termos de ML: um extrator de características pré-treinado (ArcFace, treinado com *metric learning* em milhões de rostos) + classificação por **k-NN (k=1) com rejeição por limiar**, calibrada pela avaliação da seção 7A.

**Não implementar** classificador próprio na v1. Se a avaliação mostrar necessidade, a evolução permitida (Fase 5) é um classificador leve **sobre os embeddings** (ex.: SVM linear ou regressão logística, mantendo a rejeição por limiar), comparado na mesma avaliação antes de ser adotado.

### 5.1 Câmera Yoosee
- Pré-requisito manual (README): no app Yoosee, ativar RTSP/NVR e definir a senha. Testar antes no VLC.
- URLs:
  - Principal: `rtsp://admin:<SENHA>@192.168.1.65:554/onvif1`
  - Substream (menor resolução): `rtsp://admin:<SENHA>@192.168.1.65:554/onvif2`
- O stream é **UDP**. Definir a variável **antes** de criar o `VideoCapture`:
  ```python
  os.environ["OPENCV_FFMPEG_CAPTURE_OPTIONS"] = f"rtsp_transport;{settings.rtsp_transport}"
  cap = cv2.VideoCapture(url, cv2.CAP_FFMPEG)
  ```
- **Escolha do stream (decidir na Fase 0):** medir a resolução real dos dois streams.
  - Se o `onvif2` tiver altura ≥ 480 px, usar `onvif2` para análise.
  - Se for menor (comum: 360 px ou menos), rostos a poucos metros ficam abaixo de `MIN_FACE_PX`. Nesse caso usar `onvif1` para análise.
  - Registrar a decisão no README e no `.env`. **Uma única conexão RTSP** é usada (não abrir uma segunda conexão para snapshot: demora segundos e o evento se perde).
- `VIDEO_SOURCE` aceita: URL RTSP, caminho de arquivo de vídeo (`.mp4`) ou índice de webcam (`0`). Isso permite desenvolver e testar sem a câmera.
- Leitura contínua na `CaptureThread` (descartando quadros) para não acumular atraso. A análise pega só o quadro mais recente a cada `1/ANALYSIS_FPS` s.
- Reconexão: se `read()` falhar ou nenhum quadro chegar por `RTSP_TIMEOUT_SECONDS` (padrão 10), liberar e reabrir com backoff exponencial 1, 2, 4, 8, 16, 30, 30… s.
- Status exposto: `online`, `reconectando`, `offline` (offline = mais de 2 min sem quadro). Mudança de status é publicada no WebSocket. Se ficar `offline` por mais de 10 min, enviar **um** aviso no Telegram ("câmera sem sinal").

### 5.2 Modelo e filtro de qualidade
- `FaceAnalysis(name=FACE_MODEL, root=DATA_DIR/models, allowed_modules=["detection", "recognition"], providers=[...])`, `prepare(ctx_id=0 se GPU senão -1, det_size=(DET_SIZE, DET_SIZE))`.
- Para cada rosto: `bbox`, `det_score`, `kps` (5 pontos: olho esq., olho dir., nariz, canto esq. da boca, canto dir. da boca), `normed_embedding`.
- **Redimensionar** imagens com lado maior que `MAX_IMAGE_SIDE` (padrão 1920) antes de detectar. Os bboxes são convertidos de volta para as coordenadas originais.

Um rosto é **válido** somente se passar em todos os critérios:

| Critério | Cálculo | Padrão |
|---|---|---|
| Tamanho | `min(x2-x1, y2-y1)` em px na imagem original | `MIN_FACE_PX = 60` |
| Confiança | `det_score` | `MIN_DET_SCORE = 0.6` |
| Nitidez | recorte do bbox → cinza → redimensionar para 112×112 → `cv2.Laplacian(img, cv2.CV_64F).var()` | `MIN_SHARPNESS = 50`; no modo noite `MIN_SHARPNESS_NIGHT = 30` (calibrar ambos na Fase 1) |
| Pose (yaw) | `r = (nariz.x − olho_esq.x) / (olho_dir.x − olho_esq.x)`; válido se `0.25 ≤ r ≤ 0.75` (e denominador > 0) | `YAW_RATIO_MIN = 0.25`, `YAW_RATIO_MAX = 0.75` |

`quality_score` (0 a 1) guardado no banco = média de: `min(1, lado/120)`, `det_score`, `min(1, nitidez/150)` e `1 − |r − 0.5| × 2`.

Rostos inválidos vindos de uma **fonte de fotos** (Drive, pasta local ou upload) são gravados com `status = 'baixa_qualidade'` (o admin pode rotular mesmo assim). Rostos inválidos vindos da **câmera** são descartados (não geram decisão).

### 5.3 Comparação com a galeria
- Galeria: matriz `G` float32 `(N, 512)` + vetor `pessoa_ids` `(N,)`.
- Existem **duas galerias** em memória, **dia** e **noite** (composição na seção 5.9). Cada quadro é comparado com a galeria do modo atual da câmera.
- Para um embedding `e`: `sims = G @ e`. Para cada pessoa, pegar a **maior** similaridade entre os embeddings dela.
- Melhor pessoa `p` com score `s`:
  - `s ≥ limiar do modo` → reconhecido como `p`. Limiares: `RECOGNITION_THRESHOLD` (dia, padrão **0.45**) e `RECOGNITION_THRESHOLD_NIGHT` (noite, padrão **0.40**). Ambos são calibrados pela avaliação (seção 7A).
  - caso contrário → `desconhecido`.
- Galeria vazia → todo rosto válido é `desconhecido`, mas **alertas ficam suspensos** até existir pelo menos uma pessoa com 3 ou mais rostos rotulados. Mostrar aviso no painel ("cadastre a família antes de ativar os alertas").

### 5.4 Tracker
- Associação por IoU entre o bbox novo e o último bbox de cada track ativo: `IoU ≥ TRACK_IOU_MIN` (padrão 0.3).
- Fallback: se nenhum IoU passar, associar ao track ativo cujo último embedding tenha similaridade ≥ 0.5 e cujo centro esteja a menos de 1,5 × a largura do bbox.
- Track expira se ficar `TRACK_MAX_AGE_SECONDS` (padrão 2) sem detecção.
- Cada track guarda: id, últimos bboxes, embeddings e decisões das análises **válidas**, melhor recorte (maior `quality_score`) e se já gerou evento.

### 5.5 Regra de decisão e alerta (crítico)
Objetivo: **evitar alarme falso**.

1. Só análises **válidas** contam. Rosto de costas, pequeno ou borrado **não** conta como desconhecido.
2. Votação numa janela das últimas `CONFIRM_WINDOW` (padrão 8) análises válidas do track:
   - **Desconhecido confirmado:** pelo menos `CONFIRM_MIN_VOTES` (padrão 5) votos `desconhecido`.
   - **Reconhecido confirmado:** pelo menos `CONFIRM_MIN_VOTES` votos para a **mesma** pessoa.
   - Track com menos de `CONFIRM_MIN_VOTES` análises válidas não decide nada.
   - No modo noite usar `CONFIRM_MIN_VOTES_NIGHT` (padrão 6) na mesma janela, para compensar a imagem pior.
3. Cada track gera **no máximo um evento**. Depois de confirmado, o track não vota mais.
4. Evento `desconhecido`:
   - sempre gravado no banco;
   - notificação (WebSocket com destaque + Telegram) somente se: alertas ativos, dentro de `ALERT_SCHEDULE`, galeria com o mínimo do item 5.3, e passaram `ALERT_COOLDOWN_SECONDS` (padrão 120) desde a última notificação de desconhecido. Se estiver no cooldown, grava com `alerta_enviado = false`.
5. Evento `reconhecido`: gravado se `REGISTRAR_RECONHECIDOS = true` (padrão), no máximo **um por pessoa a cada 10 min**. Não gera notificação externa; aparece no painel.
6. `ALERT_SCHEDULE`: lista de faixas `HH:MM-HH:MM` no fuso `America/Sao_Paulo`, que podem cruzar a meia-noite (ex.: `22:00-06:00`). Vazio = 24h.

### 5.6 Leitura e gravação de imagens (obrigatório usar estas funções)
```python
def read_image(path) -> np.ndarray:  # BGR
    # Pillow + pillow_heif.register_heif_opener() no import do módulo
    img = Image.open(path)
    img = ImageOps.exif_transpose(img).convert("RGB")
    return cv2.cvtColor(np.asarray(img), cv2.COLOR_RGB2BGR)

def write_image(path, bgr: np.ndarray, quality=90) -> None:
    ok, buf = cv2.imencode(".jpg", bgr, [cv2.IMWRITE_JPEG_QUALITY, quality])
    if not ok:
        raise IOError(path)
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    buf.tofile(str(path))
```

### 5.7 Ao confirmar um evento
1. Salvar o quadro inteiro (com bbox e rótulo desenhados) em `DATA_DIR/events/AAAA/MM/DD/<evento_uuid>.jpg` e o melhor recorte do track em `DATA_DIR/faces/<rosto_uuid>.jpg`. Data da pasta no fuso local.
2. Numa única transação: inserir `evento` e `rosto` (origem `evento`, `modo` atual da câmera em ambos, com o embedding do melhor recorte, `status = 'pendente'` para desconhecido ou `'automatico'` para reconhecido).
3. Publicar no `EventHub`; se for notificar, enviar no Telegram (`sendPhoto` com o snapshot, legenda com data/hora local e o link `PUBLIC_BASE_URL/eventos/<id>`). Falha do Telegram é logada e **não** desfaz o evento.

### 5.8 Stream ao vivo (MJPEG)
- Um produtor de quadros ao vivo (dentro do `VisionWorker`) pega o quadro mais recente da `CaptureThread` a `LIVE_FPS` (padrão 10), desenha por cima as **últimas anotações conhecidas** (bboxes, nome, score da análise mais recente, mantidas por até 1 s para não piscar), redimensiona e codifica **um** JPEG, guardado em memória. Assim o vídeo não fica limitado à taxa de análise.
- Endpoint com gerador **assíncrono** (`await asyncio.sleep(1/LIVE_FPS)` entre quadros), `media_type="multipart/x-mixed-replace; boundary=frame"`. Todos os clientes leem o mesmo buffer (não codificar por cliente).
- Largura máxima do quadro ao vivo: `LIVE_MAX_WIDTH` (padrão 960).

### 5.9 Visão noturna (infravermelho)
À noite, a Yoosee liga os LEDs infravermelhos e a imagem fica em tons de cinza, com contraste e brilho diferentes. O ArcFace foi treinado com fotos coloridas, então a similaridade entre um rosto IR e uma foto colorida do cadastro cai, o que gera mais "desconhecidos" falsos. Tratamento obrigatório:

1. **Detecção do modo.** A cada análise, reduzir o quadro para 160 px de largura e calcular `d = mean(|B − G|) + mean(|G − R|)`. Se `d < IR_COLOR_DIFF_MAX` (padrão 6), o quadro é candidato a **noite**. Histerese: só trocar de modo depois de `MODE_SWITCH_FRAMES` (padrão 10) análises seguidas no novo modo. O modo aparece em `/api/camera/status` e é publicado no WebSocket.
2. **Transição.** Na troca de modo, o filtro IR comuta e a exposição se reajusta. Descartar os tracks ativos e ignorar decisões por `MODE_SWITCH_GRACE_SECONDS` (padrão 5).
3. **Pré-processamento noturno.** Se `NIGHT_CLAHE=true` (padrão), aplicar CLAHE (`clipLimit=2.0`, `tileGridSize=(8, 8)`) no canal cinza e replicar para 3 canais BGR antes de detectar e extrair embeddings (o modelo espera 3 canais). A avaliação da Fase 1 compara com e sem CLAHE; manter o que der maior acurácia noturna.
4. **Embedding em cinza do cadastro.** Para cada rosto de fonte de fotos, além do `embedding` colorido, gravar `embedding_cinza`: converter a imagem inteira para cinza (aplicando o mesmo CLAHE noturno), replicar em 3 canais e rodar **só o modelo de reconhecimento** sobre o mesmo rosto já detectado (`face_app.models["recognition"].get(img_cinza_3c, face)`, reaproveitando os `kps`).
5. **Composição das galerias.**
   - **Galeria dia:** `embedding` de rostos `rotulado` com `modo = 'dia'`.
   - **Galeria noite:** `embedding_cinza` de rostos `rotulado` com `modo = 'dia'` **mais** `embedding` de rostos `rotulado` com `modo = 'noite'` (capturas IR reais da câmera, rotuladas na revisão de eventos).
6. **Modo de cada rosto.** Rostos de eventos herdam o modo da câmera. Rostos de fontes de fotos usam o mesmo teste de cor do item 1 aplicado à foto (uma foto antiga em preto e branco entra como `noite`, o que é desejável).
7. **Parâmetros próprios da noite:** `RECOGNITION_THRESHOLD_NIGHT`, `MIN_SHARPNESS_NIGHT`, `CONFIRM_MIN_VOTES_NIGHT`.
8. **Orientação ao usuário.** Rotular capturas noturnas reais é o que mais melhora o reconhecimento à noite. A tela Desempenho mostra um aviso quando alguma pessoa tem menos de 5 rostos noturnos rotulados, com link para os eventos noturnos dela.
9. **Material de teste.** Na Fase 0, gravar clipes de 60 s de dia e de noite (`scripts/test_stream.py --gravar 60`) em `DATA_DIR/review/clips/`. Eles servem de `VIDEO_SOURCE` para desenvolver e calibrar sem esperar anoitecer.

---

## 6. Fontes de fotos: Google Drive, pasta local e upload

Há três tipos de fonte, e todos alimentam o mesmo pipeline (detecção → recortes → agrupamento → rotulagem → avaliação):

| Tipo | Quando usar | Seção |
|---|---|---|
| `drive` | Fotos numa pasta do Google Drive | 6.1–6.3 |
| `local` | Fotos numa pasta do PC onde o sistema roda (ou unidade externa) | 6.6 |
| `upload` | Envio de fotos pelo navegador, inclusive do celular | 6.7 |

O Google Drive é **opcional**. Sem o arquivo da conta de serviço, o sistema sobe normalmente, a opção Drive aparece desabilitada com o passo a passo, e pasta local e upload funcionam por completo. As seções 6.4 e 6.5 valem para todas as fontes.

### 6.1 Autenticação: conta de serviço
Usar **conta de serviço**, não OAuth de usuário. Com OAuth, um app pessoal fica no modo "Testing", e nesse modo o refresh token expira em 7 dias.

Passo a passo (README):
1. Criar um projeto no Google Cloud usando a **conta Google pessoal** (não usar conta corporativa).
2. Ativar a **Google Drive API**.
3. Criar uma conta de serviço, gerar uma chave JSON e salvar em `DATA_DIR\secrets\gdrive-sa.json`.
4. No Google Drive, compartilhar a pasta de fotos com o e-mail da conta de serviço (termina em `iam.gserviceaccount.com`) como **Leitor**.

Escopo: `https://www.googleapis.com/auth/drive.readonly`.
Se o arquivo de chave não existir, a aplicação sobe normalmente; as telas do Drive mostram um aviso com o passo a passo.

### 6.2 Chamadas à API (detalhes que evitam bugs)
- Toda chamada `files.list` deve: paginar com `pageToken` até acabar; usar `supportsAllDrives=True` e `includeItemsFromAllDrives=True`; pedir `fields="nextPageToken, files(id, name, mimeType, md5Checksum, modifiedTime, parents, shortcutDetails, trashed)"`; filtrar `trashed = false`.
- **Pastas disponíveis:** `q = "mimeType = 'application/vnd.google-apps.folder' and sharedWithMe = true and trashed = false"`.
- **Conteúdo de uma pasta:** `q = "'<folder_id>' in parents and trashed = false"`, percorrendo subpastas recursivamente (BFS). Guardar o caminho relativo (ex.: `Maria/Praia 2025`).
- **Atalhos** (`application/vnd.google-apps.shortcut`): seguir `shortcutDetails.targetId` se o alvo for imagem ou pasta. Proteger contra ciclos com um conjunto de IDs visitados.
- **Extrair `folder_id` de um link:** aceitar `https://drive.google.com/drive/folders/<id>`, `.../drive/u/0/folders/<id>`, `...?id=<id>` e o ID puro. Validar chamando `files.get(fileId=id, fields="id,name,mimeType")` e exigir que seja pasta.
- **Download:** `files.get_media` com `MediaIoBaseDownload`, gravando em arquivo temporário e renomeando ao final (evita arquivo corrompido se cair no meio).
- Erros 403 de cota/limite e 5xx: repetir com backoff exponencial (máx. 5 tentativas). Erro 404 na pasta: marcar a fonte com erro "pasta não encontrada ou não compartilhada com a conta de serviço".
- Tipos aceitos: `image/jpeg`, `image/png`, `image/webp`, `image/heic`, `image/heif`. Demais arquivos são ignorados.

### 6.3 Escolha da pasta pelo admin
Tela **Configurações › Fontes de fotos**:
- Botão "Adicionar fonte" com as opções **Google Drive**, **Pasta local** e **Enviar fotos**. Se o Drive não estiver configurado, a opção fica desabilitada e mostra o passo a passo da seção 6.1.
- Para o Drive: mostra o e-mail da conta de serviço (lido do JSON) com botão "copiar", para o admin compartilhar a pasta.
- Lista as pastas disponíveis e aceita colar um link.
- Permite várias fontes, cada uma ativável/desativável, com o resultado da última sincronização.

### 6.4 Sincronização (todas as fontes)
- Disparo: botão "Sincronizar agora" e agendamento para fontes ativas, a cada `DRIVE_SYNC_MINUTES` (padrão 30) no Drive e `LOCAL_SCAN_MINUTES` (padrão 10) na pasta local. A fonte `upload` é processada logo após cada envio.
- **Uma sincronização por vez** (lock global). Pedido durante uma execução → HTTP 409 com o id da execução em andamento.
- Roda via `asyncio.to_thread`; progresso gravado em `sync_execucao` (a tela consulta a cada 2 s via HTMX).
- Algoritmo por fonte:
  1. Listar todas as imagens da fonte (recursivo). **Se a listagem falhar** (Drive fora do ar, pasta local inacessível, HD externo desconectado), registrar o erro em `fonte_fotos.ultimo_erro` e **abortar sem marcar nada como removido** — senão um HD desconectado apagaria a galeria.
  2. Para cada arquivo: novo (não existe `(fonte_id, id_externo)`) → inserir `foto` e processar. Existe com conteúdo diferente (Drive: `md5_drive` diferente; local: `tamanho_bytes` ou `modificado_em` diferentes **e** `sha256` diferente) → marcar os rostos antigos dessa foto como `removido` (com `pessoa_id = NULL`, respeitando o CHECK), **atualizar** a mesma linha de `foto` e reprocessar. Existe com status `removida` e voltou a aparecer → tratar como alterado. Igual → pular.
  3. Arquivos que estão no banco (dessa fonte) e não vieram na listagem → `foto.status = 'removida'` e seus rostos → `removido`.
  4. Processar = obter o arquivo (Drive: baixar para `DATA_DIR/cache/drive/<file_id>.<ext>`; local e upload: ler direto do caminho original), calcular o `sha256` do conteúdo — **se outra foto não removida já tiver o mesmo `sha256`**, gravar `status = 'duplicada'` e não detectar rostos (a mesma foto no Drive e na pasta local inflaria a galeria e a acurácia) —, `read_image`, detectar, gerar recortes (bbox com margem de 20%) em `DATA_DIR/faces/<rosto_uuid>.jpg`, calcular o `modo` e os dois embeddings (seção 5.9), gravar `rosto` com `status = 'pendente'` ou `'baixa_qualidade'`. Foto sem rosto → `foto.status = 'sem_rosto'`. Erro de leitura → `foto.status = 'erro'` com a mensagem; continuar com as demais.
  5. Gravar em lotes de 20 fotos por transação.
  6. Ao final: rodar o agrupamento (6.5), incrementar `gallery_version` se algum rosto rotulado foi removido, atualizar `fonte_fotos.ultima_sync_em` e agendar a avaliação (7A).
- **Sugestão por subpasta:** normalizar nomes (minúsculas, sem acentos via `unicodedata`, sem espaços nas pontas). Se algum segmento do caminho da foto for igual ao nome normalizado de uma `pessoa` e a foto tiver **exatamente um** rosto válido, preencher `pessoa_sugerida_id` com `origem_sugestao = 'pasta'`. **Nunca** rotular automaticamente.

### 6.5 Agrupamento e sugestões
- Entrada: todos os rostos com status `pendente` ou `baixa_qualidade`.
- `DBSCAN(eps=DBSCAN_EPS, min_samples=2, metric="cosine")`. **Atenção:** `eps` é **distância** de cosseno (= 1 − similaridade). Padrão `DBSCAN_EPS = 0.45` (equivale a similaridade ≥ 0,55).
- Rótulo `-1` (ruído) → `cluster_id = NULL`. Os IDs de cluster são recalculados a cada execução (não são estáveis); a tela sempre recarrega a lista.
- Sugestão pela galeria: para cada pendente, se a melhor similaridade contra a galeria do modo do rosto (5.9) for ≥ `RECOGNITION_THRESHOLD`, preencher `pessoa_sugerida_id`, `score_sugestao` e `origem_sugestao = 'galeria'` (tem prioridade sobre a sugestão por pasta).
- O agrupamento também é recalculado depois de cada operação de rotulagem que afete mais de 20 rostos (em background), para atualizar as sugestões.

### 6.6 Pasta local
- Caminho absoluto no PC onde o servidor roda (ex.: `D:\Fotos\Família`). O navegador não enxerga o disco do servidor, então o sistema oferece um **navegador de pastas do lado do servidor** (`GET /api/local/pastas`), limitado às raízes listadas em `LOCAL_PHOTO_ROOTS` (separadas por `;`, padrão `%USERPROFILE%\Pictures`). O admin também pode digitar o caminho.
- Validação do caminho: `Path(caminho).resolve()` deve existir, ser pasta, ser legível e estar **dentro** de uma das raízes permitidas (comparar caminhos resolvidos, o que bloqueia `..` e links). Fora das raízes → 403. Isso evita expor o disco inteiro pela rede.
- Acesso **somente leitura**: o sistema nunca move, renomeia ou apaga fotos do usuário.
- `id_externo` = caminho relativo à pasta da fonte, com `/` como separador. `caminho_relativo` = pasta relativa (usada na sugestão por subpasta).
- Varredura recursiva com `os.scandir`. Aceitar extensões `.jpg .jpeg .png .webp .heic .heif` (sem diferenciar maiúsculas). Ignorar `Thumbs.db`, `desktop.ini`, arquivos ocultos e nomes iniciados por `.` ou `~$`.
- Detecção de mudança barata: só recalcular o `sha256` quando `tamanho_bytes` ou `modificado_em` (mtime) mudarem.
- Caminhos com acento e espaço: usar `pathlib.Path` e `read_image` (seção 5.6); nunca montar caminhos concatenando strings.
- Pasta dentro do OneDrive com "Arquivos sob demanda": ler o arquivo força o download, o que é esperado. Falha de leitura → `foto.status = 'erro'` com a mensagem, e a varredura continua.
- Detecção de mudanças em tempo real (`watchdog`) é opcional e fica para depois; a v1 usa varredura agendada + botão.

### 6.7 Envio de fotos pelo navegador (upload)
- Tela **Enviar fotos**: `<input type="file" multiple accept="image/*">` (no celular abre a galeria ou a câmera), com campo opcional "Estas fotos são de: [pessoa]".
- Existe uma fonte fixa do tipo `upload`, criada pela migração inicial, apontando para `DATA_DIR/uploads`. Arquivos gravados em `DATA_DIR/uploads/AAAA/MM/<uuid>.<ext>`.
- Limites: 20 MB por arquivo, 100 arquivos por envio. Validar o tipo abrindo com Pillow (não confiar só na extensão). Arquivo inválido é recusado com mensagem, sem derrubar o lote.
- Duplicados (mesmo `sha256` de uma foto existente) não são gravados de novo; a resposta lista quais já estavam cadastrados.
- Se o admin informou a pessoa e a foto tiver **exatamente um** rosto válido, preencher a sugestão com `origem_sugestao = 'envio'`. Como nas outras fontes, a confirmação é feita na tela Rotular ("aceitar sugestões" em lote).
- Processamento em background logo após o envio; a tela mostra o progresso (mesma `sync_execucao`).

---

## 7. Rotulagem

Tela **Rotular** (somente admin):
- Grade de recortes (miniaturas 112×112) agrupados por cluster; rostos sem cluster ficam no grupo "Sem grupo". Grupos ordenados por tamanho, decrescente.
- Cada miniatura mostra a sugestão (nome + score + origem) quando existir, e um selo "baixa qualidade" quando for o caso.
- Filtros: origem (fonte de fotos / câmera), modo (dia / noite), com sugestão, baixa qualidade, fonte específica.
- Depois de cada ação, mostrar um aviso discreto quando a nova avaliação terminar: "Acurácia atualizada: dia 96% (+2), noite 81% (+5)", com link para a tela Desempenho.
- Seleção múltipla: clique, shift-clique, "selecionar grupo inteiro", "selecionar todos com a mesma sugestão".
- Ações sobre a seleção: **atribuir a pessoa** (dropdown + "Nova pessoa" inline), **aceitar sugestão**, **ignorar**, **desfazer** (volta para pendente). Toda ação: valida que os rostos existem e estão num status compatível, atualiza em uma transação, incrementa `gallery_version`, grava `auditoria`.
- Paginação: 200 rostos por página.
- Ficha da pessoa (tela Pessoas): todos os rostos rotulados dela, com opção de remover o rótulo de um rosto errado (volta para pendente).
- Revisão de evento (`POST /api/eventos/{id}/revisar`), válida para os dois tipos:
  - com `pessoa_id`: o rosto do evento vira `rotulado` para essa pessoa (entra na galeria), `evento.pessoa_id` recebe a pessoa e `evento.revisado = true`. Serve para "era a Maria" em um desconhecido e para corrigir um reconhecido errado.
  - com `pessoa_id = null` ("desconhecido mesmo" / "não é ninguém da casa"): o rosto vai para `ignorado`, `evento.pessoa_id = null`, `evento.revisado = true`.
  - Em ambos os casos: incrementar `gallery_version`, gravar `revisado_por`, `revisado_em` e `auditoria`.
- Mínimo recomendado exibido na tela: 5 rostos por pessoa (aviso se tiver menos).

---

## 7A. Avaliação e acurácia

Objetivo: responder com números honestos "quão bem o sistema reconhece minha família, de dia e à noite?".

### 7A.1 Quando roda
- Automaticamente **30 s depois da última alteração de rótulos** (debounce) e ao fim de cada sincronização; também pelo botão "Recalcular".
- Uma avaliação por vez (lock; pedido concorrente → 409). Roda em `asyncio.to_thread`.
- Usa apenas os embeddings já gravados (não roda o modelo de novo), então leva segundos mesmo com milhares de rostos (matriz de similaridade N×N com NumPy; se N > 5.000, processar em blocos).
- Grava **uma linha por modo** (dia e noite) na tabela `avaliacao`, mantendo o histórico para mostrar a evolução.

### 7A.2 Dados usados
- **Genuínos:** rostos `rotulado` de pessoas ativas, separados por modo e comparados com a galeria daquele modo (seção 5.9).
- **Impostores reais:** rostos `ignorado` vindos de eventos revisados como "desconhecido mesmo".
- **Quase duplicados:** dentro de cada pessoa, rostos com similaridade ≥ 0,95 entre si (fotos em sequência) formam um grupo. No teste, o grupo inteiro sai da galeria junto com o rosto testado; senão o teste "cola" de uma cópia quase idêntica e a acurácia fica inflada.

### 7A.3 Testes
1. **Identificação (leave-one-out):** para cada rosto genuíno, retirar o rosto e seu grupo de quase duplicados da galeria e comparar com o restante. Resultado: **acerto** (pessoa certa e score ≥ limiar), **erro de identidade** (outra pessoa com score ≥ limiar) ou **falsa rejeição** (score < limiar). Rostos cuja pessoa fica sem nenhum outro rosto na galeria não entram no teste.
2. **Pessoa ausente (leave-one-person-out):** para cada pessoa P, retirar todos os rostos de P da galeria e consultar os rostos de P. Qualquer pessoa com score ≥ limiar = **falsa aceitação** (simula um estranho parecido com alguém da casa). Exige pelo menos 2 pessoas.
3. **Impostores reais:** consultar os impostores reais contra a galeria completa; score ≥ limiar = falsa aceitação.
4. **Noite simulada:** se não houver rostos noturnos rotulados suficientes, estimar a noite consultando os `embedding_cinza` dos rostos diurnos (leave-one-out) contra a galeria noite. Gravar com `simulada = true` e exibir como **estimativa**, porque fotos convertidas para cinza não são iguais a imagens infravermelhas reais.

### 7A.4 Métricas exibidas

| Métrica | Cálculo | Frase exibida ao usuário |
|---|---|---|
| Acurácia de identificação | acertos / genuínos testados | "De cada 100 aparições de moradores, X são reconhecidas corretamente." |
| FRR | falsas rejeições / genuínos testados | "Chance de alarme falso quando um morador passa: X%." |
| Erro de identidade | erros de identidade / genuínos testados | "Chance de confundir um morador com outro: X%." |
| FAR | falsas aceitações / consultas de impostores (testes 2 e 3) | "Chance de um estranho passar como morador: X%." |
| EER | ponto onde FAR = FRR na varredura de limiar | (detalhe técnico, mostrado no gráfico) |
| Limiar sugerido | ver abaixo | "Limiar recomendado: 0,47 (atual: 0,45)" |

- **Varredura de limiar:** de 0,20 a 0,80, passo 0,01, calculando FAR e FRR em cada ponto. **Limiar sugerido** = o de menor FRR com FAR ≤ `TARGET_FAR` (padrão 1%); se nenhum atingir, usar o EER e avisar.
- Botão **"Aplicar limiar sugerido"** (admin), separado para dia e noite: grava em `configuracao`, registra em `auditoria` e o worker passa a usar em até 5 s.
- **Por pessoa:** quantidade de rostos (dia/noite), acurácia, FRR, com quem mais é confundida e a lista dos rostos que falharam (miniatura, score, link para corrigir). Rostos que falham sempre costumam ser **rótulos errados**; a tela deve sugerir conferir.
- **Matriz de confusão:** pessoas × (pessoas + "desconhecido").
- **Intervalo de confiança:** quando o número de testes for menor que 200, exibir o intervalo de Wilson de 95% (ex.: "94% (88–97%)"), para não passar falsa precisão.

### 7A.5 Quando não mostrar um número
- Pessoa com menos de 5 rostos rotulados no modo: "dados insuficientes" para essa pessoa (ela fica fora da média).
- FAR sem nenhuma consulta de impostor possível (menos de 2 pessoas e nenhum impostor real): "não estimável — cadastre mais uma pessoa ou revise eventos de desconhecidos".
- Linha de `avaliacao` com status insuficiente: métricas `NULL` e o motivo em `detalhes`.

### 7A.6 Desempenho real (produção)
A acurácia calculada com fotos de cadastro **não é** a acurácia na câmera (ângulo de cima, distância, noite). Por isso, a tela Desempenho tem um segundo painel, calculado na hora por SQL a partir dos eventos revisados (padrão: últimos 30 dias), separado por dia e noite:
- Alertas de desconhecido: total, revisados e **falsos alarmes** (revisados como morador) → **precisão dos alertas**.
- Reconhecimentos corrigidos na revisão (outra pessoa ou desconhecido) → **erros de identificação reais**.
- Percentual de eventos revisados. Abaixo de 50%, avisar que os números são parciais.

### 7A.7 Script
`scripts/evaluate.py` gera o mesmo relatório no terminal (usado na Fase 1, antes da interface web) e salva em `DATA_DIR/review/` a curva FAR × FRR e os histogramas de similaridade (genuínos × impostores) em PNG. Opção `--comparar-clahe` roda a avaliação noturna com e sem CLAHE (seção 5.9, item 3).

---

## 8. Banco de dados (SQLite)

### 8.1 Configuração
- Arquivo: `DATA_DIR/db/visao.sqlite3`.
- `create_engine(url, connect_args={"check_same_thread": False, "timeout": 15})`.
- Event listener `connect` executando:
  ```sql
  PRAGMA journal_mode=WAL;
  PRAGMA synchronous=NORMAL;
  PRAGMA foreign_keys=ON;
  PRAGMA busy_timeout=5000;
  ```
- **Um escritor por vez:** transações de escrita curtas. O `VisionWorker` grava apenas eventos confirmados, nunca a cada quadro.
- Sessões: uma `Session` por requisição (dependência do FastAPI) e uma por unidade de trabalho nas threads. Nunca compartilhar `Session` entre threads.
- **Datas sempre em UTC** no banco (`datetime.now(timezone.utc)`); converter para `America/Sao_Paulo` (`zoneinfo`) só na exibição.
- Embeddings: `BLOB` com 512 × float32 = **2048 bytes**. Escrita `emb.astype(np.float32).tobytes()`; leitura `np.frombuffer(blob, dtype=np.float32)`. Validar o tamanho na leitura.

### 8.2 Migrações (Alembic)
- `alembic/env.py`: importar `app.db.models` e usar `target_metadata = SQLModel.metadata`; URL lida do `config.py`.
- **Obrigatório:** `context.configure(..., render_as_batch=True)` — o SQLite não suporta a maioria dos `ALTER TABLE`, e sem isso as migrações futuras quebram.
- Incluir `import sqlmodel` no template `script.py.mako` (colunas `AutoString` do SQLModel).
- A aplicação executa `alembic upgrade head` programaticamente no startup.
- A migração inicial também insere os dados fixos: a fonte `upload` (`tipo = 'upload'`, `nome = 'Envios pelo navegador'`, `caminho_local = DATA_DIR/uploads`) e a chave `gallery_version = 0` em `configuracao`.
- Manter os modelos portáveis (nada específico de SQLite fora dos PRAGMAs) para uma futura migração para PostgreSQL.

### 8.3 Tabelas

```
usuario
  id               INTEGER PK
  email            TEXT UNIQUE NOT NULL          -- guardar em minúsculas
  nome             TEXT NOT NULL
  senha_hash       TEXT NOT NULL
  papel            TEXT NOT NULL CHECK (papel IN ('admin','visualizador'))
  ativo            BOOLEAN NOT NULL DEFAULT 1
  criado_em        DATETIME NOT NULL
  ultimo_login_em  DATETIME

pessoa
  id               INTEGER PK
  nome             TEXT NOT NULL UNIQUE
  nome_normalizado TEXT NOT NULL UNIQUE          -- minúsculas, sem acento (para sugestão por pasta)
  tipo             TEXT NOT NULL CHECK (tipo IN ('morador','visitante_frequente'))
  ativo            BOOLEAN NOT NULL DEFAULT 1    -- inativo = sai da galeria sem apagar rostos
  observacao       TEXT
  criado_em        DATETIME NOT NULL

fonte_fotos
  id               INTEGER PK
  tipo             TEXT NOT NULL CHECK (tipo IN ('drive','local','upload'))
  nome             TEXT NOT NULL
  folder_id        TEXT NULL        -- tipo drive
  caminho_local    TEXT NULL        -- tipo local (caminho absoluto) e upload (DATA_DIR/uploads)
  ativo            BOOLEAN NOT NULL DEFAULT 1
  ultima_sync_em   DATETIME
  ultimo_erro      TEXT
  criado_por       INTEGER NULL FK -> usuario.id   -- NULL na fonte 'upload' criada pela migração
  criado_em        DATETIME NOT NULL
  CHECK ((tipo = 'drive') = (folder_id IS NOT NULL))
  CHECK ((tipo = 'drive') <> (caminho_local IS NOT NULL))
  UNIQUE (folder_id)
  UNIQUE (caminho_local)

foto
  id               INTEGER PK
  fonte_id         INTEGER NOT NULL FK -> fonte_fotos.id
  id_externo       TEXT NOT NULL     -- drive: file id; local/upload: caminho relativo à fonte ("/")
  nome_arquivo     TEXT NOT NULL
  caminho_relativo TEXT NOT NULL DEFAULT ''   -- pasta relativa à fonte (sugestão por subpasta)
  md5_drive        TEXT NULL         -- md5Checksum do Drive (detecção de mudança)
  sha256           TEXT NULL         -- hash do conteúdo, igual para todas as fontes (duplicados)
  tamanho_bytes    INTEGER NULL
  modificado_em    DATETIME NULL     -- modifiedTime (Drive) ou mtime (local), em UTC
  caminho_cache    TEXT NULL         -- drive: arquivo baixado; local/upload: NULL (lê do original)
  modo             TEXT NULL CHECK (modo IN ('dia','noite'))
  status           TEXT NOT NULL CHECK (status IN ('ok','sem_rosto','erro','removida','duplicada'))
  erro             TEXT
  sincronizada_em  DATETIME NOT NULL
  UNIQUE (fonte_id, id_externo)

evento
  id               INTEGER PK
  uuid             TEXT NOT NULL UNIQUE
  tipo             TEXT NOT NULL CHECK (tipo IN ('desconhecido','reconhecido'))
  pessoa_id        INTEGER FK -> pessoa.id NULL  -- preenchido em 'reconhecido' ou após revisão
  score            REAL                          -- melhor similaridade observada no track
  camera           TEXT NOT NULL DEFAULT 'yoosee-01'
  modo             TEXT NOT NULL CHECK (modo IN ('dia','noite'))
  snapshot_path    TEXT NOT NULL
  ocorrido_em      DATETIME NOT NULL
  alerta_enviado   BOOLEAN NOT NULL DEFAULT 0
  revisado         BOOLEAN NOT NULL DEFAULT 0
  revisado_por     INTEGER FK -> usuario.id NULL
  revisado_em      DATETIME NULL

rosto
  id                  INTEGER PK
  uuid                TEXT NOT NULL UNIQUE
  origem              TEXT NOT NULL CHECK (origem IN ('fonte','evento'))
  foto_id             INTEGER FK -> foto.id NULL
  evento_id           INTEGER FK -> evento.id NULL
  bbox                TEXT NOT NULL      -- JSON [x1,y1,x2,y2] na imagem original
  recorte_path        TEXT NOT NULL
  embedding           BLOB NOT NULL      -- 2048 bytes
  embedding_model     TEXT NOT NULL      -- ex.: 'buffalo_l'
  embedding_cinza     BLOB NULL          -- 2048 bytes; obrigatório quando origem = 'fonte' (seção 5.9)
  modo                TEXT NOT NULL CHECK (modo IN ('dia','noite'))
  preprocessamento    TEXT NOT NULL DEFAULT ''   -- ex.: 'clahe' (para recalcular se a configuração mudar)
  det_score           REAL NOT NULL
  quality_score       REAL NOT NULL
  cluster_id          INTEGER NULL
  pessoa_id           INTEGER FK -> pessoa.id NULL
  pessoa_sugerida_id  INTEGER FK -> pessoa.id NULL
  score_sugestao      REAL NULL
  origem_sugestao     TEXT NULL CHECK (origem_sugestao IN ('galeria','pasta','envio'))
  status              TEXT NOT NULL CHECK (status IN
                        ('pendente','baixa_qualidade','rotulado','automatico','ignorado','removido'))
  rotulado_por        INTEGER FK -> usuario.id NULL
  rotulado_em         DATETIME NULL
  criado_em           DATETIME NOT NULL
  CHECK ((foto_id IS NULL) <> (evento_id IS NULL))          -- exatamente uma origem
  CHECK (CASE WHEN status IN ('rotulado','automatico')
              THEN pessoa_id IS NOT NULL
              ELSE pessoa_id IS NULL END)                   -- pessoa só em rotulado/automatico
  CHECK ((origem = 'fonte') = (foto_id IS NOT NULL))        -- origem coerente com a FK
  CHECK (origem <> 'fonte' OR embedding_cinza IS NOT NULL)

sync_execucao
  id               INTEGER PK
  fonte_id         INTEGER FK -> fonte_fotos.id NULL   -- NULL = todas as fontes
  disparo          TEXT NOT NULL CHECK (disparo IN ('manual','agendado','envio'))
  iniciado_em      DATETIME NOT NULL
  finalizado_em    DATETIME
  fotos_total      INTEGER NOT NULL DEFAULT 0
  fotos_processadas INTEGER NOT NULL DEFAULT 0
  fotos_novas      INTEGER NOT NULL DEFAULT 0
  fotos_alteradas  INTEGER NOT NULL DEFAULT 0
  fotos_removidas  INTEGER NOT NULL DEFAULT 0
  rostos_novos     INTEGER NOT NULL DEFAULT 0
  erros            INTEGER NOT NULL DEFAULT 0
  status           TEXT NOT NULL CHECK (status IN ('rodando','ok','erro'))
  erro             TEXT

configuracao
  chave            TEXT PK
  valor            TEXT NOT NULL     -- JSON
  atualizado_em    DATETIME NOT NULL

auditoria
  id               INTEGER PK
  usuario_id       INTEGER FK -> usuario.id NULL   -- NULL = sistema
  acao             TEXT NOT NULL     -- rotular, ignorar, desfazer, revisar_evento, criar_pessoa,
                                     -- editar_pessoa, criar_fonte, enviar_fotos, alterar_config,
                                     -- aplicar_limiar, criar_usuario, login
  detalhe          TEXT              -- JSON
  criado_em        DATETIME NOT NULL

avaliacao                             -- uma linha por modo a cada execução (seção 7A)
  id                    INTEGER PK
  execucao_uuid         TEXT NOT NULL     -- igual nas linhas dia e noite da mesma execução
  criado_em             DATETIME NOT NULL
  disparo               TEXT NOT NULL CHECK (disparo IN ('automatico','manual'))
  embedding_model       TEXT NOT NULL
  modo                  TEXT NOT NULL CHECK (modo IN ('dia','noite'))
  simulada              BOOLEAN NOT NULL DEFAULT 0   -- noite estimada com fotos convertidas para cinza
  status                TEXT NOT NULL CHECK (status IN ('ok','insuficiente'))
  limiar_usado          REAL NOT NULL
  n_pessoas             INTEGER NOT NULL
  n_genuinos            INTEGER NOT NULL
  n_consultas_impostor  INTEGER NOT NULL
  acuracia              REAL NULL         -- NULL quando insuficiente
  frr                   REAL NULL
  erro_identidade       REAL NULL
  far                   REAL NULL
  eer                   REAL NULL
  limiar_sugerido       REAL NULL
  detalhes              TEXT NOT NULL     -- JSON: por pessoa, matriz de confusão, curva FAR×FRR,
                                          -- rostos que falharam (ids + score), intervalos de confiança,
                                          -- motivo quando insuficiente
```

Status de `rosto`:
- `pendente`: aguardando rotulagem.
- `baixa_qualidade`: de uma fonte de fotos, reprovado no filtro; pode ser rotulado manualmente.
- `rotulado`: associado a uma pessoa pelo admin → **entra na galeria**.
- `automatico`: rosto de evento `reconhecido`; tem `pessoa_id` mas **não entra na galeria** (evita que um erro do sistema se reforce sozinho).
- `ignorado`: descartado pelo admin.
- `removido`: a foto de origem saiu da fonte, foi alterada ou a fonte foi excluída.

### 8.4 Índices
- `rosto(status)`, `rosto(pessoa_id)`, `rosto(cluster_id)`, `rosto(foto_id)`, `rosto(evento_id)`
- `evento(ocorrido_em)`, `evento(tipo, revisado)`
- `foto(fonte_id, status)`, `foto(sha256)`
- `rosto(modo, status)`
- `evento(modo, tipo)`
- `avaliacao(criado_em)`, `avaliacao(modo, criado_em)`
- `auditoria(criado_em)`

### 8.5 Consultas das galerias
```sql
-- Galeria dia
SELECT r.id, r.pessoa_id, r.embedding AS emb
FROM rosto r JOIN pessoa p ON p.id = r.pessoa_id
WHERE r.status = 'rotulado' AND p.ativo = 1
  AND r.embedding_model = :modelo_atual
  AND r.modo = 'dia';

-- Galeria noite
SELECT r.id, r.pessoa_id, r.embedding_cinza AS emb
FROM rosto r JOIN pessoa p ON p.id = r.pessoa_id
WHERE r.status = 'rotulado' AND p.ativo = 1
  AND r.embedding_model = :modelo_atual
  AND r.modo = 'dia' AND r.embedding_cinza IS NOT NULL
UNION ALL
SELECT r.id, r.pessoa_id, r.embedding AS emb
FROM rosto r JOIN pessoa p ON p.id = r.pessoa_id
WHERE r.status = 'rotulado' AND p.ativo = 1
  AND r.embedding_model = :modelo_atual
  AND r.modo = 'noite';
```
Se `NIGHT_CLAHE` mudar, os `embedding_cinza` gravados com outro `preprocessamento` ficam desatualizados: oferecer na tela Configurações o botão "Recalcular embeddings noturnos" (tarefa em background que relê as fotos de origem).

### 8.6 Configuração dinâmica
- Chaves editáveis pela tela de Configurações e gravadas na tabela `configuracao`: `recognition_threshold`, `recognition_threshold_night`, `confirm_window`, `confirm_min_votes`, `confirm_min_votes_night`, `alert_cooldown_seconds`, `alert_schedule`, `alerts_enabled`, `registrar_reconhecidos`, `telegram_enabled`, `retencao_dias`, `drive_sync_minutes`, `local_scan_minutes`, `target_far`.
- Chave interna (não editável): `gallery_version`.
- Precedência: valor da tabela > `.env` > padrão do código. Validar tipo e faixa ao salvar (ex.: limiar entre 0,2 e 0,8).
- O worker relê a configuração junto com a verificação de `gallery_version` (a cada 5 s). Não é preciso reiniciar o servidor.

### 8.7 Backup e retenção
- **Backup diário** às 03:00 (horário local): `sqlite3.connect(origem).backup(destino)` para `DATA_DIR/backups/visao-AAAAMMDD.sqlite3`; manter os 7 mais recentes.
- **Retenção diária** às 03:30, para eventos com `ocorrido_em` anterior a `retencao_dias` (padrão 90):
  - Se o rosto do evento estiver `rotulado` (faz parte da galeria): **manter** a linha do evento e a linha/arquivo do rosto; apagar só o arquivo de snapshot e gravar `snapshot_path = ''`. A tela de eventos mostra "imagem expirada".
  - Caso contrário: apagar o arquivo de snapshot, o arquivo de recorte, a linha do rosto e a linha do evento, nessa ordem de dependência, numa transação (arquivos apagados depois do commit; falha ao apagar arquivo só gera log).
- Cache do Drive: arquivos em `cache/drive` de fotos com status `removida` são apagados na mesma rotina.

---

## 9. Autenticação e segurança

- `SessionMiddleware` com `secret_key = SECRET_KEY`, `https_only = False` na rede local (`True` na Fase 4), `same_site = "lax"`, `max_age` de 7 dias.
- A aplicação **não sobe** se `SECRET_KEY` estiver vazio ou com o valor do exemplo.
- Senhas com bcrypt. Login com limite de 5 tentativas erradas por e-mail a cada 15 min (contador em memória).
- **CSRF:** gerar um token por sessão (inclusive para visitantes não logados, ao abrir `GET /login`); incluir em `<meta name="csrf-token">` no layout; o HTMX envia em todo pedido via `hx-headers='{"X-CSRF-Token": "..."}'` no `<body>`; formulários comuns enviam em campo oculto `csrf_token`. Toda requisição não GET em `/api/*`, `/ui/*` e formulários de página valida o token. Única exceção: `POST /api/auth/login` chamado sem cookie de sessão (clientes de API/testes); o formulário de `/login` valida normalmente. Após o login, regenerar a sessão e o token.
- **Primeiro admin:** criado **somente** pelo script `scripts/create_admin.py` (pede e-mail, nome e senha no terminal). Não existe tela pública de criação de admin.
- **WebSocket:** validar a sessão no handshake (o cookie vem junto, mesma origem). Sem sessão válida → fechar com código 1008.
- **Imagens** (snapshots, recortes, MJPEG) só por rotas autenticadas. **Nunca** montar `DATA_DIR` como `StaticFiles`. Validar que o caminho resolvido está dentro de `DATA_DIR` (sem path traversal) e servir via `FileResponse`.
- Usuário `visualizador`: vê Ao vivo e Eventos; não revisa, não rotula, não configura, não vê a tela Desempenho.
- **Navegador de pastas locais:** só lista subpastas (nunca arquivos de fora das fontes nem conteúdo) e só dentro de `LOCAL_PHOTO_ROOTS`, com a validação de caminho da seção 6.6. Somente admin.
- **Upload:** limites de tamanho e quantidade da seção 6.7; nome do arquivo no disco é sempre um UUID gerado pelo sistema (nunca o nome enviado pelo navegador); validação do conteúdo com Pillow.
- Logs nunca contêm senha, token, URL RTSP com senha (mascarar a senha) nem conteúdo da chave JSON.
- `HOST=0.0.0.0` expõe o sistema na rede local (necessário para o celular em casa). Documentar a liberação no Firewall do Windows **apenas para redes privadas**.

---

## 10. API e rotas

### 10.1 Convenção
- **`/api/*`** → JSON. Usado por testes, integrações futuras e pelo app móvel (Fase 4).
- **`/ui/*`** → fragmentos HTML (parciais Jinja2) para o HTMX.
- **Páginas** (`/`, `/eventos`, `/rotular`, …) → HTML completo.
- Rotas `/api` e `/ui` chamam a **mesma camada de serviço** (`app/services/`). Nenhuma regra de negócio dentro das rotas.
- Erros JSON no formato `{"detail": "mensagem em português"}`. Sem sessão → 401 em `/api`, redirecionamento para `/login` nas páginas. Sem permissão → 403.
- Listagens paginadas: `?page=1&page_size=50` (máx. 200), resposta `{"items": [...], "total": N, "page": 1, "page_size": 50}`.

### 10.2 Rotas JSON

**[admin]** = exige papel admin.

```
Auth
POST   /api/auth/login                         {email, senha}
POST   /api/auth/logout
GET    /api/auth/me

Câmera
GET    /api/camera/status                      {status, modo, fps_captura, fps_analise, resolucao, provider_onnx, ultimo_quadro_em}
GET    /stream/live.mjpeg

Eventos
GET    /api/eventos?tipo=&de=&ate=&revisado=&pessoa_id=&page=
GET    /api/eventos/{id}
GET    /api/eventos/{id}/snapshot              image/jpeg
POST   /api/eventos/{id}/revisar               [admin]  {pessoa_id: int | null}
WS     /ws/eventos                             mensagens: {"type": "evento", ...} | {"type": "camera_status", ...} | {"type": "sync", ...}

Pessoas
GET    /api/pessoas
POST   /api/pessoas                            [admin]  {nome, tipo, observacao?}
PATCH  /api/pessoas/{id}                       [admin]  {nome?, tipo?, ativo?, observacao?}
GET    /api/pessoas/{id}/rostos

Fontes de fotos
GET    /api/drive/conta-servico                [admin]  {email, configurada: bool}
GET    /api/drive/pastas-disponiveis           [admin]  400 se o Drive não estiver configurado
GET    /api/local/pastas?caminho=              [admin]  sem caminho: lista as raízes de LOCAL_PHOTO_ROOTS;
                                                        com caminho: subpastas dele (403 fora das raízes)
GET    /api/fontes                             [admin]
POST   /api/fontes                             [admin]  {tipo: "drive", url_ou_id} | {tipo: "local", caminho, nome?}
PATCH  /api/fontes/{id}                        [admin]  {ativo?, nome?}
DELETE /api/fontes/{id}                        [admin]  marca fotos como removidas e rostos como removidos
                                                        (inclusive rotulados), incrementa gallery_version;
                                                        a fonte 'upload' não pode ser excluída (400)
POST   /api/fontes/upload/fotos                [admin]  multipart: arquivos[], pessoa_id?
                                                        -> 202 {execucao_id, aceitos, duplicados: [...], recusados: [...]}
POST   /api/sync                               [admin]  {fonte_id?: int}  -> 202 {execucao_id} | 409
GET    /api/sync/{execucao_id}                 [admin]
GET    /api/sync?page=                         [admin]  histórico

Rostos
GET    /api/rostos?status=&origem=&cluster_id=&com_sugestao=&fonte_id=&page=   [admin]
GET    /api/rostos/{id}/recorte                image/jpeg
POST   /api/rostos/rotular                     [admin]  {rosto_ids: [int], pessoa_id: int}
POST   /api/rostos/aceitar-sugestao            [admin]  {rosto_ids: [int]}
POST   /api/rostos/ignorar                     [admin]  {rosto_ids: [int]}
POST   /api/rostos/desfazer                    [admin]  {rosto_ids: [int]}

Avaliação
GET    /api/avaliacao/atual                    [admin]  última avaliação de dia e de noite (com detalhes)
GET    /api/avaliacao/historico?modo=&page=    [admin]  série para o gráfico de evolução
POST   /api/avaliacao/recalcular               [admin]  202 | 409 se já estiver rodando
POST   /api/avaliacao/aplicar-limiar           [admin]  {modo: "dia" | "noite"} -> aplica o limiar sugerido
GET    /api/avaliacao/producao?dias=30         [admin]  métricas reais a partir dos eventos revisados

Configurações e usuários
GET    /api/config                             [admin]
PATCH  /api/config                             [admin]
POST   /api/config/telegram/teste              [admin]
GET    /api/usuarios                           [admin]
POST   /api/usuarios                           [admin]  {email, nome, senha, papel}
PATCH  /api/usuarios/{id}                      [admin]  {nome?, papel?, ativo?, senha?}

Saúde
GET    /health                                 sem autenticação: {"status": "ok"} (não expõe detalhes)
```

Regras das ações em lote: `rosto_ids` com 1 a 500 itens; IDs inexistentes ou em status incompatível → 400 listando os IDs problemáticos, e **nada** é alterado (tudo ou nada). Um admin não pode desativar a si mesmo nem remover o último admin ativo.

---

## 11. Interface web

- Mobile-first; testar em **375 px** e **1440 px** de largura.
- Navegação: barra lateral no desktop, barra inferior fixa no celular.
- Layout base com: título, indicador de status da câmera (verde/amarelo/vermelho), menu conforme o papel, meta CSRF.

| Tela | Rota | Conteúdo | Papel |
|---|---|---|---|
| Login | `/login` | e-mail + senha | público |
| Ao vivo | `/` | vídeo MJPEG, status, últimos 5 eventos (WebSocket), aviso se galeria vazia | todos |
| Eventos | `/eventos` | linha do tempo com miniaturas e filtros; detalhe em `/eventos/{id}` com snapshot; botões "É fulano" e "Desconhecido mesmo" | ver: todos · revisar: admin |
| Rotular | `/rotular` | seção 7 | admin |
| Pessoas | `/pessoas`, `/pessoas/{id}` | lista com contagem de rostos (dia/noite); ficha | admin |
| Enviar fotos | `/enviar` | upload múltiplo (seção 6.7), pessoa opcional, progresso | admin |
| Desempenho | `/desempenho` | ver abaixo | admin |
| Configurações | `/config` | abas: Fontes de fotos (Drive, pasta local, upload; progresso de sync), Reconhecimento, Alertas, Telegram, Usuários | admin |

**Tela Desempenho** (seção 7A):
- Dois cartões lado a lado, **Dia** e **Noite**, com a acurácia em destaque, FRR, FAR, erro de identidade, intervalo de confiança e a frase em linguagem simples da tabela 7A.4. Selo "estimativa" quando a noite for simulada; selo "dados insuficientes" com o motivo quando for o caso.
- Limiar atual × sugerido, com botão "Aplicar limiar sugerido" para cada modo.
- Gráfico de evolução da acurácia ao longo das avaliações (Chart.js, linhas dia e noite).
- Gráfico da curva FAR × FRR com marcação do limiar atual e do sugerido.
- Tabela por pessoa (rostos dia/noite, acurácia, FRR, com quem confunde), com aviso para quem tem menos de 5 rostos em algum modo.
- Matriz de confusão.
- Lista de rostos que falharam, com miniatura, score e link para corrigir o rótulo.
- Painel "Desempenho real" (seção 7A.6), separado por dia e noite.
- Botão "Recalcular" e a data da última avaliação.

- Alerta no painel: toast fixo no topo + som opcional. Navegadores bloqueiam áudio sem interação: mostrar o botão "Ativar som" e só tocar depois do clique.
- WebSocket com reconexão automática no JS (backoff até 30 s).
- Textos da interface em português; datas no formato `19/12/2026 23:15`.

---

## 12. Configuração (`.env`)

Fornecer `.env.example` exatamente com estas chaves (valores de exemplo):

```
# Geral
DATA_DIR=C:\VisaoData
SECRET_KEY=troque-por-um-valor-aleatorio-longo
HOST=0.0.0.0
PORT=8000
PUBLIC_BASE_URL=http://localhost:8000
TIMEZONE=America/Sao_Paulo
LOG_LEVEL=INFO

# Câmera
VIDEO_SOURCE=rtsp://admin:SENHA@192.168.1.65:554/onvif2
RTSP_TRANSPORT=udp
RTSP_TIMEOUT_SECONDS=10
ANALYSIS_FPS=5
LIVE_FPS=10
LIVE_MAX_WIDTH=960
CAMERA_NAME=yoosee-01

# Reconhecimento
FACE_MODEL=buffalo_l
DET_SIZE=640
MAX_IMAGE_SIDE=1920
MIN_FACE_PX=60
MIN_DET_SCORE=0.6
MIN_SHARPNESS=50
YAW_RATIO_MIN=0.25
YAW_RATIO_MAX=0.75
RECOGNITION_THRESHOLD=0.45
TRACK_IOU_MIN=0.3
TRACK_MAX_AGE_SECONDS=2
CONFIRM_WINDOW=8
CONFIRM_MIN_VOTES=5

# Visão noturna (infravermelho)
RECOGNITION_THRESHOLD_NIGHT=0.40
MIN_SHARPNESS_NIGHT=30
CONFIRM_MIN_VOTES_NIGHT=6
IR_COLOR_DIFF_MAX=6
MODE_SWITCH_FRAMES=10
MODE_SWITCH_GRACE_SECONDS=5
NIGHT_CLAHE=true

# Avaliação
TARGET_FAR=0.01
EVAL_DEBOUNCE_SECONDS=30

# Alertas
ALERTS_ENABLED=true
ALERT_COOLDOWN_SECONDS=120
ALERT_SCHEDULE=
REGISTRAR_RECONHECIDOS=true
RETENCAO_DIAS=90

# Google Drive
GDRIVE_SERVICE_ACCOUNT_FILE=C:\VisaoData\secrets\gdrive-sa.json
DRIVE_SYNC_MINUTES=30
DBSCAN_EPS=0.45

# Pasta local e upload
LOCAL_PHOTO_ROOTS=C:\Users\rick2\Pictures
LOCAL_SCAN_MINUTES=10
UPLOAD_MAX_MB=20
UPLOAD_MAX_FILES=100

# Telegram
TELEGRAM_ENABLED=false
TELEGRAM_BOT_TOKEN=
TELEGRAM_CHAT_ID=
```

Na inicialização, criar automaticamente:
```
C:\VisaoData\
├── db\              visao.sqlite3
├── backups\
├── models\          modelos do InsightFace
├── secrets\         gdrive-sa.json (colocado manualmente)
├── cache\drive\
├── uploads\         fotos enviadas pelo navegador (fonte 'upload')
├── review\          mosaicos, gráficos e clipes de teste (Fase 0 e 1)
├── faces\
├── events\AAAA\MM\DD\
└── logs\
```

README deve explicar como obter o token do Telegram (BotFather) e o `chat_id` (mandar uma mensagem ao bot e consultar `getUpdates`).

---

## 13. Estrutura do repositório

```
ProjetoVisaoComputacional/
├── app/
│   ├── __main__.py             # lê Settings e chama uvicorn.run("app.main:app", host, port, workers=1)
│   ├── main.py                 # cria a app, middlewares, lifespan (migrações, worker, scheduler)
│   ├── config.py               # Settings (pydantic-settings) + config dinâmica
│   ├── security.py             # sessão, CSRF, hash, dependências require_user / require_admin
│   ├── timeutil.py             # UTC <-> America/Sao_Paulo, ALERT_SCHEDULE
│   ├── imageio.py              # read_image / write_image (seção 5.6)
│   ├── db/
│   │   ├── session.py          # engine + PRAGMAs + get_session
│   │   ├── models.py           # SQLModel
│   │   └── maintenance.py      # backup + retenção
│   ├── vision/
│   │   ├── capture.py          # CaptureThread
│   │   ├── face_engine.py      # InsightFace + filtro de qualidade
│   │   ├── gallery.py          # matriz em memória + recarga por versão
│   │   ├── tracker.py          # tracks + votação (sem dependência de câmera, testável)
│   │   ├── annotate.py         # desenho de bbox/nome
│   │   └── worker.py           # VisionWorker
│   ├── sources/
│   │   ├── base.py             # interface PhotoSource: list_files(), open_file(), tipo
│   │   ├── drive.py            # conta de serviço, listagem paginada, download
│   │   ├── local.py            # varredura de pasta, validação de raízes
│   │   ├── upload.py           # recebimento, validação e gravação dos envios
│   │   ├── sync.py             # PhotoSync: sync incremental genérico (seção 6.4)
│   │   └── clustering.py       # DBSCAN + sugestões
│   ├── evaluation/
│   │   ├── metrics.py          # leave-one-out, pessoa ausente, varredura de limiar, Wilson (puro NumPy, testável)
│   │   ├── evaluator.py        # Evaluator: monta dados do banco, roda metrics, grava avaliacao
│   │   └── production.py       # métricas reais a partir dos eventos revisados
│   ├── alerts/
│   │   ├── hub.py              # EventHub (fila → WebSockets)
│   │   └── telegram.py
│   ├── services/               # regras de negócio (pessoas, rostos, eventos, fontes, config, usuarios)
│   ├── api/                    # rotas JSON
│   ├── ui/                     # rotas de fragmentos HTMX
│   ├── pages.py                # rotas de páginas completas
│   ├── templates/
│   │   ├── base.html
│   │   ├── pages/
│   │   └── partials/
│   └── static/                 # css, js, ícones (manifest.json na Fase 4)
├── alembic/
├── scripts/
│   ├── test_stream.py          # Fase 0
│   ├── sync_fotos.py           # Fase 1: --local <caminho> | --drive <url|id>
│   ├── review_clusters.py      # Fase 1: gera folhas de contato por cluster
│   ├── label.py                # Fase 1: rotulagem por linha de comando
│   ├── evaluate.py             # Fase 1: relatório de acurácia (seção 7A.7)
│   ├── recognize_live.py       # Fase 1: reconhecimento no terminal
│   └── create_admin.py
├── tests/
│   ├── fixtures/               # imagens e vídeo curto de teste (sem fotos reais da família)
│   └── ...
├── .env.example
├── .gitignore                  # .env, *.json de chave, .venv, __pycache__, *.sqlite3
├── requirements.txt
├── requirements-gpu.txt
├── alembic.ini
├── run.bat                     # set VENV_DIR=C:\VisaoData\.venv no topo; ativa o venv e executa: python -m app
├── CHANGELOG.md
└── README.md
```

---

## 14. Testes

- **Unitários (sem câmera, sem Drive, sem modelo real):**
  - `tracker`: rosto de costas (inválido) não gera evento; 5 de 8 desconhecidos gera **um** evento; track que mistura pessoas não confirma; track curto não decide; cooldown suprime a notificação mas grava o evento.
  - `gallery`: maior similaridade por pessoa; pessoa inativa fora; recarga ao mudar `gallery_version`.
  - Filtro de qualidade com valores sintéticos.
  - `ALERT_SCHEDULE` cruzando a meia-noite.
  - Extração de `folder_id` de todos os formatos de link.
  - Sync incremental com cliente do Drive **mockado**: novo, alterado (md5 diferente), removido, atalho, paginação.
  - DBSCAN: ruído vira `NULL`.
  - Ações em lote: tudo ou nada; incremento de `gallery_version`; auditoria gravada.
  - Retenção: rosto rotulado de evento antigo é preservado.
  - Pasta local: caminho fora de `LOCAL_PHOTO_ROOTS` (inclusive com `..`) é recusado; arquivos ocultos ignorados; mudança só de mtime sem mudança de conteúdo não reprocessa; pasta inacessível não remove fotos.
  - Duplicados: a mesma foto em duas fontes gera rostos uma vez só (`status = 'duplicada'` na segunda).
  - Upload: arquivo que não é imagem é recusado; limite de tamanho; duplicado listado na resposta.
  - Modo dia/noite: quadro sintético colorido → dia; cinza → noite; histerese exige `MODE_SWITCH_FRAMES` análises; período de transição descarta tracks.
  - Galerias: composição da galeria noite (cinza dos rostos diurnos + rostos noturnos).
  - Avaliação (`metrics.py` com embeddings sintéticos de clusters conhecidos): acurácia, FRR, FAR e erro de identidade batem com valores calculados à mão; quase duplicados saem juntos no leave-one-out; varredura escolhe o menor FRR com FAR ≤ alvo; Wilson correto; "insuficiente" com menos de 5 rostos ou sem impostores.
- **API:** login, 401/403 por papel, CSRF rejeitado sem token, rotular/desfazer, revisar evento, 409 de sync concorrente.
- `FaceEngine` é injetado por interface; nos testes usar um fake que devolve embeddings determinísticos.
- Banco de teste: SQLite em arquivo temporário (com as migrações aplicadas), não em memória (WAL e threads se comportam diferente).
- Teste de integração opcional (marcado `@pytest.mark.slow`) com um vídeo curto em `tests/fixtures/` e o modelo real.

---

## 15. Fases e critérios de pronto

### Fase 0 — Validar o stream
- `scripts/test_stream.py`: abre `VIDEO_SOURCE`, mostra numa janela, imprime FPS, resolução e o valor `d` do teste de cor (seção 5.9) a cada 5 s, reconecta se cair. Aceita `--source` para testar `onvif1` e `onvif2` e `--gravar <segundos>` para salvar um clipe em `DATA_DIR/review/clips/`.
- **Pronto quando:** o vídeo fica estável por 10 minutos; a resolução dos dois streams está anotada no README; o stream de análise foi escolhido (regra da seção 5.1); há pelo menos um clipe de dia e um de noite gravados, com os valores de `d` observados em cada modo anotados (para confirmar `IR_COLOR_DIFF_MAX`).

### Fase 1 — Núcleo de visão + fontes de fotos + avaliação, por linha de comando
- Banco com Alembic e todas as tabelas da seção 8.
- `scripts/create_admin.py`.
- `scripts/sync_fotos.py --local <caminho>` ou `--drive <url|id>`: cadastra a fonte (se não existir) e roda a sincronização completa da seção 6.4 + agrupamento. **Implementar primeiro a pasta local** (não depende de configurar o Google Cloud); o Drive vem em seguida, na mesma fase.
- `scripts/review_clusters.py`: gera em `DATA_DIR/review/` uma imagem-mosaico por cluster (até 40 rostos, com o `cluster_id` e os IDs dos rostos escritos), para o humano ver quem é quem sem interface web.
- `scripts/label.py`: `--criar-pessoa "Maria" --tipo morador`, `--cluster 3 --pessoa "Maria"`, `--rostos 10,11,12 --pessoa "Maria"`, `--ignorar-cluster 7`, `--listar`.
- `scripts/evaluate.py`: relatório completo da seção 7A (dia e noite, por pessoa, limiar sugerido), gráficos em `DATA_DIR/review/` e `--comparar-clahe`.
- `scripts/recognize_live.py`: abre o stream, roda detecção + galeria + tracker e imprime `pessoa (score)` / `desconhecido` / eventos confirmados, sem gravar no banco (flag `--gravar` para gravar).
- Testes unitários de tracker, galeria, qualidade, sync (mock) e DBSCAN.
- **Pronto quando:** a sincronização funciona com pasta local e com Drive; `evaluate.py` mostra acurácia diurna ≥ 95% com FAR ≤ 1% no limiar sugerido (ou o relatório explica o que falta, ex.: poucas fotos de alguém); todos os moradores são reconhecidos de frente em `recognize_live.py` com o clipe diurno e com o clipe noturno; uma pessoa não cadastrada gera "desconhecido confirmado"; os limiares de dia e noite e a decisão sobre CLAHE estão gravados no `.env` e no README.

### Fase 2 — Aplicação web
- FastAPI com segurança (seção 9), worker no lifespan (com modo dia/noite), MJPEG, eventos com snapshot, rotas das seções 10 e 11 (incluindo Enviar fotos e Desempenho), scheduler (sync, avaliação, backup, retenção).
- **Pronto quando:** o admin entra pelo navegador, cadastra uma pasta local **e** (se configurado) uma pasta do Drive, envia fotos pelo navegador, sincroniza, rotula pela tela Rotular, vê a acurácia atualizar na tela Desempenho e aplica o limiar sugerido; um desconhecido aparece no painel em tempo real de dia e de noite; o sistema funciona sem o arquivo da conta de serviço do Drive; o visualizador não acessa telas de admin; todos os testes passam.

### Fase 3 — Alertas e responsividade
- Toast e som no painel, Telegram com foto, aviso de câmera offline, layout validado em 375 px.
- **Pronto quando:** o alerta de desconhecido chega no Telegram em menos de 5 s após a confirmação, e todas as telas são usáveis no celular dentro da rede local.

### Fase 4 — Celular fora de casa
- PWA (`manifest.json`, service worker, ícones 192/512), Web Push (VAPID, biblioteca `pywebpush`) como canal adicional ao Telegram.
- Acesso remoto via **Tailscale** (preferencial) ou Cloudflare Tunnel, com HTTPS e `https_only=True` no cookie. **Nunca** abrir portas no roteador.
- **Pronto quando:** o app é instalável no celular e recebe notificação fora da rede de casa.

### Fase 5 — Backlog
- Detecção de pessoa sem rosto (YOLO) → evento "pessoa não identificada".
- Classificador leve sobre os embeddings (SVM linear / regressão logística, com rejeição por limiar), adotado só se superar o k-NN atual na avaliação da seção 7A (ver seção 5.0).
- Clipe curto de vídeo por evento.
- Rodar como serviço do Windows (NSSM) ou Docker.
- Migração para PostgreSQL, se necessário.

---

## 16. Requisitos não funcionais

- **Desempenho:** 1 câmera com análise a 5 fps em CPU, sem travar a interface. Logar a cada minuto o tempo médio por análise; se passar de `1/ANALYSIS_FPS`, logar aviso e reduzir automaticamente a taxa (mínimo 2 fps).
- **Resiliência:** falha da câmera, do Drive ou do Telegram não derruba o servidor; o erro aparece no painel e no log.
- **Logs:** `logging` com `TimedRotatingFileHandler` em `DATA_DIR/logs/app.log`, rotação diária, 14 dias; também no console.
- **Privacidade:** fotos de rosto são dados biométricos. Ficam somente no Drive privado do Henrique e em `DATA_DIR` local. Nenhum dado é enviado a serviços externos além do snapshot de alerta no Telegram (desativável).
- **Qualidade de código:** tipagem nas funções públicas, `ruff` para lint e formatação, nenhuma regra de negócio em templates.

---

## 17. Pontos em aberto (usar o padrão até confirmação do Henrique)

| Item | Padrão adotado |
|---|---|
| PC tem GPU NVIDIA? | CPU (`requirements.txt`); GPU via `requirements-gpu.txt` |
| Senha RTSP | Placeholder no `.env.example`; Henrique preenche |
| Stream de análise | Decidido na Fase 0 pela regra da seção 5.1 |
| Notificar reconhecidos? | Não (só registra no painel) |
| Horário de alerta | 24h |
| Retenção de eventos | 90 dias |
| Vídeo dos eventos | Não, só snapshot (Fase 5) |
| Canal de alerta no celular | Telegram (Fases 3–4), Web Push adicional na Fase 4 |
| Pastas locais permitidas | `C:\Users\rick2\Pictures`; Henrique acrescenta outras em `LOCAL_PHOTO_ROOTS` |
| Meta de falsa aceitação | `TARGET_FAR = 1%` |
| CLAHE à noite | Ligado até a comparação da Fase 1 |
| Limiar noturno | 0,40 até a calibração da Fase 1 |
