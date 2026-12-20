# Cadastro guiado de rosto — plano de implementação

> Execução: nativa (o admin pediu para implementar direto e ajustar depois).

**Goal:** página de celular que guia o admin a capturar 11 ângulos do rosto de uma pessoa e grava os rostos já rotulados.

**Architecture:** função pura de pose (`app/vision/pose.py`) + serviço (`app/services/enrollment_service.py`) com `analisar_quadro` e `concluir_cadastro`; o modelo é o mesmo do `BrowserRecognizer` (instância única carregada sob demanda, com lock). Controller `/api/cadastro-guiado/*` e página `/admin/pessoas/{id}/cadastro-guiado`.

**Spec:** `docs/superpowers/specs/2026-12-20-cadastro-guiado-rosto-design.md`

## Global Constraints
- pt-BR; apenas admin; CSRF em POST; `log_audit("cadastro_guiado")`.
- Sem `cv2.imread/imwrite` (decodificar bytes com `cv2.imdecode`, gravar com `write_image`).
- Faixas: yaw frente 0,42–0,58; lados 0,27–0,37 e 0,63–0,73; pitch ±0,10 da referência (padrão 0,55).
- Mínimo de 5 fotos aceitas; limiar de mesma pessoa 0,45 (cosseno com a média das fotos de frente).

## Review Focus
- Outra pessoa no fundo → quadro com 2+ rostos nunca é capturável (teste em Task 2).
- Foto de outra pessoa entre as capturas → descartada na conclusão (teste em Task 2).
- Sincronização posterior da fonte upload não pode marcar as fotos como removidas/alteradas (teste em Task 2: `run_sync` após concluir mantém rostos rotulados).
- Quadro inválido/vazio/grande → 400/413 (teste em Task 3).
- Visualizador ou sem CSRF → 403/401 (teste em Task 3).

## Decisões de execução (desvios do design)
- **Sem `espelhado`:** os quadros crus de `getUserMedia` não vêm espelhados (só a prévia), então a direita da pessoa é sempre o lado esquerdo da imagem (`yaw_ratio` baixo). Validar no teste real.
- **Sem migração:** `origem_sugestao='envio'` (valor já permitido) em vez de criar `'cadastro_guiado'`; a origem fica registrada na auditoria.
- **Modelo compartilhado com a câmera do navegador** (`BrowserRecognizer.engine_exclusivo()`), em vez de uma terceira instância.

### Task 1: pose (`app/vision/pose.py`, `tests/test_cadastro_guiado.py`)
- `medir_pose(kps) -> tuple[float, float]` → `(yaw_ratio, pitch_ratio)`.
- `avaliar_alvo(alvo: str, yaw: float, pitch: float, ref_pitch: float | None) -> tuple[bool, str | None]` → (atingiu, dica).
- `ALVOS = ("frente","direita","esquerda","cima","baixo")`.

### Task 2: serviço (`app/services/enrollment_service.py`)
- `analisar_quadro(face_engine, settings, data: bytes, alvo: str, ref_pitch: float | None) -> dict` com `largura, altura, rostos, bbox, yaw_ratio, pitch_ratio, valido, motivos, capturavel, dica`.
- `concluir_cadastro(session, settings, face_engine, pessoa_id, admin_id, fotos: list[tuple[str, bytes]]) -> dict` (`str` = ângulo) → `{ok, aceitas, descartadas: [{indice, angulo, motivo}]}`; grava via `process_uploaded_bytes`, cria `Foto` compatível com `LocalPhotoSource` e `Rosto(status='rotulado')`, incrementa `gallery_version`.
- `BrowserRecognizer.engine_exclusivo()` (context manager com lock) e `obter_recognizer(app)`.

### Task 3: API (`app/controllers/api/enrollment_controller.py`, registro em `app/main.py`)
- `POST /api/cadastro-guiado/analisar?alvo=&ref_pitch=` (corpo JPEG, ≤3 MB).
- `POST /api/cadastro-guiado/concluir` (multipart: `pessoa_id`, `arquivos[]`, `angulos[]`; máx. 20).

### Task 4: página (`pages/enrollment.html`, rota em `admin_pages_controller.py`, botões em `person_detail.html` e `upload.html`)
- Teste: página renderiza para admin, redireciona visualizador, 404 para pessoa inexistente.

### Task 5: verificação
- `pytest -q`, `ruff check app scripts tests`; teste real no celular para calibrar faixas.
