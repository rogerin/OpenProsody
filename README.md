# OpenProsody · MeuSotaque

Ei, chegue mais. O **MeuSotaque** é um estúdio de voz local que junta duas coisas:

1. o [OmniVoice](https://github.com/k2-fsa/OmniVoice) clona uma voz autorizada a partir de uma gravação curta;
2. o **DeepSeek V4 Flash** adapta o texto ao jeito informal de falar de um estado do Nordeste, de leve e sem caricatura.

Você escreve, escolhe o estado, confere a adaptação e manda a voz preparada ler. As gravações, os áudios gerados, o histórico e os metadados ficam no seu computador, dentro de `data/`. Só o **texto** que você pedir para adaptar vai para a API do DeepSeek; o áudio não sai da máquina.

> [!IMPORTANT]
> Use somente a sua voz ou uma voz cujo dono autorizou claramente a clonagem. O projeto exige esse consentimento no formulário e não deve ser usado para se passar por outra pessoa, aplicar golpe ou enganar ninguém.

## O que já vem pronto

- gravação pelo microfone ou upload de `WAV`, `MP3`, `M4A`, `FLAC`, `OGG`, `AAC`, `MP4` e `WebM`;
- validação de tamanho e duração, com conversão segura pelo FFmpeg para WAV mono, PCM 16-bit e 24 kHz;
- perfis de voz com consentimento, transcrição exata e amostra local;
- adaptação com `deepseek-v4-flash` para `AL`, `BA`, `CE`, `MA`, `PB`, `PE`, `PI`, `RN` e `SE`;
- prompt que preserva sentido, nomes, números, datas, URLs e ordem das ideias;
- revisão lado a lado do texto original e do adaptado antes da leitura;
- voz clonada em português (`language="pt"`) com velocidade e qualidade ajustáveis;
- fila durável e sequencial de síntese: um trabalho por vez, sem estourar a memória da máquina;
- logs por leitura, gravados no SQLite: fila, início do OmniVoice, conclusão e falha aparecem na tela;
- histórico com status, player e arquivo WAV para salvar;
- SQLite local em modo WAL, com retomada de trabalhos interrompidos;
- exclusão da voz, da referência e dos áudios ligados a ela;
- API documentada automaticamente em `/docs`;
- interface responsiva, acessível e sem CDN nem dependência de frontend externa;
- estúdio experimental de avatar falante, atrás de feature flag, com mock sem GPU e provider
  HTTP preparado para LongCat-Video-Avatar 1.5;
- testes de domínio, banco, áudio, DeepSeek, OmniVoice, worker e API.

## Uma decisão importante: preparar não é treinar

Para uma amostra curta, o fluxo oficial do OmniVoice é **clonagem zero-shot**. O modelo já vem treinado; o MeuSotaque prepara a gravação, salva a transcrição e cria um prompt reutilizável para manter a mesma voz.

Um fine-tuning de verdade precisa de vários áudios transcritos, preparação de dataset e treinamento acelerado. Isso fica fora deste MVP. Para começar num instante e com bem menos custo, a clonagem zero-shot é o caminho certo.

O sotaque falado vem da **gravação de referência**. Grave uma pessoa cearense para obter prosódia cearense, por exemplo. O DeepSeek regionaliza o vocabulário, mas não inventa a prosódia. O atributo `portuguese accent` do Voice Design não é usado aqui, pois no OmniVoice ele significa inglês falado com sotaque português — não sotaque nordestino em português.

## Antes de começar

Você vai precisar de:

- macOS ou Linux;
- Python **3.12**;
- [uv](https://docs.astral.sh/uv/);
- [FFmpeg](https://ffmpeg.org/);
- uma chave da [DeepSeek Platform](https://platform.deepseek.com/);
- espaço em disco para o checkpoint do OmniVoice.

No macOS com Homebrew:

```bash
brew install python@3.12 uv ffmpeg
```

No Ubuntu/Debian:

```bash
sudo apt update
sudo apt install -y ffmpeg python3.12
curl -LsSf https://astral.sh/uv/install.sh | sh
```

## Bora botar para rodar

Clone o projeto e entre na pasta:

```bash
git clone https://github.com/rogerin/OpenProsody.git
cd OpenProsody
```

Crie sua configuração local:

```bash
cp .env.example .env
```

Abra o `.env` e preencha pelo menos isto:

```dotenv
DEEPSEEK_API_KEY=cole-sua-chave-aqui
```

Instale a aplicação, as ferramentas de teste e a inferência do OmniVoice:

```bash
uv sync --extra dev --extra inference
```

Agora inicie:

```bash
uv run meu-sotaque
```

Pronto. Abra [http://127.0.0.1:8000](http://127.0.0.1:8000).

Na primeira síntese, o OmniVoice baixa o checkpoint `k2-fsa/OmniVoice`, com aproximadamente **3,27 GB**. É só nessa primeira carga; depois o Hugging Face aproveita o cache local. Como o formulário exige a transcrição exata da amostra, o projeto não precisa baixar mais cerca de 1,6 GB do Whisper.

### Só quero testar a API sem baixar o modelo agora

Sem aperreio. Instale apenas a parte leve:

```bash
uv sync --extra dev
uv run meu-sotaque
```

Upload, SQLite, DeepSeek e interface funcionam. A síntese ficará com status `failed` e explicará que falta instalar o extra `inference` até você rodar o comando completo.

### Quero testar o fluxo de avatar sem GPU

O mock percorre upload, validação, fila, histórico, player e retenção usando uma imagem estática
com o áudio enviado. Ele é um teste técnico do produto e **não faz lipsync**:

```dotenv
MYVOICE_FEATURE_AVATAR_VIDEO_ENABLED=true
MYVOICE_AVATAR_PROVIDER=mock
MYVOICE_AVATAR_ACCESS_MODE=local
```

Reinicie a aplicação e a seção **Crie um avatar falante** aparecerá. A integração LongCat real
usa um microserviço GPU separado; não instale suas dependências CUDA no ambiente do monólito.
Veja [arquitetura, contrato e segurança](docs/avatar-video.md) e o
[runbook operacional](docs/avatar-video-runbook.md).

## Como usar, passo a passo

### 1. Prepare a voz

- permita o microfone ou escolha um arquivo;
- grave de **3 a 10 segundos**, sem música, eco forte ou outra pessoa falando;
- fale naturalmente no sotaque que você quer preservar;
- escreva a **transcrição exata**, palavra por palavra;
- confirme que a voz é sua ou que o dono autorizou;
- clique em **Preparar esta voz**.

Uma frase boa para referência é:

> Hoje o sol apareceu cedo, peguei meu café e fui conversar com o pessoal lá fora.

O sistema aceita até 20 segundos, mas o próprio OmniVoice recomenda 3–10 segundos para clonar melhor e mais rápido.

### 2. Adapte o texto

- escolha uma voz preparada;
- escreva o texto original;
- selecione Alagoas, Bahia, Ceará, Maranhão, Paraíba, Pernambuco, Piauí, Rio Grande do Norte ou Sergipe;
- clique em **Adaptar o texto**;
- leia a versão adaptada e edite o que quiser.

O comando enviado ao DeepSeek pede uma adaptação informal e natural, preservando o conteúdo e evitando estereótipos, bordões forçados e grafia fonética exagerada. A revisão continua sendo sua — e isso é de propósito.

### 3. Gere a leitura

- ajuste a velocidade entre `0.7×` e `1.3×`;
- use **Rápida (16 passos)** para testar ou **Caprichada (32 passos)** para o resultado final;
- clique em **Gerar com minha voz**;
- acompanhe o cartão da geração: em **Ver logs desta geração** dá para ver se entrou na fila, se o OmniVoice começou ou se houve uma falha;
- quando terminar, o player aparece no histórico.

O worker processa uma síntese por vez. Em CPU pode demorar; CUDA, Intel XPU e Apple MPS são detectados quando `MYVOICE_DEVICE=auto`. Na primeira vez, o download do modelo e o carregamento dos pesos também entram nos logs — aí dá para saber que ele está trabalhando, sem ficar no escuro.

## Configuração do `.env`

| Variável | Padrão | Para que serve |
|---|---|---|
| `DEEPSEEK_API_KEY` | — | Chave usada somente no backend |
| `DEEPSEEK_BASE_URL` | `https://api.deepseek.com` | Endpoint OpenAI-compatible |
| `DEEPSEEK_MODEL` | `deepseek-v4-flash` | Modelo de adaptação regional |
| `OMNIVOICE_MODEL` | `k2-fsa/OmniVoice` | ID ou caminho local do checkpoint |
| `MYVOICE_DEVICE` | `auto` | `auto`, `mps`, `cuda:0`, `xpu` ou `cpu` |
| `MYVOICE_HOST` | `127.0.0.1` | Loopback local (`127.0.0.1`, `localhost` ou `::1`) |
| `MYVOICE_PORT` | `8000` | Porta da aplicação |
| `MYVOICE_DATA_DIR` | `data` | Pasta do SQLite e dos áudios |
| `MYVOICE_MAX_UPLOAD_MB` | `25` | Limite por upload |
| `MYVOICE_TRUSTED_HOSTS` | hosts locais | Hosts aceitos; use seu domínio no Coolify |
| `MYVOICE_FEATURE_AVATAR_VIDEO_ENABLED` | `false` | Monta a feature experimental de avatar |
| `MYVOICE_AVATAR_PROVIDER` | `mock` | `mock` ou `longcat` |
| `MYVOICE_AVATAR_ACCESS_MODE` | `local` | Único modo aceito neste release |
| `MYVOICE_AVATAR_SERVICE_URL` | — | Serviço LongCat interno; HTTPS fora de loopback |
| `MYVOICE_AVATAR_SERVICE_API_KEY` | — | Bearer interno, somente no backend |
| `MYVOICE_AVATAR_RETENTION_DAYS` | `7` | Prazo dos assets de avatar |

No Apple Silicon, rode nativamente para usar MPS. O Docker Desktop não entrega MPS para um container Linux. Numa máquina NVIDIA, use `MYVOICE_DEVICE=cuda:0` se não quiser a detecção automática. O comando local recusa bind em rede; o Dockerfile é a exceção controlada para rodar atrás do proxy do Coolify.

## Publicar no Coolify, com juízo

O repositório já traz um `Dockerfile` multi-stage pronto para o Build Pack **Dockerfile** do Coolify. Ele instala FFmpeg e o extra de inferência, roda sem root, usa `tini`, expõe a porta `8000`, responde ao health check em `/api/health` e mantém o cache do OmniVoice no volume de dados.

1. Crie uma aplicação a partir deste repositório, escolha a branch `main` e selecione o Build Pack **Dockerfile**.
2. Informe a porta `8000` no domínio da aplicação.
3. Em **Environment Variables**, crie estas variáveis somente em runtime:

   ```dotenv
   DEEPSEEK_API_KEY=sua-chave-aqui
   MYVOICE_TRUSTED_HOSTS=voz.seudominio.com
   MYVOICE_DEVICE=cpu
   ```

   Não marque `DEEPSEEK_API_KEY` como variável de build. O Dockerfile usa as wheels CPU-only oficiais do PyTorch para manter a imagem viável em servidor comum, então deixe `MYVOICE_DEVICE=cpu`. Para GPU NVIDIA, use uma imagem própria com as wheels CUDA compatíveis.
4. Em **Persistent Storage**, adicione um volume com destino **`/data`**. Ali ficam SQLite, referências, WAVs e o cache do checkpoint. Sem esse volume, tudo some num redeploy e o modelo baixa de novo.
5. Defina limites de CPU e memória no Coolify antes de publicar. A inferência roda uma por vez, mas o checkpoint é grande; deixe espaço em disco para os 3,27 GB do modelo mais seus áudios.
6. Faça o deploy. A primeira síntese ainda precisa baixar aproximadamente 3,27 GB; os logs da aplicação mostram quando essa etapa começou.

O container começa com `MYVOICE_TRUSTED_HOSTS=*` para o primeiro deploy não quebrar antes de você cadastrar o domínio. Troque pelo domínio real assim que o Coolify entregar a URL. E atenção, meu patrão: este MVP não tem contas de usuário. Antes de deixar o domínio aberto ao mundo, coloque autenticação no proxy ou mantenha a aplicação numa rede privada — voz e áudio são dado sensível.

### Se precisar voltar atrás

No Coolify, selecione o commit anterior na aba de deploys e faça um redeploy. Não apague o armazenamento `/data`: é ele que guarda suas vozes, histórico e cache. Para um backup antes de mexer, pare a aplicação e copie esse volume.

## Onde ficam seus dados

```text
data/
├── myvoice.sqlite3       # perfis, textos, adaptações, jobs, logs e histórico
├── voices/               # referências normalizadas
├── outputs/              # leituras geradas em WAV
└── avatar/
    ├── inputs/           # imagens PNG e áudios WAV normalizados
    └── outputs/          # vídeos MP4 privados
```

O SQLite usa `foreign_keys`, `busy_timeout` e modo WAL. As pastas de dados são criadas com permissão `0700`, e banco, WAVs e `.env` ficam em `0600` no macOS/Linux. Para fazer backup, pare o servidor e copie a pasta `data/` inteira. A chave do DeepSeek fica no `.env`, que já está no `.gitignore` e não entra no repositório.

## API local

| Método | Rota | Ação |
|---|---|---|
| `GET` | `/api/health` | Saúde do servidor e do armazenamento |
| `GET` | `/api/capabilities` | Estados, modelo, dispositivo e limites |
| `POST` | `/api/voices` | Prepara uma voz com multipart |
| `GET` | `/api/voices` | Lista vozes |
| `GET` | `/api/voices/{id}` | Busca uma voz |
| `DELETE` | `/api/voices/{id}` | Exclui voz e arquivos ligados |
| `POST` | `/api/adaptations` | Adapta um texto para um estado |
| `POST` | `/api/syntheses` | Enfileira uma leitura |
| `GET` | `/api/syntheses` | Lista o histórico |
| `GET` | `/api/syntheses/{id}` | Consulta o status |
| `GET` | `/api/syntheses/{id}/logs` | Lista os registros locais da geração |
| `GET` | `/api/syntheses/{id}/audio` | Entrega o WAV pronto |
| `POST` | `/api/avatar-generations` | Valida e enfileira um avatar, quando habilitado |
| `GET` | `/api/avatar-generations` | Lista o histórico de avatar |
| `GET` | `/api/avatar-generations/{id}` | Consulta status e resultado |
| `POST` | `/api/avatar-generations/{id}/cancel` | Solicita cancelamento |
| `POST` | `/api/avatar-generations/{id}/retry` | Repete job falho/cancelado |
| `GET` | `/api/avatar-generations/{id}/video` | Entrega o MP4 pronto e não expirado |

Veja os schemas e teste as rotas em [http://127.0.0.1:8000/docs](http://127.0.0.1:8000/docs).

## Desenvolvimento e testes

```bash
uv sync --extra dev
uv run pytest
uv run ruff check src tests
uv run ruff format --check src tests
```

O fluxo de implementação segue RED → GREEN → REFACTOR: primeiro o teste falha pelo comportamento que falta, depois entra a menor implementação e, por fim, vem a limpeza com a suíte verde.

## Arquitetura, sem munganga

```text
Navegador
   │
   ▼
FastAPI ───────► SQLite (WAL)
   │                │
   │                └── histórico e fila durável
   │
   ├── texto ─────► DeepSeek V4 Flash
   │
   ├── worker único ─► OmniVoice ─► WAV local
   │
   └── fila de avatar ─► AvatarVideoProvider
                          ├── mock ─► MP4 técnico local
                          └── LongCat HTTP ─► serviço GPU isolado
```

É um monólito modular local-first: não precisa de Redis, PostgreSQL nem serviço de armazenamento. A fila usa o SQLite para recuperar trabalhos que ficaram como `processing` se o processo for interrompido.

## Privacidade e uso responsável

- **Fica local:** amostra de voz, transcrição, SQLite, checkpoint e áudios gerados.
- **Vai ao DeepSeek:** estado escolhido e texto enviado para adaptação.
- **Não vai ao DeepSeek:** áudio, perfil de voz, WAV gerado e chave em resposta de API.
- **Avatar com mock:** imagem, áudio normalizado e MP4 ficam no filesystem privado local.
- **Avatar com LongCat:** imagem e áudio vão apenas ao serviço GPU interno configurado; não vão
  para Hugging Face Spaces nem provider externo por padrão.
- o servidor aceita somente loopback local e valida `Host`/`Origin` nas ações que mudam dados;
- este MVP não oferece modo público; se um dia você for expor algo parecido, faça outro deploy com autenticação, HTTPS, rate limiting e isolamento por usuário;
- apague um perfil pela interface quando não precisar mais dele.

## Licenças e avisos de terceiros

Preste atenção aqui antes de uso comercial:

- o código do OmniVoice é publicado sob Apache-2.0;
- o card oficial informa condições próprias para os pesos pré-treinados, incluindo uso não comercial em sua descrição atual;
- o tokenizer de áudio incluído possui a **Boson Higgs Audio 2 Community License**, com obrigações de atribuição e condição adicional para produtos acima do limite de usuários definido por ela;
- o DeepSeek tem termos e cobrança próprios da plataforma.
- o código e os pesos oficiais do LongCat-Video-Avatar 1.5 são MIT; isso não concede direitos
  sobre marcas/patentes e não elimina as obrigações de consentimento, privacidade e segurança.

Confira sempre as versões atuais no [repositório do OmniVoice](https://github.com/k2-fsa/OmniVoice), no [modelo oficial](https://huggingface.co/k2-fsa/OmniVoice), na [licença do tokenizer](https://huggingface.co/k2-fsa/OmniVoice/blob/main/audio_tokenizer/LICENSE), na [documentação do DeepSeek](https://api-docs.deepseek.com/) e no [LongCat-Video oficial](https://github.com/meituan-longcat/LongCat-Video).

## Resolução de aperreios

### `FFmpeg não está instalado`

Instale `ffmpeg`, confirme com `ffmpeg -version` e reinicie o servidor.

### `OmniVoice não está instalado`

```bash
uv sync --extra inference
```

### A primeira síntese parece parada

Abra **Ver logs desta geração** no cartão que está processando. Se aparecer que o OmniVoice começou, ele está na lida; na primeira vez ele pode baixar cerca de 3,27 GB e carregar os pesos, o que leva alguns minutos. O terminal também mostra a barra de download. Depois da primeira vez, o cache deixa as próximas inicializações bem mais ligeiras.

### O sotaque não ficou como esperado

Use uma referência limpa, em português, de alguém que realmente fale com o sotaque desejado. Mantenha 3–10 segundos e uma transcrição exata. A escolha do estado ajusta o texto; quem carrega a prosódia é a voz de referência.

### O DeepSeek não adapta

Confirme `DEEPSEEK_API_KEY`, saldo e acesso a `https://api.deepseek.com`. O restante dos dados locais continua preservado mesmo quando a API externa falha.

---

Feito para valorizar voz de verdade, com controle local e sem transformar o Nordeste em caricatura. Agora bora gravar bonito.
