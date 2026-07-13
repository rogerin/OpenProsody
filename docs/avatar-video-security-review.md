# Revisão de segurança: Avatar Falante

- Data: 2026-07-12
- Escopo: `src/myvoice/avatar`, UI de avatar, wiring FastAPI, Docker e `avatar-service`
- Referências: OWASP API/File Upload/Command Injection e guias FastAPI/JavaScript da skill
  `security-best-practices`
- Resultado: **aprovado para desenvolvimento local e homologação privada com mock**;
  **não aprovado para exposição pública nem uso LongCat de produção antes das pendências**.

## Resumo executivo

Não foi identificado achado crítico ou alto explorável dentro do modo suportado. A feature fica
desligada por padrão, a configuração rejeita modo público e as rotas exigem simultaneamente peer
e Host loopback. O serviço GPU exige Bearer em todas as rotas e autentica antes de armazenar o
body multipart.

O principal bloqueio é de produto: o projeto não possui identidade de usuário, tenant ou
ownership. Portanto, a proteção local não pode ser removida nem reinterpretada como autenticação.
Também permanecem lacunas de safety/abuse (face count e rate limit por período) e de minimização
de metadados. Nenhuma delas foi escondida por um fallback silencioso.

## Bloqueio de rollout

### SEC-001 — Ausência de autenticação e autorização para modo público

- Severidade: **Alta se exposto; não explorável no modo local suportado**
- Classificação: `BLOQUEIO`
- Localização: `src/myvoice/config.py:35-55`, `src/myvoice/avatar/router.py:97-107`
- Evidência: `avatar_access_mode` só aceita `local`; cada rota valida peer e Host locais.
- Impacto: se esses controles forem removidos ou contornados por um deploy, qualquer visitante
  poderá criar, consultar e excluir jobs por ID, sem owner/tenant. UUID não substitui autorização.
- Correção necessária para expandir escopo: autenticação central, `user_id`/`tenant_id` no schema,
  filtros por owner em toda query, entitlement/feature flag, sessão/CSRF quando aplicável, rate
  limit e storage privado por tenant.
- Mitigação atual: feature flag `false`, modo público rejeitado, peer+Host loopback e documentação
  explícita. O proxy não pode sobrescrever esse boundary.
- Falso positivo: pode ser encerrado somente depois de testes provarem isolamento entre dois
  usuários e dois tenants; proteção de rede isolada não satisfaz o requisito de produto público.

## Achados médios

### SEC-002 — Presença e quantidade de rostos não são validadas antes da GPU

- Rule ID: `AVATAR-SAFETY-001`
- Severidade: **Média**
- Localização: `src/myvoice/avatar/media.py:95-166`
- Evidência: a validação confirma codec, container, dimensões e pixels e reencoda PNG, mas não há
  detector de rosto nem regra single-person.
- Impacto: imagens sem rosto ou com múltiplas pessoas podem consumir GPU, falhar tarde ou produzir
  resultado ambíguo com maior risco de uso indevido.
- Correção: selecionar detector com licença comercial compatível, fixar pesos/revision e validar
  exatamente um rosto com limiares medidos. Erros públicos: `AVATAR_FACE_NOT_FOUND` e
  `AVATAR_MULTIPLE_FACES`.
- Mitigação: contrato/UI pedem foto frontal single-person; input é reencodado e limitado; falha do
  provider é segura. Não anunciar a validação enquanto ela não existir.
- Falso positivo: o modelo pode rejeitar alguns inputs internamente, mas isso não substitui
  validação pré-GPU nem controle de abuso.

### SEC-003 — Sem rate limit por período ou identidade de abuso

- Rule ID: `FASTAPI-LIMITS-001`
- Severidade: **Média para modo público; Baixa no local suportado**
- Localização: `src/myvoice/config.py:38-44`, `avatar-service/avatar_service/config.py:18-24`
- Evidência: há limite atômico de jobs ativos no app e no serviço, mas não há janela por
  IP/usuário/tenant, bloqueio de conta ou quota mensal.
- Impacto: uma credencial interna comprometida pode manter a fila cheia; um futuro frontend
  público sem quota permitiria abuso/custo excessivo.
- Correção: adicionar rate limit no edge e quota por identidade somente junto da camada de auth;
  registrar reserva/uso idempotentes por `generation_id`.
- Mitigação: local gate, Bearer interno, body/file limits, fila de concorrência 1 e duas reservas
  atômicas de capacidade.
- Falso positivo: não adicionar Redis apenas para o MVP local; o controle operacional atual é
  proporcional ao modo suportado.

## Achados baixos

### SEC-004 — Prompt e metadados permanecem após a expiração da mídia

- Rule ID: `PRIVACY-MIN-001`
- Severidade: **Baixa**
- Localização: `src/myvoice/avatar/store.py:41-75`, `src/myvoice/avatar/service.py:420-447`
- Evidência: o janitor apaga imagem/áudio/vídeo e marca cleanup, mas mantém prompt, hashes, paths e
  metadados sem uma segunda política de expiração.
- Impacto: prompts podem conter informação pessoal e permanecer no backup/SQLite além da mídia.
- Correção: definir prazo legal de metadados e, ao concluir cleanup, nulificar prompt e detalhes
  não necessários, preservando consentimento/auditoria mínima; aplicar política também a backups.
- Mitigação: SQLite/diretórios privados, logs sem prompt, API sem paths/hashes e DELETE explícito.
- Falso positivo: retenção longa pode ser necessária para auditoria, mas precisa de base e prazo
  documentados, não retenção indefinida implícita.

### SEC-005 — OpenAPI do monólito permanece habilitado por padrão

- Rule ID: `FASTAPI-OPENAPI-001`
- Severidade: **Baixa no local; Média se o monólito for publicado**
- Localização: `src/myvoice/api.py:198-203`
- Evidência: FastAPI usa `/docs`, `/redoc` e `/openapi.json` padrão. O serviço GPU desabilita os
  três em `avatar-service/avatar_service/app.py:66-73`.
- Impacto: em deploy público, a documentação facilita enumeração dos contratos existentes.
- Correção: adicionar modo de produção que desabilita/protege docs ou restringi-las no edge.
- Mitigação: aplicação documentada como local-first; avatar local gate permanece mesmo com docs.
- Falso positivo: docs são uma feature intencional do projeto local e não concedem acesso por si.

### SEC-006 — Criptografia em repouso depende do host/volume

- Rule ID: `PRIVACY-STORAGE-001`
- Severidade: **Baixa**
- Localização: `src/myvoice/config.py:12-17`, `avatar-service/compose.yaml:13-16`
- Evidência: código aplica `0700`/`0600`, mas SQLite e mídias não possuem criptografia própria.
- Impacto: cópia do disco/backup/volume fora do controle do processo pode expor dados sensíveis.
- Correção: usar disco/volume e backups criptografados, controle de acesso operacional e rotação
  de chaves no ambiente de produção; evitar criptografia caseira no app.
- Mitigação: permissions POSIX, usuário não-root, volume privado e pesos read-only.
- Falso positivo: FileVault/LUKS/KMS pode resolver fora do repo; confirmar no ambiente real.

## Controles verificados

- feature flag desligada e schema/rotas ausentes quando desabilitada;
- Host validado, Origin same-origin em mutações e proxy forwarding restrito;
- body multipart limitado antes do parser e arquivos limitados/validados após parsing;
- formatos reais por FFprobe/FFmpeg, protocol whitelist, metadata removida e paths gerados;
- SQLite parametrizado, ledger aditivo, idempotência e capacidade em `BEGIN IMMEDIATE`;
- transições/status/progresso validados e cancelamento/timeout com orçamento por operação;
- download remoto sem redirects, limitado, decode integral, H.264/AAC e replace atômico;
- erros remotos allowlisted e logs sem segredo, prompt ou corpo de provider;
- CSP `script-src 'self'`, `frame-ancestors 'none'`, `nosniff`, Referrer/Permissions Policy;
- frontend usa `textContent`/DOM APIs, não `innerHTML`/eval/storage; URL de vídeo é same-origin e
  segue path UUID fixo;
- serviço GPU: docs desabilitados, Bearer constante-time, auth antes do body, quota, usuário
  não-root, capabilities removidas, porta compose em loopback, process groups e cleanup do JSON;
- subprocessos usam lista de argumentos e nunca `shell=True`; campos de usuário não viram flags.

## Critérios de promoção

Antes de liberar LongCat com dados reais:

1. encerrar SEC-002 ou aceitar formalmente dataset/risco do piloto;
2. validar TLS/mTLS e rotação do Bearer na rede interna;
3. comprovar checksums/revision dos pesos e SBOM/scan da imagem CUDA;
4. executar testes de arquivo malformado, OOM, timeout, cancelamento e restart no container;
5. verificar criptografia/retention de volume e backup;
6. executar benchmark e definir capacidade/quota pelo pico de VRAM;
7. manter SEC-001 bloqueado até existir auth/ownership completo.
