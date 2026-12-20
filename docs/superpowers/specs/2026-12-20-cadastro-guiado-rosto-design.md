# Cadastro guiado de rosto pelo celular — design

Data: 2026-12-20 · Status: aguardando aprovação

## Intenção

Hoje o rosto de uma pessoa entra no sistema por fotos soltas (`/admin/enviar`, Drive, pasta local).
As fotos costumam ser frontais e parecidas, e as câmeras da casa (Yoosee/iCSee, Wi-Fi) veem as
pessoas de lado, de cima e em movimento. O objetivo é um **cadastro guiado, como na biometria
facial de app de banco**: o admin aponta o celular para a pessoa e o sistema pede para ela
movimentar o rosto (frente, direita, esquerda, cima, baixo), capturando sozinho cada ângulo para
a galeria de reconhecimento.

Quem usa: **o próprio admin**, logado no sistema pelo celular, segurando o aparelho na frente da
pessoa (câmera traseira). A pessoa não precisa ver a tela; o admin lê as instruções e repassa.

## Metas

- Em ~1 minuto, obter ~11 rostos válidos e variados de uma pessoa, já **confirmados**
  (`status='rotulado'`), sem passar por `/admin/rotular`.
- Toda foto capturada passa no mesmo filtro de qualidade usado pela galeria (§5.2): nada de
  capturar algo que depois seja descartado.
- Retorno ao vivo na tela: moldura do rosto, instrução atual, progresso por ângulo.
- A pessoa passa a ser reconhecida pelas câmeras logo após concluir (galeria recarregada).

## Fora do escopo (não-metas)

- Prova de vida / anti-fraude (o objetivo aqui é variedade de ângulos, não segurança).
- Autocadastro por link/QR sem login.
- Cadastro pelo vídeo das câmeras IP ou em modo noturno/IR.
- Gravar vídeo.

## Anti-metas (seria fracasso mesmo "funcionando")

- Capturar rosto de outra pessoa que apareceu no fundo e rotulá-lo com o nome errado.
- Fotos capturadas que o filtro de qualidade depois recusa (`pose_invalida`, `borrado`...).
- Guardar os quadros de análise ao vivo no disco ou em log (só as fotos escolhidas são salvas).
- Derrubar o reconhecimento das câmeras: a análise só roda durante a sessão de cadastro.

## Restrições

- pt-BR em UI, código e comentários; HTTPS já ativo (exigido pelo `getUserMedia` no celular;
  o celular pode exigir aceitar o certificado autoassinado uma vez).
- Apenas admin; CSRF nas rotas POST; registrar auditoria (`log_audit`).
- Nada de `cv2.imread/imwrite`; dados em `DATA_DIR`; app com 1 worker.
- O filtro de qualidade aceita yaw apenas com `yaw_ratio` entre 0,25 e 0,75
  (`Settings.yaw_ratio_min/max`): os ângulos laterais pedidos são de ~30°, **não perfil**.

## Abordagens consideradas

| | Como | Prós | Contras |
|---|---|---|---|
| **A (escolhida)** | Celular envia ~3 quadros/s ao servidor, que roda InsightFace + filtro de qualidade e responde se o ângulo foi atingido | Mesmo modelo/filtro da galeria: tudo que é capturado é aproveitado; sem dependência nova | Retorno em "degraus" de ~0,3 s; usa CPU/GPU do servidor durante a sessão |
| B | MediaPipe no navegador acompanha a pose em tempo real e envia as fotos no fim | Fluido como app de banco; zero carga no servidor | ~10 MB de biblioteca a embutir; modelo diferente do servidor → fotos recusadas depois |
| C | Vídeo com instruções por tempo, servidor escolhe quadros depois | Mais simples | Sem retorno ao vivo; só se descobre no fim que faltou ângulo |

O admin escolheu **A**.

## Design

### Fluxo na tela (celular)

```
┌─────────────────────────────┐
│ Cadastro guiado — Maria  ✕  │
│ ┌─────────────────────────┐ │
│ │      (vídeo ao vivo)    │ │
│ │        ╭───────╮        │ │  moldura oval; fica verde quando
│ │        │ rosto │        │ │  o ângulo atual está certo
│ │        ╰───────╯        │ │
│ └─────────────────────────┘ │
│  ➜ Peça para virar o rosto  │  instrução grande
│    para a DIREITA dela      │
│  Frente ●●●  Dir ●○  Esq ○○ │  progresso por ângulo
│  Cima ○○  Baixo ○○          │
│ [Trocar câmera] [Pausar]    │
└─────────────────────────────┘
```

1. Entrada: botão **"Cadastro guiado (celular)"** na página da pessoa (`/admin/pessoas/{id}`) e em
   `/admin/enviar`. Em `/admin/enviar`, permitir escolher a pessoa ou criar uma nova
   (reusa `POST /api/pessoas`).
2. Página nova `/admin/pessoas/{id}/cadastro-guiado`, layout pensado para celular (tela cheia).
3. Abre a câmera **traseira** por padrão (`facingMode: environment`), botão para trocar para a
   frontal; resolução ideal 1280×720.
4. Sequência de ângulos e quantidade de capturas: **frente ×3, direita ×2, esquerda ×2,
   cima ×2, baixo ×2** (11 fotos). A frente vem primeiro (serve de referência, ver abaixo).
5. A cada ~330 ms, com **no máximo uma requisição em voo** (a próxima só sai após a resposta), o
   navegador reduz o quadro para ~640 px de largura, codifica em JPEG (~0,8) e envia para análise
   junto com o ângulo-alvo atual.
6. Junto com cada quadro enviado, o navegador guarda em memória o mesmo quadro em **resolução cheia**
   (JPEG ~0,9). Quando a resposta diz `capturavel=true`, é essa versão cheia que vai para a lista de
   capturas (recortes melhores para a galeria); vibra/sinaliza e marca o progresso. Entre duas capturas do mesmo ângulo, intervalo mínimo de 0,6 s
   para variar a imagem. Completo o ângulo, passa para o próximo.
7. Ao fim, envia as 11 fotos de uma vez para conclusão; mostra o resultado (quantas aceitas) e um
   link para a página da pessoa. Botão "Refazer" descarta tudo localmente.
8. Fechar a página no meio não grava nada.

### Análise ao vivo — `POST /api/cadastro-guiado/analisar`

- Entrada: imagem JPEG (multipart) + `alvo` (`frente|direita|esquerda|cima|baixo`) +
  `espelhado` (bool, true quando câmera frontal) + `ref_pitch` opcional (ver pitch).
- Processamento: `detect_faces(bgr, mode="dia")` com o **mesmo filtro de qualidade**. Não grava nada.
- Saída (JSON): `rostos` (quantidade), `bbox` normalizada do rosto principal (para a moldura),
  `yaw_ratio`, `pitch_ratio`, `valido`, `motivos` (do filtro), `pose` detectada, `capturavel`
  e `dica` em pt-BR ("Aproxime o celular", "Só uma pessoa no quadro", "Vire um pouco mais",
  "Imagem tremida", "Mais luz").
- `capturavel` exige: exatamente **1 rosto detectado**, `valido=true` no filtro e pose dentro da
  faixa do alvo.
- Faixas iniciais (ajustar no teste real):
  - **Yaw** (`yaw_ratio` já calculado no filtro): frente 0,42–0,58; laterais 0,27–0,37 e
    0,63–0,73 (folga dentro de 0,25–0,75). Qual faixa é "direita" depende de a imagem estar
    espelhada; a instrução fala da direita **da pessoa**. O sinal deve ser confirmado com teste real.
  - **Pitch** a partir dos 5 pontos: `pitch_ratio = (nariz.y − média_olhos.y) /
    (média_boca.y − média_olhos.y)`. Como varia de rosto para rosto, usa como referência a média
    das capturas de frente (`ref_pitch`, enviada pelo navegador): cima = `pitch_ratio ≤ ref − 0,10`,
    baixo = `pitch_ratio ≥ ref + 0,10`, sempre com yaw na faixa de frente.
- Lógica de pose/faixas em função pura testável (ex.: `app/vision/pose.py`), separada do endpoint.

### Modelo no servidor

- Uma instância do `InsightFaceEngine` **carregada sob demanda** na primeira análise e guardada em
  `app.state`, protegida por lock e executada em thread (`asyncio.to_thread`), uma análise por vez.
  Não reaproveita a instância do `InferenceWorker` (criada dentro da thread dele).
- Primeira chamada pode levar alguns segundos: a tela mostra "Preparando reconhecimento…".
- Em testes, injetável (fábrica) para usar o `FakeFaceEngine`.

### Conclusão — `POST /api/cadastro-guiado/concluir`

- Entrada: `pessoa_id` + as fotos capturadas (multipart).
- Revalida cada foto no servidor (1 rosto, filtro de qualidade).
- **Checagem de mesma pessoa:** compara o embedding de cada foto com a média das fotos de frente;
  similaridade de cosseno abaixo de um limiar (inicial 0,45, ajustável) → a foto é descartada e
  listada como "parece outra pessoa". Se sobrarem menos de 5 fotos válidas, nada é gravado e a tela
  pede para refazer.
- Grava as fotos aprovadas pelo caminho existente de envio (fonte `upload`, dedupe SHA-256,
  `uploads/AAAA/MM/`) com a pessoa definida e **rotulação automática**: os rostos já nascem
  `status='rotulado'`, `pessoa_id` = pessoa. Para a origem, criar o valor `'cadastro_guiado'` em
  `origem_sugestao` (exige migração Alembic ajustando `ck_rosto_origem_sugestao`).
- Ao terminar: incrementar a versão da galeria para o worker recarregar, agendar a avaliação
  (debounce, como no envio) e registrar auditoria `cadastro_guiado` (pessoa, aceitas, descartadas).
- Se houver sincronização em andamento (409 hoje no envio), o processamento das fotos aguarda/entra
  na fila em vez de falhar para o usuário.

### Testes

- Função de pose: faixas de yaw/pitch, espelhamento, referência de pitch.
- `analisar`: com `FakeFaceEngine` (kps controláveis): 0 rosto, 2 rostos, inválido, pose certa → `capturavel`.
- `concluir`: rotulação automática, descarte por similaridade baixa, mínimo de 5, só admin, CSRF.
- Página renderiza para admin e redireciona visualizador.

## Decisões tomadas por mim (para o admin conferir)

1. Rostos do cadastro guiado entram **já confirmados** (sem `/admin/rotular`), porque o admin
   está presente e escolheu a pessoa.
2. 11 fotos: frente ×3 e 2 de cada outro ângulo.
3. Câmera traseira por padrão, com botão para trocar.
4. Checagem "mesma pessoa" com descarte automático e mínimo de 5 fotos.
5. Página própria de celular, com acesso pela página da pessoa e por `/admin/enviar`.

## Deixado para quem implementar

- Como a conclusão reaproveita `process_uploaded_bytes`/`PhotoSyncService` (nova dica de
  "rotular direto" vs. rotina dedicada), desde que o comportamento acima se mantenha.
- Detalhes visuais da página (seguir Bootstrap 5.3 do projeto), vibração/som de captura.
- Calibração final das faixas de pose após teste com o celular real.
