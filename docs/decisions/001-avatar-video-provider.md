# ADR 001: isolar a inferência de avatar atrás de providers

- Status: aceito
- Data: 2026-07-12
- Escopo: geração de avatar falante

## Contexto confirmado

- **FATO:** o MeuSotaque é um monólito local-first em FastAPI, Python 3.12, SQLite e
  armazenamento privado no filesystem. A fila de voz existente também é local.
- **FATO:** o runtime Docker atual instala PyTorch CPU-only. No macOS, a aplicação pode usar
  MPS para voz, mas um container Linux não recebe MPS.
- **FATO:** o código e os pesos oficiais do
  [LongCat-Video-Avatar 1.5](https://huggingface.co/meituan-longcat/LongCat-Video-Avatar-1.5)
  são MIT. O quick start oficial fixa Python 3.10, PyTorch 2.6.0 com CUDA 12.4 e
  FlashAttention 2.7.4, e os exemplos de avatar executam `torchrun` com dois processos/GPU.
- **FATO:** a versão 1.5 exige amostragem destilada, oferece DiT INT8 e declara suporte a
  480p e 720p. O repositório oficial não publica uma VRAM mínima nem throughput garantido.
- **FATO:** o modelo oficial não está disponível em um Inference Provider gerenciado do
  Hugging Face. Um Space não deve ser tratado como API oficial de produção.
- **FATO:** a aplicação ainda não possui autenticação, tenants, billing, Redis, object storage
  ou infraestrutura NVIDIA.
- **RISCO:** carregar LongCat no processo web mistura dependências CUDA incompatíveis com o
  ambiente leve, amplia muito a imagem e permite que OOM/segfault da inferência derrube a API.
- **BLOQUEIO:** o modo público é inseguro sem identidade autenticada e autorização por dono.
- **PENDÊNCIA:** VRAM de pico, cold start, vídeos/hora e custo por vídeo dependem da GPU e
  precisam de benchmark no hardware de homologação.

## Estratégias avaliadas

| Estratégia | Vantagens | Desvantagens | Adequação atual |
|---|---|---|---|
| Worker GPU dentro da aplicação | Menos componentes; acesso direto ao SQLite e filesystem | Acopla Python/CUDA; imagem enorme; falha de GPU afeta API; escala web e GPU juntas | Rejeitada |
| Microserviço/worker GPU próprio | Isolamento de dependências e falhas; deploy e capacidade independentes; migração por contrato | Mais operação; exige autenticação interna, storage compartilhado ou transferência segura | Selecionada para LongCat |
| Endpoint/Space externo | Menor tempo inicial e custo variável | Não existe provider oficial para o modelo; privacidade, disponibilidade e contrato ficam fora de controle | Não selecionada |

## Decisão

Criar um domínio de geração assíncrona no monólito e selecionar o backend por configuração:

```text
Navegador local
  -> FastAPI /api/avatar-generations
  -> SQLite (job, eventos e idempotência)
  -> AvatarQueue local
  -> AvatarVideoProvider
       -> MockAvatarProvider (desenvolvimento sem GPU)
       -> LongCatAvatarProvider (HTTP interno autenticado)
  -> filesystem privado
  -> polling do status e reprodução autorizada
```

O `LongCatAvatarProvider` conhece apenas o contrato HTTP. O serviço GPU é um processo/deploy
separado, usa o repositório e pesos oficiais fixados e não é exposto diretamente à internet.
O mock gera um MP4 técnico com imagem estática e áudio; ele nunca é descrito como lipsync.

A feature nasce desligada. Enquanto a aplicação não tiver autenticação/ownership, ela só pode
ser habilitada em modo local, aceitando cliente loopback. Cabeçalhos encaminhados não são
considerados identidade e o container confia em proxy apenas no endereço configurado.

## Contrato e invariantes

- A API pública não recebe nem devolve caminhos internos.
- Imagem e áudio são validados pelo conteúdo com FFprobe/FFmpeg, normalizados e armazenados
  com permissões privadas.
- A requisição HTTP apenas cria o job; inferência, codificação e upload nunca bloqueiam a rota.
- `idempotency_key` é único e associado ao fingerprint integral da entrada e configurações.
- Reserva de capacidade e criação são atômicas no SQLite.
- Transições de estado são validadas; progresso não regride.
- Saída remota só é aceita após download limitado, decode integral e verificação de H.264/AAC.
- Cancelamento é cooperativo. Resultado produzido após cancelamento/timeout é descartado.
- Ao expirar, metadados de auditoria permanecem, mas mídia privada é removida.
- Erros de provider são convertidos para códigos/mensagens locais; payload remoto não vaza.

## Alternativas open source

Nenhuma alternativa será ativada silenciosamente. Se o LongCat não passar no benchmark:

| Projeto | Entrada/escopo | Evidência operacional | Limitação para esta feature |
|---|---|---|---|
| [MuseTalk](https://github.com/TMElyralab/MuseTalk) | lipsync sobre vídeo | código MIT; pesos permitem uso comercial; documentação relata inferência FP16 em GPU de 4 GB | requer um vídeo/avatar base e não substitui geração image-to-video de corpo inteiro |
| LatentSync | lipsync sobre vídeo | pipeline open source | requer vídeo de entrada; não cria movimento completo apenas da imagem |
| LivePortrait | animação por driving video/template | execução mais leve que difusão de vídeo | depende de direção e possui dependências/licenças que exigem auditoria comercial |
| EchoMimic V2 | pose e áudio | movimento de meia altura | maturidade, licença de dependências e perfil de hardware precisam ser revalidados |

**DECISÃO:** MuseTalk é a primeira alternativa técnica a prototipar apenas se o produto aceitar
um avatar base/preanimado e priorizar custo sobre geração completa. Trocar o modelo exigirá novo
ADR, revisão de licença e aceite explícito.

## Consequências

Positivas:

- o app atual continua leve e funcional sem GPU;
- LongCat pode ser atualizado, escalado ou substituído sem mudar a API pública;
- desenvolvimento e testes completos usam o mock local;
- falhas e indisponibilidade do serviço GPU são contidas.

Negativas:

- o serviço GPU passa a ser um componente operacional adicional;
- upload e download entre serviços precisam de limites, autenticação e observabilidade;
- o filesystem compartilhado serve ao MVP local, mas um deploy distribuído exigirá object
  storage privado e URLs assinadas.

## Validação necessária antes de produção

1. Executar o repositório oficial fixado em uma GPU de homologação compatível.
2. Medir download e cold start, VRAM em repouso/pico, tempo de inferência e encoding para 480p
   e 720p, e comportamento após jobs repetidos.
3. Testar um e dois processos conforme o comando oficial; definir concorrência pelo pico real.
4. Calcular custo por segundo útil a partir do preço da GPU e throughput medido.
5. Validar licenças de todas as dependências e assets efetivamente empacotados.
6. Só habilitar acesso não local após autenticação, autorização por owner/tenant, rate limit,
   auditoria e storage privado.

## Rollback

Desabilitar `MYVOICE_FEATURE_AVATAR_VIDEO_ENABLED` impede novas rotas e novos jobs sem remover
tabelas ou mídia. Jobs existentes e o ledger aditivo permanecem compatíveis. O serviço GPU pode
ser parado independentemente; nenhum rollback destrutivo de banco é necessário.
