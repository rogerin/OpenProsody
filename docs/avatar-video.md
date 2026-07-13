# Avatar Falante

## Status e escopo

- **FATO:** a fundação local, API assíncrona, validação de mídia, mock, histórico e interface
  são executáveis sem GPU.
- **FATO:** a feature fica desligada por padrão e as rotas só são montadas quando habilitada.
- **FATO:** o acesso atual é exclusivamente local; cliente não-loopback recebe `403`.
- **FATO:** o provider LongCat é um cliente HTTP para um serviço interno autenticado. Os pesos
  não são carregados pelo processo web.
- **PENDÊNCIA:** a inferência LongCat real depende de GPU NVIDIA, pesos e benchmark em
  homologação. Não foi executada no hardware local.
- **BLOQUEIO:** exposição pública exige autenticação, ownership/tenant, rate limiting e storage
  privado distribuído. A configuração rejeita `access_mode=public`.

O mock produz um MP4 técnico com imagem estática e áudio. Ele valida o pipeline e a UX, mas
**não realiza sincronização labial**.

## Matriz técnica do LongCat-Video-Avatar 1.5

Levantamento das fontes oficiais em 2026-07-12:

| Item | Evidência/classificação |
|---|---|
| Nome/origem | **FATO:** `meituan-longcat/LongCat-Video-Avatar-1.5`, código em `meituan-longcat/LongCat-Video` |
| Licença | **FATO:** código e pesos MIT; sem concessão de marcas ou patentes |
| Runtime oficial | **FATO:** Python 3.10, Torch 2.6.0/cu124 e FlashAttention 2.7.4.post1 |
| Pesos/formato | **FATO:** checkpoint Avatar 1.5 mais base LongCat-Video; Safetensors e componentes ONNX |
| Tamanho observado | **FATO:** os repositórios HF exibiam aproximadamente 74,9 GB (avatar) e 83,3 GB (base); o subconjunto mínimo de runtime não é publicado |
| Precisão | **FATO:** BF16 base; DiT INT8 disponível somente no Avatar 1.5; `--use_distill` obrigatório no modo escolhido |
| Attention | **FATO:** FlashAttention 2 padrão; config também menciona FlashAttention 3 ou xFormers |
| GPU/VRAM | **FATO:** exemplos oficiais usam `torchrun` com 2 GPUs; **PENDÊNCIA:** VRAM mínima/pico não são publicados |
| Resolução | **FATO:** opções `480p` e `720p`; script fixa 832×480 e 1280×768 respectivamente |
| Aspect ratio | **FATO:** CLI oficial usado aqui só produz landscape; **DECISÃO:** anunciar somente `16:9` |
| Frames/FPS | **FATO:** 93 frames iniciais a 25 fps (3,72 s); continuação adiciona 80 frames (3,2 s) por segmento |
| Duração | **FATO:** `num_segments` habilita continuação; **DECISÃO:** limitar input a 15 s e cortar output à duração exata do áudio |
| Áudio | **FATO:** o script carrega via librosa a 16 kHz; **DECISÃO:** aceitar apenas WAV PCM16 mono/16 kHz no serviço interno |
| Imagem | **PENDÊNCIA:** upstream não publica allowlist formal; app aceita/normaliza JPEG, PNG e WebP e envia PNG |
| Seed | **FATO:** demo fixa seed global 42 e não expõe CLI; **DECISÃO:** rejeitar seed no provider LongCat |
| Prompt negativo | **FATO:** demo usa texto negativo fixo; **DECISÃO:** não anunciar controle |
| Movimento | **FATO:** modelo declara face/cabeça/corpo inteiro e continuação; qualidade precisa ser validada no dataset do produto |
| Múltiplos rostos | **FATO:** há script multi-áudio; **DECISÃO:** este contrato é single-person; **PENDÊNCIA:** detector de múltiplas faces antes da GPU |
| Tempo/custo | **PENDÊNCIA:** sem benchmark reproduzível no hardware deste projeto |
| Hugging Face | **FATO:** pesos oficiais podem rodar fora de Spaces; não havia Inference Provider oficial; **PENDÊNCIA:** otimizações internas de cada Space não são assumidas |
| Uso comercial | **FATO:** MIT permite uso comercial do código/pesos; operador ainda responde por dependências, direitos de imagem/voz e legislação |

O serviço fixa o checkout `6b3f4b8582a8bc3f20f795735f5383716c4ba794`. Pesos são
volumes e nunca entram na imagem Docker ou são baixados por request/startup.

## Arquitetura identificada e fluxo implementado

```text
Usuário local
  -> interface HTML/JS sem framework
  -> FastAPI multipart (limite antes do parser)
  -> validação FFprobe/FFmpeg
  -> SQLite WAL (job + eventos + idempotência + consentimento)
  -> fila local de avatar (um runner por processo)
  -> AvatarVideoProvider
       -> MockAvatarProvider
       -> LongCatAvatarProvider -> serviço GPU interno
  -> MP4 privado em data/avatar/outputs
  -> polling 3 s / 5 s
  -> reprodução e download pela rota controlada
```

O worker de avatar é separado do worker de síntese de voz, mas usa os padrões locais já
existentes: SQLite, filesystem privado, fila recuperável e eventos para diagnóstico. Não foram
adicionados Redis, RabbitMQ ou object storage ao MVP local.

## Matriz de compatibilidade

| Componente | Tecnologia atual | Necessidade | Compatibilidade | Ação adotada |
|---|---|---|---|---|
| Frontend | HTML, CSS e JavaScript local | upload, consentimento, polling, player e histórico | compatível | seção progressivamente revelada pelas capabilities |
| Backend | FastAPI/Python 3.12 | orquestração não bloqueante | compatível | domínio e router modulares |
| Banco | SQLite WAL | jobs, eventos e idempotência | compatível com o modo local | migration ledger aditivo e transações `BEGIN IMMEDIATE` |
| Storage | filesystem privado | entradas e MP4 | compatível localmente | paths nunca entram na resposta; retenção remove assets |
| Fila | executor local | processamento assíncrono | compatível com baixa concorrência | fila dedicada, recovery e limite atômico |
| GPU | ausente no container atual | LongCat CUDA | incompatível no mesmo runtime | serviço HTTP isolado |
| Observabilidade | eventos no SQLite/logs da aplicação | estágios, tempos e erros | parcial | eventos estruturados; métricas GPU ficam no serviço |
| Auth/tenant | inexistente | acesso público seguro | incompatível | feature local-only; modo público bloqueado |

## Arquivos relevantes

Reutilizados/alterados:

- `src/myvoice/api.py`, `config.py`, `static/index.html` e `static/styles.css`;
- SQLite, process lock, padrões de fila, permissões privadas e middleware Host/Origin existentes;
- `Dockerfile`, `.env.example`, `README.md` e testes de permissões/configuração.

Criados:

- `src/myvoice/avatar/`: domínio, schema, mídia, providers, serviço, router, body limit, worker e
  janitor integrado ao lifespan;
- `src/myvoice/static/avatar.js` e testes `tests/test_avatar_*.py`;
- `avatar-service/`: API autenticada, SQLite/fila, fake, adaptador LongCat, Docker/Compose e
  documentação;
- `docs/avatar-video*.md` e `docs/decisions/001-avatar-video-provider.md`.

Não alterados deliberadamente:

- contratos públicos de voz, adaptação e síntese existentes;
- tabelas legadas do SQLite;
- runtime OmniVoice/Torch do monólito;
- infraestrutura ou dados de produção.

## Dados e estados

O schema aditivo `avatar_generations` mantém mídia preparada, hashes, provider, job remoto,
configurações, consentimento, timestamps, erro e resultado. `avatar_generation_events` registra
a trilha operacional sem imagem, áudio, prompt ou segredo.

Estados persistidos:

```text
queued -> processing -> encoding -> completed -> expired
   |          |             |
   +----------+-------------+-> failed
   +----------+----------------> cancelled
```

Transições inválidas falham no domínio. Progresso é opcional, fica entre 0 e 100 e não pode
regredir. `completed` encerra polling, mas pode virar `expired` pela política de retenção.

## Contrato HTTP local

Todas as rotas abaixo só existem com a feature habilitada:

| Método | Rota | Resultado |
|---|---|---|
| `POST` | `/api/avatar-generations` | valida, persiste e enfileira (`202`) |
| `GET` | `/api/avatar-generations` | histórico privado |
| `GET` | `/api/avatar-generations/{id}` | estado atual |
| `GET` | `/api/avatar-generations/{id}/logs` | eventos seguros |
| `GET` | `/api/avatar-generations/{id}/video` | MP4 pronto; `410` após expiração |
| `POST` | `/api/avatar-generations/{id}/cancel` | cancelamento cooperativo |
| `POST` | `/api/avatar-generations/{id}/retry` | nova geração ligada à original |
| `DELETE` | `/api/avatar-generations/{id}` | exclui job terminal e assets privados |

Criação usa `multipart/form-data`:

- `image`: JPEG, PNG ou WebP real;
- `audio`: mídia decodificável pelo FFmpeg;
- `consent`: `true` obrigatório;
- `prompt`: opcional, até 1.000 caracteres;
- `resolution`: `480p` ou `720p`;
- `aspect_ratio`: conforme `GET /api/capabilities`;
- `seed`: somente se `seed_supported=true`;
- header `Idempotency-Key`: opcional, imprimível, até 128 caracteres.

O backend normaliza a imagem para PNG e o áudio para WAV PCM mono 16 kHz. O MIME declarado e
a extensão não são confiados. O limite global do corpo é aplicado antes do parser multipart e
os limites individuais continuam sendo validados depois.

## Execução local com mock

1. Instale dependências e FFmpeg conforme o README raiz.
2. Configure apenas:

   ```dotenv
   MYVOICE_FEATURE_AVATAR_VIDEO_ENABLED=true
   MYVOICE_AVATAR_PROVIDER=mock
   MYVOICE_AVATAR_ACCESS_MODE=local
   ```

3. Inicie `uv run meu-sotaque` e abra `http://127.0.0.1:8000`.

O mock usa os mesmos contratos e pode simular falha/timeout nos testes. Não habilite a feature
mock em uma demonstração que prometa lipsync real.

## Configuração

| Variável | Padrão | Uso |
|---|---:|---|
| `MYVOICE_FEATURE_AVATAR_VIDEO_ENABLED` | `false` | monta a feature e cria o schema aditivo |
| `MYVOICE_AVATAR_PROVIDER` | `mock` | `mock` ou `longcat` |
| `MYVOICE_AVATAR_ACCESS_MODE` | `local` | único modo aceito neste release |
| `MYVOICE_AVATAR_MAX_IMAGE_SIZE_MB` | `10` | limite da imagem |
| `MYVOICE_AVATAR_MAX_AUDIO_SIZE_MB` | `25` | limite do áudio |
| `MYVOICE_AVATAR_MAX_DURATION_SECONDS` | `15` | duração máxima decodificada |
| `MYVOICE_AVATAR_MAX_OUTPUT_SIZE_MB` | `100` | limite do download remoto |
| `MYVOICE_AVATAR_MAX_ACTIVE_JOBS` | `5` | quota local reservada atomicamente |
| `MYVOICE_AVATAR_JOB_TIMEOUT_SECONDS` | `600` | deadline integral do job |
| `MYVOICE_AVATAR_POLL_INTERVAL_SECONDS` | `1` | polling backend → provider |
| `MYVOICE_AVATAR_RETENTION_DAYS` | `7` | expiração da mídia |
| `MYVOICE_AVATAR_SERVICE_URL` | — | URL base interna para LongCat |
| `MYVOICE_AVATAR_SERVICE_API_KEY` | — | Bearer somente backend |
| `MYVOICE_AVATAR_ALLOW_INSECURE_SERVICE_HTTP` | `false` | opt-in para HTTP não-loopback |

Configuração LongCat mínima:

```dotenv
MYVOICE_FEATURE_AVATAR_VIDEO_ENABLED=true
MYVOICE_AVATAR_PROVIDER=longcat
MYVOICE_AVATAR_SERVICE_URL=https://avatar.internal
MYVOICE_AVATAR_SERVICE_API_KEY=segredo-fornecido-em-runtime
```

O cliente não segue redirects, exige HTTPS fora de loopback, limita o download e só materializa
um MP4 que passe em probe e decode integral com exatamente um stream H.264 e um AAC.

## Segurança, privacidade e retenção

- consentimento versionado é persistido com timestamp;
- origem mutável, Host e cliente loopback são validados;
- `X-Forwarded-For` não concede acesso e o Docker não confia em proxy arbitrário;
- diretórios usam `0700`; arquivos preparados e resultados usam `0600` em POSIX;
- respostas não contêm paths, hashes internos, segredo nem payload técnico do provider;
- idempotência usa fingerprint de bytes e configurações;
- capacidade é checada na mesma transação que cria o job;
- cancelamento ou timeout após geração descarta o artefato;
- expiração mantém metadados/eventos e apaga apenas assets contidos nas raízes privadas;
- logs não incluem imagem, áudio, prompt nem corpo de erro remoto.

Consentimento exibido:

> Tenho autorização para usar esta imagem e este áudio. Não usarei a ferramenta para fraude,
> falsificação de identidade ou violação de direitos.

Este MVP não implementa reconhecimento de identidade, moderação biométrica ou billing. A
extensão futura deve adicionar owner/tenant em todas as queries, não apenas no controller.

## Erros públicos estáveis

Entre os códigos cobertos estão:

- `AVATAR_CONSENT_REQUIRED`, `AVATAR_UPLOAD_TOO_LARGE`;
- `AVATAR_IMAGE_INVALID`, `AVATAR_AUDIO_INVALID`, `AVATAR_AUDIO_TOO_LONG`;
- `AVATAR_ASPECT_RATIO_UNSUPPORTED`, `AVATAR_SEED_UNSUPPORTED`;
- `AVATAR_QUOTA_EXCEEDED`, `AVATAR_PROVIDER_UNAVAILABLE`, `AVATAR_PROVIDER_TIMEOUT`;
- `AVATAR_GPU_OUT_OF_MEMORY`, `AVATAR_ENCODING_FAILED`, `AVATAR_STORAGE_FAILED`;
- `AVATAR_JOB_NOT_FOUND`, `AVATAR_JOB_FORBIDDEN`, `AVATAR_JOB_CANCELLED`,
  `AVATAR_JOB_EXPIRED`.

Mensagens técnicas inesperadas nunca são devolvidas. Códigos desconhecidos do serviço remoto
viram `AVATAR_GENERATION_FAILED` com mensagem local.

## Sprint: Avatar Falante Open Source

Objetivo: gerar, de forma assíncrona e privada, um vídeo curto a partir de imagem e áudio.

| Task | Objetivo e contexto | Dependências/arquivos | Implementação e aceite | Status |
|---|---|---|---|---|
| AVA-001 | mapear o projeto real | README, config, API, store, worker, Docker, testes | diagnóstico e matriz baseados no código | concluída |
| AVA-002 | validar LongCat/licença | fontes oficiais e ADR 001 | requisitos confirmados; lacunas marcadas | concluída |
| AVA-003 | modelar geração | `avatar/domain.py`, `avatar/store.py` | schema aditivo, estados e transições testados | concluída |
| AVA-004 | desacoplar providers | `provider.py` | protocolo único e seleção por configuração | concluída |
| AVA-005 | desenvolver sem GPU | `mock_provider.py` | status, falha, cancelamento e MP4 técnico testados | concluída |
| AVA-006 | criar API segura | `service.py`, `router.py`, `api.py` | local gate, consentimento, quota, idempotência e retenção | concluída |
| AVA-007 | processar assíncrono | `worker.py` | fila, recovery, timeout, cancelamento e materialização | concluída |
| AVA-008 | integrar LongCat | `longcat_provider.py`, `avatar-service/` | cliente e scaffold GPU concluídos; inferência real depende de homologação | parcial |
| AVA-009 | criar interface | HTML, CSS, `avatar.js` | upload, preview, status real, vídeo e histórico | concluída |
| AVA-010 | observar operação | eventos SQLite e serviço GPU | eventos locais concluídos; métricas GPU pendentes | parcial |
| AVA-011 | validar qualidade | `tests/test_avatar_*.py` | unitários/integração; benchmark GPU pendente | parcial |
| AVA-012 | documentar operação | `docs/`, `.env.example`, README | arquitetura e configuração concluídas; runbook GPU em evolução | parcial |

## Critérios para habilitar LongCat

- serviço responde health/readiness autenticados;
- pesos e revision do repositório estão fixados;
- benchmark registra GPU, VRAM pico, cold start, inferência, encoding e tamanho de saída;
- teste de OOM prova falha segura e recuperação do worker;
- resultado H.264/AAC passa no decode integral;
- limites públicos refletem somente opções realmente suportadas;
- rollback por feature flag e parada de novos jobs foi ensaiado.

Veja também o [ADR do provider](decisions/001-avatar-video-provider.md) e o
[runbook da feature](avatar-video-runbook.md), a
[política técnica de consentimento/retenção](avatar-video-consent-retention.md) e a
[revisão de segurança](avatar-video-security-review.md).
