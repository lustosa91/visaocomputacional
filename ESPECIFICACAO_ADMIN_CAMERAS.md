# Especificação complementar — Login, administração e cadastro de câmeras

> Documento de handoff para o agente de desenvolvimento.
> Projeto: `ProjetoVisaoComputacional` · Dono: Henrique
> Versão: 1.0 (2026-12-19)
> Complementa `ESPECIFICACAO_DESENVOLVIMENTO.md` (doravante **"spec principal"**).

---

## 0. Relação com a spec principal (leia primeiro)

1. Leia a spec principal inteira e depois este documento.
2. **Em caso de conflito, este documento prevalece** nos seguintes temas:

| Tema | Substitui na spec principal |
|---|---|
| Autenticação, sessões, senhas, CSRF | Seção 9 (parcialmente: `SessionMiddleware` e `passlib` são substituídos) |
| Usuários e permissões | Seções 8.3 (`usuario`), 9, 10.2 (usuários) |
| **Várias câmeras** (agora no escopo da v1) | Seções 1 ("fora do escopo"), 4, 5.1, 5.8, 8.3 (`evento.camera`), 10.2 (câmera/stream), 11 (Ao vivo), 12 (bloco Câmera do `.env`), 15 (Fase 5) |
| Área administrativa | Seção 11 (Configurações) |

3. Tudo o que este documento não menciona continua valendo como está na spec principal (reconhecimento, modo noturno, fontes de fotos, avaliação, banco SQLite, fases, testes).
4. As regras gerais da seção 0 da spec principal valem aqui também: Windows, Python 3.11, dados em `DATA_DIR`, proibido `cv2.imread`/`cv2.imwrite`, sem segredos no Git, verificar se o problema já foi corrigido antes de corrigir.

### Novas dependências
```
argon2-cffi          # hash de senha (substitui passlib[bcrypt])
cryptography         # cifra das senhas das câmeras (Fernet)
onvif-zeep-async     # ONVIF: perfis e URLs de stream
WSDiscovery          # descoberta ONVIF na rede local
nvidia-ml-py         # (só em requirements-gpu.txt) uso de GPU na tela Sistema
```
Remover `passlib[bcrypt]` do `requirements.txt`. Motivo: o `passlib` está sem manutenção, gera avisos com versões recentes do `bcrypt` e o bcrypt trunca senhas acima de 72 bytes. Argon2id não tem esses problemas.

---

## 1. Visão geral

```
                     ┌──────────── /login ────────────┐
                     │  e-mail + senha + "lembrar-me"  │
                     └───────────────┬────────────────┘
                                     │ sessão no servidor (tabela sessao)
          ┌──────────────────────────┼───────────────────────────┐
          ▼                          ▼                           ▼
   Área comum (todos)        Área admin (/admin/*)         Minha conta
   - Ao vivo (grade)         - Painel administrativo        - dados, senha
   - Eventos                 - Câmeras (+ descoberta)       - sessões ativas
                             - Usuários
                             - Pessoas / Rotular / Desempenho / Enviar fotos
                             - Fontes de fotos
                             - Reconhecimento e alertas, Telegram
                             - Sistema (status, logs, backups)
                             - Auditoria
```

Papéis:
- **admin:** tudo.
- **visualizador:** Ao vivo e Eventos, apenas das câmeras liberadas para ele (seção 3.3); não revisa eventos, não acessa `/admin`.

---

## 2. Login e sessões

### 2.1 Página de login (`/login`)
Layout centralizado, mobile-first (cartão com largura máx. 400 px; ocupa a tela toda no celular):

```
┌──────────────────────────────────┐
│        [ícone] Visão Casa         │
│                                  │
│  E-mail                          │
│  [______________________]        │
│  Senha                           │
│  [__________________] [mostrar]  │
│                                  │
│  [x] Manter conectado por 30 dias│
│                                  │
│  [        Entrar        ]        │
│                                  │
│  Esqueceu a senha? Peça a um     │
│  administrador para redefinir.   │
└──────────────────────────────────┘
```
("mostrar" = botão com ícone de olho, alternando para "ocultar".)

- Campos com `autocomplete="username"` e `autocomplete="current-password"` (gerenciadores de senha funcionam).
- Botão mostrar/ocultar senha.
- Enter envia. Botão fica desabilitado com indicador de carregamento durante o envio.
- Mensagem de erro **sempre genérica**: "E-mail ou senha inválidos." Nunca revelar se o e-mail existe.
- Limite de tentativas atingido (seção 2.4): "Muitas tentativas. Tente novamente em X minutos." O limite é contado pelo **e-mail digitado** (exista ele ou não) e pelo IP, então essa mensagem também não revela se a conta existe.
- Conta desativada: mesma mensagem genérica de credencial inválida.
- Parâmetro `?next=/caminho`: após o login, redirecionar para ele **somente se** for caminho relativo interno (começa com `/`, não começa com `//`, sem esquema). Caso contrário, ir para `/`. Isso evita redirecionamento aberto.
- Usuário já logado que abre `/login` → redirecionar para `/`.
- Se não existir nenhum usuário no banco, a página mostra: "Nenhum administrador cadastrado. Execute `scripts/create_admin.py` no computador do sistema." (não existe cadastro público).

### 2.2 Senhas
- Hash: **Argon2id** com `argon2.PasswordHasher()` (parâmetros padrão da biblioteca). Ao validar, se `check_needs_rehash` for verdadeiro, regravar o hash.
- Política: mínimo 10 caracteres, máximo 128; não pode conter a parte do e-mail antes do `@`; não pode ser igual à senha atual.
- **Proteção contra enumeração por tempo:** se o e-mail não existir, verificar a senha contra um hash fictício fixo, para o tempo de resposta ser igual.
- Campo `usuario.trocar_senha`: quando verdadeiro, após o login o usuário é levado a `/conta/trocar-senha` e não acessa mais nada até trocar. Ativado ao criar usuário com senha temporária e ao redefinir senha.
- Esqueci a senha: não há envio de e-mail. Um admin redefine a senha de outro usuário (gera senha temporária mostrada **uma única vez**). Para o próprio admin sem acesso: `scripts/reset_password.py --email ...` no computador do sistema.

### 2.3 Sessões no servidor
Substitui o `SessionMiddleware` da spec principal.
- No login bem-sucedido: gerar `token = secrets.token_urlsafe(32)`; gravar em `sessao` apenas `sha256(token)`; enviar o token no cookie `sid`.
- Cookie `sid`: `HttpOnly`, `SameSite=Lax`, `Path=/`, `Secure` quando `COOKIE_SECURE=true` (Fase 4, HTTPS).
  - Sem "manter conectado": cookie de sessão do navegador (sem `Max-Age`) e expiração no servidor de **12 h**.
  - Com "manter conectado": `Max-Age` de **30 dias**, expiração deslizante no servidor (renova a cada uso).
- A cada requisição autenticada: buscar a sessão pelo hash, verificar `revogada = 0` e `expira_em > agora`, carregar o usuário e verificar `ativo = 1`. Atualizar `ultimo_uso_em` no máximo uma vez a cada 10 min (evita escrita no SQLite a cada requisição).
- Logout: revogar a sessão e apagar o cookie.
- Revogação automática de todas as sessões do usuário quando: a senha é trocada (exceto a sessão atual, se foi o próprio usuário), a senha é redefinida por admin, o usuário é desativado, o papel muda.
- Limpeza diária (junto da rotina de retenção): apagar sessões expiradas ou revogadas há mais de 30 dias.

### 2.4 Limite de tentativas
- Toda tentativa de login é gravada em `tentativa_login` (e-mail normalizado, IP, sucesso, data), **inclusive para e-mails que não existem**.
- O bloqueio é **calculado** a partir de `tentativa_login` (não há coluna de bloqueio), antes de verificar a senha:
  - **Por e-mail:** 5 ou mais falhas nos últimos 15 min, contando apenas as posteriores ao último sucesso desse e-mail e ao `usuario.desbloqueado_em` (se a conta existir) → bloqueado até 15 min depois da última falha.
  - **Por IP:** 20 ou mais falhas nos últimos 15 min → bloqueado até 15 min depois da última falha.
- Bloqueado → responder 429 com a mensagem da seção 2.1, **sem** verificar a senha e sem gravar nova tentativa (para o bloqueio não se estender sozinho).
- O admin pode desbloquear uma conta (seção 3.1): grava `usuario.desbloqueado_em = agora`.
- Quando uma conta existente atinge o limite, registrar `bloqueio_conta` em `auditoria` (uma vez por bloqueio).

### 2.5 CSRF
Substitui o item de CSRF da seção 9 da spec principal.
- **Usuário autenticado:** token CSRF guardado na linha de `sessao`; exposto em `<meta name="csrf-token">`; HTMX envia no cabeçalho `X-CSRF-Token` (via `hx-headers` no `<body>`); formulários comuns enviam no campo oculto `csrf_token`. Validar em toda requisição não GET.
- **Página de login (anônimo):** padrão *double-submit*. Ao abrir `/login`, gerar um valor aleatório, enviá-lo no cookie `csrf_login` (`HttpOnly`, `SameSite=Strict`, 10 min) e no campo oculto; no POST, os dois devem ser iguais.
- `POST /api/auth/login` sem cookie algum (clientes de API/testes) é aceito sem CSRF.

### 2.6 Primeiro acesso
1. `python scripts/create_admin.py` pede nome, e-mail e senha (com confirmação, sem eco) e cria o admin com `trocar_senha = 0`.
2. O admin faz login e é levado ao **assistente de primeira configuração** (apenas enquanto não houver câmera cadastrada): (a) cadastrar a primeira câmera — Yoosee pré-selecionada; (b) escolher a fonte de fotos; (c) opcionalmente configurar o Telegram. Cada passo pode ser pulado.

---

## 3. Usuários

### 3.1 Tela `/admin/usuarios`
- Lista: nome, e-mail, papel, ativo, último login, sessões ativas.
- **Novo usuário:** nome, e-mail, papel, senha (definir agora **ou** gerar temporária), "exigir troca no primeiro login" (marcado por padrão), acesso às câmeras (visualizador).
- **Editar:** nome, papel, ativo, acesso às câmeras.
- **Redefinir senha:** gera senha temporária de 14 caracteres (`secrets`), mostra uma única vez com botão copiar, ativa `trocar_senha`, revoga as sessões.
- **Encerrar sessões** do usuário.
- **Desbloquear** (grava `desbloqueado_em`; aparece só quando a conta está bloqueada).
- E-mail é a identidade do login: único, guardado em minúsculas, sem espaços. Alteração de e-mail permitida só por admin.

### 3.2 Regras
- Não é possível desativar, rebaixar ou excluir **o último admin ativo**.
- Um admin não pode desativar a si mesmo nem rebaixar o próprio papel.
- Usuários não são excluídos fisicamente se tiverem histórico (auditoria, revisões): apenas desativados.
- Toda ação entra em `auditoria`.

### 3.3 Acesso por câmera
- `usuario.acesso_todas_cameras` (padrão verdadeiro). Se falso, o visualizador só vê as câmeras listadas em `usuario_camera`.
- Admins sempre veem todas.
- O filtro vale para: grade ao vivo, streams, snapshots, eventos (lista, detalhe, imagens) e mensagens do WebSocket. Implementar como dependência única (`cameras_permitidas(usuario)`) usada por todas essas rotas. Acesso negado → 404 (não revelar que a câmera existe).

### 3.4 Minha conta (`/conta`)
- Ver e editar o próprio nome.
- Trocar senha (exige a senha atual).
- Sessões ativas: dispositivo (resumo do user-agent), IP, início, último uso, "esta sessão"; botões "encerrar" e "encerrar todas as outras".

---

## 4. Câmeras

### 4.1 Conceito: drivers por fabricante
Cada câmera usa um **driver**, que sabe montar as URLs de stream daquele fabricante, quais campos pedir no formulário, os valores padrão e as instruções de configuração. O Henrique usa **Yoosee**, que é o driver padrão no formulário, mas o sistema já vem com os drivers da tabela 4.3 e permite URL personalizada para qualquer outra marca.

As URLs da tabela são os padrões conhecidos de cada fabricante, mas variam por modelo e firmware. Por isso:
- todo driver tem **caminhos alternativos**, que o teste de conexão tenta automaticamente quando o padrão falha;
- o admin sempre pode sobrescrever com URL personalizada;
- o botão "Testar conexão" é o juiz final.

### 4.2 Interface do driver
```python
@dataclass(frozen=True)
class DriverSpec:
    id: str                          # 'yoosee', 'hikvision', ...
    nome: str                        # exibido no formulário
    porta_rtsp_padrao: int | None    # None = não usa RTSP
    porta_onvif_padrao: int | None
    usuario_padrao: str | None
    transporte_padrao: str           # 'udp' | 'tcp'
    suporta_canal: bool              # câmeras ligadas a NVR/DVR
    caminhos_principal: list[str]    # 1º = padrão; demais = alternativas testadas em ordem
    caminhos_secundario: list[str]
    campos: list[str]                # campos do formulário a exibir
    rotulo_senha: str                # ex.: "Senha" ou "Código de verificação"
    instrucoes: str                  # markdown pt-BR: como ativar RTSP na câmera
    visivel: bool = True             # 'arquivo' só aparece com DEBUG=true

class CameraDriver(Protocol):
    spec: DriverSpec
    def montar_urls(self, cam: CameraConfig, caminho_principal: str | None = None,
                    caminho_secundario: str | None = None) -> StreamUrls: ...
    async def resolver(self, cam: CameraConfig) -> StreamUrls: ...   # padrão: montar_urls; ONVIF consulta a câmera
```
- Registro central: `app/cameras/drivers/__init__.py` expõe `DRIVERS: dict[str, CameraDriver]`. Adicionar uma marca nova = criar uma entrada com `DriverSpec` (a maioria não precisa de código além do template).
- **Placeholders** aceitos nos caminhos: `{canal}` (ex.: `1`), `{canal2d}` (ex.: `01`), `{canal_hik_p}` (`canal*100+1`, ex.: `101`), `{canal_hik_s}` (`canal*100+2`, ex.: `102`).
- Montagem da URL: `rtsp://{usuario}:{senha}@{host}:{porta}{caminho}`, com **usuário e senha codificados por `urllib.parse.quote(valor, safe="")`**. Sem isso, senhas com `@`, `:`, `/` ou `#` quebram a URL. Sem usuário → omitir `usuario:senha@`.
- A URL com senha **nunca** vai para log, banco, resposta de API ou HTML. Para exibir, usar a versão mascarada: `rtsp://admin:••••@192.168.1.65:554/onvif2`.

### 4.3 Drivers incluídos

| id | Nome | Porta RTSP / ONVIF | Usuário padrão | Transporte | Principal (padrão) | Secundário (padrão) | Alternativas | Observações para `instrucoes` |
|---|---|---|---|---|---|---|---|---|
| `yoosee` | Yoosee (padrão) | 554 / 5000 | `admin` | **udp** | `/onvif1` | `/onvif2` | principal: `/11` | Ativar RTSP/NVR no app Yoosee e definir a senha. O stream é UDP (com TCP a câmera responde erro de transporte). |
| `intelbras` | Intelbras | 554 / 80 | `admin` | tcp | `/cam/realmonitor?channel={canal}&subtype=0` | `/cam/realmonitor?channel={canal}&subtype=1` | principal: `/h264/ch{canal}/main/av_stream` | Usa o padrão Dahua. Câmera avulsa usa canal 1; via DVR/NVR, o canal do gravador. |
| `dahua` | Dahua / Imou | 554 / 80 | `admin` | tcp | igual Intelbras | igual Intelbras | — | Em câmeras Imou, a senha é o "código de segurança" da etiqueta. |
| `hikvision` | Hikvision | 554 / 80 | `admin` | tcp | `/Streaming/Channels/{canal_hik_p}` | `/Streaming/Channels/{canal_hik_s}` | principal: `/h264/ch{canal}/main/av_stream` | Canal 1 → 101/102; canal 2 → 201/202. |
| `ezviz` | EZVIZ | 554 / 80 | `admin` | tcp | `/h264/ch{canal}/main/av_stream` | `/h264/ch{canal}/sub/av_stream` | principal: `/Streaming/Channels/101`, `/ch1/main` | Rótulo da senha: "Código de verificação" (etiqueta da câmera, salvo se foi alterado). Ativar visualização em LAN / RTSP no app EZVIZ. |
| `tapo` | TP-Link Tapo | 554 / 2020 | — | tcp | `/stream1` | `/stream2` | — | Criar a "Conta da câmera" no app Tapo (configurações avançadas). **Não** é a conta TP-Link da nuvem. |
| `reolink` | Reolink | 554 / 8000 | `admin` | tcp | `/h264Preview_{canal2d}_main` | `/h264Preview_{canal2d}_sub` | principal: `/Preview_{canal2d}_main`, `/h265Preview_{canal2d}_main`; secundário: `/Preview_{canal2d}_sub` | Câmeras a bateria da Reolink não têm RTSP. A Reolink recomenda evitar caracteres especiais na senha. |
| `onvif` | ONVIF genérico | — / 80 | `admin` | tcp | resolvido pela câmera | resolvido pela câmera | — | Para qualquer câmera compatível com ONVIF. Ver 4.4. |
| `rtsp_personalizado` | URL RTSP personalizada | 554 / — | — | tcp | informado pelo admin | informado pelo admin (opcional) | — | Admin informa o caminho (ex.: `/live/ch0`) ou a URL completa **sem** usuário e senha; credenciais vêm dos campos próprios. |
| `mjpeg_http` | HTTP / MJPEG | — | — | — | URL `http(s)://...` | — | — | Câmeras antigas ou apps de celular que servem MJPEG. |
| `webcam` | Webcam USB | — | — | — | índice do dispositivo (0, 1, …) | — | — | Útil para testes. Abrir com `cv2.CAP_DSHOW` no Windows. |
| `arquivo` | Arquivo de vídeo (dev) | — | — | — | caminho do arquivo | — | — | Só com `DEBUG=true`. Repete o vídeo em loop. Na Fase 0, testar `cv2.VideoCapture` com caminho contendo acento; se falhar no Windows, aceitar apenas arquivos dentro de `DATA_DIR` (caminho sem acento) e mostrar essa orientação no formulário. |

### 4.4 Driver ONVIF genérico
- Biblioteca: `onvif-zeep-async`.
- `resolver()`: conectar em `host:porta_onvif` com usuário e senha → `GetProfiles` → para cada perfil, `GetStreamUri` (RTSP). Principal = perfil de maior resolução; secundário = o de menor resolução.
- A URL devolvida pela câmera pode vir **sem credenciais** e às vezes com IP diferente (câmera atrás de NAT): substituir host e porta pelos cadastrados e injetar usuário e senha.
- Guardar o resultado em `camera.urls_resolvidas` (JSON, **sem senha**) para não consultar a câmera a cada reconexão. Reconsultar quando a conexão falhar 3 vezes seguidas.
- Falhas comuns e mensagens: relógio da câmera muito diferente do PC (autenticação WS-Security falha) → "Acerte a data e hora da câmera"; porta ONVIF errada → "ONVIF não respondeu na porta X".

### 4.5 Campos da câmera (formulário)

| Campo | Regra |
|---|---|
| Nome | obrigatório, único, até 40 caracteres (ex.: "Portão") |
| Local | opcional (ex.: "Frente da casa") |
| Driver | obrigatório; **Yoosee** pré-selecionado |
| Host / IP | obrigatório para drivers de rede; IPv4, IPv6 ou nome DNS |
| Porta RTSP, porta ONVIF | pré-preenchidas pelo driver; 1–65535 |
| Usuário | pré-preenchido pelo driver |
| Senha | **somente escrita**: nunca é devolvida pela API. Na edição, campo vazio = manter a atual. Botão "alterar senha". |
| Canal | só se `suporta_canal`; padrão 1 |
| Caminho / URL personalizada | só para `rtsp_personalizado`, `mjpeg_http`, `webcam`, `arquivo` |
| Transporte | `auto` (padrão: tenta o do driver e depois o outro), `udp`, `tcp` |
| Stream de análise | `automatico` (padrão: regra da seção 5.1 da spec principal, decidida no teste: secundário se altura ≥ 480 px, senão principal), `principal`, `secundario` |
| Habilitada | liga/desliga a captura |
| Analisar rostos | se desligado, a câmera só aparece no ao vivo (sem reconhecimento nem alertas) |
| FPS de análise | padrão 5 (1–10) |
| Filtro de movimento | ligado por padrão; sensibilidade baixa / média / alta (4.8) |
| Modo noturno | `automatico` (padrão, detecção da seção 5.9 da spec principal), `forcar_dia`, `forcar_noite` |
| Alertas | ligados por padrão; agenda: "usar a agenda global" (padrão) ou faixas próprias |
| Zonas de interesse | editor sobre o snapshot (4.9); vazio = imagem inteira |
| Ordem | posição na grade ao vivo (arrastar e soltar na lista) |

### 4.6 Cadastro em assistente (`/admin/cameras/nova`)
1. **Fabricante:** cartões com os nomes dos drivers visíveis (sem logotipos de marcas). Yoosee em primeiro e destacado. Ao escolher, mostra as `instrucoes` do driver.
2. **Conexão:** campos de rede da tabela 4.5, com a prévia da URL mascarada atualizada enquanto digita. Botão **Testar conexão** (4.7).
3. **Análise e alertas:** analisar rostos, FPS, filtro de movimento, modo noturno, alertas e agenda.
4. **Zonas de interesse** (opcional; precisa de um teste bem-sucedido para ter o snapshot).
5. **Revisar e salvar.** Se o teste não passou, permitir salvar com o aviso "câmera não testada" (ela pode estar desligada agora); a câmera entra como `offline` e o sistema continua tentando conectar.

Ao salvar ou editar, a câmera é iniciada ou reiniciada **na hora**, sem reiniciar o servidor (4.10).

Também existe a edição pela mesma tela, em abas (Conexão, Análise, Alertas, Zonas), e ações: **Testar**, **Reiniciar conexão**, **Desabilitar**, **Arquivar**.

### 4.7 Teste de conexão
Endpoint que recebe uma configuração (salva ou não) e executa um diagnóstico em etapas, mostrado na tela com ✓/✗ (ícones da interface) e mensagem em português. Tempo máximo total: 25 s. Roda em thread (`asyncio.to_thread`).

| Etapa | Como | Falha → mensagem |
|---|---|---|
| 1. Rede | `socket.create_connection((host, porta_rtsp), timeout=3)` | "A câmera não respondeu em IP:porta. Confira o IP, se ela está ligada e na mesma rede." |
| 2. Servidor RTSP | enviar `OPTIONS rtsp://host:porta/ RTSP/1.0` + `CSeq` e ler a primeira linha | "A porta responde, mas não é RTSP. O RTSP pode estar desativado na câmera ou em outra porta." |
| 3. Autenticação e caminho | `DESCRIBE` do caminho principal, com autenticação **Digest** (ou Basic, conforme o `WWW-Authenticate`) implementada no próprio módulo `rtsp_probe.py` | 401 → "Usuário ou senha incorretos." · 404/454 → testar as alternativas do driver; se nenhuma servir: "Caminho de vídeo não encontrado para este modelo. Tente ONVIF genérico ou URL personalizada." |
| 4. Vídeo | abrir com OpenCV (4.10.2), ler um quadro em até 8 s, nos dois streams | "Conectou, mas não recebeu vídeo. Tente mudar o transporte para TCP/UDP." |
| 5. Resultado | resolução e FPS de cada stream, codec (se disponível), modo dia/noite detectado, snapshot (JPEG) | — |

- Com transporte `auto`, a etapa 4 tenta o transporte padrão do driver e, se falhar, o outro; informa qual funcionou.
- Se um caminho **alternativo** funcionou, a resposta indica qual, e o formulário oferece "Usar este caminho" (grava em `caminho_principal_override`/`caminho_secundario_override`).
- O resultado inclui a **recomendação de stream de análise** (regra da seção 5.1 da spec principal).
- Drivers sem RTSP (`mjpeg_http`, `webcam`, `arquivo`) pulam direto para a etapa 4. O driver `onvif` faz antes a resolução (4.4) e mostra os perfis encontrados.
- **Proteção contra uso indevido (SSRF):** por padrão, o host da câmera deve ser endereço privado ou de loopback (`ipaddress.ip_address(...).is_private` ou `is_loopback`, após resolver o DNS). Para câmeras na internet, exigir `CAMERA_ALLOW_PUBLIC_HOSTS=true` no `.env`. Endpoint somente admin, registrado em auditoria.

### 4.8 Filtro de movimento
Objetivo: só rodar a detecção de rostos quando houver movimento. Com a câmera parada a maior parte do tempo, isso reduz o uso médio de GPU ou CPU para perto de zero.

- Roda na thread de captura de cada câmera, a ~5 fps, sobre o quadro reduzido para 320 px de largura, em cinza, com `GaussianBlur(5×5)`.
- Fundo médio com `cv2.accumulateWeighted(alpha=0.05)`; diferença com `cv2.absdiff`; limiar de pixel 25 (noite: 35, porque o infravermelho tem mais ruído); `dilate` 2 iterações.
- Movimento = fração de pixels alterados **dentro das zonas de interesse** acima da sensibilidade: alta 0,5%, média 1% (padrão), baixa 2%.
- Detectado movimento → a câmera fica "ativa para análise" por `MOTION_HOLD_SECONDS` (padrão 3 s), renovados a cada novo movimento.
- Ignorar movimento nos 2 s após conectar e durante o período de transição de modo dia/noite (spec principal 5.9).
- Com o filtro desligado, a câmera é analisada continuamente no FPS configurado.
- O ao vivo continua funcionando normalmente; só a análise é pausada. Mostrar no ao vivo um indicador "analisando" / "em espera".

### 4.9 Zonas de interesse
- Polígonos desenhados sobre o snapshot, para ignorar áreas como a rua ou a calçada do vizinho (reduz alarmes falsos e captura de terceiros).
- Editor em JS puro sobre `<canvas>`: clicar adiciona ponto, clicar no primeiro ponto fecha o polígono, arrastar move pontos, botão direito ou toque longo remove ponto, botões "nova zona" e "limpar". Funciona com toque no celular.
- Armazenado em `camera.zonas` como JSON com coordenadas **normalizadas** (0 a 1), para valer em qualquer resolução: `{"zonas": [[[0.1, 0.2], [0.8, 0.2], [0.8, 0.9], [0.1, 0.9]]]}`.
- Uso: (a) máscara do filtro de movimento; (b) um rosto só é considerado se o **centro** do bbox estiver dentro de alguma zona (`cv2.pointPolygonTest`). Sem zonas = imagem inteira.
- A máscara em pixels é recalculada quando a resolução do stream muda.

### 4.10 Execução com várias câmeras
Substitui as seções 4.1, 4.2 e 5.8 da spec principal no que diz respeito a câmera.

#### 4.10.1 Componentes
| Componente | Quantidade | Função |
|---|---|---|
| `CameraManager` | 1 | inicia, para e reinicia câmeras conforme o banco; ponto único para "câmera mudou" |
| `CaptureThread` | 1 por câmera habilitada | lê o stream, reconecta com backoff, filtro de movimento, modo dia/noite, último quadro, status |
| `InferenceWorker` | 1 (compartilhado) | uma única instância do `FaceEngine`; atende as câmeras em rodízio |
| `Tracker` + regras de alerta | 1 por câmera | estado independente por câmera |
| `LiveFrameProducer` | 1 por câmera | JPEG do ao vivo com as últimas anotações (spec principal 5.8) |
| `Gallery` (dia e noite) | 1 (compartilhada) | igual à spec principal |

#### 4.10.2 Abertura do stream (detalhe que evita bugs)
- A variável `OPENCV_FFMPEG_CAPTURE_OPTIONS` é **global do processo** e lida no momento da abertura. Com várias câmeras usando transportes diferentes, isso causa conflito. Implementar `open_capture(url, transporte)` que, sob um `threading.Lock` global, define a variável (`rtsp_transport;udp` ou `rtsp_transport;tcp`), cria o `cv2.VideoCapture(url, cv2.CAP_FFMPEG, params)` e só então libera o lock.
- Timeouts de abertura e leitura via parâmetros do OpenCV (`cv2.CAP_PROP_OPEN_TIMEOUT_MSEC` = 8000 e `cv2.CAP_PROP_READ_TIMEOUT_MSEC` = 8000) no argumento `params`. Confirmar na Fase 0 que a versão instalada do OpenCV os suporta; se não suportar, a `CaptureThread` usa seu próprio watchdog (já previsto na spec principal).
- `VideoCapture.read()` pode bloquear: nunca chamar fora da `CaptureThread` daquela câmera.

#### 4.10.3 Orçamento de análise
- `InferenceWorker` percorre as câmeras em rodízio e só analisa as que estão **ativas para análise** (movimento ou filtro desligado), respeitando o FPS de cada uma.
- Limite global `MAX_ANALYSIS_FPS_TOTAL` (padrão: 15 com GPU, 6 sem GPU, detectado na inicialização). Se a soma pedida passar do limite, dividir proporcionalmente entre as câmeras ativas e logar aviso.
- Fila por câmera de tamanho 1 (sempre o quadro mais recente; quadros antigos são descartados).

#### 4.10.4 Mudanças em tempo de execução
- Criar, editar, habilitar, desabilitar ou arquivar câmera chama `CameraManager.recarregar(camera_id)`, que para a thread antiga (se houver), espera até 5 s e inicia a nova com a configuração atual. Mudanças só de análise ou alertas (FPS, zonas, agenda) são aplicadas sem reconectar o stream.
- Status por câmera publicado no WebSocket: `{"type": "camera_status", "camera_id": 3, "status": "online", "modo": "noite", "analisando": true}`.
- Aviso de câmera offline no Telegram: por câmera, uma vez a cada período offline (spec principal 5.1).

#### 4.10.5 Câmera com IP alterado
- Recomendação no README e na tela de cadastro: **reservar o IP da câmera no roteador (DHCP fixo)**.
- Se a câmera foi encontrada por descoberta ONVIF, guardar `onvif_endpoint` (UUID do dispositivo). Se ela ficar offline por mais de 10 min, rodar uma descoberta; se o mesmo endpoint aparecer com outro IP, avisar o admin no painel com o botão "Atualizar IP para X" (não alterar sozinho).

### 4.11 Descoberta de câmeras na rede (`/admin/cameras/descobrir`)
- **Descoberta ONVIF** (WS-Discovery, pacote `WSDiscovery`): sonda multicast por 5 s. Lista IP, endpoint, fabricante e modelo (extraídos dos *scopes* ONVIF, quando houver) e se a câmera já está cadastrada.
- **Varredura RTSP** (opcional, botão separado): conexão TCP na porta 554 (e 8554) em todos os IPs da sub-rede /24 da interface de rede local do servidor; 50 conexões simultâneas, 0,5 s de timeout. Somente admin, registrado em auditoria.
- Cada resultado tem o botão **Adicionar**, que abre o assistente com o IP preenchido e o driver sugerido: fabricante identificado → driver correspondente; não identificado → `onvif` se respondeu ONVIF, senão `rtsp_personalizado`. Para a Yoosee, que pode não se identificar, a varredura RTSP testa também o caminho `/onvif1` e, se ele responder (mesmo com 401), sugere o driver `yoosee`.
- O Firewall do Windows pode bloquear as respostas multicast; se nada for encontrado, mostrar a dica de liberar o Python para redes privadas.
- Roda em background (202 + consulta de resultado), uma por vez.

### 4.12 Arquivar e excluir
- Câmera com eventos não é excluída: é **arquivada** (para de capturar, some da grade e dos formulários, mas os eventos continuam consultáveis com o nome dela).
- Câmera sem eventos pode ser excluída de verdade.
- Arquivada pode ser restaurada.

### 4.13 Yoosee (configuração de casa)
Pré-cadastro sugerido no assistente de primeira configuração:

| Campo | Valor |
|---|---|
| Driver | `yoosee` |
| Host | `192.168.1.65` |
| Porta RTSP / ONVIF | 554 / 5000 |
| Usuário | `admin` |
| Senha | a definida no app Yoosee (digitada pelo Henrique) |
| Transporte | `udp` |
| Stream de análise | automático |
| Modo noturno | automático (a câmera tem infravermelho) |

PTZ (girar a câmera) não faz parte da v1.

---

## 5. Área administrativa

### 5.1 Layout
- Barra lateral no desktop; no celular, menu inferior com "Ao vivo", "Eventos", "Desempenho" (admin) e "Mais" (abre a lista completa).
- Cabeçalho: nome do usuário, menu da conta (Minha conta, Sair) e indicador geral das câmeras (ex.: "3/3 online").
- Rotas administrativas sob `/admin/*` (admin) — as telas da spec principal migram para cá:

| Rota | Tela |
|---|---|
| `/admin` | Painel administrativo |
| `/admin/cameras`, `/admin/cameras/nova`, `/admin/cameras/{id}`, `/admin/cameras/descobrir` | Câmeras |
| `/admin/usuarios` | Usuários |
| `/admin/pessoas`, `/admin/pessoas/{id}` | Pessoas (spec principal) |
| `/admin/rotular` | Rotular (spec principal) |
| `/admin/enviar` | Enviar fotos (spec principal) |
| `/admin/desempenho` | Desempenho (spec principal) |
| `/admin/fontes` | Fontes de fotos (spec principal) |
| `/admin/config` | Reconhecimento, alertas e Telegram (spec principal) |
| `/admin/sistema` | Sistema |
| `/admin/auditoria` | Auditoria |

Comuns: `/` (Ao vivo), `/eventos`, `/eventos/{id}`, `/conta`, `/conta/trocar-senha`, `/login`, `/logout` (POST).

### 5.2 Painel administrativo (`/admin`)
Cartões, atualizados a cada 15 s via HTMX:
- Câmeras: online / offline / desabilitadas, com link para a que está com problema.
- Eventos de hoje: desconhecidos (alertados e em cooldown) e reconhecidos.
- Eventos de desconhecido **não revisados** (atalho para revisão).
- Acurácia atual dia e noite (da avaliação mais recente) com link para Desempenho.
- Rostos pendentes de rotulagem.
- Última sincronização de cada fonte de fotos (e erros).
- Recursos: CPU, RAM, GPU (se houver), espaço livre no disco de `DATA_DIR` (alerta abaixo de 10 GB) e último backup.

### 5.3 Sistema (`/admin/sistema`)
- **Status:** versão do sistema (de `app/__version__.py`), versões de Python, OpenCV, onnxruntime e InsightFace, provedor ONNX (CUDA/CPU), uptime, uso de CPU/RAM do processo (`psutil`), GPU via `nvidia-ml-py` quando disponível (uso %, memória usada/total), tamanho de `DATA_DIR` por pasta (atualizado a cada hora, não em toda abertura).
- **Logs:** últimas N linhas de `app.log` (padrão 300, máx. 2000), filtro por nível e texto, atualização automática opcional. Os logs já não contêm segredos (spec principal 9); mesmo assim, aplicar a máscara de URL RTSP na exibição.
- **Backups:** lista dos arquivos em `DATA_DIR/backups` com tamanho e data; botões "Fazer backup agora" e "Baixar". Aviso fixo: "Guarde também uma cópia do arquivo `secrets\app.key`; sem ele, as senhas das câmeras precisarão ser digitadas de novo após uma restauração."
- **Manutenção:** "Recalcular embeddings noturnos" (spec principal 8.5), "Reiniciar todas as câmeras".

Adicionar `psutil` ao `requirements.txt`.

### 5.4 Auditoria (`/admin/auditoria`)
Tabela paginada com filtros por usuário, ação e período. Ações adicionadas por este documento: `login`, `login_falhou`, `logout`, `bloqueio_conta`, `desbloqueio_conta`, `criar_usuario`, `editar_usuario`, `redefinir_senha`, `trocar_senha`, `encerrar_sessoes`, `criar_camera`, `editar_camera`, `testar_camera`, `arquivar_camera`, `restaurar_camera`, `excluir_camera`, `descobrir_cameras`, `varredura_rtsp`, `backup_manual`, `baixar_backup`. O campo `detalhe` nunca contém senha.

### 5.5 Ao vivo com várias câmeras (`/`)
Substitui a tela Ao vivo da spec principal.
- **Grade** responsiva das câmeras permitidas ao usuário: 1 coluna no celular, 2 em tablet, 2–3 no desktop (configurável pelo usuário, guardado em `localStorage`).
- Na grade, cada câmera mostra um **snapshot atualizado a cada 1 s** (`/api/cameras/{id}/snapshot`), não MJPEG: vários MJPEG simultâneos pesam muito no celular e na rede.
- Cada quadro da grade mostra: nome, status, modo (dia/noite), "analisando"/"em espera" e o último evento.
- Clicar abre a visão ampliada com **MJPEG** (`/stream/{id}.mjpeg`) e os eventos recentes daquela câmera.
- Câmera offline: placeholder com o horário do último quadro.
- O painel de eventos recentes e os toasts mostram o nome da câmera.

---

## 6. Banco de dados (alterações e tabelas novas)

Tudo na mesma migração inicial do Alembic (o sistema ainda não foi implantado, então não há migração de dados antigos).

### 6.1 `usuario` (substitui a da spec principal)
```
usuario
  id                      INTEGER PK
  email                   TEXT NOT NULL UNIQUE       -- minúsculas
  nome                    TEXT NOT NULL
  senha_hash              TEXT NOT NULL              -- Argon2id
  papel                   TEXT NOT NULL CHECK (papel IN ('admin','visualizador'))
  ativo                   BOOLEAN NOT NULL DEFAULT 1
  trocar_senha            BOOLEAN NOT NULL DEFAULT 0
  desbloqueado_em         DATETIME NULL              -- desbloqueio manual (seção 2.4)
  acesso_todas_cameras    BOOLEAN NOT NULL DEFAULT 1
  criado_em               DATETIME NOT NULL
  atualizado_em           DATETIME NOT NULL
  ultimo_login_em         DATETIME NULL
  senha_alterada_em       DATETIME NOT NULL
```

### 6.2 Tabelas novas
```
sessao
  id               INTEGER PK
  token_hash       TEXT NOT NULL UNIQUE      -- sha256 hex do token do cookie
  usuario_id       INTEGER NOT NULL FK -> usuario.id
  csrf_token       TEXT NOT NULL
  lembrar          BOOLEAN NOT NULL
  criado_em        DATETIME NOT NULL
  expira_em        DATETIME NOT NULL
  ultimo_uso_em    DATETIME NOT NULL
  ip               TEXT
  user_agent       TEXT                      -- truncado em 300 caracteres
  revogada         BOOLEAN NOT NULL DEFAULT 0
  revogada_em      DATETIME NULL

tentativa_login
  id               INTEGER PK
  email            TEXT NOT NULL             -- normalizado, mesmo que não exista
  ip               TEXT NOT NULL
  sucesso          BOOLEAN NOT NULL
  criado_em        DATETIME NOT NULL

camera
  id                          INTEGER PK
  uuid                        TEXT NOT NULL UNIQUE
  nome                        TEXT NOT NULL
  local                       TEXT
  driver                      TEXT NOT NULL      -- id do driver (validado contra o registro)
  host                        TEXT NULL
  porta_rtsp                  INTEGER NULL
  porta_onvif                 INTEGER NULL
  usuario                     TEXT NULL
  senha_cifrada               BLOB NULL          -- Fernet (6.4)
  canal                       INTEGER NOT NULL DEFAULT 1
  caminho_personalizado       TEXT NULL          -- rtsp_personalizado / mjpeg_http / webcam / arquivo
  caminho_principal_override  TEXT NULL          -- alternativa escolhida no teste
  caminho_secundario_override TEXT NULL
  urls_resolvidas             TEXT NULL          -- JSON sem senha (ONVIF)
  onvif_endpoint              TEXT NULL          -- UUID do dispositivo (descoberta)
  transporte                  TEXT NOT NULL DEFAULT 'auto' CHECK (transporte IN ('auto','udp','tcp'))
  transporte_detectado        TEXT NULL          -- o que funcionou no último teste/conexão
  stream_analise              TEXT NOT NULL DEFAULT 'automatico'
                              CHECK (stream_analise IN ('automatico','principal','secundario'))
  stream_analise_efetivo      TEXT NULL          -- resultado do automático
  habilitada                  BOOLEAN NOT NULL DEFAULT 1
  analisar_rostos             BOOLEAN NOT NULL DEFAULT 1
  analise_fps                 REAL NOT NULL DEFAULT 5 CHECK (analise_fps BETWEEN 1 AND 10)
  movimento_ativo             BOOLEAN NOT NULL DEFAULT 1
  movimento_sensibilidade     TEXT NOT NULL DEFAULT 'media' CHECK (movimento_sensibilidade IN ('baixa','media','alta'))
  modo_noturno                TEXT NOT NULL DEFAULT 'automatico'
                              CHECK (modo_noturno IN ('automatico','forcar_dia','forcar_noite'))
  alertas_ativos              BOOLEAN NOT NULL DEFAULT 1
  agenda_alertas              TEXT NULL          -- JSON de faixas; NULL = agenda global
  zonas                       TEXT NULL          -- JSON normalizado; NULL = imagem inteira
  ordem                       INTEGER NOT NULL DEFAULT 0
  resolucao_principal         TEXT NULL          -- ex.: "1920x1080" (último teste)
  resolucao_secundaria        TEXT NULL
  ultimo_teste_em             DATETIME NULL
  ultimo_teste_ok             BOOLEAN NULL
  arquivada                   BOOLEAN NOT NULL DEFAULT 0
  criado_em                   DATETIME NOT NULL
  atualizado_em               DATETIME NOT NULL
  UNIQUE (nome)

usuario_camera
  usuario_id       INTEGER NOT NULL FK -> usuario.id ON DELETE CASCADE
  camera_id        INTEGER NOT NULL FK -> camera.id  ON DELETE CASCADE
  PRIMARY KEY (usuario_id, camera_id)
```
`sessao.usuario_id` também usa `ON DELETE CASCADE`. Lembrete: o `PRAGMA foreign_keys=ON` da spec principal é obrigatório para o cascade funcionar no SQLite.
Índice único parcial para não cadastrar a mesma câmera duas vezes (exceto arquivadas):
```python
sa.Index("ux_camera_endereco", "host", "porta_rtsp", "canal", "driver",
         unique=True, sqlite_where=sa.text("arquivada = 0 AND host IS NOT NULL"))
```

### 6.3 Alterações em tabelas da spec principal
- `evento`: **remover** `camera TEXT` e **adicionar** `camera_id INTEGER NOT NULL FK -> camera.id`. Índice `evento(camera_id, ocorrido_em)`.
- `auditoria.usuario_id` continua opcional (ações do sistema).
- `configuracao`: novas chaves globais `agenda_alertas_global`, `max_analysis_fps_total`.
- Índices: `sessao(usuario_id)`, `sessao(expira_em)`, `tentativa_login(email, criado_em)`, `tentativa_login(ip, criado_em)`, `camera(arquivada, ordem)`.

### 6.4 Cifra das senhas das câmeras
- `cryptography.fernet.Fernet`, chave em `DATA_DIR/secrets/app.key`, gerada automaticamente na primeira inicialização se não existir (`Fernet.generate_key()`).
- `cifrar(senha) -> bytes` e `decifrar(bytes) -> str` em `app/security/crypto.py`. A senha decifrada vive só em memória, dentro do driver, no momento de montar a URL.
- Se a chave não abrir uma senha (`InvalidToken`, por exemplo após restaurar o banco sem a chave), a câmera fica com status `erro_credencial` e o painel pede para digitar a senha de novo.
- Os backups do banco contêm as senhas cifradas, não a chave.

---

## 7. API

Convenções da seção 10.1 da spec principal. **[admin]** = só admin. **[permitida]** = respeita o acesso por câmera (3.3).

```
Autenticação e conta
POST   /api/auth/login                       {email, senha, lembrar}  -> 200 {usuario, trocar_senha} | 401 | 429
POST   /api/auth/logout
GET    /api/auth/me
POST   /api/conta/trocar-senha               {senha_atual, senha_nova}
PATCH  /api/conta                            {nome}
GET    /api/conta/sessoes
DELETE /api/conta/sessoes/{id}
POST   /api/conta/sessoes/encerrar-outras

Usuários                                     [admin]
GET    /api/usuarios
POST   /api/usuarios                         {nome, email, papel, senha? | gerar_temporaria: true,
                                              exigir_troca, acesso_todas_cameras, camera_ids?}
                                             -> 201 {usuario, senha_temporaria?}
PATCH  /api/usuarios/{id}                    {nome?, email?, papel?, ativo?, acesso_todas_cameras?, camera_ids?}
POST   /api/usuarios/{id}/redefinir-senha    -> {senha_temporaria}
POST   /api/usuarios/{id}/encerrar-sessoes
POST   /api/usuarios/{id}/desbloquear

Câmeras
GET    /api/cameras/drivers                  [admin]  specs dos drivers visíveis (campos, padrões, instruções)
GET    /api/cameras                          [permitida]  lista (sem senha; com status em tempo real)
GET    /api/cameras/{id}                     [permitida]
POST   /api/cameras                          [admin]  cria e inicia
PATCH  /api/cameras/{id}                     [admin]  edita e recarrega (senha vazia/ausente = manter)
POST   /api/cameras/{id}/arquivar            [admin]
POST   /api/cameras/{id}/restaurar           [admin]
DELETE /api/cameras/{id}                     [admin]  409 se tiver eventos (usar arquivar)
POST   /api/cameras/testar                   [admin]  {config completa, ainda não salva} -> diagnóstico (4.7)
POST   /api/cameras/{id}/testar              [admin]  testa a configuração salva (senha do banco)
POST   /api/cameras/{id}/reiniciar           [admin]
PUT    /api/cameras/ordem                    [admin]  {camera_ids: [...]}
GET    /api/cameras/{id}/snapshot            [permitida]  image/jpeg (último quadro; 503 se offline)
GET    /stream/{id}.mjpeg                    [permitida]
POST   /api/cameras/descobrir                [admin]  {tipo: "onvif" | "rtsp"} -> 202 {tarefa_id} | 409
GET    /api/cameras/descobrir/{tarefa_id}    [admin]  {status, resultados: [...]}

Sistema e auditoria                          [admin]
GET    /api/admin/painel                     dados dos cartões de 5.2
GET    /api/sistema/status
GET    /api/sistema/logs?nivel=&texto=&linhas=
GET    /api/sistema/backups
POST   /api/sistema/backups                  backup imediato
GET    /api/sistema/backups/{nome}           download (validar nome contra a lista; sem path traversal)
POST   /api/sistema/recalcular-embeddings-noturnos
GET    /api/auditoria?usuario_id=&acao=&de=&ate=&page=
```
- `GET /api/camera/status` e `GET /stream/live.mjpeg` da spec principal deixam de existir; usar as rotas por câmera.
- `GET /api/eventos` ganha o filtro `camera_id` e respeita **[permitida]**.
- Formato de resposta da câmera (exemplo): `{"id": 1, "nome": "Portão", "driver": "yoosee", "host": "192.168.1.65", "porta_rtsp": 554, "usuario": "admin", "senha_definida": true, "url_mascarada": "rtsp://admin:••••@192.168.1.65:554/onvif2", "status": "online", "modo": "noite", "analisando": false, ...}`. Nunca devolver `senha_cifrada`.
- O WebSocket `/ws/eventos` só entrega mensagens de câmeras permitidas ao usuário da conexão.

---

## 8. Configuração (`.env`)

Remover do `.env.example` da spec principal: `VIDEO_SOURCE`, `RTSP_TRANSPORT`, `CAMERA_NAME` (as câmeras ficam no banco). `ANALYSIS_FPS` passa a ser só o padrão para câmeras novas.

Adicionar:
```
# Sessões e segurança
COOKIE_SECURE=false
SESSION_HOURS=12
REMEMBER_DAYS=30
LOGIN_MAX_FAILS_ACCOUNT=5
LOGIN_MAX_FAILS_IP=20
LOGIN_LOCK_MINUTES=15
CAMERA_ALLOW_PUBLIC_HOSTS=false
DEBUG=false

# Câmeras
MAX_ANALYSIS_FPS_TOTAL=auto
MOTION_HOLD_SECONDS=3
CAMERA_TEST_TIMEOUT_SECONDS=25

# Opcional: cria uma câmera na primeira inicialização se não houver nenhuma
BOOTSTRAP_CAMERA_DRIVER=
BOOTSTRAP_CAMERA_HOST=
BOOTSTRAP_CAMERA_USER=
BOOTSTRAP_CAMERA_PASSWORD=
```
- `BOOTSTRAP_CAMERA_*`: se preenchidos e não houver nenhuma câmera no banco, criar uma com esses dados na inicialização (senha cifrada no banco, como qualquer outra). O sistema não altera o `.env`; o README orienta apagar `BOOTSTRAP_CAMERA_PASSWORD` depois da primeira inicialização, e a tela Sistema mostra um aviso enquanto a variável estiver preenchida.
- Os scripts da Fase 0 e 1 (`test_stream.py`, `recognize_live.py`) aceitam `--camera <id ou nome>` (lê do banco) **ou** `--source <url|arquivo|índice>` (sem banco).

---

## 9. Estrutura de código (acréscimos)

```
app/
├── __version__.py
├── security/
│   ├── passwords.py        # Argon2id, política, hash fictício
│   ├── sessions.py         # criar, validar, renovar, revogar
│   ├── csrf.py             # token de sessão + double-submit do login
│   ├── ratelimit.py        # limites por conta e IP
│   ├── crypto.py           # Fernet
│   └── deps.py             # require_user, require_admin, cameras_permitidas
├── cameras/
│   ├── drivers/
│   │   ├── __init__.py     # registro DRIVERS
│   │   ├── base.py         # DriverSpec, CameraDriver, montagem de URL, máscara
│   │   ├── rtsp_template.py# driver genérico baseado em templates (yoosee, intelbras, dahua, hikvision, ezviz, tapo, reolink)
│   │   ├── onvif.py
│   │   ├── custom.py       # rtsp_personalizado, mjpeg_http
│   │   └── local.py        # webcam, arquivo
│   ├── manager.py          # CameraManager
│   ├── capture.py          # CaptureThread (substitui vision/capture.py), open_capture com lock
│   ├── motion.py
│   ├── zones.py
│   ├── rtsp_probe.py       # OPTIONS/DESCRIBE com Digest/Basic
│   ├── tester.py           # diagnóstico em etapas (4.7)
│   └── discovery.py        # WS-Discovery + varredura RTSP
├── inference/
│   └── worker.py           # InferenceWorker compartilhado (substitui vision/worker.py)
├── admin/                  # rotas de páginas e fragmentos /admin/*
└── templates/
    ├── auth/               # login, trocar senha
    ├── account/
    └── admin/              # painel, câmeras (assistente, edição, descoberta), usuários, sistema, auditoria
static/js/
├── zones-editor.js
└── camera-grid.js
scripts/
├── create_admin.py
└── reset_password.py
```

---

## 10. Testes (acréscimos)

- **Senhas:** política (tamanho, parte do e-mail); rehash quando necessário; tempo semelhante para e-mail inexistente (verificar que o hash fictício é usado, não medir tempo).
- **Sessões:** cookie só com token; banco só com hash; expiração de 12 h vs 30 dias; renovação deslizante limitada a 10 min; revogação ao trocar senha, redefinir, desativar e mudar papel; usuário desativado perde acesso na próxima requisição.
- **Limites:** bloqueio após 5 falhas por e-mail (existente ou não, mesma resposta); por IP após 20; tentativa durante o bloqueio não verifica a senha nem estende o bloqueio; desbloqueio manual pelo admin; sucesso zera a contagem daquele e-mail.
- **CSRF:** login sem double-submit falha; requisição autenticada sem token falha; API sem cookie aceita.
- **`next`:** `//evil.com`, `https://evil.com` e `javascript:` são ignorados.
- **Usuários:** não remover o último admin; admin não se desativa; senha temporária devolvida uma vez; acesso por câmera filtra lista, snapshot, stream, eventos e WebSocket (404 para câmera não permitida).
- **Drivers:** para cada driver da tabela 4.3, a URL montada para canal 1 e canal 2 bate com a esperada; senha com `@:/#%` é codificada corretamente; máscara nunca contém a senha; driver desconhecido é recusado.
- **`rtsp_probe`:** com um servidor RTSP falso em `socket` (fixture), cobrir 200, 401 com Digest (cálculo do `response` correto), 404 e porta que não fala RTSP.
- **Teste de conexão:** alternativa usada quando o caminho padrão dá 404; transporte `auto` cai para o segundo; host público recusado sem `CAMERA_ALLOW_PUBLIC_HOSTS`.
- **Filtro de movimento:** sequência sintética parada → sem movimento; objeto entrando na zona → movimento; objeto fora da zona → sem movimento; período de espera respeitado.
- **Zonas:** coordenadas normalizadas convertidas em qualquer resolução; centro do bbox dentro/fora.
- **CameraManager:** criar, editar (com e sem reconexão), desabilitar e arquivar usando o driver `arquivo` com um vídeo de teste; nenhuma thread fica pendurada após o shutdown.
- **`open_capture`:** duas câmeras com transportes diferentes abertas em paralelo recebem cada uma a sua opção (testar com mock que registra o valor da variável no momento da abertura).
- **Cifra:** senha cifrada no banco; `InvalidToken` gera status `erro_credencial`.

---

## 11. Encaixe nas fases da spec principal

| Fase | O que deste documento entra |
|---|---|
| 0 | `test_stream.py --source` e `--camera`; validar os parâmetros de timeout do OpenCV e caminhos com acento no driver `arquivo` |
| 1 | `create_admin.py`, `reset_password.py`; tabelas deste documento na migração inicial; cadastro de câmera por script opcional (`scripts/add_camera.py --driver yoosee --host 192.168.1.65 ...`), para `recognize_live.py --camera` |
| 2 | Login, sessões, CSRF, limites, usuários, Minha conta, painel administrativo, câmeras (assistente, todos os drivers, teste de conexão), `CameraManager`, `InferenceWorker`, filtro de movimento, grade ao vivo, acesso por câmera, Sistema e Auditoria |
| 3 | Descoberta ONVIF e varredura RTSP, editor de zonas, detecção de IP alterado |
| 4 | `COOKIE_SECURE=true` com HTTPS |

**Critério de pronto adicional da Fase 2:** login e logout funcionam no celular e no desktop; a Yoosee é cadastrada pelo assistente e passa no teste de conexão; uma segunda câmera (pode ser webcam ou arquivo) funciona ao mesmo tempo, com eventos identificando a câmera; um visualizador com acesso só a uma câmera não vê a outra em nenhuma tela nem rota; com a cena parada, o uso de GPU/CPU da análise fica perto de zero (filtro de movimento).

---

## 12. Pontos em aberto (usar o padrão até confirmação)

| Item | Padrão |
|---|---|
| Outras câmeras além da Yoosee | Nenhuma cadastrada; drivers prontos para quando houver |
| Visualizadores | Nenhum criado; só o admin do Henrique |
| "Manter conectado" | 30 dias |
| Sensibilidade do movimento | Média |
| Nome do sistema na tela de login | "Visão Casa" (configurável em `configuracao.nome_sistema`) |
