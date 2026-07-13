# Runbook: Avatar Falante

## Guardrails de operação

- A feature deve iniciar com `MYVOICE_FEATURE_AVATAR_VIDEO_ENABLED=false`.
- Desenvolvimento e CI usam `MYVOICE_AVATAR_PROVIDER=mock`.
- LongCat só é habilitado após readiness e benchmark em homologação.
- O serviço GPU fica em rede interna e exige Bearer; nunca exponha o worker diretamente.
- Não coloque chave no frontend, imagem Docker, log ou comando versionado.
- Não apague `data/` para resolver incidente. Primeiro desabilite novos jobs e preserve evidências.

## Health checks

Aplicação principal:

- `GET /api/health`: processo web e SQLite;
- `GET /api/capabilities`: flag, provider, opções e limites anunciados.

Serviço GPU:

- liveness: processo HTTP vivo;
- readiness: configuração válida, GPU visível, repo/pesos presentes, FFmpeg disponível e modelo
  carregado ou pronto conforme a estratégia de preload;
- dependency health: SQLite/fila, filesystem e capacidade de GPU;
- métricas: fila, duração, erros, OOM e VRAM, sem prompt ou mídia.

Um serviço vivo mas sem modelo/GPU não está pronto. O balanceador não deve enviar jobs até a
readiness ficar positiva.

## Rollout

1. Mock local, testes automatizados e MP4 técnico.
2. Serviço LongCat em workstation GPU isolada.
3. Homologação com inputs autorizados e dataset não sensível.
4. Usuários internos em acesso local/privado.
5. Piloto somente depois de autenticação e ownership.
6. Liberação gradual por feature flag/entitlement quando essa camada existir.

Para cada fase, registre revision do app, revision do LongCat, checksum/conjunto de pesos, driver,
CUDA, modelo de GPU, limites, p50/p95 e taxa de sucesso.

## Rollback seguro

1. Defina `MYVOICE_FEATURE_AVATAR_VIDEO_ENABLED=false` e reinicie o app para impedir novas rotas.
2. Pare o consumidor do serviço GPU; não mate jobs sem registrar cancelamento/timeout.
3. Preserve SQLite e `data/avatar` para auditoria e retomada.
4. Reverta somente o frontend/app; o schema é aditivo e não exige migration destrutiva.
5. Se necessário, recoloque a versão anterior do serviço GPU mantendo o contrato `/v1`.
6. Confirme que síntese de voz, DeepSeek e histórico anterior continuam saudáveis.

## Triagem rápida

| Sintoma | Verificação | Ação segura |
|---|---|---|
| Rotas retornam 404 | capability/feature flag | esperado quando desligada; valide env de runtime |
| Rotas retornam 403 | IP observado pelo ASGI/proxy | mantenha local-only; não aceite X-Forwarded-For arbitrário |
| Provider indisponível | URL, TLS, Bearer e health | corrija rede/segredo em runtime; não use HTTP público |
| Worker sem GPU | `nvidia-smi`, device no container | retire readiness e corrija reserva/Container Toolkit |
| CUDA incompatível | driver, CUDA do container, Torch 2.6/cu124 | alinhe à matriz NVIDIA/PyTorch e refaça homologação |
| Modelo não carrega | paths, permissões, espaço e checksums | monte repo/pesos corretos; não baixe em cada request |
| OOM | VRAM pico, concorrência, resolução | pare novos jobs, reduza concorrência/resolução; reinicie worker se necessário |
| Fila parada | jobs queued, thread/processo consumidor | readiness false, reinício controlado e recovery do SQLite |
| Job preso | updated_at, estágio, processo filho e timeout | solicite cancelamento; após deadline, finalize o grupo e marque falha segura |
| Storage indisponível | espaço, inode, owner e mount | bloqueie novos jobs; restaure mount/permissão; não redirecione para path público |
| Vídeo corrompido | FFprobe e decode integral | marque encoding/provider invalid; preserve log técnico sanitizado |
| Inferência lenta | queue wait, GPU util, throttling, resolution | compare com baseline da mesma GPU/revision; não aumente concorrência sem VRAM |
| Arquivos temporários acumulam | jobs terminais/expirados e janitor | execute cleanup idempotente contido nas raízes privadas |

## Worker sem GPU

1. Confirme que o host possui GPU NVIDIA suportada e driver carregado.
2. Confirme que o container foi iniciado com device GPU e NVIDIA Container Toolkit.
3. Execute `nvidia-smi` dentro do mesmo runtime do serviço.
4. Verifique `torch.cuda.is_available()` e quantidade de devices no ambiente LongCat.
5. Mantenha readiness negativa. Não faça fallback silencioso para CPU: o modelo não foi
   homologado nesse modo e pode ocupar o worker indefinidamente.

## CUDA ou FlashAttention incompatível

O upstream validado fixa Python 3.10, Torch 2.6.0/cu124 e FlashAttention 2.7.4. Uma combinação
diferente exige uma imagem separada e novo benchmark.

- compare driver host com CUDA requerida pelo container;
- confirme arquitetura da GPU suportada pela wheel;
- valide import de Torch e FlashAttention antes de carregar pesos;
- não atualize Torch no monólito para resolver o serviço GPU;
- registre a alteração no ADR e fixe a nova imagem por digest.

## Falta de VRAM e fragmentação

1. Pare o aceite de novos jobs e deixe somente um job por GPU.
2. Capture GPU/modelo, resolução, duração, estágio e pico de VRAM; não capture mídia.
3. Confirme `--use_int8`, obrigatório apenas na variante 1.5 escolhida, e amostragem destilada.
4. Reinicie o processo depois de OOM se o allocator não retornar a um baseline saudável.
5. Use `torch.cuda.empty_cache()` somente no boundary do job e apenas se o benchmark mostrar
   benefício; ele não corrige tensor referenciado ou vazamento.
6. Batching e concorrência acima de um permanecem desabilitados até medição.

## Fila parada e recovery

- novos jobs devem parar quando o consumer/readiness cair;
- jobs `queued` permanecem recuperáveis no SQLite;
- jobs interrompidos em `processing` só voltam de forma segura quando possuem provider job ID
  idempotente ou são marcados como falha/cancelamento conforme o runner;
- nunca crie um segundo resultado para a mesma idempotency key/fingerprint;
- depois do recovery, confira um único evento de conclusão e um único MP4.

## Cancelamento e timeout

O timeout cobre criação remota, polling, inferência, encoding e materialização. Cada operação
recebe somente o orçamento restante. No serviço de comando, cancelamento/timeout termina o grupo
de processos `torchrun`, aguarda um grace period curto e então força encerramento.

Se um artefato aparecer depois do cancelamento ou deadline, ele deve ser removido antes de
qualquer transição para `completed`.

## Retenção e limpeza

- jobs concluídos recebem `expires_at`;
- o janitor consulta todos os concluídos vencidos, não apenas a página de histórico;
- transição para `expired` e remoção são idempotentes;
- falha de unlink/rmtree registra evento seguro e volta a ser tentada;
- limpeza só atua em paths resolvidos dentro de `avatar/inputs` e `avatar/outputs`;
- metadata, consentimento e eventos podem permanecer conforme política de auditoria;
- DELETE explícito de job terminal também remove os assets contidos.

Antes de mudar `MYVOICE_AVATAR_RETENTION_DAYS`, documente base legal, impacto em storage e
tratamento de backups. Backups que contenham mídia seguem a mesma política ou um prazo formal
separado.

## Vídeo corrompido

O cliente LongCat só aceita `video/mp4`, tamanho dentro do limite, duração finita, uma faixa H.264
e uma AAC e decode integral pelo FFmpeg. Se falhar:

1. marque `AVATAR_PROVIDER_RESPONSE_INVALID` ou `AVATAR_ENCODING_FAILED`;
2. não mova o temporário para o output final;
3. remova o temporário;
4. registre duração/codec/tamanho e revision, nunca o arquivo ou prompt;
5. reproduza em homologação com input não sensível.

## Benchmark e custos

Não há meta numérica até existir hardware definido. Para cada combinação 480p/720p e duração,
meça ao menos 20 jobs após warm-up e registre:

- download/preload e cold start;
- queue wait, inferência, encoding, upload e total p50/p95;
- VRAM em repouso e pico;
- tamanho de entrada/saída;
- sucesso, timeout, OOM e recovery;
- jobs simultâneos seguros e vídeos/hora.

Fórmulas:

```text
videos_por_hora = concorrencia_segura * 3600 / duracao_total_media_segundos
custo_gpu_por_video = preco_gpu_hora * segundos_gpu_ocupados / 3600
custo_total = gpu + storage_retencao + egress + processamento_auxiliar
```

Se créditos forem introduzidos, reserve antes de enfileirar, efetive uma vez após sucesso e
libere a reserva em falha/cancelamento. O `generation_id` deve ser a chave anti-duplicação da
cobrança. Este release não cobra nem inventa preço.

## Observabilidade mínima

Campos de log permitidos:

```text
generationId provider workerId status stage durationMs queueWaitMs
inferenceMs encodingMs uploadMs gpuModel peakVramMb
inputDurationSeconds outputDurationSeconds errorCode
```

Campos proibidos por padrão: bytes/path de imagem ou áudio, prompt, Bearer, resposta crua do
provider, nome original sensível.

Métricas desejadas:

```text
avatar_jobs_total
avatar_jobs_completed_total
avatar_jobs_failed_total
avatar_queue_depth
avatar_queue_wait_seconds
avatar_generation_duration_seconds
avatar_inference_duration_seconds
avatar_gpu_memory_used_bytes
avatar_gpu_oom_total
avatar_output_size_bytes
avatar_provider_errors_total
```

## Checklist de incidente encerrado

- causa e revision identificadas;
- nenhum segredo ou mídia foi colocado no ticket/log;
- jobs afetados reconciliados para estado terminal ou fila recuperável;
- temporários e resultados tardios removidos;
- readiness restaurada antes do tráfego;
- teste autorizado reproduz o caminho corrigido;
- benchmark/regressão atualizado;
- ação preventiva registrada com owner e prazo.
