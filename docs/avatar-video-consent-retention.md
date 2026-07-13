# Política técnica de consentimento e retenção do avatar

> Este documento descreve o comportamento do software e não substitui revisão jurídica/LGPD.

## Consentimento

Cada criação exige confirmação afirmativa, nunca pré-marcada:

> Tenho autorização para usar esta imagem e este áudio. Não usarei a ferramenta para fraude,
> falsificação de identidade ou violação de direitos.

O backend rejeita `consent=false` e persiste `consent_version=avatar-consent-v1` com timestamp. O
registro é ligado ao job e não prova identidade nem titularidade; ele fornece trilha de aceite.

O operador deve:

- informar finalidade, provider e se a mídia sai da máquina para o serviço GPU interno;
- aceitar somente mídia própria ou com autorização verificável;
- disponibilizar canal de denúncia e retirada antes de qualquer rollout público;
- não usar reconhecimento de identidade como substituto de consentimento;
- atualizar a versão do texto quando finalidade/provider/política mudarem.

Retirada: no modo local, o usuário pode excluir um job terminal. Em produto autenticado, a
retirada deverá localizar jobs/assets por owner/tenant e registrar a operação de auditoria.

## Retenção

- padrão: 7 dias, configurável por `MYVOICE_AVATAR_RETENTION_DAYS`;
- escopo: imagem normalizada, áudio normalizado e vídeo resultante;
- execução: janitor na inicialização e periódico, mais expiração lazy no acesso;
- falha de remoção: job permanece `expired` com cleanup pendente e volta a ser tentado;
- contenção: somente paths resolvidos sob as raízes privadas podem ser apagados;
- DELETE explícito: remove assets de job terminal imediatamente;
- backups: devem aplicar prazo equivalente ou prazo jurídico separado documentado.

Metadados, consentimento e eventos permanecem no SQLite neste release para auditoria. O prompt
também permanece; a auditoria de segurança registra a minimização desse campo como `SEC-004`.
Antes de produção, defina prazo para metadata e implemente purge/anonymização verificável.

## Providers

- mock: nenhuma mídia sai do processo/local filesystem;
- longcat: imagem e áudio preparados são enviados ao serviço configurado pelo backend;
- Spaces/endpoints públicos: não usados por padrão;
- troca de provider: exige nova comunicação/versão de consentimento quando mudar a finalidade ou
  o controlador/processador dos dados.

## Logs

São permitidos IDs, provider, estado, estágio, durações, GPU/VRAM e código de erro. São proibidos
por padrão bytes/paths de mídia, prompt, transcrição, Bearer e payload bruto do provider.
