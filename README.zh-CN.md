<p align="center">
  <a href="https://ffroliva.github.io/gflow-cli/"><img src="https://raw.githubusercontent.com/ffroliva/gflow-cli/develop/docs/assets/social/logo.png" alt="gflow" width="260"></a>
</p>

# gflow (gflow-cli)：Google Flow 的 MCP 服务器和命令行工具（Veo 3.1、Omni、Nano Banana）

[English](README.md) | **简体中文** | [Türkçe](README.tr.md) | [Português (Brasil)](README.pt-BR.md) | [日本語](README.ja.md)

> **gflow（`gflow-cli`）是一个开源的 MCP 服务器和命令行工具，用于自动化 [Google Flow](https://labs.google/fx/tools/flow)。** 它可以在 Claude Code、Claude Desktop、Cursor、Codex、VS Code 或终端中生成 Veo 3.1 和 Omni 视频，以及 Nano Banana 图片，费用计入你自己 Google 账号的 Flow 积分。可作为 Google Flow 命令行工具或 Veo MCP 服务器使用。通过 PyPI 安装：`uv tool install gflow-cli`（MIT 许可，支持 macOS、Windows 和 Linux）。

> 本文是 [README.md](README.md) 的中文翻译，内容以英文版为准；省略了部分状态徽章、统计数据、赞助者名单和 Star 历史，完整内容见英文版。命令、参数和程序输出保持英文。如发现翻译不准确，欢迎提交 [issue](https://github.com/ffroliva/gflow-cli/issues) 或 pull request。

## 运行安装脚本

在本地 [develop 分支](https://github.com/ffroliva/gflow-cli/tree/develop)的仓库根目录中，使用 [uv](https://docs.astral.sh/uv/getting-started/installation/) 运行以下命令即可启动设置向导。

```bash
uv run --frozen gflow setup
```

如果通过此方式连接 MCP 客户端，请保留仓库和 `.venv` 的原有位置。移动仓库后，请用 `uv sync` 重建环境，将客户端中 `gflow` 服务器的启动命令改为 `.venv/bin/gflow`（Windows 上为 `.venv\Scripts\gflow.exe`）的新绝对路径，然后重启客户端。重新运行向导不会覆盖已有配置。

> **PyPI 上的 v0.124.0** 不包含 `gflow setup`。首次安装此版本时，以下脚本会先安装 CLI，然后以退出码 11 结束。如需使用设置向导，请运行上方的命令。

在仓库根目录中，运行适用于你操作系统的命令。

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

<p align="center">
  <a href="https://trendshift.io/repositories/51593?utm_source=repository-badge&amp;utm_medium=badge&amp;utm_campaign=badge-repository-51593" target="_blank" rel="noopener noreferrer"><img src="https://trendshift.io/api/badge/repositories/51593" alt="ffroliva/gflow-cli on Trendshift" width="250" height="55"/></a>
  <a href="https://trendshift.io/repositories/51593?utm_source=trendshift-badge&amp;utm_medium=badge&amp;utm_campaign=badge-trendshift-51593" target="_blank" rel="noopener noreferrer"><img src="https://trendshift.io/api/badge/trendshift/repositories/51593/daily?language=Python" alt="ffroliva/gflow-cli daily Trendshift rank, Python" width="250" height="55"/></a>
</p>

**存在的目的：自动化。** gflow-cli 让 Agent、自动化框架和脚本在用户自己的 Google Flow 账号上生成图片和视频，结果可预期，并沿着正确、可追溯的路径花费用户付费购买的积分。对这些用户而言，Flow 的网页界面只是干扰。浏览器只在绝对必要时使用，即生成每个请求所需的 reCAPTCHA 令牌，并且默认以无头（headless）模式运行；已测量的请求形态随后通过直接 HTTP 发送给 Flow。哪些命令使用浏览器、以何种方式使用，按命令列在 [BROWSER_MODES](docs/BROWSER_MODES.md) 中。其余限制见[架构与当前限制](#架构与当前限制)。

<!-- browser-modes-table -->

在默认的 `GFLOW_CLI_BROWSER_VISIBILITY=auto` 下，哪些命令会打开浏览器（摘自唯一来源 [BROWSER_MODES](docs/BROWSER_MODES.md)）：

**无头**（直接 HTTP；浏览器只生成 reCAPTCHA 令牌）

| 命令 | v0.124.0 中的浏览器模式 | 原因 |
|---|---|---|
| `image t2i` | headless | 使用 `nano2` 在五种经典实测比例之一进行文生图（数量 1-4），或 9:16、数量 1、无参考图的 `nano2-lite` / `nano3`，均不带 `--thinking-level`：已测量的图片请求形态（九种额外菜单比例通过有头的 Flow 界面处理） |
| `image generate` | headless | 解析为 `t2i` 或 `i2i`；解析后的命令适用相同规则 |
| `image i2i` | headless | 已测量的参考图形态（[DIRECT_TRANSPORT](docs/DIRECT_TRANSPORT.md)）：使用 `nano2` 时，一张参考图（项目内，有无说明均可，或来自其他项目；数量 1-4），或 2 到 4 张不同的带说明参考图（9:16，数量 1；项目内的参考图须未保留本地文件）；使用 `nano2-lite` / `nano3` 时，一张来自其他项目的图片（9:16，数量 1）；或通过 `--reference-entity` 及其 `--reference-entity-name` 传入一个已保存的角色（数量 1-4）；均不可带 `--thinking-level`，且仅限五种实测比例 |
| `run` | per row | 每个图片行按自身形态选择路径；带 `"ref"` 或角色的行走 UI 路径，只要有一行走 UI，整次运行都以有头模式启动 |
| `video t2v` | headless | `--model omni-1.2-flash --duration 4 --resolution 360p`，9:16 或 16:9，数量 1：已测量的文生视频键。未指定 `--model` 时，键由账号 Flow 设置中选中的模型构成；若该选择构成已测量的键，命令走直接路径 |
| `video i2v` | headless | **本地**起始帧，9:16，默认模型（Veo 3.1 Lite）或 `--model veo-lite`，不带 `--duration` / `--resolution`：已测量的图生视频键。EXIF 方向为四分之一圈旋转的 JPEG（竖拍的手机照片）走 UI 路径 |
| `video generate` | headless | 解析为 `t2v` / `i2v` / `r2v`；适用解析后命令的规则 |
| `video upscale` | headless | 本地媒体库中有 workflow id 且为 16:9 或 9:16 的片段，任意模型：1080p 和 720p 通过 Flow 的导出请求（令牌在浏览器中生成），720p 原片和 270p GIF 无需令牌直接读取。4K 按决定走同一路径，未测量（没有 Ultra 账号；消耗积分）；设置 `GFLOW_CLI_MAX_CREDITS` 时仍走菜单（[#1554](https://github.com/ffroliva/gflow-cli/issues/1554)） |
| `image upscale` | headless | 2K 通过 Flow 的放大请求完成，令牌在浏览器中生成；已在两个账户上测量，0 积分（[#1592](https://github.com/ffroliva/gflow-cli/issues/1592)）。拒绝无头令牌的账户会以有头模式重试一次。4K 按决定走同一路径（未测量） |
| `image layers` | headless | 在 `flow.google.com` 上通过直接 HTTP（无头浏览器生成令牌）单次请求拆分图层（`b7qELb`），0 Veo 积分；配置代理时走页面内无头上下文，自动新建项目时为有头 |
| `image svg` | headless | 在 `flow.google.com` 上通过直接 HTTP（无头浏览器生成令牌）单次请求生成分层 SVG（`NY6MHc`），0 Veo 积分；配置代理时走页面内无头上下文，自动新建项目时为有头 |
| `video chain` | per clip | 每个片段都是已测量形态时走直接路径；只要有一个片段走 UI，整条链都以有头模式启动 |
| `serve` | same rules | MCP 工具和 HTTP 端点与 CLI 完全相同地为每个请求选择路径；`browser_visibility` 是 `--browser-visibility` 的单次调用对应参数 |
| `mcp run` | same rules | 同 `serve` |

**无头**（Flow 的界面，已按无头测量）

| 命令 | 浏览器模式 | 原因 |
|---|---|---|
| `video extend` | 在 `flow.google.com` 上为 headless；labs.google 上为 headed | 驱动 Flow 的扩展控件；已测量一次计费的无头扩展（[#1554](https://github.com/ffroliva/gflow-cli/issues/1554)）。`GFLOW_CLI_TRANSPORT=ui_automation` 保持有头 |
| `media trash` | 无浏览器或 headless | 直接读取可用时不使用浏览器发送；否则从 flow.google.com 页面发送，已测量可无头运行（[#1554](https://github.com/ffroliva/gflow-cli/issues/1554)）。`media restore` 同样。`GFLOW_CLI_TRANSPORT=ui_automation` 使页面回退保持有头 |
| `image i2i --ref` | 单个本地文件为 headless | 在已有项目中仅使用一个本地参考文件、且文件上传后的请求可直接发送时：新文件直接上传并生成，项目中已有的文件通过 Flow 的 UI 附加，两者均在无头浏览器中运行（[#1554](https://github.com/ffroliva/gflow-cli/issues/1554)）。多个文件、其他参考、角色或未测量的模型则保持有头 |
| `image upload --project` | 上传到已有项目时为 headless | 与本地 `image i2i --ref` 文件相同的上传方式，按决定沿用该行（[#1200](https://github.com/ffroliva/gflow-cli/issues/1200)）。不带 `--project` 时，新项目通过 Flow 的 UI 创建，以 headed 运行 |
| `video upscale --scale 720p` (menu) | 在 `flow.google.com` 上为 headless | 直连行未覆盖的片段驱动下载菜单；720p 和 270p GIF 已测量可无头运行，0 积分（[#1554](https://github.com/ffroliva/gflow-cli/issues/1554)） |
| `video upscale --scale 4k` (menu) | 在 `flow.google.com` 上为 headless（未测量） | 直连行未覆盖的片段或设置了积分上限的 4K。仅 Ultra；按决定沿用已测量的菜单路径（[#1554](https://github.com/ffroliva/gflow-cli/issues/1554)） |
| `video t2v --max-credits` | 仅因积分上限需要 UI 时为 headless | 显式指定的已测量形态（例如 `--model omni-1.2-flash --duration 4 --resolution 360p`）加上积分上限时，以无头方式读取 Flow 报价（[#1554](https://github.com/ffroliva/gflow-cli/issues/1554)） |
| `video r2v --ref` | 仅一张本地图片时为 headless | 仅用一张本地图片（无已存素材、角色或 `@` 提及，输出 1 个）的参考图生视频在无头浏览器中驱动 Flow 编辑器；已对照有头模式测量，一次计费的无头运行已完成（[#1554](https://github.com/ffroliva/gflow-cli/issues/1554)） |
| `movie run` | 普通影片时为 headless | 不含角色和指令卡的清单在无头浏览器中通过 Flow 编辑器生成每个场景；一次计费的无头运行和 e2e 均已完成（[#1554](https://github.com/ffroliva/gflow-cli/issues/1554)） |

**有头**（Flow 的界面）

| 命令 | v0.124.0 中的浏览器模式 | 原因 |
|---|---|---|
| `auth login` | headed | 交互式登录；需要一次图形界面 |
| `auth accept-upload-terms` | headed | 账户所有者在终端中为每个配置文件记录一次 Flow 的视频上传条款；无头模式下该值能否保留尚未测量 |
| `auth open` | headed | 以交互方式打开已有配置文件的浏览器且不自动关闭（[#1788](https://github.com/ffroliva/gflow-cli/issues/1788)） |
| `image batch` | headed | 常驻的 UI 批处理驱动编辑器；在 flow.google.com 账户上 gflow 暂时无法驱动（exit 36，[#639](https://github.com/ffroliva/gflow-cli/issues/639)） |
| `image upscale` (menu) | headed | 在启用回退开关（`GFLOW_CLI_TRANSPORT=ui_automation`）、使用代理或直连请求未能发送时运行下载菜单（labs.google 改为从有头浏览器发送 `upsampleImage`）；在两个账户之一上，无头运行被拒而有头运行通过（[#1554](https://github.com/ffroliva/gflow-cli/issues/1554)） |
| `movie run` (with characters or instruction cards) | headed | 角色和指令卡需在 Flow 界面中设置，尚未在无头模式下测量 |
| agent-only composer | 沿用命令自身的启动方式（未测量） | 仅在页面加载后才能识别，因此沿用命令启动的浏览器；没有可用账号被分配到它（[#799](https://github.com/ffroliva/gflow-cli/issues/799)），因此无头模式尚未测量 |
| `video r2v` (other shapes) | headed | 两张及以上参考图、已存素材、角色或 `@` 提及尚未在无头模式下测量 |
| `video edit` | headed | 在 flow.google.com 账户上，编辑驱动程序会到达已校验的 `jIps6` 请求（提交被中止）：按媒体 ID 编辑已有片段时，在 $0 e2e 中以有头模式、在 $0 spike 中以无头模式验证；本地片段仅在 $0 e2e 中以有头模式验证（2026-12-08，[#1605](https://github.com/ffroliva/gflow-cli/issues/1605)）；计费的无头编辑尚未测量 |
| `video i2v --end-frame` | headed | 不是已测量的形态；一次计费的无头运行被拒绝，而有头运行完成（[#1554](https://github.com/ffroliva/gflow-cli/issues/1554)） |
| `video upscale --scale 1080p` (menu) | headed | 直连行未覆盖的片段的 1080p 驱动下载菜单；未测量无头运行 |
| `scene create` | headed | 场景在 UI 中构建；在 flow.google.com 账号上无论无头还是有头均被拒绝 |
| `scene show` | headed | 在 UI 中读取场景；同 `scene create`，在 flow.google.com 上被拒绝 |
| `character create` | headed | 角色创建是 UI 界面 |
| `character list` | headed | 在 UI 中读取项目的角色（`character show` 和 `character rm` 同样） |
| `instructions add` | headed | Agent 模式指令卡是 UI 界面（所有 `instructions` 子命令）；在 flow.google.com 账号上无论无头还是有头均被拒绝 |
| `project create` | headed | 在 UI 中创建项目（`project rename` 同样）；设置 `GFLOW_CLI_WIRE_WRITES=1`（默认关闭）时，单独创建项目会不启动浏览器直接发送 Flow 的创建请求（[BROWSER_MODES](docs/BROWSER_MODES.md)） |
| `doctor --composer` | headed | 打开一个项目并读取渲染的编辑器类型，不点击项目页面上的任何内容；普通 `doctor` 不打开浏览器 |
| `video t2v --max-credits` (other shapes) | headed | 未测量形态的积分上限视频在 UI 中读取 Flow 的报价；直连视频没有线上报价 |

**不使用浏览器**

| 命令 | v0.124.0 中的浏览器模式 | 原因 |
|---|---|---|
| `video assemble` | none | 本地 ffmpeg 处理 |
| `video seam` | none | 本地视频分析 |
| `video captions` | none | 本地 ffmpeg 处理 |
| `image pptx` | none | 本地 SVG 转 PowerPoint |
| `video transcribe` | none | 调用已配置的转写端点 |
| `voice tts` | none | 调用已配置的文字转语音服务 |
| `audio narrate` (deprecated) | none | 调用已配置的文字转语音服务 |
| `audio generate` | none | 调用 ElevenLabs 音效生成（`ELEVENLABS_API_KEY`）；不需要 Flow 账号，也不消耗 Flow 额度 |
| `docs` | none | 随包附带的文档 |
| `data list` | none | 本地媒体库（除 `data sync` 外的所有 `data` 子命令） |
| `data sync` | flow.google.com 上为 none；labs.google 上为 headed | 在 flow.google.com 上直接读取项目标题，以及媒体标题与存在状态，不使用浏览器（[#1799](https://github.com/ffroliva/gflow-cli/issues/1799)、[#1815](https://github.com/ffroliva/gflow-cli/issues/1815)）；在 labs.google 上于该配置文件的浏览器中读取每个项目 |
| `telemetry status` | none | 本地设置和每周一次上传（所有 `telemetry` 子命令） |
| `update` | none | 运行安装程序 |
| `models list` | none | 实时停用日期，每天最多通过默认配置（其 Cookie）读取一次；静态表作为回退；`--refresh` 强制重新读取（`models show` 同样） |
| `capabilities` | none | 静态能力报告 |
| `request-key` | none | 只读取命令行及其中指定的本地文件 |
| `cancel` | none | 本地任务队列 |
| `reconcile` | none | 直接读取任务所在的 Flow 项目，确定结果未知的队列任务（[#1199](https://github.com/ffroliva/gflow-cli/issues/1199)） |
| `auth renew` | none or headless | 以无头方式刷新已保存的会话，无需登录 |
| `credits user` | none or headless | 已保存的会话被接受时直接读取；否则在该配置文件的浏览器中读取（`credits list` 同样） |
| `collection list` | none or headless | 直接读取可用时不使用浏览器；否则使用无头的 flow.google.com 页面。`create`、`move`、`rename`、`delete` 同样；新建文件夹（`create`、`move --create-if-missing`）使用无头页面，除非设置 `GFLOW_CLI_WIRE_WRITES=1` 且直接写入可用 |
| `setup` | none；登录时为 headed | 诊断不打开窗口；选择 Chrome 登录时会打开窗口 |
| `video upscale` | none, else as above | 270p GIF、720p 原始文件和 Flow 已有的导出文件用已保存的会话直接读取；需要令牌的操作以无头模式运行；任何读取失败（包括限流）时同样如此（[#1554](https://github.com/ffroliva/gflow-cli/issues/1554)） |

Flow 以异常活动为由拒绝的直接提交，会从一个新的无头浏览器**重试一次**；第二次拒绝即为最终结果，只有设置了 `--browser-visibility headed`（或 `GFLOW_CLI_BROWSER_VISIBILITY=headed`）时才会打开有头窗口。已在 Windows 上测量；macOS 和 Linux 尚未测量。路由规则以及强制走 UI 路径的条件见 [BROWSER_MODES](docs/BROWSER_MODES.md)。

<!-- /browser-modes-table -->

本项目是独立项目，与 Google 无关联。它使用你自己已登录的 Flow 会话，因此 Google 的条款适用于你的账号：请阅读 [DISCLAIMER](DISCLAIMER.md) 和 [ACCOUNT_SAFETY](docs/ACCOUNT_SAFETY.md)。

## gflow-cli 概览

| | |
|---|---|
| **它是什么** | 一个 Python 包，同时是 Google Flow 的命令行工具（`gflow`）和 MCP 服务器（`gflow mcp run`、`gflow serve`） |
| **面向 Agent** | **48 个 MCP 工具**，外加资源和提示词，支持 stdio 和 Streamable HTTP；已在[官方 MCP Registry](https://registry.modelcontextprotocol.io/) 中登记为 `io.github.ffroliva/gflow-cli` |
| **面向终端** | 70 多个命令，退出码有明确类型，大多数支持 `--json` 输出；`gflow --help --json` 可为 Agent 输出完整命令树 |
| **视频模型** | Veo 3.1 Lite 和 Omni 1.2 Flash（最长 15 秒，最多 7 张参考图） |
| **图片模型** | Nano Banana 2.1、Nano Banana 2 Lite、Nano Banana 3 |
| **适用于** | Claude Code（插件）、Claude Desktop、Cursor、VS Code、Codex、任意 MCP 客户端、Shell 脚本和 CI |
| **费用** | 免费，MIT 许可。视频消耗你自己的 Flow 积分；图片不消耗积分（计入每日图片配额） |
| **成熟度** | 各版本记录在[更新日志](https://github.com/ffroliva/gflow-cli/blob/main/CHANGELOG.md)中；自 v0.54.0 起，每个版本发布前都会在真实的 Google Flow 上实测验证 |

## gflow-cli 能做什么？

- **生成视频**：文生视频、带首帧和尾帧的图生视频，以及参考图生视频，支持 Veo 3.1 和 Omni（`gflow video t2v | i2v | r2v`，或用 `gflow video generate` 自动选择模式）。
- **制作长视频**：`gflow video extend --segments N` 可将片段延长到超过 Flow 的 8 秒上限，衔接连贯；`gflow video chain` 通过首尾帧串联镜头；`gflow scene create` 在服务器端免费拼接片段。
- **生成图片**：文生图和图生图，每次 1 到 4 张，14 种画面比例（`gflow image t2i | i2i`）；Flow 比例菜单中的九种比例仅适用于能看到该菜单的账号，其他账号会以退出码 11 拒绝请求。
- **保持角色一致**：`gflow character create` 创建可复用的 Flow 角色（面部、身体、声音），提示词中可用 `@Name` 引用。
- **超分与高清导出**：只要 Flow 对该视频提供 4K 选项，即可超分至 4K，也支持导出 1080p 或 GIF；图片可超分至 2K，Ultra 套餐支持 4K。
- **批处理和流水线**：JSON 批量生成，后续条目可直接引用前面条目生成的图片（`gflow run`）；根据清单文件生成多场景影片（`gflow movie run`）；持久化的 Agent Mode 指令卡（`gflow instructions`）。
- **改写提示词**：`--tool creative-director` 以及另外两个内置提示词工具（`reverse-engineer`、`storyboard`），也可以使用你自己的工具（[TOOLS](docs/TOOLS.md)）。
- **跟踪花费和媒体**：Veo 积分余额（`gflow credits`）、本地媒体库（catalog，`gflow data`）、健康检查（`gflow doctor`），并可将输出保存到 S3、MinIO 或 Google Cloud Storage。

即将推出的功能记录在 [#1367](https://github.com/ffroliva/gflow-cli/issues/1367)。

## 如何在 Windows、macOS 或 Linux 上安装 gflow-cli？

如果稳定版已包含设置向导，可使用 `uv` 安装 Google Flow CLI 并开始设置。

```bash
uv tool install gflow-cli
gflow setup
```

你可以在 Chrome 中登录 Google 账号，并选择通过 MCP 连接哪些 AI 助手。每一步都可以按回车键跳过。设置向导可随时重新运行，不消耗 Flow 积分。

如果尚未安装 uv，请在[最新稳定版](https://github.com/ffroliva/gflow-cli/releases/latest)的发布附件中查找 `INSTALL.md`。其中的 PowerShell 或 Bash 命令会先校验脚本，再运行安装程序。如果找不到该文件或 `gflow setup` 命令，请按下文的手动步骤操作。

在 CI 中，`gflow setup --non-interactive` 仅运行诊断。退出码 33 表示 `gflow doctor` 发现需要检查的项目，例如尚未创建登录配置。 [安装与故障排查](https://ffroliva.github.io/gflow-cli/docs/installation/)

## 连接 AI 客户端

安装 gflow-cli 并登录一次，然后在你的客户端中注册 MCP 服务器。

```bash
uv tool install gflow-cli
gflow auth login --browser chrome
```

| 客户端 | 一步完成 |
|---|---|
| **Claude Code** | `/plugin marketplace add ffroliva/gflow-cli`，然后 `/plugin install gflow@gflow-cli`（添加 MCP 服务器以及 `gflow-cli` 和 `video-production` 两个技能） |
| **Claude Desktop** | `gflow mcp setup --target claude-desktop` |
| **Cursor** | `gflow mcp setup --target cursor` |
| **VS Code** | `gflow mcp setup --target vscode` |
| **Codex** | 技能：在克隆的仓库中运行 `codex plugin marketplace add .`，然后 `codex plugin add gflow@gflow-cli`；MCP：`gflow mcp setup --target codex` |
| **任意 MCP 客户端** | 命令 `uvx`，参数 `gflow-cli mcp run`；或用 `gflow serve` 在 `/mcp` 提供 Streamable HTTP |
| **OpenAI SDK 代码** | 运行 `gflow serve`，然后设置 `base_url="http://127.0.0.1:8000/v1"`：`POST /v1/images/generations` 和 `POST /v1/images/edits`，使用 Flow 图片模型，返回 `b64_json`；`GET /v1/models` 返回模型对象列表（[docs/MCP.md](docs/MCP.md#openai-compatible-image-endpoint)） |

Claude Code 插件默认处于禁用状态，因为启用后会启动一个可能消耗你 Veo 积分的服务器。如需硬性保证，请注册 `gflow mcp run --no-spend`，它不会注册任何消耗积分的工具。完整配置：[docs/MCP.md](docs/MCP.md)。

## 快速上手

**安装之前**，请确认你具备：

- Python 3.12 至 3.14（3.11 仍可使用，但已弃用；`uv tool install` 会自动获取）和 [`uv`](https://docs.astral.sh/uv/getting-started/installation/)；
- Google Chrome（默认以无头模式生成 reCAPTCHA 令牌，并承载登录）；
- 图形界面只在一次性登录和仍需驱动 Flow 界面的命令中需要（[BROWSER_MODES](docs/BROWSER_MODES.md)）；
- 一个有 Flow 使用权限的 Google 账号，且所在地区在 [Google 提供 Flow 服务的地区](https://support.google.com/flow/answer/16353544)之内。

如果 PyPI、Chromium 下载或 Google 无法直接访问，请先阅读下文的[网络与地区](#网络与地区)。

支持 **macOS**（Apple Silicon 和 Intel）、**Windows** 和 **Linux**（x86_64）。无头令牌生成和直接 HTTP 传输在 Windows 上测量过；macOS 和 Linux 尚未测量。

```bash
# 1 · 安装（推荐 uv；也可以用 pip install gflow-cli）
uv tool install gflow-cli
uv tool run --from gflow-cli playwright install chromium     # 只需一次，约 150 MB
# 可选扩展：'gflow-cli[tts]' 用于 `voice tts`（Edge），'gflow-cli[chain]' 用于 `video chain`/`assemble`/`captions`，'gflow-cli[pptx]' 用于 `image pptx`
# 以后：`gflow update` 原地升级（有新版本时，其他命令会显示提示）
# Windows 上用 pip 安装的 0.99.0 或更早版本？请先手动升级一次（#1298）：
#   关闭所有 gflow 进程，然后运行 <venv>\Scripts\python.exe -m pip install --upgrade gflow-cli
#   （升级时保留你的扩展，例如 "gflow-cli[patchright]"，否则它们的固定版本不会更新）
#   （--user 安装：py -3.X -m pip install --user --upgrade gflow-cli；见 https://github.com/ffroliva/gflow-cli/blob/main/docs/USAGE.md#gflow-update）

# 2 · 登录（只需一次，会打开真实的 Chrome 窗口）
# 使用代理（例如 Clash）？请先设置 GFLOW_CLI_BROWSER_PROXY=http://127.0.0.1:7897；详见下文“网络与地区”
gflow auth login --browser chrome

# 检查会话（不消耗任何积分）
gflow auth status
gflow credits user          # Veo 积分余额（开启直接读取且已保存的会话被接受时不启动浏览器；不消耗积分）
gflow capabilities          # gflow 在这里能驱动什么：每项能力为 yes/no/partial（不访问 Flow）
gflow models list           # 图片和视频模型、别名、时长、实时或静态停用日期（不启动浏览器，不消耗积分）
gflow doctor                # 只读的预检：退出码 33 表示发现了需要处理的问题，不是程序崩溃
# 每个错误都会说明 Flow 是否可能已扣费，以及下一步该怎么做：docs/ERRORS.md

# 3 · 生成
gflow image t2i "a hot air balloon over Tokyo at sunrise"
# 或者：
gflow video t2v "Slow cinematic push-in on a sunlit forest clearing" --aspect 16:9
# 或者创建一个可复用的角色（面部 + 身体参考），它需要一个项目 ID：
# `gflow project create` 创建项目；`gflow project list` 列出本地媒体库中记录的项目
gflow character create --project <project-id> --name "Aria" --face-prompt "..." --body-prompt "..."
```

输出保存在 `$GFLOW_CLI_OUTPUT_DIR` 下（默认：系统“下载”文件夹中的 `gflow-cli`，通常是 `~/Downloads/gflow-cli`），也可以通过 [`GFLOW_CLI_STORAGE_URI`](docs/EXTERNAL_STORAGE.md) 保存到 S3、MinIO 或 Google Cloud Storage。每个需要浏览器的命令都会启动自己的浏览器，因此不同命令之间不会共享已预热的会话。

要把结果保存到指定路径，请使用 `--out-file PATH`（例如 `gflow image t2i "..." --out-file hero.png`）。`-o/--output` 用于选择输出格式（`json|table|id`）。给 `-o` 传入格式以外的值会立即以退出码 2 失败，并提示你改用 `--out-file`。详见 [USAGE](docs/USAGE.md#gflow-image-t2i)。

需要根据退出码分支的脚本，现在可以通过设置 `GFLOW_CLI_EXIT_CODES=2` 启用稳定的核心退出码（0 成功，1 错误，2 用法错误，3 认证，130 中断）。它将在以后的版本中成为默认值。详见 [ERRORS：稳定核心](docs/ERRORS.md#exit-codes-the-stable-core-opt-in-in-this-release)。

> **为什么要用 `--browser chrome`？** 这是唯一会把账号配置（profile）标记为真实 Chrome 配置的策略——后续生成任务正是以这种方式打开它的。在已安装 Chrome 的机器上，默认的 `auto` 也会自动选用它，详见 [docs/AUTHENTICATION.md](docs/AUTHENTICATION.md)。

> **从本地源码目录安装？** `uv tool install <路径>` **会忽略 `uv.lock`**，而是根据 `pyproject.toml` 中的版本范围解析依赖，因此可能装上本项目从未测试过的 Playwright 版本。Playwright 自带浏览器驱动，未经测试的小版本可能让生成悄无声息地卡住。请显式指定锁定的版本：
>
> ```bash
> uv tool install --force --with playwright==1.66.0 .
> ```
>
> 从 PyPI 安装（`uv tool install gflow-cli`）不受影响，因为发布的版本范围有上限。可以用 `uv tool run --from gflow-cli python -c "import importlib.metadata as m; print(m.version('playwright'))"` 查看实际安装的版本。

完整的 10 分钟入门指南（包括故障排除和多账号配置）见 **[USER_GUIDE：Journey 1](docs/USER_GUIDE.md#journey-1--first-time-setup-10-minutes)**。

## 网络与地区

只有在 PyPI、Chromium 下载或 Google 无法直接访问时，才需要阅读本节。gflow-cli 不会改变 Google 对地区的限制，也不能让你在 Google 未提供服务的地区使用 Flow：Google Flow 只在 Google 提供服务的地区可用，请以 Google 的官方页面[在哪些地区可以使用 Google Flow](https://support.google.com/flow/answer/16353544)为准。

**1. 软件包镜像。** 让 uv 使用 PyPI 镜像源地址：

```bash
uv tool install --default-index <PyPI 镜像源地址> gflow-cli
# pip：pip install -i <PyPI 镜像源地址> gflow-cli
# 浏览器安装这一步同样通过 uv 解析 gflow-cli，因此要传入同样的参数：
uv tool run --default-index <PyPI 镜像源地址> --from gflow-cli playwright install chromium
```

也可以用环境变量 `UV_DEFAULT_INDEX` 代替 `--default-index`。`<PyPI 镜像源地址>` 是你所选镜像站的 PyPI simple 索引地址。Playwright 会读取 `PLAYWRIGHT_DOWNLOAD_HOST` 来决定一次性的 Chromium 下载地址。请使用你信任的镜像：它提供你安装的代码，也提供你用来登录 Google 的浏览器。gflow-cli 没有测试或认可任何镜像。

**2. 浏览器代理。** 在第一次登录之前，把 `GFLOW_CLI_BROWSER_PROXY=http://127.0.0.1:<端口>` 写入 `$GFLOW_CLI_HOME/.env` 或当前目录的 `.env`（例如本地 Clash 客户端监听 `http://127.0.0.1:7897`，并关闭其“系统代理”开关），同时在进程环境变量中把 `HTTPS_PROXY` 设置为同一个地址，供 gflow 自己的 HTTP 请求使用（它不是 `GFLOW_CLI_` 开头的设置，写入 `.env` 不会生效）。浏览器只读取 `GFLOW_CLI_BROWSER_PROXY`，会忽略 `HTTPS_PROXY`（仅 Linux 上的 Chromium 会读取代理环境变量，但不应依赖它）；gflow 也不会把其中一个复制到另一个。

```bash
# macOS / Linux
export GFLOW_CLI_BROWSER_PROXY=http://127.0.0.1:7897
export HTTPS_PROXY=http://127.0.0.1:7897
gflow auth login --browser chrome
```

通过 MCP 客户端使用时，客户端不会读取你 Shell 所在目录的 `.env`。请把 `HTTPS_PROXY` 写入客户端配置的 `env` 块（它是进程环境变量，写在 `.env` 中不会生效）；`GFLOW_CLI_BROWSER_PROXY` 既可以写在 `env` 块中，也可以写入 `$GFLOW_CLI_HOME/.env`：

```json
{
  "mcpServers": {
    "gflow": {
      "command": "uvx",
      "args": ["gflow-cli", "mcp", "run"],
      "env": {
        "GFLOW_CLI_BROWSER_PROXY": "http://127.0.0.1:7897",
        "HTTPS_PROXY": "http://127.0.0.1:7897"
      }
    }
  }
}
```

**3. 同一个出口，且代理不能要求密码。** 登录、续期和生成必须经过同一个代理出口，这样 Google 在一个会话中只会看到一个 IP（[ACCOUNT_SAFETY](docs/ACCOUNT_SAFETY.md#what-it-deliberately-does-not-do)）。

要求密码的代理会让 Flow 页面一直无法加载，所以 gflow 不接受带凭据（`user:pass@`）的代理地址：请在本地运行代理客户端，由它保存上游凭据（Clash 和 v2ray 默认就是这样工作的）。

**4. 积分读取会变慢。** 无论使用哪种代理，`gflow credits user` 都通过浏览器读取余额。`gflow doctor` 会显示 `env.browser_proxy`。

长时间运行的服务（`gflow mcp run`、`gflow serve`）只在启动时读取该设置，修改后需要重启。完整规则：[docs/USER_GUIDE.md](docs/USER_GUIDE.md#15-behind-a-proxy-or-a-package-mirror) 和 [docs/CONFIGURATION.md](docs/CONFIGURATION.md#gflow_cli_browser_proxy)。

## gflow-cli 支持哪些 Google Flow 模型？

`gflow models list` 会列出已安装版本支持的全部模型（包括低优先级的 Veo 3.1 Lite：`veo-lite-lp`）。当有已保存的会话时，其中的 `retires on` 列会从 Flow 的实时模型目录读取停用日期（不加载页面，每个配置缓存 24 小时；传入 `--refresh` 可重新读取），否则回退到内置静态日期，全程不启动浏览器且不消耗积分。

| 类型 | 模型 | 别名 | 最长时长 / 参考图 |
|---|---|---|---|
| 视频 | Omni 1.2 Flash | `omni-1.2` | 15 秒，7 张参考图 |
| 视频 | Veo 3.1 Lite | `veo-lite` | 8 秒，3 张参考图 |
| 图片 | Nano Banana 2.1 | `nano2` | 10 张参考图 |
| 图片 | Nano Banana 2 Lite | `nano2-lite` | 3 张参考图 |
| 图片 | Nano Banana 3 | `nano3` | 14 张参考图 |

Flow 已停用 Omni 1.1 Flash、Veo 3.1 Fast、Veo 3.1 Quality、Nano Banana Pro 和 Imagen 4。gflow 会在提交前拒绝这些模型，并给出替代模型（[已知问题](KNOWN_ISSUES.md#models-flow-has-retired)）。Nano Banana Pro 仍可通过 `--provider gemini` 使用。

视频支持 16:9 和 9:16；图片支持 16:9、4:3、1:1、3:4 和 9:16，以及 Flow 比例菜单中的九种比例（8:1、4:1、21:9、3:2、5:4、1:8、1:4、2:3、4:5，在 `flow.google.com` 上）；没有该菜单的账号会以退出码 11 拒绝这些比例。你的账号能看到哪些模型和时长取决于你的 Flow 套餐；`gflow capabilities` 会报告当前安装能驱动的功能。

## gflow-cli 如何保护我的 Flow 积分和账号？

- **只有视频消耗积分。** 生成图片不消耗积分（计入每日图片配额），场景拼接免费。
- **零扣费安全模式。** `gflow mcp run --no-spend` 不会注册任何消耗积分的工具，因此 Agent 根本无法调用它们。
- **多片段运行先看费用。** `video chain`、`video extend` 和 `movie run` 支持 `--dry-run`，只显示计划而不提交；`chain` 和 `extend` 在花费积分前会先询问。
- **绝不重复扣费。** 计费请求只发送一次，绝不自动重试；`gflow run --resume` 只在某个条目写出的所有文件仍然存在且与本地媒体库一致时才跳过它，其余条目会重新生成。
- **每个错误都说明是否扣费。** gflow 抛出的错误带有 `charged: yes | no | maybe`，且几乎所有错误都带有 `next_action`（`retry`、`reauth`、`reconcile`、`fix_input`），在命令行的 `--json` 输出和 MCP 回复中都有（[ERRORS](docs/ERRORS.md)）。唯一例外：命令行中 `media trash` 的确认错误没有 `next_action`（其 MCP 对应工具返回 `fix_input`）。在 gflow 运行前就被 MCP 模式校验拒绝的调用会返回 MCP SDK 自身的错误。
- **控制节奏，不做伪装。** gflow 控制提交节奏，仍需驱动 Flow 界面的命令使用随机化的交互时间。无头浏览器会以 `HeadlessChrome` 标识自己。它不轮换 IP，除非你自行设置，否则不使用代理，默认也不伪造浏览器指纹（[ACCOUNT_SAFETY](docs/ACCOUNT_SAFETY.md)）。
- **出错时明确报告。** 当 Flow 的界面发生变化时，运行会以专门的退出码停止（选择器失效为退出码 23），而不是去猜测。

## gflow-cli 与其他 Google Flow 自动化工具相比如何？

根据各项目自己的 README 于 2026-11-25 比较。“—”表示该 README 未说明。

| | gflow-cli | [GTAI-1/flow-mcp](https://github.com/GTAI-1/flow-mcp) | [ByteLandTechnology/flow-mcp](https://github.com/ByteLandTechnology/flow-mcp) | [kodelyx/flow-agent](https://github.com/kodelyx/flow-agent) | [swissmarley/gflow-cli](https://github.com/swissmarley/gflow-cli) | [crisng95/flowkit](https://github.com/crisng95/flowkit) |
|---|---|---|---|---|---|---|
| 使用方式 | 命令行和 MCP 服务器（48 个工具），两者一致性由 CI 保证 | MCP 服务器、本地网页面板 | MCP 服务器 | 命令行、MCP 服务器（5 个工具）、OpenAI 兼容 REST API | 命令行 | Chrome 扩展、本地 REST API、仪表盘 |
| 安装 | `uv tool install gflow-cli`（PyPI） | git clone，npm 构建 | npm、二进制文件 | 克隆、`pip install -e`、未打包的 Chrome 扩展、桥接进程 | npm | git clone，加载未打包的扩展 |
| 官方 MCP Registry | 是 | — | — | — | 无 MCP | 无 MCP |
| 通过 HTTP 提供 MCP | 是（`gflow serve`） | — | — | SSE（见其 `docs/MCP_GUIDE.md`） | 无 MCP | 无 MCP |
| macOS / Windows / Linux | 全部支持 | macOS、Windows | 全部支持 | — | — | macOS、Linux；Windows 通过 WSL 或 Git Bash |
| 许可证 | MIT | — | MIT | MIT（README 中说明；仓库中没有许可证文件） | MIT | MIT |
| 视频、图片、首尾帧、参考图 | 是 | 是 | 是 | 文生视频、图生视频、文生图 | 是 | 是 |
| 延长到 8 秒以上 | 是 | 是 | 是 | — | 是（最长 148 秒） | — |
| 角色 | 是 | 是，可编辑 | 是，可编辑 | — | 是 | 是 |
| 超分 / 高清导出 | 视频 4K/1080p，图片 2K/4K | 1080p、2K | — | — | 2K、4K | 图片 2K/4K 导出；视频超分尚未移植 |
| OpenAI 兼容 API | 图片（`gflow serve` 上的 `POST /v1/images/generations` 和 `/v1/images/edits`）；视频计划中（[#1365](https://github.com/ffroliva/gflow-cli/issues/1365)） | — | — | 是 | — | — |
| 在多个 Google 账号间合并积分 | 否（每次调用使用一个账号配置；用 `gflow auth use` 切换） | — | — | 是 | — | — |
| 禁止 Agent 花费积分（`--no-spend`） | 是 | — | — | — | — | — |
| 每个错误都带 `charged` 字段 | 是 | — | — | — | — | — |
| 单次调用积分上限 | 是（`--max-credits`，读取 Flow 自己的报价） | 是（`max_credits`） | — | — | — | — |
| 视频编辑（基于已有视频改绘） | 是（`video edit`，flow.google.com；支持上传本地视频并带最多 5 张参考图，或直接编辑已有片段） | 是 | 是 | — | — | — |
| 旁白音频 | 是（`voice tts`：edge-tts、Gemini 或 ElevenLabs 语音） | 是 | — | — | — | 是 |
| 字幕 | 是（`video captions`，导出 `.srt`） | 是 | — | — | — | — |
| 拼接片段 | 是，服务器端（`scene create`）或本地加配乐和旁白（`video assemble`） | 是，可加配乐和旁白 | — | — | 是（scene） | 是，可加配乐和旁白 |
| Agent Mode 批量生成图片 | 计划中（[#1361](https://github.com/ffroliva/gflow-cli/issues/1361)） | 是 | — | — | — | — |
| 网页控制面板 | 计划中（[#1364](https://github.com/ffroliva/gflow-cli/issues/1364)） | 是 | — | — | — | 是 |
| 机器可读的自我描述 | `capabilities`、`--help --json`、`models`、`llms.txt`、Agent 技能 | — | — | — | — | Agent 技能 |
| 每个版本都在真实 Flow 上实测 | 是（自 v0.54.0 起） | — | — | — | — | — |

完整的计划列表见 [#1367](https://github.com/ffroliva/gflow-cli/issues/1367)。如果发现表格中有错误，欢迎提交 issue 或 pull request 更正。

## 常见问题

### gflow-cli 是 Google 官方工具吗？

不是。它是一个独立的、MIT 许可的项目，驱动的是你自己已登录的 Google Flow 会话。

### 它是 npm 或 JSR 上的 gflow-cli 包吗？

不是。还有其他项目使用这个名字，包括 npm 和 JSR 上的 Node.js 包。本项目是 PyPI 上的 Python 包，维护地址为 [github.com/ffroliva/gflow-cli](https://github.com/ffroliva/gflow-cli)，在 MCP Registry 中登记为 `io.github.ffroliva/gflow-cli`。

### 需要 Gemini 或 Vertex AI 的 API 密钥吗？

不需要。gflow-cli 默认使用你 Google 账号的 Flow 访问权限和 Flow 积分，而不是按量计费的 API。也可以选择 [`image t2i` / `i2i --provider gemini`](docs/USAGE.md#images-through-the-gemini-api)，使用你自己的 Gemini API 密钥，费用由 Google 收取。

### 需要付费吗？

工具本身免费。生成视频消耗你的 Flow 积分；生成图片不消耗积分，但计入每日图片配额。

### AI Agent 会不经询问就花掉我的积分吗？

注册 `gflow mcp run --no-spend` 时不会：消耗积分的工具根本不会被注册。Claude Code 插件默认也处于禁用状态。

### 能在无头环境或服务器上运行吗？

大部分可以。登录时需要一次图形界面。之后，已测量的图片和视频请求形态在无头 Chrome 中生成 reCAPTCHA 令牌，并通过直接 HTTP 发送给 Flow，不会出现可见窗口。仍需驱动 Flow 界面的命令（例如 `video edit`、`character create`、多张参考图的 `video r2v`）会打开有头窗口并需要图形界面（`video extend`、`media trash`/`restore`、带一张本地参考图的 `image i2i`、720p 和 270p 视频导出、显式指定已测量键的限额文生视频、单张本地图片的参考图生视频以及普通的 `movie run` 也驱动界面，但以无头方式运行）；在 Linux 服务器上即需要 Xvfb。逐命令列表见 [BROWSER_MODES](docs/BROWSER_MODES.md)；macOS、Linux 以及 Flow 在 labs.google 上提供服务的账号尚未测量（见[架构与当前限制](#架构与当前限制)）。

### 除了 labs.google，它也支持 flow.google.com 吗？

支持。它可以驱动 Flow 的两个前端，并根据 Flow 为你的账号提供的域名自动选择驱动。在 flow.google.com 上，它支持文生视频，以及基于本地文件的图生视频和参考图生视频；还支持 Nano Banana 图片生成、单段延长、图片和视频超分，以及通过 `@Name` 引用角色。尚未移植的功能继续使用 labs 驱动（[架构与当前限制](#架构与当前限制)）。

### 需要哪个 Python 版本？

Python 3.12 至 3.14。3.11 已弃用，3.15 尚不支持。`uv tool install gflow-cli` 会自动处理。

### Google Flow 有 API 吗？

Google 没有公开的 Flow API。gflow-cli 驱动你自己已登录的 Flow 会话，并把它提供为命令行工具、MCP 工具和 OpenAI 兼容的图片接口（`gflow serve`：`POST /v1/images/generations`、`/v1/images/edits`、`GET /v1/models`）。

### 有 Veo 3 的命令行工具吗？

有。`gflow video t2v`、`i2v` 和 `r2v` 可以在终端中生成 Veo 3.1 视频，同样的操作也都是 MCP 工具。Omni 模型使用相同的命令。

### Google Flow 在哪些地区可用？

Google 在[在哪些地区可以使用 Google Flow](https://support.google.com/flow/answer/16353544)中列出了支持的国家和地区，请先在该页面查询你所在的地区。gflow-cli 不提供任何地区访问能力。如果你的网络需要代理或软件包镜像，见上文[网络与地区](#网络与地区)；代理或镜像只用于解决网络连通性，不会让账号获得所在地区本不具备的 Flow 使用权限。

## 示例

一条命令，得到真实的 Flow 输出。左：`gflow image t2i` 在你的媒体库中生成一张写实场景图。右：帧间变换。

![gflow-cli 示例：文生图，以及前后对比的帧间变换](https://raw.githubusercontent.com/ffroliva/gflow-cli/main/docs/assets/examples.webp)

## 演示

![gflow image t2i 运行一个 9:16 提示词，输出 structlog 日志，并把 PNG 写入磁盘](https://raw.githubusercontent.com/ffroliva/gflow-cli/main/docs/assets/example-run.gif)

在已登录的 Flow 账号配置（profile）上运行一次 `gflow image t2i "..." --aspect 9:16 --model nano2`。终端实时输出本次运行的 `structlog` JSON 日志，然后列出写入的 PNG 文件。Chrome 仅以无头模式启动以生成 reCAPTCHA 令牌；请求本身通过直接 HTTP 发送到 Flow，因此不会打开浏览器窗口。

## 文档

[**docs/INDEX.md**](docs/INDEX.md) 是全部文档的总索引（英文）。快速链接：

**使用数据：** gflow 在本地保存使用计数，并在交互式提示后（欧盟/欧洲经济区需明确同意）上传不含标识符的每周汇总数据。见[隐私说明](docs/TELEMETRY.md)和[如何关闭](docs/TELEMETRY.md#turn-usage-uploads-off-or-on)。

| 主题 | 阅读 |
|---|---|
| 🎯 **入门** | [User Guide](docs/USER_GUIDE.md) · [Usage](docs/USAGE.md) · [Configuration](docs/CONFIGURATION.md) |
| **存储和媒体库** | [External Storage](docs/EXTERNAL_STORAGE.md) · [Data Layer](docs/DATA_LAYER.md) |
| 🎭 **角色** | [Characters](docs/CHARACTER.md)，可复用的主体（`gflow character`） |
| 🤖 **Agent 与自动化** | [Instructions](docs/INSTRUCTIONS.md)（`gflow instructions`，持久化指令卡） · [Movie](docs/MOVIE.md)（`gflow movie`，多场景清单） · [Tools](docs/TOOLS.md)（`--tool`，改写提示词） · [MCP server](docs/MCP.md)（`gflow mcp run` / `gflow serve`） |
| 🔐 **认证和会话** | [Authentication](docs/AUTHENTICATION.md) · [Known issues](KNOWN_ISSUES.md) |
| 📣 **从哪里安装** | [Marketplaces](docs/MARKETPLACES.md)（每个渠道及其实际提供的内容） · [Container](docs/CONTAINER.md)（为什么镜像只能自检而不能生成） |
| 🏗️ **内部实现** | [Architecture](docs/ARCHITECTURE.md) · [Security](docs/SECURITY.md) · [Usage data notice](docs/TELEMETRY.md) · [Debugging](docs/DEBUGGING.md) |
| 📦 **版本发布** | [Changelog](CHANGELOG.md) · [Roadmap](ROADMAP.md) · [Release protocol](RELEASE.md) · [Project status](docs/PROJECT_STATUS.md) |
| 🤝 **参与贡献** | [Contributing](CONTRIBUTING.md) · [Development](docs/DEVELOPMENT.md) · [GitHub workflow](docs/GITHUB.md) |

## 面向 AI Agent 和大语言模型

gflow-cli 提供四个 Agent 入口，请选择你的工具最先读取的那个。

| 文件 | 面向 | 工具 |
|---|---|---|
| [**AGENTS.md**](AGENTS.md) | 通用编程 Agent 规范 | Cursor · Codex · Aider · Antigravity · Jules · Devin · Windsurf · Zed · Warp · opencode · Copilot |
| [**CLAUDE.md**](CLAUDE.md) | Claude Code 自动加载的项目记忆 | Claude Code |
| [**llms.txt**](llms.txt) | 供大语言模型阅读的摘要（llmstxt.org 格式） | 粘贴到 ChatGPT、Claude 或 Gemini 中让模型快速了解本项目 |
| [`skills/gflow-cli/SKILL.md`](skills/gflow-cli/SKILL.md) | Claude Code 技能 | 软链接到 `~/.claude/skills/` |

Agent 也可以直接从命令行读取完整命令树：`gflow --help --json`。

连接 MCP 客户端的方法见[连接 AI 客户端](#连接-ai-客户端)。

## 架构与当前限制

```text
gflow CLI / MCP server
   ├─ measured shapes ─→ headless Chrome mints the reCAPTCHA token ─→ direct HTTP ─→ Flow
   └─ other surfaces  ─→ headed Chrome drives Flow's interface (ui_automation)    ─→ Flow
```

**当前传输方式：** 对已测量的请求形态，gflow-cli 只为生成 reCAPTCHA 令牌而以无头模式启动 Chrome，然后通过直接 HTTP 把请求发送给 Flow：文生图、带已测量参考图形态或一个已保存角色的图生图、`gflow run` 中不带参考图的图片行、在已测量设置下的文生视频、基于本地首帧的图生视频、1080p 视频放大，以及 2K 图片放大。`gflow serve` 和 `gflow mcp run` 遵循相同规则。Flow 会把部分提交判定为异常活动而拒绝，且不计费；这种拒绝会从一个新的无头浏览器进程重试一次（在 `auto` 下，图片放大改用有头浏览器重试）。`GFLOW_CLI_BROWSER_VISIBILITY`（`auto`、`headless`、`headed`；默认 `auto`）或 `--browser-visibility headed` 可显示窗口。逐命令列表见 [BROWSER_MODES](docs/BROWSER_MODES.md)；证据见[直接视频与无头令牌实测](https://github.com/ffroliva/gflow-cli/blob/main/docs/superpowers/spikes/2026-11-27-direct-video-and-headless-mint.md)（[#1371](https://github.com/ffroliva/gflow-cli/issues/1371)）。v0.108.0 之前的工作方式只在一处记录：[ARCHITECTURE § Before v0.108.0](docs/ARCHITECTURE.md#before-v01080-a-headed-browser-for-generation)。

**两个 Flow 前端：** Google 正在把账号从 `labs.google` 迁移到 `flow.google.com`（[#639](https://github.com/ffroliva/gflow-cli/issues/639)）。两者是同一个产品，但界面组件库和通信协议不同（使用 `batchexecute` 而不是 `aisandbox-pa`）。flow.google.com 驱动支持：

- 文生视频、基于本地首尾帧或同一 `--project` 中带已存标题的图片 UUID 的图生视频，以及基于本地文件的参考图生视频；
- 文生图，以及基于本地文件的图生图；
- 单段 `video extend`。

图片生成支持 Nano Banana 2.1（`nano2`，[#958](https://github.com/ffroliva/gflow-cli/issues/958)）、2 Lite 和 3（`nano3`，[#1922](https://github.com/ffroliva/gflow-cli/issues/1922)），支持在该域名上测得的五种画面比例（16:9、4:3、1:1、3:4、9:16），以及比例菜单中的九种额外选项（8:1、4:1、21:9、3:2、5:4、1:8、1:4、2:3、4:5；[#1967](https://github.com/ffroliva/gflow-cli/issues/1967)）；没有该菜单的账号会以退出码 11 拒绝这九种比例；这些比例走 Flow 界面，来自其他项目、未收录或没有说明文字的图片 UUID 无法使用此路径（退出码 36）。数量为 1 到 4。传输层要求已有项目。图片可以用 `@Name` 引用角色；参考图生视频用 `--reference-entity` 和 `--reference-entity-name` 指定具名角色（[#723](https://github.com/ffroliva/gflow-cli/issues/723)）。被分配到**仅 Agent** 编辑器（[#799](https://github.com/ffroliva/gflow-cli/issues/799)）的账号只能使用文生图和文生视频。当本地媒体库记录显示图片在同一个 `--project` 中且保存了 Flow 标题时，图片的 `--ref <uuid>`（[#995](https://github.com/ffroliva/gflow-cli/issues/995)）以及视频 `i2v` 的 `--initial-frame` / `--end-frame <uuid>`（[#1542](https://github.com/ffroliva/gflow-cli/issues/1542)；自 #2280 起标题可选）均会原地绑定，无需重复上传。

在移植完成之前，以下功能继续使用 labs 驱动：其他 UUID 媒体引用、没有名称的实体 ID、指令卡，以及矩阵中的其余部分（`GFLOW_CLI_FLOW_HOST`，见 [CONFIGURATION](docs/CONFIGURATION.md#gflow_cli_flow_host)）。

**其余限制：**

- 一次性的 `auth login` 是交互式的，需要图形界面。
- 超出一张本地图片的参考图生视频、`video edit`、带尾帧的图生视频、直连路径未覆盖片段的 1080p 视频放大、`scene create`、`character create`、`instructions`、含角色或指令卡的 `movie run`，以及除显式指定已测量键的文生视频之外的任何设置了积分上限的视频运行（`--max-credits`、MCP `max_credits`），仍在有头浏览器中驱动 Flow 界面；`flow.google.com` 上的 `video extend` 以无头方式驱动界面，`media trash`/`restore` 不使用浏览器或在无头浏览器中运行，在已有项目中基于单个本地 `--ref` 文件、且请求本可直接发送的图生图以无头方式运行，仅一张本地图片的参考图生视频和普通 `movie run` 以无头方式运行，720p、GIF 和（未测量的）4K 视频放大以无头方式运行。每个界面的无头运行已在 [#1554](https://github.com/ffroliva/gflow-cli/issues/1554) 中测量；仍为有头的界面，其依据见 [BROWSER_MODES](docs/BROWSER_MODES.md)。
- 未测量的请求形态会回退到界面路径。
- 无头令牌生成只在 Windows 上、在 Flow 提供 flow.google.com 服务的账号上测量过。macOS、Linux 以及 Flow 在 labs.google 上提供服务的账号尚未测量。
- 无头浏览器会以 `HeadlessChrome` 标识自己。这不是隐身技术，Google 将来也可能区别对待它。

## 项目状态

**Beta。** 以下功能已在 `ui_automation` 上端到端运行：

- 图片：t2i、i2i、upload、upscale 和 batch；
- 视频：t2v、i2v、r2v、chain、extend 和 upscale；
- `image generate` 和 `video generate`，它们根据输入自动选择模式；
- 多个视频模型可选（Veo 3.1 和 Omni），并支持 `--duration` 和 `--count`。

除单次生成外：

- `gflow movie` 渲染多场景清单；
- `gflow instructions` 管理持久化的 Agent Mode 指令卡（不消耗积分）；
- `gflow character` 管理可复用的主体；
- `gflow scene` 在服务器端免费拼接；
- `--tool` 应用提示词改写工具。

MCP 服务器（`gflow mcp run` 使用 stdio，`gflow serve` 使用 Streamable HTTP）向 AI Agent 开放核心功能。命令行与 MCP 的一致性由 CI 强制保证。

完整的里程碑历史见 [CHANGELOG.md](CHANGELOG.md)，项目方向见 [ROADMAP.md](ROADMAP.md)。

## 支持 gflow-cli

gflow-cli 由一个人维护。每个版本都在真实的 Google Flow 上验证，这会消耗真实的 AI 积分。赞助用于支付这项验证的成本。

[![Sponsor $5 one-time](https://img.shields.io/badge/☕_sponsor-$5_one--time-ea4aaa?logo=githubsponsors&logoColor=white)](https://github.com/sponsors/ffroliva/sponsorships?frequency=one-time&amount=5)
[![Sponsor $5 a month](https://img.shields.io/badge/💖_sponsor-$5_a_month-ea4aaa?logo=githubsponsors&logoColor=white)](https://github.com/sponsors/ffroliva/sponsorships?frequency=monthly&amount=5)

在工作中依赖 gflow-cli，或希望触达它的用户？企业可以赞助英文版 README 顶部的推荐横幅或赞助者列表中的一行，均附带可追踪链接。详情：[docs/SPONSORS.md](docs/SPONSORS.md)。

在你的 fork 中修复了 gflow-cli 的问题？欢迎[提交 issue](https://github.com/ffroliva/gflow-cli/issues) 或 pull request，合并到上游的修复对所有人都有帮助。

## 许可证和法律声明

[MIT 许可证](LICENSE) © 2026 Flavio Oliva（`ffroliva`）。MIT 许可证仅涵盖 `gflow-cli` 的代码，不授予对 Flow、Veo 模型输出或任何 Google 服务的任何权利。你的生成内容受 Google 自己的条款约束（Labs 附加条款以及任何套餐相关的订阅条款）。见 [DISCLAIMER](DISCLAIMER.md)。

## 致谢

- [`edge-tts`](https://github.com/rany2/edge-tts)，在私有云 API 之上构建社区 SDK 的设计灵感来源。
- [`googleapis/python-genai`](https://github.com/googleapis/python-genai)，官方 Veo SDK，未来的提供方版本可能会与之对接。
- [Keysight，*Google Labs – Flow AI with Veo3: A Network Traffic Analysis*](https://www.keysight.com/blogs/en/tech/nwvs/2025/08/04/google-flow-ai-har-analysis)，一份独立的抓包分析，帮助验证了路由模式。

---

如果 `gflow-cli` 帮你节省了时间，欢迎给仓库点个 ⭐。这是支持本项目最简单的方式。
