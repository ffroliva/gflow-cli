<p align="center">
  <a href="https://ffroliva.github.io/gflow-cli/"><img src="https://raw.githubusercontent.com/ffroliva/gflow-cli/develop/docs/assets/social/logo.png" alt="gflow" width="260"></a>
</p>

# gflow (gflow-cli): servidor MCP e CLI para o Google Flow (Veo 3.1, Omni, Nano Banana)

[English](README.md) | [简体中文](README.zh-CN.md) | [Türkçe](README.tr.md) | **Português (Brasil)** | [日本語](README.ja.md)

> **O gflow (`gflow-cli`) é um servidor MCP e uma ferramenta de linha de comando de código aberto que automatiza o [Google Flow](https://labs.google/fx/tools/flow).** Com ele, você gera imagens e vídeos com IA no Google Flow: vídeos com Veo 3.1 e Omni, imagens com Nano Banana, a partir do Claude Code, Claude Desktop, Cursor, Codex, VS Code ou do seu terminal, usando os créditos do Flow da sua própria conta Google. Use o `gflow` como CLI do Google Flow ou como servidor MCP do Veo para o seu agente de IA. Instale pelo PyPI com `uv tool install gflow-cli` (MIT, macOS, Windows e Linux).

> Esta é a tradução em português do Brasil do [README.md](README.md). Em caso de divergência, vale a versão em inglês. Comandos, flags, variáveis de ambiente e saídas do programa ficam em inglês. Encontrou um erro de tradução? Abra uma [issue](https://github.com/ffroliva/gflow-cli/issues) ou um pull request.

## Como executar o instalador

Para abrir o assistente agora, use o [uv](https://docs.astral.sh/uv/getting-started/installation/) na raiz do repositório com a [branch develop](https://github.com/ffroliva/gflow-cli/tree/develop) ativa.

```bash
uv run --frozen gflow setup
```

Se conectar um cliente MCP dessa forma, mantenha o repositório e a pasta `.venv` no mesmo local. Se mover o repositório, recrie o ambiente com `uv sync`, altere o comando do servidor `gflow` no cliente para o novo caminho absoluto de `.venv/bin/gflow` (`.venv\Scripts\gflow.exe` no Windows) e reinicie o cliente. O assistente preserva as entradas existentes.

> **A versão 0.124.0 do PyPI** não inclui `gflow setup`. Em uma instalação nova dessa versão, os scripts abaixo instalam a CLI e terminam com o código 11. Para usar o assistente, execute o comando acima.

Na raiz do repositório, execute o comando do seu sistema.

**Windows · PowerShell** · [install.ps1](https://github.com/ffroliva/gflow-cli/blob/develop/install.ps1)

```powershell
.\install.ps1
```

**macOS / Linux · Bash** · [install.sh](https://github.com/ffroliva/gflow-cli/blob/develop/install.sh)

```bash
bash ./install.sh
```

[![Indexed on TensorBlock MCP Index](https://mcp-index.tensorblock.co/v1/servers/github-ffroliva-gflow-cli-9b16404d/badge.svg)](https://www.tensorblock.co/mcp/servers/github-ffroliva-gflow-cli-9b16404d)

[![PyPI version](https://img.shields.io/pypi/v/gflow-cli.svg)](https://pypi.org/project/gflow-cli/)
[![CI](https://github.com/ffroliva/gflow-cli/actions/workflows/ci.yml/badge.svg)](https://github.com/ffroliva/gflow-cli/actions/workflows/ci.yml)
[![Python versions](https://img.shields.io/pypi/pyversions/gflow-cli.svg)](https://pypi.org/project/gflow-cli/)
[![PyPI downloads](https://static.pepy.tech/badge/gflow-cli/month)](https://pepy.tech/project/gflow-cli)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
[![Status: beta](https://img.shields.io/badge/status-beta-blue.svg)](docs/PROJECT_STATUS.md)
[![Coverage](https://sonarcloud.io/api/project_badges/measure?project=ffroliva_gflow-cli&metric=coverage)](https://sonarcloud.io/component_measures?id=ffroliva_gflow-cli&metric=coverage)
[![OpenSSF Scorecard](https://api.scorecard.dev/projects/github.com/ffroliva/gflow-cli/badge)](https://scorecard.dev/viewer/?uri=github.com/ffroliva/gflow-cli)
[![Listed on mcpservers.org](https://mcpservers.org/badge.svg)](https://mcpservers.org/servers/ffroliva/gflow-cli)

<p align="center">
  <a href="https://trendshift.io/repositories/51593?utm_source=repository-badge&amp;utm_medium=badge&amp;utm_campaign=badge-repository-51593" target="_blank" rel="noopener noreferrer"><img src="https://trendshift.io/api/badge/repositories/51593" alt="ffroliva/gflow-cli on Trendshift" width="250" height="55"/></a>
  <a href="https://trendshift.io/repositories/51593?utm_source=trendshift-badge&amp;utm_medium=badge&amp;utm_campaign=badge-trendshift-51593" target="_blank" rel="noopener noreferrer"><img src="https://trendshift.io/api/badge/trendshift/repositories/51593/daily?language=Python" alt="ffroliva/gflow-cli daily Trendshift rank, Python" width="250" height="55"/></a>
</p>

**Por que ele existe: automação.** O gflow-cli permite que agentes de IA, harnesses e scripts gerem imagens e vídeos na conta do próprio usuário no Google Flow de forma previsível, gastando os créditos que o usuário paga por um caminho correto e rastreável. Para esse público, a interface web do Flow só atrapalha. O navegador é usado apenas onde é estritamente necessário, para gerar o token do reCAPTCHA que cada requisição leva, e roda em modo headless (sem janela visível) por padrão; os formatos de requisição já medidos seguem então para o Flow por HTTP direto. Quais comandos usam navegador, e de que forma, está listado comando a comando em [BROWSER_MODES](docs/BROWSER_MODES.md). As limitações que ainda existem estão em [Arquitetura e limitações atuais](#arquitetura-e-limitações-atuais).

<!-- browser-modes-table -->

Quais comandos abrem um navegador com o padrão `GFLOW_CLI_BROWSER_VISIBILITY=auto` (copiado de [BROWSER_MODES](docs/BROWSER_MODES.md), a fonte única). `headless` roda sem janela; `headed` abre uma janela visível:

**Headless** (HTTP direto; o navegador só gera o token do reCAPTCHA)

| Comando | Modo do navegador na v0.124.0 | Motivo |
|---|---|---|
| `image t2i` | headless | Texto para imagem com `nano2` em uma das cinco proporções clássicas medidas (quantidade de 1 a 4); as nove proporções do menu usam a interface do Flow, ou `nano2-lite` / `nano3` em 9:16, quantidade 1, sem referência; sem `--thinking-level`: os formatos de imagem medidos |
| `image generate` | headless | Resolve para `t2i` ou `i2i`; valem as regras do comando resolvido |
| `image i2i` | headless | Os formatos de referência medidos ([DIRECT_TRANSPORT](docs/DIRECT_TRANSPORT.md)): com `nano2`, uma imagem de referência (no projeto, com ou sem legenda, ou de outro projeto; quantidade de 1 a 4) ou de 2 a 4 imagens distintas com legenda (9:16, quantidade 1; uma do próprio projeto sem arquivo local guardado); com `nano2-lite` / `nano3`, uma imagem de outro projeto (9:16, quantidade 1); ou um personagem salvo passado como `--reference-entity` com o seu `--reference-entity-name` (quantidade de 1 a 4); nenhum deles com `--thinking-level`, e somente nas cinco proporções clássicas medidas |
| `run` | por linha | Cada linha de imagem segue a rota do próprio formato; uma linha com `"ref"` ou com personagem vai pelo caminho da interface, e uma execução com qualquer linha de interface abre com janela do começo ao fim |
| `video t2v` | headless | `--model omni-1.2-flash --duration 4 --resolution 360p`, 9:16 ou 16:9, quantidade 1: a chave de texto para vídeo medida. Sem `--model`, a chave é montada a partir do modelo selecionado nas configurações do Flow da conta, e o comando vai direto quando essa seleção forma uma chave medida |
| `video i2v` | headless | Um quadro inicial **local**, 9:16, o modelo padrão (Veo 3.1 Lite) ou `--model veo-lite`, sem `--duration` / `--resolution`: a chave de imagem para vídeo medida. Um JPEG cuja orientação EXIF é um quarto de volta (uma foto de celular tirada na vertical) vai pelo caminho da interface |
| `video generate` | headless | Resolve para `t2v` / `i2v` / `r2v`; valem as regras do comando resolvido |
| `video upscale` | headless | Um clipe catalogado com ID de workflow e proporção 16:9 ou 9:16, qualquer modelo: 1080p e 720p pela requisição de exportação do Flow (token gerado no navegador), o 720p original e o GIF de 270p lidos sem token. O 4K segue o mesmo caminho por decisão, sem medição (não há conta Ultra; gasta créditos); com `GFLOW_CLI_MAX_CREDITS` definido, ele continua no menu ([#1554](https://github.com/ffroliva/gflow-cli/issues/1554)) |
| `image upscale` | headless | 2K pela requisição de aumento de resolução do Flow, com token gerado no navegador, medido em duas contas, 0 créditos ([#1592](https://github.com/ffroliva/gflow-cli/issues/1592)). Uma conta que recusa o token headless tenta mais uma vez com janela. O 4K segue o mesmo caminho por decisão (sem medição) |
| `image layers` | headless | Divisão em camadas em uma única requisição (`b7qELb`) por HTTP direto no `flow.google.com` com token gerado em modo headless, 0 créditos Veo (com fallback headless na página sob proxy; criar projeto novo abre janela) |
| `image svg` | headless | Geração de SVG em camadas (`NY6MHc`) por HTTP direto no `flow.google.com` com token gerado em modo headless, 0 créditos Veo (com fallback headless na página sob proxy; criar projeto novo abre janela) |
| `video chain` | por clipe | Direto quando todo clipe tem um formato medido; uma sequência com qualquer clipe de interface abre com janela do começo ao fim |
| `serve` | mesmas regras | As ferramentas MCP e o endpoint HTTP roteiam cada requisição exatamente como a CLI; `browser_visibility` é o equivalente por chamada de `--browser-visibility` |
| `mcp run` | mesmas regras | Igual a `serve` |

**Headless** (interface do Flow, medida em modo headless)

| Comando | Modo do navegador | Motivo |
|---|---|---|
| `video extend` | headless no `flow.google.com`; headed no labs.google | Aciona o controle Extend do Flow; uma extensão cobrada em modo headless foi medida ([#1554](https://github.com/ffroliva/gflow-cli/issues/1554)). `GFLOW_CLI_TRANSPORT=ui_automation` mantém em modo headed |
| `media trash` | nenhum ou headless | Enviado sem navegador quando a leitura direta está disponível; caso contrário, a partir de uma página do flow.google.com, medido em modo headless ([#1554](https://github.com/ffroliva/gflow-cli/issues/1554)). Vale também para `media restore`. `GFLOW_CLI_TRANSPORT=ui_automation` mantém em modo headed o fallback pela página |
| `image i2i --ref` | headless com um arquivo local | Um arquivo de referência local em um projeto existente, numa requisição que iria direto depois do upload do arquivo: um arquivo novo é enviado e gerado direto, um arquivo que já está no projeto é anexado pela interface do Flow, ambos a partir de um navegador headless ([#1554](https://github.com/ffroliva/gflow-cli/issues/1554)). Mais arquivos, outra referência, um personagem ou um modelo não medido mantêm com janela |
| `image upload --project` | headless em um projeto existente | O mesmo upload que um arquivo local de `image i2i --ref` faz; segue aquela linha por decisão ([#1200](https://github.com/ffroliva/gflow-cli/issues/1200)). Sem `--project`, o projeto novo é criado na interface do Flow, com janela |
| `video upscale --scale 720p` (menu) | headless no `flow.google.com` | Um clipe que a linha direta não cobre usa o menu de download; 720p e o GIF de 270p medidos em modo headless, 0 créditos ([#1554](https://github.com/ffroliva/gflow-cli/issues/1554)) |
| `video upscale --scale 4k` (menu) | headless no `flow.google.com` (sem medição) | Um clipe que a linha direta não cobre, ou um 4K com limite de créditos. Só no Ultra; gasta créditos no clique; segue o caminho de menu medido por decisão ([#1554](https://github.com/ffroliva/gflow-cli/issues/1554)) |
| `video t2v --max-credits` | headless quando só o limite precisa da interface | Uma chave medida explícita com limite (por exemplo `--model omni-1.2-flash --duration 4 --resolution 360p`) lê o orçamento do Flow em modo headless ([#1554](https://github.com/ffroliva/gflow-cli/issues/1554)) |
| `video r2v --ref` | headless com uma imagem local | Referência para vídeo a partir de exatamente uma imagem local (sem ativo salvo, personagem ou menção `@`, uma saída) roda o compositor do Flow em modo headless; medido em headless contra um controle com janela, e uma execução cobrada em headless foi concluída ([#1554](https://github.com/ffroliva/gflow-cli/issues/1554)) |
| `movie run` | headless para um filme simples | Um manifesto sem personagens e sem cartões de instrução roda cada cena pelo compositor do Flow em modo headless; uma execução cobrada em headless e o e2e foram concluídos ([#1554](https://github.com/ffroliva/gflow-cli/issues/1554)) |

**Headed** (interface do Flow)

| Comando | Modo do navegador na v0.124.0 | Motivo |
|---|---|---|
| `auth login` | headed | Login interativo; precisa de uma tela uma única vez |
| `auth accept-upload-terms` | headed | O dono da conta registra os termos de upload de vídeo do Flow uma vez por perfil, num terminal; a persistência do valor em modo headless não foi medida |
| `auth open` | headed | Sessão interativa do navegador num perfil existente sem fechar automaticamente ([#1788](https://github.com/ffroliva/gflow-cli/issues/1788)) |
| `image batch` | headed | O lote pela interface, que mantém a página montada, aciona o compositor; numa conta atendida pelo flow.google.com, o gflow ainda não consegue acioná-lo (exit 36, [#639](https://github.com/ffroliva/gflow-cli/issues/639)) |
| `image upscale` (menu) | headed | O menu de download roda com o kill switch, com proxy ou quando a requisição direta não pôde ser enviada (o labs.google envia `upsampleImage` a partir de um navegador com janela); o modo headless foi recusado em uma de duas contas, enquanto o modo com janela passou ([#1554](https://github.com/ffroliva/gflow-cli/issues/1554)) |
| `movie run` (with characters or instruction cards) | headed | Personagens e cartões de instrução são configurados na interface do Flow, que não foi medida em modo headless |
| compositor só de agente | o navegador que o próprio comando abrir (sem medição) | Só é reconhecido depois que a página carrega, então roda no navegador que o comando abriu; nenhuma conta disponível recebeu esse compositor ([#799](https://github.com/ffroliva/gflow-cli/issues/799)), então o modo headless nele não foi medido |
| `video r2v` (other shapes) | headed | Duas ou mais referências, um ativo salvo, um personagem ou uma menção `@` não foram medidos em modo headless |
| `video edit` | headed | Numa conta atendida pelo flow.google.com, o driver de edição chega à requisição `jIps6` verificada com o envio abortado: para um clipe existente pelo ID de mídia, com janela num e2e de $0 e em headless num spike de $0; para um clipe local, só com janela no e2e de $0 (2026-12-08, [#1605](https://github.com/ffroliva/gflow-cli/issues/1605)); uma edição cobrada em headless não foi medida |
| `video i2v --end-frame` | headed | Não é um formato medido; uma execução cobrada em headless foi recusada, enquanto com janela foi concluída ([#1554](https://github.com/ffroliva/gflow-cli/issues/1554)) |
| `video upscale --scale 1080p` (menu) | headed | O 1080p de um clipe que a linha direta não cobre usa o menu de download; não foi medido em modo headless |
| `scene create` | headed | As cenas são montadas na interface; recusado em contas atendidas pelo flow.google.com, em headless e em headed |
| `scene show` | headed | Lê a cena na interface; recusado no flow.google.com, como o `scene create` |
| `character create` | headed | A criação de personagem é uma superfície da interface |
| `character list` | headed | Lê os personagens do projeto na interface (também `character show` e `character rm`) |
| `instructions add` | headed | Os cartões de instrução do modo agente são uma superfície da interface (todo subcomando de `instructions`); recusado em contas atendidas pelo flow.google.com, em headless e em headed |
| `project create` | headed | Cria o projeto na interface (também `project rename`); com `GFLOW_CLI_WIRE_WRITES=1` (desligado por padrão), uma criação avulsa envia a requisição de criação do Flow sem navegador ([BROWSER_MODES](docs/BROWSER_MODES.md)) |
| `doctor --composer` | headed | Abre um projeto e lê qual compositor foi renderizado, sem clicar em nada na página do projeto; o `doctor` simples não abre navegador |
| `video t2v --max-credits` (other shapes) | headed | Um vídeo com limite de créditos e formato não medido lê o orçamento do Flow na interface; o vídeo direto não tem orçamento na requisição |

**Sem navegador**

| Comando | Modo do navegador na v0.124.0 | Motivo |
|---|---|---|
| `video assemble` | nenhum | Processamento local com ffmpeg |
| `video seam` | nenhum | Análise local de vídeo |
| `video captions` | nenhum | Processamento local com ffmpeg |
| `image pptx` | nenhum | Conversão local de SVG para PowerPoint |
| `video transcribe` | nenhum | Chama o endpoint de transcrição configurado |
| `voice tts` | nenhum | Chama o serviço de texto para fala configurado |
| `audio narrate` (deprecated) | nenhum | Chama o serviço de texto para fala configurado |
| `audio generate` | nenhum | Chama a geração de efeitos sonoros da ElevenLabs (`ELEVENLABS_API_KEY`); não usa conta nem créditos do Flow |
| `docs` | nenhum | Documentação embutida no pacote |
| `data list` | nenhum | Catálogo local (todo subcomando de `data`, exceto `data sync`) |
| `data sync` | nenhum no flow.google.com; headed no labs.google | Títulos dos projetos, depois legendas e presença, lidos direto no flow.google.com ([#1799](https://github.com/ffroliva/gflow-cli/issues/1799), [#1815](https://github.com/ffroliva/gflow-cli/issues/1815)); no labs.google, lê cada projeto no navegador do perfil |
| `telemetry status` | nenhum | Configurações locais e um envio semanal (todo subcomando de `telemetry`) |
| `update` | nenhum | Executa o instalador |
| `models list` | nenhum | Datas de descontinuação ao vivo, lidas no máximo uma vez por dia pelo perfil padrão (os cookies dele); a tabela estática é o fallback; `--refresh` força uma leitura (também `models show`) |
| `capabilities` | nenhum | Relatório estático de capacidades |
| `request-key` | nenhum | Lê uma linha de comando e os arquivos locais que ela cita |
| `cancel` | nenhum | Fila local de jobs |
| `reconcile` | nenhum | Lê o projeto do job direto no Flow para resolver um job da fila com resultado desconhecido ([#1199](https://github.com/ffroliva/gflow-cli/issues/1199)) |
| `auth renew` | nenhum ou headless | Renova as sessões salvas em modo headless, sem login |
| `credits user` | nenhum ou headless | Lido direto quando a sessão salva é aceita; caso contrário, no navegador do perfil (também `credits list`) |
| `collection list` | nenhum ou headless | Usa a leitura direta quando disponível; caso contrário, uma página headless do flow.google.com. Vale também para `create`, `move`, `rename` e `delete`; criar uma pasta nova (`create`, `move --create-if-missing`) usa a página headless, exceto com `GFLOW_CLI_WIRE_WRITES=1` e a escrita direta disponível |
| `setup` | nenhum, ou headed no login | O diagnóstico não abre janela; escolher o login no Chrome abre uma |
| `video upscale` | nenhum, senão como acima | O GIF de 270p, o 720p original e uma exportação que o Flow já guarda são lidos direto com a sessão salva; o que precisa de token roda em headless, assim como qualquer leitura que falhar ([#1554](https://github.com/ffroliva/gflow-cli/issues/1554)) |

Um envio direto que o Flow recusa como atividade incomum é repetido **uma vez** a partir de um navegador headless novo; uma segunda recusa é final, e uma janela visível só abre quando `--browser-visibility headed` (ou `GFLOW_CLI_BROWSER_VISIBILITY=headed`) está definido. Medido no Windows; macOS e Linux não foram medidos. A regra de rota e as condições que forçam o caminho da interface: [BROWSER_MODES](docs/BROWSER_MODES.md).

<!-- /browser-modes-table -->

Projeto independente, sem vínculo com o Google. Ele funciona na sua própria sessão logada do Flow, então os termos do Google se aplicam à sua conta: leia o [DISCLAIMER](DISCLAIMER.md) e o [ACCOUNT_SAFETY](docs/ACCOUNT_SAFETY.md).

## gflow-cli em resumo

| | |
|---|---|
| **O que é** | Um único pacote Python que é ao mesmo tempo uma CLI (`gflow`) e um servidor MCP (`gflow mcp run`, `gflow serve`) para o Google Flow |
| **Para agentes de IA** | **48 ferramentas MCP**, além de resources e prompts, via stdio e Streamable HTTP; listado no [MCP Registry oficial](https://registry.modelcontextprotocol.io/) como `io.github.ffroliva/gflow-cli` |
| **No terminal** | Mais de 70 comandos com códigos de saída tipados, a maioria com saída `--json`; `gflow --help --json` imprime a árvore inteira para agentes |
| **Modelos de vídeo** | Veo 3.1 Lite e Omni 1.2 Flash (até 15 s, até 7 imagens de referência) |
| **Modelos de imagem** | Nano Banana 2.1, Nano Banana 2 Lite, Nano Banana 3 |
| **Funciona com** | Claude Code (plugin), Claude Desktop, Cursor, VS Code, Codex, qualquer cliente MCP, scripts de shell e CI |
| **Custo** | Gratuito e com licença MIT. Vídeo usa os seus próprios créditos do Flow; imagens não gastam créditos (contam numa cota diária de imagens) |
| **Maturidade** | As versões estão listadas no [changelog](https://github.com/ffroliva/gflow-cli/blob/main/CHANGELOG.md); toda versão desde a v0.54.0 é verificada ao vivo contra o Google Flow real antes de ser publicada |

## O que o gflow-cli faz?

- **Gera vídeos com IA**: texto para vídeo, imagem para vídeo com quadro inicial e final, e referência para vídeo, com Veo 3.1 e Omni (`gflow video t2v | i2v | r2v`, ou `gflow video generate` para escolher o modo por você).
- **Faz vídeos longos**: `gflow video extend --segments N` continua um clipe além do limite de 8 s do Flow com uma emenda contínua, `gflow video chain` encadeia tomadas quadro a quadro, e `gflow scene create` junta clipes no servidor, de graça.
- **Gera imagens com IA**: texto para imagem e imagem para imagem, de 1 a 4 por chamada, 14 proporções (`gflow image t2i | i2i`); as nove opções do menu do Flow só funcionam em contas que recebem esse menu e são recusadas com código de saída 11 nas demais; com um plano pago do Google AI, separa uma imagem em camadas (`gflow image layers`) ou gera um SVG em camadas (`gflow image svg`).
- **Mantém personagens consistentes**: `gflow character create` cria um personagem reutilizável no Flow (rosto, corpo, voz), e os prompts podem mencioná-lo como `@Name`.
- **Aumenta a resolução**: vídeo em 4K onde o Flow oferece para o item, 1080p ou GIF; imagens em 2K, ou 4K no plano Ultra.
- **Roda lotes e pipelines**: execuções em lote via JSON em que uma linha pode partir de uma linha anterior (`gflow run`), filmes com várias cenas a partir de um manifesto (`gflow movie run`) e briefings persistentes do Agent Mode (`gflow instructions`).
- **Reescreve prompts**: `--tool creative-director` e outras duas ferramentas de prompt embutidas (`reverse-engineer`, `storyboard`), ou as suas próprias ([TOOLS](docs/TOOLS.md)).
- **Acompanha gastos e mídias**: o saldo de créditos do Veo (`gflow credits`), um catálogo local de mídias (`gflow data`), uma verificação de saúde (`gflow doctor`), um rascunho de relatório de bug gerado a partir de um pacote local de incidente (`gflow feedback`) e saída para S3, MinIO ou Google Cloud Storage.

Os recursos que estão a caminho são acompanhados na [#1367](https://github.com/ffroliva/gflow-cli/issues/1367).

## Como instalar o gflow-cli no Windows, macOS ou Linux?

Nas versões estáveis que incluem o assistente, instale a CLI do Google Flow com o `uv` e inicie a configuração.

```bash
uv tool install gflow-cli
gflow setup
```

Faça login no Google pelo Chrome e escolha quais assistentes de IA conectar via MCP. Pressione Enter para pular uma etapa. Você pode repetir a configuração quando quiser, sem gastar créditos do Flow.

Se você não tem o uv, procure o arquivo `INSTALL.md` na [versão estável mais recente](https://github.com/ffroliva/gflow-cli/releases/latest). Os comandos para PowerShell e Bash verificam a integridade do script antes de executá-lo. Se o arquivo ou o comando `gflow setup` não estiver disponível, siga as instruções manuais abaixo.

Em CI, `gflow setup --non-interactive` executa apenas o diagnóstico. O código de saída 33 indica que o `gflow doctor` encontrou algo a verificar, como a ausência de um perfil. [Instalação e solução de problemas](https://ffroliva.github.io/gflow-cli/docs/installation/)

## Como conectar o Claude Code, o Cursor ou o Codex ao Google Flow?

Instale o gflow-cli e faça login uma vez; depois registre o servidor MCP no seu cliente.

```bash
uv tool install gflow-cli
gflow auth login --browser chrome
```

| Cliente | Um passo |
|---|---|
| **Claude Code** | `/plugin marketplace add ffroliva/gflow-cli` e depois `/plugin install gflow@gflow-cli` (adiciona o servidor MCP e as skills `gflow-cli` e `video-production`) |
| **Claude Desktop** | `gflow mcp setup --target claude-desktop` |
| **Cursor** | `gflow mcp setup --target cursor` |
| **VS Code** | `gflow mcp setup --target vscode` |
| **Codex** | Skills: a partir de um clone, `codex plugin marketplace add .` e depois `codex plugin add gflow@gflow-cli`; MCP: `gflow mcp setup --target codex` |
| **Qualquer cliente MCP** | comando `uvx`, argumentos `gflow-cli mcp run`; ou `gflow serve` para Streamable HTTP em `/mcp` |
| **Código com o SDK da OpenAI** | `gflow serve` e depois `base_url="http://127.0.0.1:8000/v1"`: `POST /v1/images/generations` e `POST /v1/images/edits` com os modelos de imagem do Flow, respostas `b64_json` e `GET /v1/models` ([docs/MCP.md](docs/MCP.md#openai-compatible-image-endpoint)) |

O plugin do Claude Code vem desativado, porque ativá-lo inicia um servidor que pode gastar os seus créditos do Veo. Para uma garantia absoluta, registre `gflow mcp run --no-spend`, que nunca registra as ferramentas que gastam créditos. Configuração completa: [docs/MCP.md](docs/MCP.md).

## Comece em 60 segundos

**Antes de instalar**, confira se você tem:

- Python 3.12 a 3.14 (o 3.11 ainda funciona, mas está obsoleto; o `uv tool install` baixa para você) e o [`uv`](https://docs.astral.sh/uv/getting-started/installation/);
- Google Chrome (ele gera o token do reCAPTCHA, em modo headless por padrão, e hospeda o login);
- uma tela só para o login inicial e para os comandos que ainda acionam a interface do Flow ([BROWSER_MODES](docs/BROWSER_MODES.md));
- uma conta Google com acesso ao Flow, numa [região onde o Google oferece o Flow](https://support.google.com/flow/answer/16353544).

Se o PyPI, o download do Chromium ou o Google não estiverem acessíveis diretamente, leia antes [Behind a proxy or a package mirror](https://github.com/ffroliva/gflow-cli/blob/develop/docs/USER_GUIDE.md#15-behind-a-proxy-or-a-package-mirror).

Compatível com **macOS** (Apple Silicon e Intel), **Windows** e **Linux** (x86_64). A geração do token em modo headless e o transporte por HTTP direto foram medidos no Windows; macOS e Linux não foram medidos.

```bash
# 1 · Instalação (uv recomendado; também funciona: pip install gflow-cli)
uv tool install gflow-cli
uv tool run --from gflow-cli playwright install chromium     # só uma vez, ~150 MB
# extras opcionais: 'gflow-cli[tts]' para `voice tts` (Edge), 'gflow-cli[chain]' para `video chain`/`assemble`/`captions`, 'gflow-cli[pptx]' para `image pptx`
# depois: `gflow update` se atualiza sozinho (os outros comandos mostram um aviso quando sai uma versão nova)
# Instalou com pip no Windows na 0.99.0 ou anterior? Atualize uma vez à mão primeiro (#1298):
#   feche todos os processos do gflow e rode <venv>\Scripts\python.exe -m pip install --upgrade gflow-cli
#   (mantenha os seus extras na especificação, por exemplo "gflow-cli[patchright]", senão as versões fixadas deles ficam para trás)
#   (instalação com --user: py -3.X -m pip install --user --upgrade gflow-cli; veja https://github.com/ffroliva/gflow-cli/blob/main/docs/USAGE.md#gflow-update)

# 2 · Autenticação (só uma vez, abre uma janela real do Chrome)
# Atrás de um proxy (por exemplo Clash)? Defina antes GFLOW_CLI_BROWSER_PROXY=http://127.0.0.1:7897; espelhos de pacotes e detalhes: docs/USER_GUIDE.md#15-behind-a-proxy-or-a-package-mirror
gflow auth login --browser chrome

# Confira a sessão (não gasta nada)
gflow auth status
gflow credits user          # saldo de créditos do Veo (sem navegador quando a leitura direta está ativa e a sessão salva é aceita; não gasta nada)
gflow capabilities          # o que o gflow consegue acionar aqui: yes/no/partial por capacidade (nenhuma chamada ao Flow)
gflow models list           # modelos de imagem e vídeo, aliases, durações, datas de descontinuação ao vivo ou estáticas (sem navegador, sem gasto)
gflow doctor                # verificação prévia somente leitura; exit 33 significa que achou algo para corrigir, não uma falha
# Todo erro informa se o Flow pode ter cobrado você e o que fazer em seguida: docs/ERRORS.md

# 3 · Geração
gflow image t2i "a hot air balloon over Tokyo at sunrise"
# ou:
gflow video t2v "Slow cinematic push-in on a sunlit forest clearing" --aspect 16:9
# ou crie um personagem reutilizável (referência de rosto + corpo); ele precisa de um ID de projeto:
# `gflow project create` cria um projeto; `gflow project list` mostra os projetos registrados no catálogo local
gflow character create --project <project-id> --name "Aria" --face-prompt "..." --body-prompt "..."
# ou monte um a partir das suas próprias imagens (gratuito; veja docs/USAGE.md, `gflow character create`):
gflow character create --project <project-id> --name "Aria" --image face.png --body-image body.png
```

Os resultados vão para `$GFLOW_CLI_OUTPUT_DIR` (padrão: `gflow-cli` na pasta Downloads da sua plataforma, normalmente `~/Downloads/gflow-cli`), ou você pode enviá-los para S3, MinIO ou Google Cloud Storage com [`GFLOW_CLI_STORAGE_URI`](docs/EXTERNAL_STORAGE.md). Cada comando que precisa de um navegador abre o seu, então comandos separados não compartilham uma sessão aquecida.

Para salvar um resultado num caminho exato, passe `--out-file PATH` (por exemplo `gflow image t2i "..." --out-file hero.png`). Use `-o/--output` para escolher o formato de saída (`json|table|id`). Argumentos de `-o` que não são formatos falham na hora com exit 2, lembrando você de usar `--out-file`. Veja [USAGE](docs/USAGE.md#gflow-image-t2i).

Scripts que tomam decisões pelo código de saída já podem optar pelo núcleo estável (0 ok, 1 erro, 2 uso, 3 autenticação, 130 interrompido) definindo `GFLOW_CLI_EXIT_CODES=2`. Ele vira o padrão numa versão futura. Veja [ERRORS: the stable core](docs/ERRORS.md#exit-codes-the-stable-core-opt-in-in-this-release).

> **Por que `--browser chrome`?** É a única estratégia que marca o perfil como um perfil do Chrome real, que é como as gerações seguintes o abrem. O padrão `auto` escolhe essa estratégia sempre que o Chrome está instalado; veja [docs/AUTHENTICATION.md](docs/AUTHENTICATION.md).

> **Instalando a partir de um checkout local?** O `uv tool install <path>` **ignora o `uv.lock`** e resolve as dependências pelas faixas do `pyproject.toml`, então pode entregar uma versão do Playwright que este projeto nunca testou. O Playwright traz o driver do navegador, e uma versão menor não testada pode travar uma geração sem aviso. Fixe a versão do lock explicitamente:
>
> ```bash
> uv tool install --force --with playwright==1.66.0 .
> ```
>
> A instalação pelo PyPI (`uv tool install gflow-cli`) não é afetada, porque a faixa publicada tem limite superior. Confira o que você tem de fato com `uv tool run --from gflow-cli python -c "import importlib.metadata as m; print(m.version('playwright'))"`.

Para o passo a passo completo de 10 minutos, com solução de problemas e configuração de várias contas, veja **[USER_GUIDE: Journey 1](docs/USER_GUIDE.md#journey-1--first-time-setup-10-minutes)**.

## Quais modelos do Google Flow o gflow-cli suporta?

`gflow models list` imprime a lista completa da versão instalada (incluindo `veo-lite-lp`, um Veo 3.1 Lite de prioridade mais baixa). A coluna `retires on` lê as datas de descontinuação do catálogo de modelos ao vivo do Flow (sem abrir página, com cache de 24 h por perfil; passe `--refresh` para ler de novo) quando há uma sessão salva disponível, e volta para as datas estáticas embutidas sem navegador e sem gasto.

| Tipo | Modelo | Alias | Duração máxima / referências |
|---|---|---|---|
| Vídeo | Omni 1.2 Flash | `omni-1.2` | 15 s, 7 imagens de referência |
| Vídeo | Veo 3.1 Lite | `veo-lite` | 8 s, 3 imagens de referência |
| Imagem | Nano Banana 2.1 | `nano2` | 10 imagens de referência |
| Imagem | Nano Banana 2 Lite | `nano2-lite` | 3 imagens de referência |
| Imagem | Nano Banana 3 | `nano3` | 14 imagens de referência |

O Flow descontinuou Omni 1.1 Flash, Veo 3.1 Fast, Veo 3.1 Quality, Nano Banana Pro e Imagen 4. O gflow recusa esses modelos antes do envio e indica um substituto ([problema conhecido](KNOWN_ISSUES.md#models-flow-has-retired)). O Nano Banana Pro continua disponível com `--provider gemini`.

Vídeo sai em 16:9 e 9:16; imagens em 16:9, 4:3, 1:1, 3:4 e 9:16, além das nove proporções do menu do Flow (8:1, 4:1, 21:9, 3:2, 5:4, 1:8, 1:4, 2:3 e 4:5, no `flow.google.com`). Essas nove proporções são recusadas com código de saída 11 em contas sem esse menu. Quais modelos e durações a sua conta enxerga depende do seu plano do Flow; `gflow capabilities` informa o que esta instalação consegue acionar.

## Como o gflow-cli protege os meus créditos do Flow e a minha conta?

- **Só vídeo gasta créditos.** Gerar imagens não gasta créditos (conta numa cota diária de imagens), e juntar cenas é gratuito.
- **Um servidor que não consegue gastar.** `gflow mcp run --no-spend` nunca registra as ferramentas que gastam créditos, então um agente de IA não tem como chamá-las.
- **Veja o custo antes de gastar em execuções com vários clipes.** `video chain`, `video extend` e `movie run` aceitam `--dry-run` para mostrar o plano sem enviar nada, e `chain` e `extend` pedem confirmação antes de gastar.
- **Nunca cobra duas vezes.** Uma requisição cobrada é enviada uma vez e nunca é repetida automaticamente, e `gflow run --resume` só pula uma linha quando todos os arquivos que ela gravou ainda existem e batem com o catálogo local; as demais são geradas de novo.
- **Todo erro diz se você foi cobrado.** Os erros que o gflow gera trazem `charged: yes | no | maybe` e, em quase todos os casos, um `next_action` (`retry`, `reauth`, `reconcile`, `fix_input`), tanto na saída `--json` da CLI quanto nas respostas MCP ([ERRORS](docs/ERRORS.md)). Uma exceção: o erro de confirmação do `media trash` na CLI não tem `next_action` (o equivalente MCP retorna `fix_input`). Uma chamada que o esquema MCP recusa antes de o gflow rodar recebe o erro do próprio SDK do MCP.
- **Ritmo controlado, sem disfarce.** O gflow espaça os envios, e os comandos que ainda acionam a interface do Flow usam tempos de interação aleatórios. O navegador headless se identifica como `HeadlessChrome`. Ele não faz rotação de IP, não usa proxy a menos que você configure um, e não falsifica fingerprint por padrão ([ACCOUNT_SAFETY](docs/ACCOUNT_SAFETY.md)).
- **Falha de forma explícita.** Quando a interface do Flow muda, a execução para com um código de saída próprio (mudança de seletor é exit 23) em vez de tentar adivinhar.

## Como o gflow-cli se compara a outras ferramentas de automação do Google Flow?

Comparação feita a partir do README de cada projeto em 2026-11-25. "—" significa que aquele README não informa.

| | gflow-cli | [GTAI-1/flow-mcp](https://github.com/GTAI-1/flow-mcp) | [ByteLandTechnology/flow-mcp](https://github.com/ByteLandTechnology/flow-mcp) | [kodelyx/flow-agent](https://github.com/kodelyx/flow-agent) | [swissmarley/gflow-cli](https://github.com/swissmarley/gflow-cli) | [crisng95/flowkit](https://github.com/crisng95/flowkit) |
|---|---|---|---|---|---|---|
| Interfaces | CLI e servidor MCP (48 ferramentas), paridade garantida no CI | Servidor MCP, painel web local | Servidor MCP | CLI, servidor MCP (5 ferramentas), API REST compatível com OpenAI | CLI | Extensão do Chrome, API REST local, dashboards |
| Instalação | `uv tool install gflow-cli` (PyPI) | git clone, build com npm | npm, binários | clone, `pip install -e`, extensão do Chrome descompactada, processo de ponte | npm | git clone, carregar extensão descompactada |
| MCP Registry oficial | Sim | — | — | — | sem MCP | sem MCP |
| MCP via HTTP | Sim (`gflow serve`) | — | — | SSE (segundo o `docs/MCP_GUIDE.md` dele) | sem MCP | sem MCP |
| macOS / Windows / Linux | Os três | macOS, Windows | Os três | — | — | macOS, Linux; Windows via WSL ou Git Bash |
| Licença | MIT | — | MIT | MIT (segundo o README; sem arquivo de licença no repositório) | MIT | MIT |
| Vídeo, imagem, quadros inicial/final, referências | Sim | Sim | Sim | Texto e imagem para vídeo, texto para imagem | Sim | Sim |
| Estender além de 8 s | Sim | Sim | Sim | — | Sim (até 148 s) | — |
| Personagens | Sim | Sim, com edição | Sim, com edição | — | Sim | Sim |
| Aumento de resolução | Vídeo 4K/1080p, imagem 2K/4K | 1080p, 2K | — | — | 2K, 4K | Exportação de imagem 2K/4K; aumento de resolução de vídeo não portado |
| API compatível com OpenAI | Imagens (`POST /v1/images/generations` e `/v1/images/edits` no `gflow serve`); vídeo planejado ([#1365](https://github.com/ffroliva/gflow-cli/issues/1365)) | — | — | Sim | — | — |
| Juntar créditos de várias contas Google | Não (um perfil por chamada; troque com `gflow auth use`) | — | — | Sim | — | — |
| Bloqueio de gastos para agentes (`--no-spend`) | Sim | — | — | — | — | — |
| Campo `charged` em todo erro | Sim | — | — | — | — | — |
| Limite de créditos por chamada | Sim (`--max-credits`, lido do próprio orçamento do Flow) | Sim (`max_credits`) | — | — | — | — |
| Edição de vídeo para vídeo | Sim (`video edit`, flow.google.com; arquivo local com até 5 referências, ou um clipe) | Sim | Sim | — | — | — |
| Áudio de narração | Sim (voice tts: vozes do edge-tts, Gemini ou ElevenLabs) | Sim | — | — | — | Sim |
| Legendas | Sim (`video captions`, exportação `.srt`) | Sim | — | — | — | — |
| Juntar clipes | Sim, no servidor (`scene create`) ou localmente com música e locução (`video assemble`) | Sim, com música e locução | — | — | Sim (cena) | Sim, com música e narração |
| Lote de imagens em massa no modo agente | Planejado ([#1361](https://github.com/ffroliva/gflow-cli/issues/1361)) | Sim | — | — | — | — |
| Painel de controle web | Planejado ([#1364](https://github.com/ffroliva/gflow-cli/issues/1364)) | Sim | — | — | — | Sim |
| Autodescrição legível por máquina | `capabilities`, `--help --json`, `models`, `llms.txt`, skills para agentes | — | — | — | — | Skills para agentes |
| Verificado ao vivo contra o Flow real a cada versão | Sim (desde a v0.54.0) | — | — | — | — | — |

A lista completa de itens planejados está na [#1367](https://github.com/ffroliva/gflow-cli/issues/1367). Correções em qualquer célula são bem-vindas, por issue ou pull request.

## Perguntas frequentes

### O gflow-cli é uma ferramenta oficial do Google?

Não. É um projeto independente, com licença MIT, que aciona a sua própria sessão logada do Google Flow.

### Este é o pacote gflow-cli do npm ou do JSR?

Não. Outros projetos usam esse nome, incluindo pacotes Node.js no npm e no JSR. Este gflow-cli é o pacote Python do PyPI, mantido em [github.com/ffroliva/gflow-cli](https://github.com/ffroliva/gflow-cli) e listado no MCP Registry como `io.github.ffroliva/gflow-cli`.

### Preciso de uma chave de API do Gemini ou do Vertex AI?

Não. Por padrão, o gflow-cli usa o acesso ao Flow e os créditos do Flow da sua conta Google, não a API paga por uso. Opcionalmente, [`image t2i` / `i2i --provider gemini`](docs/USAGE.md#images-through-the-gemini-api) usa a sua própria chave da API do Gemini, cobrada pelo Google.

### Custa alguma coisa?

A ferramenta é gratuita. Gerar vídeo gasta os seus créditos do Flow; gerar imagem não gasta créditos, mas conta numa cota diária de imagens.

### Um agente de IA pode gastar os meus créditos sem perguntar?

Não, se você registrar `gflow mcp run --no-spend`: as ferramentas que gastam créditos nunca são registradas. O plugin do Claude Code também vem desativado.

### Ele roda em modo headless ou num servidor?

Na maior parte, sim. O login precisa de uma tela uma única vez. Depois disso, os formatos de imagem e vídeo medidos geram o token do reCAPTCHA num Chrome headless e vão para o Flow por HTTP direto, sem nenhuma janela visível. Os comandos que ainda acionam a interface do Flow (por exemplo `video edit`, `character create`, `video r2v` com mais de uma referência) abrem uma janela e precisam de uma tela (`video extend`, `media trash`/`restore`, `image i2i` com uma referência local, as exportações de vídeo em 720p e 270p, texto para vídeo com limite de créditos numa chave medida explícita, referência para vídeo a partir de uma imagem local e um `movie run` simples também acionam a interface, mas em modo headless); num servidor Linux, isso significa Xvfb. A lista por comando está em [BROWSER_MODES](docs/BROWSER_MODES.md); macOS, Linux e contas que o Flow atende no labs.google não foram medidos (veja [Arquitetura](#arquitetura-e-limitações-atuais)).

### Funciona com o flow.google.com e também com o labs.google?

Sim. Ele aciona os dois frontends do Flow e escolhe o driver pelo host que o Flow entrega para a sua conta. No flow.google.com, ele suporta texto para vídeo, imagem para vídeo e referência para vídeo a partir de arquivos locais. Também suporta geração de imagens com Nano Banana, uma extensão de um segmento, aumento de resolução de imagem e de vídeo, e personagens por `@Name`. Os recursos que ainda não foram portados continuam usando o driver do labs ([Arquitetura](#arquitetura-e-limitações-atuais)).

### Qual versão do Python?

Python 3.12 a 3.14. O 3.11 está obsoleto e o 3.15 ainda não é compatível. O `uv tool install gflow-cli` cuida disso para você.

### Existe uma API do Google Flow?

O Google não publica uma API pública do Flow. O gflow-cli aciona a sua própria sessão logada do Flow e a expõe como ferramenta de linha de comando, ferramentas MCP e um endpoint de imagens compatível com OpenAI (`gflow serve`: `POST /v1/images/generations`, `/v1/images/edits`, `GET /v1/models`).

### Existe uma CLI do Veo 3?

Sim. `gflow video t2v`, `i2v` e `r2v` geram vídeo com Veo 3.1 pelo terminal, e as mesmas operações existem como ferramentas MCP. Os modelos Omni usam os mesmos comandos.

### Onde o Google Flow está disponível?

O Google lista os países e territórios suportados em [Where you can use Google Flow](https://support.google.com/flow/answer/16353544). O gflow-cli não adiciona acesso regional. Se a sua rede precisa de proxy ou de um mirror de pacotes, veja [Behind a proxy or a package mirror](https://github.com/ffroliva/gflow-cli/blob/develop/docs/USER_GUIDE.md#15-behind-a-proxy-or-a-package-mirror).


## Feito com gflow-cli: um avatar falante

[![Avalyn, um avatar do Google Flow feito com gflow-cli: assista no YouTube](https://img.youtube.com/vi/4In3FZYw5S4/maxresdefault.jpg)](https://youtu.be/4In3FZYw5S4)

Avalyn é um único personagem consistente, falando três frases em três ângulos de câmera. Todas as tomadas foram geradas no Google Flow pelo gflow-cli (Nano Banana 2 para o retrato, Veo Omni 1.2 Flash para as tomadas), sem nenhum clique na interface do Flow: um personagem com voz, três tomadas de referência para vídeo, uma checagem de sincronia labial por tomada e `gflow video assemble` para juntá-las. Os gráficos de TV são uma [composição Remotion](https://github.com/ffroliva/gflow-cli-remotion).

**Faça o seu:** a [receita do vídeo de avatar](docs/AVATAR_VIDEO_RECIPE.md) lista os requisitos, os motores e cada comando, e [`examples/avatar-video/`](examples/avatar-video/) traz os prompts e um script que roda tudo de ponta a ponta (no máximo 48 créditos do Flow). O script verifica a sincronia labial, a menos que `SKIP_QA` esteja definido, e não confere as palavras: assista a cada tomada antes de publicar a montagem.

## Exemplos

Você roda um comando e recebe a saída real do Flow. À esquerda: `gflow image t2i` gerando uma cena fotorrealista na sua biblioteca. À direita: uma transformação quadro a quadro.

![Exemplos do gflow-cli: geração de texto para imagem e uma transformação de quadro antes/depois](https://raw.githubusercontent.com/ffroliva/gflow-cli/main/docs/assets/examples.webp)

## Demonstração

![gflow image t2i roda um único prompt em 9:16, transmite a saída do structlog e grava um PNG no disco](https://raw.githubusercontent.com/ffroliva/gflow-cli/main/docs/assets/example-run.gif)

Uma única chamada `gflow image t2i "..." --aspect 9:16 --model nano2` contra um perfil do Flow já logado. O terminal transmite o JSON do `structlog` da execução e depois lista o PNG gravado. O Chrome abre em modo headless só para gerar o token do reCAPTCHA; a requisição em si vai para o Flow por HTTP direto, então nenhuma janela de navegador se abre.

Reproduza a gravação com [`scripts/record_demo.ps1`](scripts/record_demo.ps1) (Windows, OBS, ffmpeg, gifski). Mais formatos, incluindo a tela dividida lado a lado: **[docs/DEMOS.md](docs/DEMOS.md)**.

## Documentação

[**docs/INDEX.md**](docs/INDEX.md) é o índice principal de navegação. Links rápidos (a documentação está em inglês):

**Dados de uso:** o gflow guarda contadores de uso locais e, depois de um aviso interativo (e de consentimento explícito na UE/EEE), envia totais semanais sem identificador. Veja [o aviso de privacidade](docs/TELEMETRY.md) e [como desativar](docs/TELEMETRY.md#turn-usage-uploads-off-or-on).

| Tema | Leitura |
|---|---|
| 🎯 **Primeiros passos** | [User Guide](docs/USER_GUIDE.md) · [Usage](docs/USAGE.md) · [Configuration](docs/CONFIGURATION.md) |
| **Armazenamento e catálogo** | [External Storage](docs/EXTERNAL_STORAGE.md) · [Data Layer](docs/DATA_LAYER.md) |
| 🎭 **Personagens** | [Characters](docs/CHARACTER.md), personagens reutilizáveis (`gflow character`) |
| 🤖 **Agentes de IA e automação** | [Instructions](docs/INSTRUCTIONS.md) (`gflow instructions`, cartões de briefing persistentes) · [Movie](docs/MOVIE.md) (`gflow movie`, manifestos com várias cenas) · [Tools](docs/TOOLS.md) (`--tool`, reescrita de prompts) · [Servidor MCP](docs/MCP.md) (`gflow mcp run` / `gflow serve`) |
| 🔐 **Autenticação e sessões** | [Authentication](docs/AUTHENTICATION.md) · [Known issues](KNOWN_ISSUES.md) |
| 📣 **Onde instalar** | [Marketplaces](docs/MARKETPLACES.md) (cada canal e o que ele entrega de fato) · [Container](docs/CONTAINER.md) (por que a imagem faz introspecção, mas não gera) |
| 🏗️ **Funcionamento interno** | [Architecture](docs/ARCHITECTURE.md) · [Security](docs/SECURITY.md) · [Aviso sobre dados de uso](docs/TELEMETRY.md) · [Debugging](docs/DEBUGGING.md) |
| 📦 **Versões** | [Changelog](CHANGELOG.md) · [Roadmap](ROADMAP.md) · [Protocolo de release](RELEASE.md) · [Status do projeto](docs/PROJECT_STATUS.md) |
| 🤝 **Como contribuir** | [Contributing](CONTRIBUTING.md) · [Development](docs/DEVELOPMENT.md) · [Fluxo no GitHub](docs/GITHUB.md) |

## Para agentes de IA e LLMs

O gflow-cli traz quatro pontos de entrada para agentes. Escolha o que a sua ferramenta lê primeiro.

| Arquivo | Público | Ferramentas |
|---|---|---|
| [**AGENTS.md**](AGENTS.md) | Especificação universal para agentes de código | Cursor · Codex · Aider · Antigravity · Jules · Devin · Windsurf · Zed · Warp · opencode · Copilot |
| [**CLAUDE.md**](CLAUDE.md) | Memória carregada automaticamente pelo Claude Code | Claude Code |
| [**llms.txt**](llms.txt) | Resumo legível por LLMs (formato llmstxt.org) | Cole no ChatGPT, Claude ou Gemini para apresentar o projeto ao modelo |
| [`skills/gflow-cli/SKILL.md`](skills/gflow-cli/SKILL.md) | Skill do Claude Code | Crie um symlink em `~/.claude/skills/` |

Um agente também pode ler a árvore inteira de comandos pela própria CLI: `gflow --help --json`. Uma vez por sessão, ele deve ler `gflow docs overview` (o servidor MCP envia o mesmo briefing como instruções de inicialização); clientes MCP leem cada página publicada (ou seções `##` individuais) como os resources `gflow://docs`, `gflow://docs/{topic}` e `gflow://docs/{topic}/{section}`, e o membro `docs` de cada erro indica o tópico a ler em seguida.

Para conectar um cliente MCP, veja [Como conectar o Claude Code, o Cursor ou o Codex ao Google Flow?](#como-conectar-o-claude-code-o-cursor-ou-o-codex-ao-google-flow)

Apresente o projeto a qualquer agente com uma linha. Cole isto no agente da sua preferência:

> *"Read [AGENTS.md](https://github.com/ffroliva/gflow-cli/blob/main/AGENTS.md) and [docs/INDEX.md](https://github.com/ffroliva/gflow-cli/blob/main/docs/INDEX.md), then help me with my Flow batch."*

## Arquitetura e limitações atuais

```text
gflow CLI / MCP server
   ├─ measured shapes ─→ headless Chrome mints the reCAPTCHA token ─→ direct HTTP ─→ Flow
   └─ other surfaces  ─→ headed Chrome drives Flow's interface (ui_automation)    ─→ Flow
```

**Transporte atual.** Para os formatos de requisição já medidos, o gflow-cli abre o Chrome em modo headless só para gerar o token do reCAPTCHA e envia a requisição ao Flow por HTTP direto: texto para imagem, imagem para imagem com um formato de referência de imagem medido ou um personagem salvo, as linhas de imagem do `gflow run` sem referência, texto para vídeo com configurações medidas, imagem para vídeo a partir de um quadro inicial local, o aumento de resolução de vídeo para 1080p e o aumento de resolução de imagem para 2K. `gflow serve` e `gflow mcp run` seguem as mesmas regras. O Flow recusa alguns envios como atividade incomum sem cobrá-los; uma recusa dessas é repetida uma vez, a partir de um processo novo de navegador headless (com janela, no caso de aumento de resolução de imagem com `auto`). `GFLOW_CLI_BROWSER_VISIBILITY` (`auto`, `headless`, `headed`; padrão `auto`) ou `--browser-visibility headed` mostra a janela. A lista por comando está em [BROWSER_MODES](docs/BROWSER_MODES.md); a evidência é o [spike de vídeo direto e geração headless do token](https://github.com/ffroliva/gflow-cli/blob/main/docs/superpowers/spikes/2026-11-27-direct-video-and-headless-mint.md) ([#1371](https://github.com/ffroliva/gflow-cli/issues/1371)). Como o produto funcionava antes da v0.108.0 está registrado uma única vez, em [ARCHITECTURE § Before v0.108.0](docs/ARCHITECTURE.md#before-v01080-a-headed-browser-for-generation).

**Dois frontends do Flow:** o Google está migrando contas do `labs.google` para o `flow.google.com` ([#639](https://github.com/ffroliva/gflow-cli/issues/639)). É o mesmo produto, com outro kit de componentes de interface e outro protocolo de comunicação (`batchexecute` em vez de `aisandbox-pa`). O driver migrado cobre:

- texto para vídeo, imagem para vídeo a partir de quadros inicial/final locais ou de UUIDs de imagens com legenda catalogadas no mesmo `--project`, e referência para vídeo a partir de arquivos locais;
- texto para imagem e imagem para imagem a partir de arquivos locais;
- um `video extend` de um segmento.

A geração de imagens suporta Nano Banana 2.1 (`nano2`, [#958](https://github.com/ffroliva/gflow-cli/issues/958)), 2 Lite e 3 (`nano3`, [#1922](https://github.com/ffroliva/gflow-cli/issues/1922)). Ela suporta as cinco proporções medidas nesse host (16:9, 4:3, 1:1, 3:4, 9:16) e quantidades de 1 a 4. Um projeto existente é obrigatório na fronteira do transporte. As imagens podem marcar um personagem por `@Name`. Referência para vídeo aceita um personagem nomeado com `--reference-entity` e `--reference-entity-name` ([#723](https://github.com/ffroliva/gflow-cli/issues/723)). Uma conta que recebe o compositor **só de agente** ([#799](https://github.com/ffroliva/gflow-cli/issues/799)) tem apenas texto para imagem e texto para vídeo. Um `--ref <uuid>` de imagem ([#995](https://github.com/ffroliva/gflow-cli/issues/995)) ou um `--initial-frame` / `--end-frame <uuid>` do `video i2v` ([#1542](https://github.com/ffroliva/gflow-cli/issues/1542); legenda opcional desde a #2280) é vinculado diretamente, sem upload, quando o catálogo o registra no mesmo `--project` com uma legenda do Flow guardada. Os `--ref <uuid>` de imagem de outro projeto, ou que o gflow nunca catalogou, só podem ser enviados pelo ID via HTTP direto nas cinco proporções clássicas medidas: até 4 com o modelo padrão `nano2` (com legenda, 9:16 e quantidade 1 quando há vários), de 2 a 5 com `nano3` (com legenda, 3:4 e quantidade 1), ou um com `nano2-lite` ou `nano3` em 9:16 e quantidade 1, sem `--thinking-level` ([#933](https://github.com/ffroliva/gflow-cli/issues/933), [#1906](https://github.com/ffroliva/gflow-cli/issues/1906), [#1922](https://github.com/ffroliva/gflow-cli/issues/1922)). O menu de proporções também oferece nove opções adicionais (8:1, 4:1, 21:9, 3:2, 5:4, 1:8, 1:4, 2:3 e 4:5; [#1967](https://github.com/ffroliva/gflow-cli/issues/1967)); contas sem esse menu recusam essas proporções com código de saída 11.

Estes continuam no driver do labs até serem portados: outras referências de mídia por UUID, um ID de entidade sem nome, instruções e o resto da matriz (`GFLOW_CLI_FLOW_HOST`, veja [CONFIGURATION](docs/CONFIGURATION.md#gflow_cli_flow_host)).

**Limitações que ainda existem.**

- O `auth login` inicial é interativo e precisa de uma tela.
- Referência para vídeo além de uma imagem local, `video edit`, imagem para vídeo com quadro final, aumentos de resolução para 1080p de clipes que a rota direta não cobre, `scene create`, `character create`, `instructions`, `movie run` com personagens ou cartões de instrução, e qualquer outra execução de vídeo com limite de créditos (`--max-credits`, `max_credits` no MCP) que não seja texto para vídeo de uma chave medida explícita ainda acionam a interface do Flow num navegador com janela; `video extend` no flow.google.com aciona a interface em modo headless, `media trash`/`restore` rodam sem navegador ou num navegador headless, imagem para imagem a partir de um arquivo `--ref` local num projeto existente roda em headless quando a requisição iria direto, referência para vídeo a partir de uma imagem local e um `movie run` simples rodam em headless, e os aumentos de resolução de vídeo para 720p, GIF e 4K (sem medição) rodam em headless. Cada superfície da interface foi medida em headless na [#1554](https://github.com/ffroliva/gflow-cli/issues/1554); a evidência das que continuam com janela está em [BROWSER_MODES](docs/BROWSER_MODES.md).
- Formatos de requisição que não foram medidos voltam para o caminho da interface.
- A geração headless do token foi medida apenas no Windows, em contas atendidas pelo flow.google.com. macOS, Linux e contas que o Flow atende no labs.google não foram medidos.
- O navegador headless se identifica como `HeadlessChrome`. Isso não é uma técnica de camuflagem, e o Google pode passar a tratá-lo de outra forma no futuro.

## Status do projeto

**Beta.** Estes recursos rodam de ponta a ponta em `ui_automation`:

- imagens: t2i, i2i, upload, aumento de resolução e lote;
- vídeo: t2v, i2v, r2v, chain, extend e aumento de resolução;
- `image generate` e `video generate`, que escolhem o modo a partir das entradas;
- um seletor com seis modelos de vídeo (Veo 3.1 e Omni), além de `--duration` e `--count`.

Além das gerações avulsas:

- `gflow movie` renderiza manifestos com várias cenas;
- `gflow instructions` gerencia cartões de briefing persistentes do Agent Mode (sem gastar créditos);
- `gflow character` cuida de personagens reutilizáveis;
- `gflow scene` junta clipes no servidor sem gastar créditos;
- `--tool` aplica ferramentas de reescrita de prompts.

Um servidor MCP (`gflow mcp run` para stdio, `gflow serve` para Streamable HTTP) expõe a superfície principal para agentes de IA. Um contrato de paridade CLI↔MCP garantido no CI mantém as duas superfícies alinhadas.

O histórico completo de marcos está no [CHANGELOG.md](CHANGELOG.md). Para onde o projeto vai: [ROADMAP.md](ROADMAP.md).

## Apoie o gflow-cli

O gflow-cli é mantido por uma única pessoa. Toda versão é verificada contra o Google Flow real, o que gasta créditos de IA de verdade. O patrocínio paga essa verificação.

[![Sponsor $5 one-time](https://img.shields.io/badge/☕_sponsor-$5_one--time-ea4aaa?logo=githubsponsors&logoColor=white)](https://github.com/sponsors/ffroliva/sponsorships?frequency=one-time&amount=5)
[![Sponsor $5 a month](https://img.shields.io/badge/💖_sponsor-$5_a_month-ea4aaa?logo=githubsponsors&logoColor=white)](https://github.com/sponsors/ffroliva/sponsorships?frequency=monthly&amount=5)

Usa o gflow-cli no trabalho ou quer alcançar os usuários dele? Empresas podem patrocinar um banner em destaque ou uma linha de patrocinador aqui, cada um com link rastreado. Detalhes: [docs/SPONSORS.md](docs/SPONSORS.md).

Corrigiu o gflow-cli no seu fork? [Abra uma issue](https://github.com/ffroliva/gflow-cli/issues) ou um pull request: uma correção que entra no projeto principal ajuda todo mundo.

### Hall da fama

A lista atualizada de patrocinadores fica no [README em inglês](README.md#hall-of-fame) e em [docs/SPONSORS.md](docs/SPONSORS.md). Todo patrocinador público aparece lá. <a href="https://github.com/sponsors/ffroliva/sponsorships?frequency=one-time&amp;amount=5">Quer entrar na lista?</a>

## Licença e aspectos legais

[Licença MIT](LICENSE) © 2026 Flavio Oliva (`ffroliva`). A licença MIT cobre apenas o código do `gflow-cli`. Ela não concede nenhum direito sobre o Flow, sobre o que os modelos Veo geram nem sobre qualquer serviço do Google. Os termos do próprio Google (Labs Additional Terms e os termos de assinatura de cada plano) regem as suas gerações. Veja o [DISCLAIMER](DISCLAIMER.md).

## Agradecimentos

- [`edge-tts`](https://github.com/rany2/edge-tts), inspiração de design para SDKs da comunidade para APIs de nuvem privadas.
- [`googleapis/python-genai`](https://github.com/googleapis/python-genai), o SDK oficial do Veo, que uma versão futura de provedor pode usar como alias.
- [Keysight, *Google Labs – Flow AI with Veo3: A Network Traffic Analysis*](https://www.keysight.com/blogs/en/tech/nwvs/2025/08/04/google-flow-ai-har-analysis), uma captura independente que ajudou a validar os padrões de rota.

---

## Estatísticas

[![GitHub stars](https://img.shields.io/github/stars/ffroliva/gflow-cli?style=social&cacheSeconds=3600)](https://github.com/ffroliva/gflow-cli/stargazers)
[![GitHub forks](https://img.shields.io/github/forks/ffroliva/gflow-cli?style=social&cacheSeconds=3600)](https://github.com/ffroliva/gflow-cli/network/members)
[![GitHub watchers](https://img.shields.io/github/watchers/ffroliva/gflow-cli?style=social&cacheSeconds=3600)](https://github.com/ffroliva/gflow-cli/watchers)
[![GitHub issues](https://img.shields.io/github/issues/ffroliva/gflow-cli?cacheSeconds=3600)](https://github.com/ffroliva/gflow-cli/issues)
[![GitHub pull requests](https://img.shields.io/github/issues-pr/ffroliva/gflow-cli?cacheSeconds=3600)](https://github.com/ffroliva/gflow-cli/pulls)
[![GitHub last commit](https://img.shields.io/github/last-commit/ffroliva/gflow-cli?cacheSeconds=3600)](https://github.com/ffroliva/gflow-cli/commits/main)
[![GitHub repo size](https://img.shields.io/github/repo-size/ffroliva/gflow-cli?cacheSeconds=3600)](https://github.com/ffroliva/gflow-cli)
[![PyPI downloads](https://static.pepy.tech/badge/gflow-cli/month)](https://pepy.tech/project/gflow-cli)

### Qualidade do projeto

[![Quality Gate Status](https://sonarcloud.io/api/project_badges/measure?project=ffroliva_gflow-cli&metric=alert_status)](https://sonarcloud.io/summary/new_code?id=ffroliva_gflow-cli)
[![Release](https://github.com/ffroliva/gflow-cli/actions/workflows/release.yml/badge.svg)](https://github.com/ffroliva/gflow-cli/actions/workflows/release.yml)
[![Type checked: pyright](https://img.shields.io/badge/type%20checked-pyright-blue.svg)](https://github.com/microsoft/pyright)
[![Code style: ruff](https://img.shields.io/badge/code%20style-ruff-000000.svg)](https://github.com/astral-sh/ruff)
[![Tests: TDD](https://img.shields.io/badge/tests-TDD-brightgreen.svg)](CONTRIBUTING.md)
[![Platforms: macOS · Windows · Linux](https://img.shields.io/badge/platforms-macOS%20%C2%B7%20Windows%20%C2%B7%20Linux-lightgrey.svg)](docs/CONFIGURATION.md)
[![Ask DeepWiki](https://img.shields.io/badge/Ask-DeepWiki-1f6feb.svg)](https://deepwiki.com/ffroliva/gflow-cli)

### Histórico de estrelas

O gráfico de estrelas fica no [README em inglês](README.md#star-history), o único que o monitoramento do token do gráfico verifica.

Se o `gflow-cli` economiza o seu tempo, deixe uma ⭐ no repositório. É o jeito mais barato de apoiar o projeto.
