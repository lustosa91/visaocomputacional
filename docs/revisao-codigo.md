# Revisão técnica do sistema de reconhecimento facial

Data: 2026-12-20. Revisão somente leitura, aprovada pelo usuário para correção na ordem do plano (seção 5).

Método: 4 subagentes de leitura (captura/inferência, reconhecimento/acurácia, segurança, fontes/alertas/banco), com verificação pessoal dos achados principais; `pytest` (89 passaram), `ruff`, `bandit` e `pip-audit` (no venv do projeto); consultas somente leitura ao banco real; teste mobile (390×844) com Playwright numa instância temporária. Sem MCP de docs (Context7 exige autenticação): comportamento de FastAPI, httpx e InsightFace conferido no código instalado.

## 1. Resumo executivo

1. O processo de análise de rostos não tem proteção contra erros: um erro do modelo ou uma agenda de alertas inválida numa câmera derruba o reconhecimento de todas as câmeras, e a tela segue mostrando "online".
2. Segurança: XSS na descoberta de câmeras (dados vindos da rede) e visualizador com acesso aos recortes de rosto.
3. Dados de cadastro podem se perder: renomear pasta de fotos ou falha de download do Drive apaga rótulos.
4. Acurácia e alertas: limiar sugerido pode sair baixo demais e é aplicável sem proteção; cadastro guiado aceita rosto de outra pessoa; desconhecidos geram eventos repetidos.
5. A base é boa (Argon2id, CSRF, sessões no servidor, BGR correto, backup consistente, dependências sem CVE conhecida, git sem segredos).

Evidência real (banco): 18 eventos "Desconhecido" com score 0.0 em 8 min (17:36–17:44 UTC) com a galeria vazia, após a pessoa ser desativada/excluída/recriada; depois do cadastro guiado foi reconhecida com score 0,68–0,76.

## 2. Achados

| # | Sev. | Categoria | Arquivo:linha | Problema | Cenário de falha | Correção |
|---|---|---|---|---|---|---|
| 1 | Crítico | Robustez | app/inference/worker.py:177-305 | Laço do worker sem try/except (detect_faces, process_detections, reload inicial); thread única para todas as câmeras | Erro de ONNX/CUDA, blob corrompido ou agenda inválida mata a thread; ninguém é reconhecido, câmera "online" | try/except por câmera e iteração, backoff, watchdog, estado em /api/sistema |
| 2 | Alto | Robustez | app/cameras/capture.py:240-336 | run() da captura sem try/finally; callbacks com DB/rede dentro da thread | Câmera 10 min fora → callback lança → thread morre, RTSP preso | try/except, finally release, callbacks fora da thread |
| 3 | Alto | Captura | capture.py:124-139, worker.py:242-246 | Worker ignora idade do frame e frame repetido | Câmera cai: mesmo frame reanalisado, "5 de 8" fecha sobre imagem congelada | Descartar frame > ~2 s; só frame novo; "sem sinal" |
| 4 | Alto | Backend async | app/cameras/tester.py:108-225; cameras_controller.py:199,238 | Sockets/cap.read/sleep síncronos em função async | "Testar" em câmera fora do ar congela o servidor > 30 s | asyncio.to_thread |
| 5 | Alto | Fontes | app/sources/sync.py:190-202,271-290,398-408 | Foto renomeada vira duplicada da antiga, que depois é removida com os rótulos | Renomear pasta Maria→Mariana apaga rótulos | Remoções antes das novas; migrar rótulos por sha256 |
| 6 | Alto | Fontes | sync.py:194-202,220-234,344-376 | Status erro nunca retentado; rostos antigos removidos antes do download | Drive 503 em foto editada: rótulos perdidos | Remover só após sucesso; retry |
| 7 | Alto | Banco | sync.py:124-308; app/db/session.py:38 | Transação de escrita aberta durante download/inferência; busy_timeout 5000 sobrescreve timeout=15 | Sync grande + câmera ativa: database is locked, evento e alerta perdidos | Commit por foto, busy_timeout 15–30 s, retry em _persist_event |
| 8 | Alto | Acurácia | app/evaluation/metrics.py:286-287; evaluation_controller.py:131-148 | Limiar sugerido = menor com FRR mínimo; "Aplicar" sem guarda | Poucos impostores: sugere 0,31; estranho parecido é reconhecido | Centro do platô, Wilson, n mínimo, piso 0,35, bloquear simulada |
| 9 | Alto | XSS | admin/camera_discover.html:64-66; cameras_list.html:42 | Dados do WS-Discovery em innerHTML/onclick sem escape | Aparelho do Wi-Fi injeta script no admin | escHtml/textContent, validar IP, data-* |
| 10 | Alto | RBAC | faces_controller.py:55-60; people_controller.py:24-26,81-84 | Recorte/lista de pessoas só com require_user | Visualizador baixa todos os rostos | require_admin ou checar câmera |
| 11 | Alto | Cadastro guiado | app/services/enrollment_service.py:158-171 | "Mesma pessoa" só contra o próprio lote | Escolhe João, filma Maria: João reconhecido pelo rosto da Maria | Comparar com centroide existente e com outros moradores |
| 12 | Médio | Alertas | tracker.py:281-313,160-166 | Todo track confirmado vira evento; cooldown só do alerta | 18 desconhecidos em 8 min | Deduplicar por câmera/janela; sem evento com galeria vazia |
| 13 | Médio | Alertas | tracker.py:282,299; worker.py:291-295; hub.py:70-88 | Estado consumido antes de persistir; alerta_enviado antes do envio; sem retry | Disco/DB/internet falha: alerta some, cooldown gasto | Persistir primeiro; retry; marcar após sucesso |
| 14 | Médio | Config | app/config.py:228-230 | Sem validação cruzada janela × votos mínimos | Janela 5 e mínimo noturno 6: nenhum evento à noite | Validar janela/2 < min ≤ janela |
| 15 | Médio | Alertas | app/models/schemas.py:82,108; timeutil.py:39-64 | agenda_alertas por câmera sem validação | "22-06" derruba o worker | Validar no schema |
| 16 | Médio | Logs | app/logging_config.py:15-28; alerts/telegram.py:69-89; config_controller.py:57-59 | Filtro só mascara str; httpx loga URL; str(exc) volta ao cliente | Token do bot vaza em log e no navegador | Mascarar getMessage/exc_text; httpx WARNING; mensagem genérica |
| 17 | Médio | Segurança | config.py:37; security/sessions.py:161 | Cookie sem Secure com HTTPS | Cookie em texto claro em http://host:outra-porta | secure se há SSL; HSTS |
| 18 | Médio | Segurança | security/ratelimit.py:67-82 | Bloqueio por e-mail global; checagem não atômica | 5 erros travam o admin por 15 min | Par (e-mail, IP) |
| 19 | Médio | Segurança | ws_controller.py:17-39; hub.py:93-111; worker.py:171 | WS/MJPEG validam sessão só na abertura; sem Origin; caminho absoluto no payload | Sessão revogada segue recebendo | Revalidar; checar Origin; remover snapshot_path |
| 20 | Médio | Segurança | base.html:8-9,194-196 | CDN sem SRI; sem CSP/X-Frame-Options | CDN comprometido; clickjacking | Hospedar local; middleware de cabeçalhos |
| 21 | Médio | LGPD | people_service.py:215-218; sources_service.py:156-173; maintenance.py:105-116; sync.py:228-234 | Exclusão incompleta de biometria | Dados seguem no disco/backups | Purgar removidos; snapshots; auditoria |
| 22 | Médio | Manutenção | app/main.py:99-132 | Backup/retenção só em janela de 30 min, sem catch-up | PC hibernado: nunca roda | Rodar se passou de 03:00; persistir data |
| 23 | Médio | Backend | sources_controller.py:131-211; enrollment_service.py:177-250 | Upload grava antes do 409; event loop bloqueado; cadastro sem lock do sync | Arquivos órfãos; IntegrityError | 409 antes; to_thread; lock |
| 24 | Médio | Captura | cameras/manager.py:81-86; opener.py:27-36 | join(5 s) < open/read 8 s; lock global | Duas sessões RTSP ao editar câmera | Esperar thread antiga |
| 25 | Médio | Reconhecimento | worker.py:213-237; config.py:82 | fps efetivo cai, max_age fixo 2 s | Sem evento com várias câmeras em CPU | max_age = max(2 s, 3×intervalo) |
| 26 | Médio | Métricas | evaluation/production.py:38; events_service.py:150-151 | Troca de identidade não conta como erro | Desempenho mostra 100 % | Guardar pessoa prevista |
| 27 | Médio | Reconhecimento | tracker.py:225-226 | Rosto inválido ignorado por completo | Intruso de perfil não gera alerta | Evento "não identificado" |
| 28 | Médio | Galeria | faces_service.py:16,172-178; gallery.py:147-152 | Rotula baixa qualidade; aceita 500 em lote | Estranho parecido reconhecido | Aviso/outliers |
| 29 | Baixo | UI/dados | tracker.py:301; gallery.py:135-136 | Score do desconhecido = máximo de todos os votos; 0.0 sem explicação | Evento 0,49 acima do limiar; 0.0 confuso | Score só dos votos desconhecidos; "galeria vazia" |
| 30 | Baixo | Anotação | annotate.py:73-74 | putText sem acentos | "José" vira "Jos??" | Pillow + TTF |
| 31 | Baixo | Galeria | people_service.py:120-133 | Renomear não incrementa gallery_version | Nome antigo no vídeo | Incrementar |
| 32 | Baixo | Config | sources/clustering.py:50-54 | Lê Settings em vez de get_effective_config | Limiar da UI ignorado | get_effective_config |
| 33 | Baixo | Segurança | main.py:221-224 | /docs público | Mapa da API exposto | Desligar sem debug |
| 34 | Baixo | Segurança | local_folder_browser.html:36,46; live.html:50; app.js:80-89 | onclick/innerHTML com interpolação | Pasta maliciosa executa JS | data-* e textContent |
| 35 | Baixo | Segurança | cameras_service.py:153,258-262; .vscode/launch.json:24-26 | update_camera sem validate_camera_host; DEBUG=true libera driver arquivo | Admin edita câmera para arquivo arbitrário | Validar em create/update |
| 36 | Baixo | Banco | auditoria 56/58 | Id de pessoa excluída reutilizado | Auditoria ambígua | sqlite_autoincrement |
| 37 | Baixo | UI | /admin/desempenho (mobile) | Gráficos vazios sem mensagem | Admin não entende | Mensagem |
| 38 | Baixo | Desempenho | capture.py:327-329 | JPEG ao vivo a 10 fps sem espectador | CPU desperdiçada | Sob demanda |
| 39 | Baixo | Dependências | requirements.txt | Versões não fixadas | Instalação futura incompatível | Lockfile + pip-audit no CI |

bandit: só MD5 do Digest RTSP (exigido pelo protocolo) e 0.0.0.0 (intencional) — falsos positivos. pip-audit: sem vulnerabilidades.

## 3. Suspeitas não confirmadas

- Stream MJPEG prende conexão do pool (Depends(get_session) vive até o fim do stream) — provar com 16 streams.
- Atraso acumulado do buffer FFmpeg (read() sem grab(), trabalho pesado no laço) — logar agora − frame_ts.
- Modo noite por diferença de cor (ir_color_diff_max=6) pode errar — logar o valor por 24 h.
- Rostos distantes (det_size=640 reduz 60 px para ~20 px); nitidez em IR medida antes do CLAHE — testar com a câmera real.
- Acurácia otimista (leave-one-out sem agrupar sessão do cadastro guiado; avaliação noturna sem moradores sem foto noturna).
- Migração 0002 (PRAGMA foreign_keys=OFF dentro de transação; sem backup antes) — migrar uma cópia e rodar foreign_key_check.
- Drive: RefreshError, md5 vazio, pasta de rede desmontada removendo todos os rótulos.
- Datas da API sem fuso; filtro de data inválido dá 500.
- Cooldown por câmera e não por pessoa (decisão de produto).

## 4. O que está bem feito

Argon2id com rehash e tempo constante; sessões no servidor (hash); CSRF em todas as rotas que alteram estado; open redirect tratado; senhas de câmera com Fernet; BGR correto e embeddings normalizados; galeria por versão; thread leitora com último frame, backoff e release; backup com sqlite3.backup; UTC no banco; upload com UUID e Pillow; navegador de pastas limitado; git sem segredos; CI verde; mobile sem overflow.

## 5. Plano de correção

| Ordem | Itens | Esforço | Testes |
|---|---|---|---|
| 1 | Worker/captura resilientes + validação da agenda (1, 2, 15) | M | Engine que lança uma vez → próximo frame processado; callback lança → thread viva; agenda 22-06 → 422 |
| 2 | Idade do frame, dedupe de desconhecido, persistir antes de consumir, retry Telegram (3, 12, 13, 29) | M | Frame velho → 0 votos; mesmo frame 2× → 1 voto; 3 reaparições em 60 s → 1 evento; falha de imagem → evento gravado |
| 3 | Segurança rápida (9, 10, 16, 17, 20, 33, 34) | M | Visualizador 403; token mascarado; cookie Secure; /docs 404 |
| 4 | Tester async, lockout, WS/MJPEG (4, 18, 19) | M | healthz < 1 s durante teste; IP diferente não bloqueia; WS fecha após logout |
| 5 | Sync (5, 6, 7, 23) | G | Renomear preserva rótulos; erro retentado; sem locked; 409 sem gravar |
| 6 | Acurácia (8, 11, 14, 26) | M | Simulada recusada; piso 0,35; lote de outro morador bloqueado; janela×votos 422 |
| 7 | LGPD/manutenção (21, 22, 36) | M | Excluir pessoa sem arquivos; backup com catch-up |
| 8 | Reconhecimento (24, 25, 27, 28) | M | 1 fps/3 s → evento; rosto inválido → "não identificado" |
| 9 | Baixos (30, 31, 32, 35, 37, 38, 39) | P | Acento renderizado; renomear → nova versão; update_camera 422 |

Pendências do usuário: revisão em lote na tela de Eventos (primeiro a implementar após o plano); política de zonas (registrar fora da área sem alerta, ou ignorar); commit do contraste do `base.html`.
