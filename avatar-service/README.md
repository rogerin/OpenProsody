# LongCat Avatar Service

Serviço interno e autenticado que isola as dependências CUDA do MeuSotaque. A API principal
continua em Python 3.12/CPU; este pacote usa Python 3.10, Torch 2.6/cu124, FlashAttention 2.7.4 e
o checkout oficial fixado do LongCat.

## Limites honestos

- O backend `fake` é executável sem GPU e valida API, persistência, fila e cancelamento.
- O backend `longcat` chama o CLI oficial Avatar 1.5 com `torchrun`, INT8 e distill.
- O CLI oficial recarrega o modelo a cada job. Preload persistente requer uma adaptação futura do
  pipeline e benchmark; o serviço não afirma cold start ou throughput não medidos.
- Somente `16:9`, `480p`/`720p` e áudio WAV mono PCM16 16 kHz são aceitos.
- Seed e prompt negativo não são anunciados: o script oficial fixa a seed e o negative prompt.
- A saída é recodificada para H.264/AAC e cortada à duração exata do áudio.

Upstream fixado:

```text
https://github.com/meituan-longcat/LongCat-Video
6b3f4b8582a8bc3f20f795735f5383716c4ba794
```

Atualizar esse revision exige revisão de licença, dependências e novo benchmark.

## Contrato

Todas as rotas, inclusive health, readiness, métricas e vídeo, exigem:

```http
Authorization: Bearer <AVATAR_SERVICE_API_KEY>
```

| Método | Rota | Uso |
|---|---|---|
| `POST` | `/v1/generations` | cria job multipart idempotente |
| `GET` | `/v1/generations/{id}` | status seguro |
| `POST` | `/v1/generations/{id}/cancel` | cancelamento durável/cooperativo |
| `GET` | `/v1/generations/{id}/video` | MP4 privado concluído |
| `GET` | `/health` | liveness e SQLite HTTP |
| `GET` | `/ready` | CUDA, checkout e pesos |
| `GET` | `/metrics` | contagem de jobs em texto Prometheus |

O serviço não devolve paths, logs do subprocesso ou mensagens CUDA. OOM, timeout, encoding e
falha genérica viram códigos allowlisted. O corpo é autenticado e limitado antes do parser
multipart; imagem/áudio têm limites individuais e o WAV normalizado é verificado novamente.

## Desenvolvimento sem GPU

Use o ambiente Python da raiz ou um ambiente Python 3.10 dedicado:

```bash
cp avatar-service/.env.example avatar-service/.env
# preencha AVATAR_SERVICE_API_KEY e mantenha AVATAR_SERVICE_BACKEND=fake
PYTHONPATH=avatar-service uv run pytest avatar-service/tests
PYTHONPATH=avatar-service AVATAR_SERVICE_API_KEY=dev-secret \
  AVATAR_SERVICE_BACKEND=fake uv run uvicorn avatar_service.app:create_app \
  --factory --host 127.0.0.1 --port 8010
```

O fake grava bytes técnicos e não produz lipsync.

## Pesos

O Dockerfile inclui o código upstream fixado, mas não incorpora pesos. Baixe manualmente em um
volume controlado:

```text
models/
├── LongCat-Video/
└── LongCat-Video-Avatar-1.5/
```

O repositório base deve ser irmão do checkpoint de avatar porque o script oficial resolve
tokenizer, text encoder e VAE por `../LongCat-Video`.

Exemplo oficial de download, executado pelo operador fora do build:

```bash
huggingface-cli download meituan-longcat/LongCat-Video \
  --local-dir avatar-service/models/LongCat-Video
huggingface-cli download meituan-longcat/LongCat-Video-Avatar-1.5 \
  --local-dir avatar-service/models/LongCat-Video-Avatar-1.5
```

Verifique espaço, origem e checksums/revision antes de promover. Não execute download no startup.

## Docker/GPU

Pré-requisitos: driver compatível com CUDA 12.4, NVIDIA Container Toolkit, duas GPUs para o
comando oficial padrão e espaço para checkout/pesos/cache.

```bash
cp avatar-service/.env.example avatar-service/.env
# configure um segredo longo e troque BACKEND para longcat
docker compose -f avatar-service/compose.yaml build
docker compose -f avatar-service/compose.yaml up
```

O compose publica apenas em `127.0.0.1:8010`, usa usuário não-root, remove capabilities e monta
pesos read-only. Em rede de containers, remova a porta e conecte somente a API principal à rede
interna. HTTPS/mTLS deve ser terminado pelo proxy/service mesh quando não for loopback.

## Recovery e cancelamento

SQLite mantém jobs `queued` e `processing`. No restart, ambos voltam à fila; o processo CUDA
anterior não sobrevive ao container. No shutdown, jobs pendentes recebem cancelamento antes de a
fila aguardar. `torchrun` inicia em process group próprio: cancel/timeout envia SIGTERM, aguarda o
grace period e escala para SIGKILL.

Temporários e logs do comando são privados e removidos. O log é lido apenas para classificar OOM
e nunca é retornado nem mantido como observabilidade de conteúdo.

## Readiness e benchmark

`/ready` fica `503` sem CUDA, script fixado ou diretório de pesos. `model_loaded=false` deve ser
interpretado como backend CLI cold-per-job; não use essa rota para afirmar preload.

Antes de produção, execute o checklist e fórmulas em
[`../docs/avatar-video-runbook.md`](../docs/avatar-video-runbook.md). Registre GPU, driver, VRAM,
cold start, p50/p95, OOM, vídeos/hora e custo por vídeo; não aumente concorrência acima de um sem
medição.
