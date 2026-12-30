<!-- mcp-name: io.github.ffroliva/gflow-cli -->

<p align="center">
  <a href="https://ffroliva.github.io/gflow-cli/"><img src="https://raw.githubusercontent.com/ffroliva/gflow-cli/develop/docs/assets/social/logo.png" alt="gflow" width="260"></a>
</p>

# gflow (gflow-cli)：Google Flow の MCP サーバーとコマンドラインツール（Veo 3.1、Omni、Nano Banana）

[English](README.md) | [简体中文](https://github.com/ffroliva/gflow-cli/blob/develop/README.zh-CN.md) | [Türkçe](https://github.com/ffroliva/gflow-cli/blob/develop/README.tr.md) | [Português (Brasil)](README.pt-BR.md) | **日本語** · **[ドキュメント](https://ffroliva.github.io/gflow-cli/docs/)**

> **gflow（`gflow-cli`）は、[Google Flow](https://labs.google/fx/tools/flow) を自動化するオープンソースの MCP サーバーおよびコマンドラインツールです。** Claude Code、Claude Desktop、Cursor、Codex、VS Code、またはターミナルから、Veo 3.1 と Omni の動画、Nano Banana の画像を生成します。費用はご自身の Google アカウントの Flow クレジットから支払われます。`gflow` は Google Flow の CLI としても、Veo の MCP サーバーとしても利用できます。PyPI から `uv tool install gflow-cli` でインストールします（MIT、macOS、Windows、Linux）。

## インストーラーを実行する

[develop ブランチ](https://github.com/ffroliva/gflow-cli/tree/develop)のルートで [uv](https://docs.astral.sh/uv/getting-started/installation/) を使うと、今すぐ設定ウィザードを起動できます。

```bash
uv run --frozen gflow setup
```

この方法で MCP クライアントを接続した場合は、チェックアウト先と `.venv` をそのまま残してください。移動した場合は `uv sync` で環境を再作成し、クライアントの `gflow` サーバーのコマンドを `.venv/bin/gflow`（Windows では `.venv\Scripts\gflow.exe`）の新しい絶対パスに変更して、クライアントを再起動してください。セットアップは既存の設定を上書きしません。

> **PyPI の v0.124.0** には `gflow setup` がありません。以下のスクリプトでこのバージョンを新規インストールすると、CLI のインストール後に終了コード 11 で停止します。ウィザードを使うには上記のコマンドを実行してください。

リポジトリのルートで、OS に合ったコマンドを実行してください。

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

**開発の目的は自動化です。** gflow-cli は、エージェント、ハーネス、スクリプトがユーザー自身の Google Flow アカウントで画像や動画を予測どおりに生成し、ユーザーが支払ったクレジットを正しく追跡可能な経路で消費できるようにします。こうしたユーザーにとって、Flow の Web 画面はノイズでしかありません。ブラウザーは、各リクエストに含まれる reCAPTCHA トークンを発行するという、どうしても必要な場面でのみ使用し、既定ではヘッドレスで動作します。その後、計測済みのリクエスト形式は直接 HTTP で Flow に送信されます。どのコマンドがブラウザーをどのように使うかは、[BROWSER_MODES](https://ffroliva.github.io/gflow-cli/docs/BROWSER_MODES/) にコマンドごとに一覧化されています。残る制限事項は[アーキテクチャと現在の制限](#アーキテクチャと現在の制限)に記載しています。

<!-- browser-modes-table -->

既定の `GFLOW_CLI_BROWSER_VISIBILITY=auto` で、どのコマンドがブラウザーを開くかを示します（唯一の情報源である [BROWSER_MODES](docs/BROWSER_MODES.md) からの転記です）：

**ヘッドレス**（直接 HTTP。ブラウザーは reCAPTCHA トークンの発行のみ）

| コマンド | v0.124.0 でのブラウザーモード | 理由 |
|---|---|---|
| `image t2i` | headless | `nano2` で計測済みの 5 つの標準アスペクト比のいずれか（枚数 1-4）、または `nano2-lite` / `nano3` で 9:16、枚数 1、参照画像なしのテキストから画像の生成。`--thinking-level` は指定しないこと。これらが計測済みの画像リクエスト形式です（ドロップダウンの 9 つの比率は Flow のヘッド付き UI を使用） |
| `image generate` | headless | `t2i` または `i2i` に解決され、解決後のコマンドと同じルールが適用されます |
| `image i2i` | headless | 計測済みの参照形式（[DIRECT_TRANSPORT](docs/DIRECT_TRANSPORT.md)）：`nano2` では、参照画像 1 枚（プロジェクト内のものはキャプションの有無を問わず、または別のプロジェクトのもの。枚数 1-4）、もしくはキャプション付きの異なる参照画像 2～4 枚（9:16、枚数 1。プロジェクト内の画像はローカルファイルが保持されていないもの）。`nano2-lite` / `nano3` では、別のプロジェクトの画像 1 枚（9:16、枚数 1）。または、`--reference-entity` と対応する `--reference-entity-name` で渡す保存済みキャラクター 1 体（枚数 1-4）。いずれも `--thinking-level` は指定できず、計測済みの 5 つのアスペクト比に限ります |
| `run` | per row | 画像の各行はそれぞれの形式に応じて経路が決まります。`"ref"` やキャラクターを持つ行は UI 経路を使い、UI 経路の行が 1 つでもある実行は全体がヘッド付きで起動します |
| `video t2v` | headless | `--model omni-1.2-flash --duration 4 --resolution 360p`、9:16 または 16:9、本数 1：テキストからの動画生成で計測済みのキーです。`--model` を指定しない場合、キーはアカウントの Flow 設定で選択されているモデルから構成され、その選択が計測済みのキーになるときはコマンドが直接経路を使います |
| `video i2v` | headless | **ローカル**の開始フレーム、9:16、既定のモデル（Veo 3.1 Lite）または `--model veo-lite`、`--duration` / `--resolution` の指定なし：画像からの動画生成で計測済みのキーです。EXIF の向きが 4 分の 1 回転の JPEG（縦向きで撮影したスマートフォンの写真）は UI 経路を使います |
| `video generate` | headless | `t2v` / `i2v` / `r2v` に解決され、解決後のコマンドのルールが適用されます |
| `video upscale` | headless | workflow id を持ち、アスペクト比が 16:9 または 9:16 のカタログ登録済みクリップ（モデルは問いません）：1080p と 720p は Flow の書き出しリクエスト経由（トークンはブラウザーで発行）、720p のオリジナルと 270p GIF はトークンなしで読み取ります。4K は方針上同じ経路を使いますが未計測です（Ultra アカウントがないため。クレジットを消費します）。`GFLOW_CLI_MAX_CREDITS` が設定されている場合、4K はメニュー経由のままです（[#1554](https://github.com/ffroliva/gflow-cli/issues/1554)） |
| `image upscale` | headless | 2K は、ブラウザーで発行したトークンを使う Flow のアップスケールリクエスト経由です。2 つのアカウントで計測し、0 クレジットでした（[#1592](https://github.com/ffroliva/gflow-cli/issues/1592)）。ヘッドレスのトークンを拒否するアカウントでは、ヘッド付きで 1 回だけ再試行します。4K は方針上同じ経路を使います（未計測） |
| `image layers` | headless | `flow.google.com` でヘッドレスのトークン発行を使い、直接 HTTP の単一リクエストで複数レイヤーに分割します（`b7qELb`）。Veo クレジットは 0（プロキシ使用時はページ内のヘッドレス処理にフォールバック。プロジェクトを自動作成する場合はヘッド付きのまま） |
| `image svg` | headless | `flow.google.com` でヘッドレスのトークン発行を使い、直接 HTTP の単一リクエストでレイヤー付き SVG を生成します（`NY6MHc`）。Veo クレジットは 0（プロキシ使用時はページ内のヘッドレス処理にフォールバック。プロジェクトを自動作成する場合はヘッド付きのまま） |
| `video chain` | per clip | すべてのクリップが計測済みの形式なら直接経路です。UI 経路のクリップが 1 つでもあるチェーンは、全体がヘッド付きで起動します |
| `serve` | same rules | MCP ツールと HTTP エンドポイントは、CLI とまったく同じように各リクエストの経路を決めます。`browser_visibility` は `--browser-visibility` に対応する呼び出し単位の指定です |
| `mcp run` | same rules | `serve` と同じ |

**ヘッドレス**（Flow の UI、ヘッドレスで計測済み）

| コマンド | ブラウザーモード | 理由 |
|---|---|---|
| `video extend` | `flow.google.com` では headless、labs.google では headed | Flow の Extend コントロールを操作します。課金されるヘッドレスの延長を計測済みです（[#1554](https://github.com/ffroliva/gflow-cli/issues/1554)）。`GFLOW_CLI_TRANSPORT=ui_automation` を指定するとヘッド付きのままになります |
| `media trash` | none または headless | 直接読み取りが利用できる場合はブラウザーなしで送信し、それ以外は flow.google.com のページから送信します（ヘッドレスで計測済み、[#1554](https://github.com/ffroliva/gflow-cli/issues/1554)）。`media restore` も同様です。`GFLOW_CLI_TRANSPORT=ui_automation` を指定するとページ経由のフォールバックはヘッド付きのままになります |
| `image i2i --ref` | ローカルファイル 1 つなら headless | 既存のプロジェクトで、ローカル参照ファイルが 1 つあり、ファイルのアップロード後に直接経路になるリクエストの場合：新しいファイルはアップロードして直接生成し、プロジェクトに既にあるファイルは Flow の UI で添付します。どちらもヘッドレスブラウザーから行います（[#1554](https://github.com/ffroliva/gflow-cli/issues/1554)）。ファイルが 2 つ以上ある場合や、別の参照、キャラクター、未計測のモデルがある場合はヘッド付きのままです |
| `image upload --project` | 既存のプロジェクトへは headless | ローカルファイルを `image i2i --ref` で指定した場合と同じアップロードで、方針上その行に従います（[#1200](https://github.com/ffroliva/gflow-cli/issues/1200)）。`--project` を指定しない場合、新しいプロジェクトは Flow の UI でヘッド付きで作成します |
| `video upscale --scale 720p` (menu) | `flow.google.com` では headless | 直接経路の行の対象外となるクリップはダウンロードメニューを操作します。720p と 270p GIF はヘッドレスで計測済みで、0 クレジットです（[#1554](https://github.com/ffroliva/gflow-cli/issues/1554)） |
| `video upscale --scale 4k` (menu) | `flow.google.com` では headless（未計測） | 直接経路の行の対象外となるクリップ、または上限付きの 4K。Ultra のみで、クリック時にクレジットを消費します。方針上、計測済みのメニュー経路に従います（[#1554](https://github.com/ffroliva/gflow-cli/issues/1554)） |
| `video t2v --max-credits` | 上限指定だけが UI を必要とする場合は headless | 計測済みキーを明示し、上限を指定した場合（例：`--model omni-1.2-flash --duration 4 --resolution 360p`）は、Flow の見積もりをヘッドレスで読み取ります（[#1554](https://github.com/ffroliva/gflow-cli/issues/1554)） |
| `video r2v --ref` | ローカル画像 1 枚なら headless | ローカル画像ちょうど 1 枚（保存済みアセット、キャラクター、`@` メンションなし、出力 1 本）を参照とする動画生成は、Flow のコンポーザーをヘッドレスで実行します。ヘッド付きの対照と比較してヘッドレスを計測し、課金されるヘッドレス実行も完了しています（[#1554](https://github.com/ffroliva/gflow-cli/issues/1554)） |
| `movie run` | 単純なムービーは headless | キャラクターも指示カードもないマニフェストは、各シーンを Flow のコンポーザーでヘッドレス実行します。課金されるヘッドレス実行と e2e が完了しています（[#1554](https://github.com/ffroliva/gflow-cli/issues/1554)） |

**ヘッド付き**（Flow の UI）

| コマンド | v0.124.0 でのブラウザーモード | 理由 |
|---|---|---|
| `auth login` | headed | 対話型のサインインです。一度だけディスプレイが必要です |
| `auth accept-upload-terms` | headed | アカウント所有者が、プロファイルごとに一度、ターミナルから Flow の動画アップロード規約への同意を記録します。ヘッドレスでこの値が保持されるかは未計測です |
| `auth open` | headed | 既存のプロファイルで、自動的に閉じない対話型のブラウザーセッションを開きます（[#1788](https://github.com/ffroliva/gflow-cli/issues/1788)） |
| `image batch` | headed | 常駐型の UI バッチがコンポーザーを操作します。flow.google.com が提供されるアカウントでは、gflow はまだ操作できません（終了コード 36、[#639](https://github.com/ffroliva/gflow-cli/issues/639)） |
| `image upscale` (menu) | headed | ダウンロードメニューは、キルスイッチの有効時、プロキシ使用時、または直接リクエストを送信できなかった場合に実行されます（labs.google では代わりにヘッド付きブラウザーから `upsampleImage` を送信します）。2 つのアカウントのうち 1 つで、ヘッドレスは拒否され、ヘッド付きは成功しました（[#1554](https://github.com/ffroliva/gflow-cli/issues/1554)） |
| `movie run` (with characters or instruction cards) | headed | キャラクターと指示カードは Flow の UI で設定します。ヘッドレスでは未計測です |
| agent-only composer | コマンド自体の起動方法（未計測） | ページの読み込み後に初めて識別されるため、コマンドが起動したブラウザーで実行されます。利用可能なアカウントのいずれにも提供されなかったため（[#799](https://github.com/ffroliva/gflow-cli/issues/799)）、ヘッドレスでの動作は未計測です |
| `video r2v` (other shapes) | headed | 参照 2 つ以上、保存済みアセット、キャラクター、`@` メンションは、ヘッドレスでは未計測です |
| `video edit` | headed | flow.google.com が提供されるアカウントでは、編集ドライバーは送信を中止した状態で、検証済みの `jIps6` リクエストまで到達します。メディア ID で指定した既存クリップは $0 の e2e でヘッド付き、$0 の spike でヘッドレス、ローカルクリップは $0 の e2e でヘッド付きのみです（2026-12-08、[#1605](https://github.com/ffroliva/gflow-cli/issues/1605)）。課金されるヘッドレス編集は未計測です |
| `video i2v --end-frame` | headed | 計測済みの形式ではありません。課金されるヘッドレス実行は拒否され、ヘッド付きは完了しました（[#1554](https://github.com/ffroliva/gflow-cli/issues/1554)） |
| `video upscale --scale 1080p` (menu) | headed | 直接経路の行の対象外となるクリップの 1080p は、ダウンロードメニューを操作します。ヘッドレスでは未計測です |
| `scene create` | headed | シーンは UI で構築します。flow.google.com が提供されるアカウントでは、ヘッドレスでもヘッド付きでも拒否されます |
| `scene show` | headed | UI でシーンを読み取ります。`scene create` と同様、flow.google.com では拒否されます |
| `character create` | headed | キャラクターの作成は UI 上の操作です |
| `character list` | headed | UI でプロジェクトのキャラクターを読み取ります（`character show` と `character rm` も同様） |
| `instructions add` | headed | エージェントモードの指示カードは UI 上の機能です（すべての `instructions` サブコマンド）。flow.google.com が提供されるアカウントでは、ヘッドレスでもヘッド付きでも拒否されます |
| `project create` | headed | UI でプロジェクトを作成します（`project rename` も同様）。`GFLOW_CLI_WIRE_WRITES=1`（既定ではオフ）の場合、単独の作成はブラウザーなしで Flow の作成リクエストを送信します（[BROWSER_MODES](https://ffroliva.github.io/gflow-cli/docs/BROWSER_MODES/)） |
| `doctor --composer` | headed | プロジェクトを 1 つ開き、どのコンポーザーが表示されたかを読み取ります。プロジェクトページ上では何もクリックしません。通常の `doctor` はブラウザーを開きません |
| `video t2v --max-credits` (other shapes) | headed | 未計測の形式でクレジット上限を指定した動画は、UI で Flow の見積もりを読み取ります。直接経路の動画にはAPI 応答に見積もりが含まれません |

**ブラウザーなし**

| コマンド | v0.124.0 でのブラウザーモード | 理由 |
|---|---|---|
| `video assemble` | none | ローカルの ffmpeg 処理 |
| `video seam` | none | ローカルの動画解析 |
| `video captions` | none | ローカルの ffmpeg 処理 |
| `image pptx` | none | ローカルの SVG から PowerPoint への変換 |
| `video transcribe` | none | 設定済みの文字起こしエンドポイントを呼び出します |
| `voice tts` | none | 設定済みの音声合成サービスを呼び出します |
| `audio narrate` (deprecated) | none | 設定済みの音声合成サービスを呼び出します |
| `audio generate` | none | ElevenLabs の効果音生成を呼び出します（`ELEVENLABS_API_KEY`）。Flow のアカウントもクレジットも不要です |
| `docs` | none | 同梱ドキュメント |
| `data list` | none | ローカルカタログ（`data sync` を除くすべての `data` サブコマンド） |
| `data sync` | flow.google.com では none、labs.google では headed | flow.google.com では、プロジェクトのタイトル、続いてキャプションと存在状況を直接読み取ります（[#1799](https://github.com/ffroliva/gflow-cli/issues/1799)、[#1815](https://github.com/ffroliva/gflow-cli/issues/1815)）。labs.google では、各プロジェクトをプロファイルのブラウザーで読み取ります |
| `telemetry status` | none | ローカル設定と週 1 回のアップロード（すべての `telemetry` サブコマンド） |
| `update` | none | インストーラーを実行します |
| `models list` | none | 提供終了日の最新情報を、既定のプロファイル（その Cookie）で多くても 1 日 1 回読み取ります。静的な一覧表がフォールバックで、`--refresh` は再読み取りを強制します（`models show` も同様） |
| `capabilities` | none | 静的な機能レポート |
| `request-key` | none | コマンドラインと、そこで指定されたローカルファイルを読むだけ |
| `cancel` | none | ローカルのジョブキュー |
| `reconcile` | none | ジョブの Flow プロジェクトを直接読み取り、結果が不明なキュー内ジョブを確定します（[#1199](https://github.com/ffroliva/gflow-cli/issues/1199)） |
| `auth renew` | none または headless | サインインなしで、保存済みセッションをヘッドレスで更新します |
| `credits user` | none または headless | 保存済みセッションが受け付けられる場合は直接読み取り、それ以外はプロファイルのブラウザーで読み取ります（`credits list` も同様） |
| `collection list` | none または headless | 直接読み取りが利用できる場合はブラウザーなし、それ以外はヘッドレスの flow.google.com ページを使います。`create`、`move`、`rename`、`delete` も同様です。新しいフォルダーの作成（`create`、`move --create-if-missing`）は `GFLOW_CLI_WIRE_WRITES=1` を設定し、直接書き込みが利用できる場合を除き、ヘッドレスのページを使います |
| `setup` | none、サインイン時は headed | 診断ではウィンドウを開きません。Chrome でのサインインを選ぶと開きます |
| `video upscale` | none、それ以外は上記のとおり | 270p GIF、720p のオリジナル、Flow が既に保持している書き出しは、保存済みセッションで直接読み取ります。トークンが必要な処理はヘッドレスで実行し、読み取りに失敗した場合も同様です（[#1554](https://github.com/ffroliva/gflow-cli/issues/1554)） |

Flow が異常なアクティビティとして拒否した直接送信は、新しいヘッドレスブラウザーから **1 回だけ**再試行します。2 回目の拒否は確定となり、ヘッド付きのウィンドウが開くのは `--browser-visibility headed`（または `GFLOW_CLI_BROWSER_VISIBILITY=headed`）を指定した場合のみです。Windows で計測済みで、macOS と Linux は未計測です。経路の決定ルールと、UI 経路が強制される条件は [BROWSER_MODES](https://ffroliva.github.io/gflow-cli/docs/BROWSER_MODES/) を参照してください。

<!-- /browser-modes-table -->

本プロジェクトは独立したプロジェクトであり、Google とは関係ありません。ご自身がサインインしている Flow セッション上で動作するため、お使いのアカウントには Google の規約が適用されます。[DISCLAIMER](DISCLAIMER.md) と [ACCOUNT_SAFETY](https://ffroliva.github.io/gflow-cli/docs/ACCOUNT_SAFETY/) をお読みください。

## gflow-cli の概要

| | |
|---|---|
| **概要** | Google Flow 向けの CLI（`gflow`）と MCP サーバー（`gflow mcp run`、`gflow serve`）を兼ねる 1 つの Python パッケージ |
| **エージェント向けの機能** | **48 個の MCP ツール**に加えてリソースとプロンプトを、stdio と Streamable HTTP で提供。[公式 MCP Registry](https://registry.modelcontextprotocol.io/) に `io.github.ffroliva/gflow-cli` として掲載 |
| **ターミナル向けの機能** | 型付きの終了コードを持つ 70 以上のコマンド。大半は `--json` 出力に対応し、`gflow --help --json` はエージェント向けにコマンドツリー全体を出力 |
| **動画モデル** | Veo 3.1 Lite と Omni 1.2 Flash（最長 15 秒、参照画像は最大 7 枚） |
| **画像モデル** | Nano Banana 2.1、Nano Banana 2 Lite、Nano Banana 3 |
| **対応環境** | Claude Code（プラグイン）、Claude Desktop、Cursor、VS Code、Codex、任意の MCP クライアント、シェルスクリプト、CI |
| **費用** | 無料、MIT ライセンス。動画はご自身の Flow クレジットを消費します。画像はクレジットを消費しません（1 日あたりの画像の利用枠に計上されます） |
| **成熟度** | リリースは[変更履歴](https://github.com/ffroliva/gflow-cli/blob/main/CHANGELOG.md)に記載。v0.54.0 以降のすべてのリリースは、出荷前に実際の Google Flow で動作検証しています |

## gflow-cli で何ができますか？

- **動画生成**：Veo 3.1 と Omni で、テキストから動画、開始フレームと終了フレームを使った画像から動画、参照から動画を生成します（`gflow video t2v | i2v | r2v`、または `gflow video generate` でモードを自動選択）。
- **長尺動画の作成**：`gflow video extend --segments N` は Flow の 8 秒の上限を超えてクリップを途切れなく延長し、`gflow video chain` は前のショットの最終フレームから次のショットをつなぎ、`gflow scene create` はサーバー側で無料でクリップを結合します。
- **画像生成**：テキストから画像、画像から画像を、1 回の呼び出しで 1～4 枚、14 種類のアスペクト比で生成します（`gflow image t2i | i2i`）。Flow のドロップダウンがないアカウントでは、ドロップダウンの 9 つの比率は終了コード 11 になります。有料の Google AI プランでは、画像をレイヤーに分割したり（`gflow image layers`）、レイヤー付き SVG を生成したりできます（`gflow image svg`）。
- **キャラクターの一貫性を維持**：`gflow character create` は再利用できる Flow キャラクター（顔、体、声）を作成します。プロンプトでは `@Name` で参照できます。
- **アップスケール**：動画は Flow がその項目に提供している場合は 4K へ、または 1080p や GIF へ。画像は 2K へ、Ultra プランでは 4K へアップスケールします。
- **バッチとパイプラインの実行**：前の行を基に次の行を生成できる JSON バッチ実行（`gflow run`）、マニフェストからの複数シーンの映像作成（`gflow movie run`）、永続的な Agent Mode の指示カード（`gflow instructions`）。
- **プロンプトの書き換え**：`--tool creative-director` とその他 2 つの組み込みプロンプトツール（`reverse-engineer`、`storyboard`）、または独自のツール（[TOOLS](https://ffroliva.github.io/gflow-cli/docs/TOOLS/)）。
- **利用量とメディアの管理**：Veo クレジット残高（`gflow credits`）、ローカルのメディアカタログ（`gflow data`）、ヘルスチェック（`gflow doctor`）、ローカルのインシデントバンドルから作成するバグ報告の下書き（`gflow feedback`）、S3、MinIO、Google Cloud Storage への出力。

今後の機能は [#1367](https://github.com/ffroliva/gflow-cli/issues/1367) で管理しています。

## Windows、macOS、Linux に gflow-cli をインストールするには？

ウィザードを含む安定版では、次のコマンドで Google Flow CLI をインストールしてセットアップできます。

```bash
uv tool install gflow-cli
gflow setup
```

Chrome で Google にログインし、MCP で接続する AI アシスタントを選べます。どちらの手順も Enter キーでスキップできます。セットアップはいつでも再実行でき、Flow クレジットを消費しません。

uv がない場合は、[最新の安定版](https://github.com/ffroliva/gflow-cli/releases/latest) の `INSTALL.md` を参照してください。PowerShell または Bash 用のコマンドは実行前にチェックサムを検証します。ファイルまたは `gflow setup` がない場合は、以下の手動手順に従ってください。

CI では `gflow setup --non-interactive` で診断のみを実行します。終了コード 33 は、プロファイルがないなど、`gflow doctor` が確認の必要な項目を検出したことを示します。 [インストールとトラブルシューティング](https://ffroliva.github.io/gflow-cli/docs/installation/)

## Claude Code、Cursor、Codex を Google Flow に接続するには？

gflow-cli をインストールして一度サインインし、お使いのクライアントに MCP サーバーを登録します。

```bash
uv tool install gflow-cli
gflow auth login --browser chrome
```

| クライアント | 手順 |
|---|---|
| **Claude Code** | `/plugin marketplace add ffroliva/gflow-cli` の後に `/plugin install gflow@gflow-cli`（MCP サーバーと `gflow-cli`、`video-production` の各スキルを追加） |
| **Claude Desktop** | `gflow mcp setup --target claude-desktop` |
| **Cursor** | `gflow mcp setup --target cursor` |
| **VS Code** | `gflow mcp setup --target vscode` |
| **Codex** | スキル：クローンしたリポジトリで `codex plugin marketplace add .`、続いて `codex plugin add gflow@gflow-cli`。MCP：`gflow mcp setup --target codex` |
| **任意の MCP クライアント** | コマンド `uvx`、引数 `gflow-cli mcp run`。または `gflow serve` で `/mcp` の Streamable HTTP を利用 |
| **OpenAI SDK のコード** | `gflow serve` を実行し、`base_url="http://127.0.0.1:8000/v1"` を指定：Flow の画像モデルを使う `POST /v1/images/generations` と `POST /v1/images/edits`、`b64_json` 形式の応答、`GET /v1/models`（[docs/MCP.md](https://ffroliva.github.io/gflow-cli/docs/MCP/#openai-compatible-image-endpoint)） |

Claude Code プラグインは無効の状態で配布されます。有効にすると、Veo クレジットを消費できるサーバーが起動するためです。確実に防ぐには、`gflow mcp run --no-spend` を登録してください。クレジットを消費するツールは一切登録されません。詳しい設定方法：[docs/MCP.md](https://ffroliva.github.io/gflow-cli/docs/MCP/)。

## 60 秒クイックスタート

サイトの日本語ページ：[日本語クイックスタート](https://ffroliva.github.io/gflow-cli/docs/QUICKSTART_JA/)

**インストールの前に**、次のものがそろっていることを確認してください。

- Python 3.12〜3.14（3.11 も動作しますが非推奨です。`uv tool install` が取得します）と [`uv`](https://docs.astral.sh/uv/getting-started/installation/)。
- Google Chrome（reCAPTCHA トークンを既定ではヘッドレスで発行し、サインインにも使います）。
- ディスプレイ。必要なのは一度だけのサインインと、引き続き Flow の画面を操作するコマンドのみです（[BROWSER_MODES](https://ffroliva.github.io/gflow-cli/docs/BROWSER_MODES/)）。
- Flow を利用できる Google アカウント（[Google が Flow を提供している地域](https://support.google.com/flow/answer/16353544)内であること）。

PyPI、Chromium のダウンロード、または Google に直接接続できない場合は、先に[プロキシやパッケージミラーを経由する場合](https://ffroliva.github.io/gflow-cli/docs/USER_GUIDE/#15-behind-a-proxy-or-a-package-mirror)をお読みください。

**macOS**（Apple Silicon と Intel）、**Windows**、**Linux**（x86_64）に対応しています。ヘッドレスでのトークン発行と直接 HTTP 通信は Windows で計測したもので、macOS と Linux は未計測です。

```bash
# 1 · インストール（uv を推奨。pip install gflow-cli も可）
uv tool install gflow-cli
uv tool run --from gflow-cli playwright install chromium     # 初回のみ、約 150 MB
# 任意の追加機能：'gflow-cli[tts]' は `voice tts`（Edge）用、'gflow-cli[chain]' は `video chain`/`assemble`/`captions` 用、'gflow-cli[pptx]' は `image pptx` 用
# 今後：`gflow update` でその場でアップグレード（新しいリリースがあると、他のコマンドがバナーを表示します）
# Windows で pip を使って 0.99.0 以前をインストールした場合は、先に一度だけ手動でアップグレードしてください（#1298）：
#   すべての gflow プロセスを終了してから <venv>\Scripts\python.exe -m pip install --upgrade gflow-cli
#   （追加機能は指定に含めたままにしてください。例："gflow-cli[patchright]"。含めないと固定バージョンが古いままになります）
#   （--user インストールの場合：py -3.X -m pip install --user --upgrade gflow-cli。参照：https://github.com/ffroliva/gflow-cli/blob/main/docs/USAGE.md#gflow-update）

# 2 · 認証（初回のみ、実際の Chrome ウィンドウが開きます）
# プロキシ（Clash など）を使う場合は、先に GFLOW_CLI_BROWSER_PROXY=http://127.0.0.1:7897 を設定してください。ミラーと詳細：docs/USER_GUIDE.md#15-behind-a-proxy-or-a-package-mirror
gflow auth login --browser chrome

# セッションの確認（クレジットは消費しません）
gflow auth status
gflow credits user          # Veo クレジット残高（直接読み取りが有効で保存済みセッションが受け付けられる場合はブラウザーなし。消費なし）
gflow capabilities          # この環境で gflow が操作できる機能：機能ごとに yes/no/partial（Flow への通信なし）
gflow models list           # 画像と動画のモデル、別名、長さ、最新または静的な提供終了日（ブラウザーなし、消費なし）
gflow doctor                # 読み取り専用の事前チェック。終了コード 33 はクラッシュではなく、修正すべき項目が見つかったことを示します
# すべてのエラーは、Flow が課金した可能性があるかと、次に行うべきことを示します：docs/ERRORS.md

# 3 · 生成
gflow image t2i "a hot air balloon over Tokyo at sunrise"
# または：
gflow video t2v "Slow cinematic push-in on a sunlit forest clearing" --aspect 16:9
# または再利用できるキャラクター（顔と体の参照）を作成します。プロジェクト ID が必要です：
# `gflow project create` はプロジェクトを作成し、`gflow project list` はローカルカタログに記録されたプロジェクトを表示します
gflow character create --project <project-id> --name "Aria" --face-prompt "..." --body-prompt "..."
# または手元の画像から作成します（無料。docs/USAGE.md の `gflow character create` を参照）：
gflow character create --project <project-id> --name "Aria" --image face.png --body-image body.png
```

出力は `$GFLOW_CLI_OUTPUT_DIR`（既定：お使いのプラットフォームのダウンロードフォルダー内の `gflow-cli`、通常は `~/Downloads/gflow-cli`）に保存されます。[`GFLOW_CLI_STORAGE_URI`](https://ffroliva.github.io/gflow-cli/docs/EXTERNAL_STORAGE/) を使えば、S3、MinIO、Google Cloud Storage に保存先を変更できます。ブラウザーが必要なコマンドはそれぞれ個別にブラウザーを起動するため、別々のコマンド間で起動済みのセッションは共有されません。

結果を 1 件、指定したパスに保存するには `--out-file PATH` を渡します（例：`gflow image t2i "..." --out-file hero.png`）。`-o/--output` は出力形式（`json|table|id`）の選択に使います。`-o` に形式以外の引数を指定すると、`--out-file` を使うよう促して終了コード 2 で直ちに失敗します。[USAGE](https://ffroliva.github.io/gflow-cli/docs/USAGE/#gflow-image-t2i) を参照してください。

終了コードで分岐するスクリプトは、`GFLOW_CLI_EXIT_CODES=2` を設定すると、安定版のコア終了コード（0 成功、1 エラー、2 使い方の誤り、3 認証、130 中断）を今から利用できます。今後のリリースで既定になります。[ERRORS：安定版コア](https://ffroliva.github.io/gflow-cli/docs/ERRORS/#exit-codes-the-stable-core-opt-in-in-this-release)を参照してください。

> **`--browser chrome` を指定する理由** これは、プロファイルを実際の Chrome のプロファイルとして記録する唯一の方式で、以降の生成実行はそのプロファイルを Chrome で開きます。既定の `auto` は、Chrome がインストールされていれば常にこの方式を選びます。[docs/AUTHENTICATION.md](https://ffroliva.github.io/gflow-cli/docs/AUTHENTICATION/) を参照してください。

> **ローカルのチェックアウトからインストールする場合** `uv tool install <path>` は **`uv.lock` を無視し**、`pyproject.toml` のバージョン範囲から依存関係を解決するため、本プロジェクトで一度もテストしていない Playwright のビルドが入る可能性があります。Playwright はブラウザードライバーを同梱しているため、テストしていないマイナーバージョンでは、生成がエラーを出さずに止まったままになることがあります。ロックされたバージョンを明示的に指定してください。
>
> ```bash
> uv tool install --force --with playwright==1.66.0 .
> ```
>
> PyPI からのインストール（`uv tool install gflow-cli`）は影響を受けません。公開されているバージョン範囲には上限があります。実際にインストールされているバージョンは `uv tool run --from gflow-cli python -c "import importlib.metadata as m; print(m.version('playwright'))"` で確認できます。

トラブルシューティングと複数アカウントの設定を含む 10 分間の詳しい手順は、**[USER_GUIDE：Journey 1](https://ffroliva.github.io/gflow-cli/docs/USER_GUIDE/#journey-1-first-time-setup-10-minutes)** を参照してください。

## gflow-cli はどの Google Flow モデルに対応していますか？

`gflow models list` は、インストール済みバージョンの全モデル一覧を表示します（低優先度の Veo 3.1 Lite である `veo-lite-lp` を含みます）。`retires on` 列は、保存済みセッションがある場合は Flow の最新のモデルカタログから提供終了日を読み取り（ページ読み込みなし、プロファイルごとに 24 時間キャッシュ。再読み取りは `--refresh`）、ない場合は組み込みの静的な日付にフォールバックします。ブラウザーは使わず、クレジットも消費しません。

| 種類 | モデル | 別名 | 最大長 / 参照画像数 |
|---|---|---|---|
| 動画 | Omni 1.2 Flash | `omni-1.2` | 15 秒、参照画像 7 枚 |
| 動画 | Veo 3.1 Lite | `veo-lite` | 8 秒、参照画像 3 枚 |
| 画像 | Nano Banana 2.1 | `nano2` | 参照画像 10 枚 |
| 画像 | Nano Banana 2 Lite | `nano2-lite` | 参照画像 3 枚 |
| 画像 | Nano Banana 3 | `nano3` | 参照画像 14 枚 |

Omni 1.1 Flash、Veo 3.1 Fast、Veo 3.1 Quality、Nano Banana Pro、Imagen 4 は Flow での提供が終了しました。gflow は送信前に拒否し、代わりのモデルを示します（[既知の問題](KNOWN_ISSUES.md#models-flow-has-retired)）。Nano Banana Pro は `--provider gemini` で引き続き使えます。

動画は 16:9 と 9:16、画像は 16:9、4:3、1:1、3:4、9:16 に加えて、Flow のアスペクト比ドロップダウンの 9 つの比率（`flow.google.com` の 8:1、4:1、21:9、3:2、5:4、1:8、1:4、2:3、4:5）に対応しています。アカウントで表示されるモデルと長さは Flow のプランによって異なります。このインストールで操作できる機能は `gflow capabilities` で確認できます。

## gflow-cli は Flow クレジットとアカウントをどのように保護しますか？

- **クレジットを消費するのは動画のみです。** 画像生成はクレジットを消費せず（1 日あたりの画像の利用枠に計上されます）、Scene の結合は無料です。
- **クレジットを消費できないサーバー。** `gflow mcp run --no-spend` は、クレジットを消費するツールを一切登録しないため、エージェントはそれらを呼び出すことができません。
- **複数クリップの実行では、確定前に費用を確認できます。** `video chain`、`video extend`、`movie run` は `--dry-run` で何も送信せずに計画を表示でき、`chain` と `extend` は消費前に確認を求めます。
- **二重課金はありません。** 課金されるリクエストは一度だけ送信し、自動で再試行することはありません。`gflow run --resume` は、書き出したすべてのファイルが残っていてローカルカタログと一致する行だけをスキップし、それ以外の行は再生成します。
- **すべてのエラーが課金の有無を示します。** gflow が送出するエラーには、CLI の `--json` 出力と MCP の応答の両方で、`charged: yes | no | maybe` と、ほぼすべての場合に `next_action`（`retry`、`reauth`、`reconcile`、`fix_input`）が含まれます（[ERRORS](https://ffroliva.github.io/gflow-cli/docs/ERRORS/)）。例外が 1 つあります。CLI の `media trash` の確認エラーには `next_action` がありません（MCP の対応ツールは `fix_input` を返します）。gflow の実行前に MCP のスキーマで拒否された呼び出しには、MCP SDK 自体のエラーが返ります。
- **送信間隔は調整しますが、偽装はしません。** gflow は送信のペースを調整し、引き続き Flow の画面を操作するコマンドはランダム化した操作タイミングを使います。ヘッドレスブラウザーは自身を `HeadlessChrome` と名乗ります。IP ローテーションは行わず、ユーザーが設定しない限りプロキシは使わず、既定ではフィンガープリントの偽装も行いません（[ACCOUNT_SAFETY](https://ffroliva.github.io/gflow-cli/docs/ACCOUNT_SAFETY/)）。
- **失敗は明確に通知します。** Flow の画面が変更されると、推測で処理を続けず、固有の終了コードで停止します（セレクターのずれは終了コード 23）。

## gflow-cli は他の Google Flow 自動化ツールとどう違いますか？

各プロジェクト自身の README を基に、2026-11-25 時点で比較しました。「—」は、その README に記載がないことを示します。

| | gflow-cli | [GTAI-1/flow-mcp](https://github.com/GTAI-1/flow-mcp) | [ByteLandTechnology/flow-mcp](https://github.com/ByteLandTechnology/flow-mcp) | [kodelyx/flow-agent](https://github.com/kodelyx/flow-agent) | [swissmarley/gflow-cli](https://github.com/swissmarley/gflow-cli) | [crisng95/flowkit](https://github.com/crisng95/flowkit) |
|---|---|---|---|---|---|---|
| 提供形態 | CLI と MCP サーバー（48 ツール）、両者の整合性を CI で強制 | MCP サーバー、ローカル Web パネル | MCP サーバー | CLI、MCP サーバー（ツール 5 個）、OpenAI 互換 REST API | CLI | Chrome 拡張機能、ローカル REST API、ダッシュボード |
| インストール | `uv tool install gflow-cli`（PyPI） | git clone、npm ビルド | npm、バイナリ | クローン、`pip install -e`、パッケージ化されていない Chrome 拡張機能、ブリッジプロセス | npm | git clone、パッケージ化されていない拡張機能を読み込み |
| 公式 MCP Registry | あり | — | — | — | MCP なし | MCP なし |
| HTTP 経由の MCP | あり（`gflow serve`） | — | — | SSE（同プロジェクトの `docs/MCP_GUIDE.md` による） | MCP なし | MCP なし |
| macOS / Windows / Linux | 3 つすべて | macOS、Windows | 3 つすべて | — | — | macOS、Linux。Windows は WSL または Git Bash 経由 |
| ライセンス | MIT | — | MIT | MIT（README の記載。リポジトリにライセンスファイルなし） | MIT | MIT |
| 動画、画像、開始/終了フレーム、参照 | あり | あり | あり | テキストと画像からの動画生成、テキストから画像 | あり | あり |
| 8 秒を超える延長 | あり | あり | あり | — | あり（148 秒まで） | — |
| キャラクター | あり | あり（編集可） | あり（編集可） | — | あり | あり |
| アップスケール | 動画 4K/1080p、画像 2K/4K | 1080p、2K | — | — | 2K、4K | 画像の 2K/4K 書き出し。動画のアップスケールは未移植 |
| OpenAI 互換 API | 画像（`gflow serve` の `POST /v1/images/generations` と `/v1/images/edits`）。動画は予定（[#1365](https://github.com/ffroliva/gflow-cli/issues/1365)） | — | — | あり | — | — |
| 複数の Google アカウントのクレジットをまとめて利用 | なし（呼び出しごとに 1 プロファイル。`gflow auth use` で切り替え） | — | — | あり | — | — |
| エージェントの消費禁止（`--no-spend`） | あり | — | — | — | — | — |
| すべてのエラーに `charged` フィールド | あり | — | — | — | — | — |
| 呼び出しごとのクレジット上限 | あり（`--max-credits`、Flow 自体の見積もりを参照） | あり（`max_credits`） | — | — | — | — |
| 動画から動画への編集 | あり（`video edit`、flow.google.com。最大 5 つの参照を付けたローカルファイル、またはクリップ） | あり | あり | — | — | — |
| ナレーション音声 | あり（voice tts：edge-tts、Gemini、ElevenLabs の音声） | あり | — | — | — | あり |
| 字幕 | あり（`video captions`、`.srt` 書き出し） | あり | — | — | — | — |
| クリップの結合 | あり（サーバー側の `scene create`、または音楽とナレーションを付けたローカルの `video assemble`） | あり（音楽とナレーション付き） | — | — | あり（scene） | あり（音楽とナレーション付き） |
| エージェントモードの画像一括生成 | 予定（[#1361](https://github.com/ffroliva/gflow-cli/issues/1361)） | あり | — | — | — | — |
| Web コントロールパネル | 予定（[#1364](https://github.com/ffroliva/gflow-cli/issues/1364)） | あり | — | — | — | あり |
| 機械可読の自己記述 | `capabilities`、`--help --json`、`models`、`llms.txt`、エージェントスキル | — | — | — | — | エージェントスキル |
| 毎リリースを実際の Flow で動作検証 | あり（v0.54.0 以降） | — | — | — | — | — |

予定している項目の全一覧は [#1367](https://github.com/ffroliva/gflow-cli/issues/1367) にあります。表の内容の訂正は、Issue またはプルリクエストで受け付けています。

## よくある質問

### gflow-cli は Google の公式ツールですか？

いいえ。ご自身がサインインしている Google Flow セッションを操作する、独立した MIT ライセンスのプロジェクトです。

### これは npm や JSR にある gflow-cli パッケージですか？

いいえ。npm や JSR の Node.js パッケージなど、他のプロジェクトも同じ名前を使っています。この gflow-cli は PyPI で配布している Python パッケージで、[github.com/ffroliva/gflow-cli](https://github.com/ffroliva/gflow-cli) で保守され、MCP Registry に `io.github.ffroliva/gflow-cli` として掲載されています。

### Gemini や Vertex AI の API キーは必要ですか？

いいえ。gflow-cli はデフォルトでは、従量課金の API ではなく、お使いの Google アカウントの Flow 利用権と Flow クレジットを使います。任意で [`image t2i` / `i2i --provider gemini`](docs/USAGE.md#images-through-the-gemini-api) を指定すると、ご自身の Gemini API キーを使い、料金は Google から請求されます。

### 費用はかかりますか？

ツールは無料です。動画生成は Flow クレジットを消費します。画像生成はクレジットを消費しませんが、1 日あたりの画像の利用枠に計上されます。

### AI エージェントが確認なしにクレジットを消費することはありますか？

`gflow mcp run --no-spend` を登録した場合はありません。クレジットを消費するツールは一切登録されないためです。また、Claude Code プラグインは無効の状態で配布されます。

### ヘッドレスやサーバー上で動作しますか？

ほとんどは動作します。サインインには一度だけディスプレイが必要です。その後、計測済みの画像と動画の形式は、ヘッドレスの Chrome で reCAPTCHA トークンを発行し、ウィンドウを表示せずに直接 HTTP で Flow に送信します。引き続き Flow の画面を操作するコマンド（例：`video edit`、`character create`、参照が 2 つ以上の `video r2v`）はヘッド付きのウィンドウを開くため、ディスプレイが必要です（`video extend`、`media trash`/`restore`、ローカル参照 1 つの `image i2i`、720p と 270p の動画書き出し、計測済みキーを明示し、上限を指定したテキストからの動画生成、ローカル画像 1 枚を参照とする動画生成、単純な `movie run` も画面を操作しますが、ヘッドレスです）。これらのヘッド付きコマンドを Linux サーバーで実行するには Xvfb が必要です。コマンドごとの一覧は [BROWSER_MODES](https://ffroliva.github.io/gflow-cli/docs/BROWSER_MODES/) にあります。macOS、Linux、および labs.google の Flow が提供されるアカウントは未計測です（[アーキテクチャ](#アーキテクチャと現在の制限)を参照）。

### labs.google だけでなく flow.google.com にも対応していますか？

はい。両方の Flow フロントエンドを操作でき、Flow がアカウントに提供するホストに応じてドライバーを選択します。flow.google.com では、テキストからの動画生成と、ローカルファイルを使った画像からの動画生成および参照からの動画生成に対応しています。また、Nano Banana の画像生成、1 セグメントの延長、画像と動画のアップスケール、`@Name` によるキャラクター指定にも対応しています。まだ移植していない機能は、引き続き labs ドライバーを使います（[アーキテクチャ](#アーキテクチャと現在の制限)）。

### どの Python バージョンが必要ですか？

Python 3.12〜3.14 です。3.11 は非推奨で、3.15 は未対応です。`uv tool install gflow-cli` が自動的に対応します。

### Google Flow の API はありますか？

Google は Flow の公開 API を提供していません。gflow-cli は、ご自身がサインインしている Flow セッションを操作し、コマンドラインツール、MCP ツール、OpenAI 互換の画像エンドポイント（`gflow serve`：`POST /v1/images/generations`、`/v1/images/edits`、`GET /v1/models`）として提供します。

### Veo 3 の CLI はありますか？

はい。`gflow video t2v`、`i2v`、`r2v` はターミナルから Veo 3.1 の動画を生成し、同じ操作は MCP ツールとしても利用できます。Omni モデルも同じコマンドを使います。

### Google Flow はどの地域で利用できますか？

Google は、対応する国と地域を [Where you can use Google Flow](https://support.google.com/flow/answer/16353544) に掲載しています。gflow-cli が利用地域を追加することはありません。ネットワークでプロキシやパッケージミラーが必要な場合は、[プロキシやパッケージミラーを経由する場合](https://ffroliva.github.io/gflow-cli/docs/USER_GUIDE/#15-behind-a-proxy-or-a-package-mirror)を参照してください。


## gflow-cli で制作した作品：話すアバター

[![gflow-cli で制作した Google Flow のアバター Avalyn：YouTube で視聴](https://img.youtube.com/vi/4In3FZYw5S4/maxresdefault.jpg)](https://youtu.be/4In3FZYw5S4)

Avalyn は一貫した 1 人のキャラクターで、3 つのカメラアングルから 3 つのセリフを話します。すべてのショットは、Flow の UI を一切クリックせず、gflow-cli を使って Google Flow で生成しました（ポートレートは Nano Banana 2、各テイクは Veo Omni 1.2 Flash）。声を持つキャラクター、参照からの動画生成による 3 テイク、テイクごとのリップシンク確認、そしてそれらを結合する `gflow video assemble` で構成されています。テレビ風のグラフィックは [Remotion のコンポジション](https://github.com/ffroliva/gflow-cli-remotion)です。

**ご自身でも作れます：** [アバター動画のレシピ](https://ffroliva.github.io/gflow-cli/docs/AVATAR_VIDEO_RECIPE/)に要件、エンジン、すべてのコマンドを掲載しています。[`examples/avatar-video/`](examples/avatar-video/) には、プロンプトと、全工程を通して実行するスクリプトがあります（Flow クレジットは最大 48）。このスクリプトは `SKIP_QA` を設定しない限りリップシンクを確認しますが、セリフの内容は確認しません。完成版を公開する前に、各テイクを視聴してください。

## サンプル

コマンド 1 つで、実際の Flow の出力が得られます。左：`gflow image t2i` で写実的なシーンをライブラリに生成。右：フレーム間の変換。

![gflow-cli のサンプル：テキストから画像の生成と、フレーム変換の前後比較](https://raw.githubusercontent.com/ffroliva/gflow-cli/main/docs/assets/examples.webp)

## デモ

![gflow image t2i が 9:16 のプロンプトを 1 件実行し、structlog の出力をストリーミングして、PNG をディスクに書き込む様子](https://raw.githubusercontent.com/ffroliva/gflow-cli/main/docs/assets/example-run.gif)

ログイン済みの Flow プロファイルに対する、`gflow image t2i "..." --aspect 9:16 --model nano2` の 1 回の呼び出しです。ターミナルには実行中の `structlog` の JSON が流れ、続いて書き込まれた PNG のパスが表示されます。Chrome は reCAPTCHA トークンを発行するためだけにヘッドレスで起動します。リクエスト自体は直接 HTTP で Flow に送られるため、ブラウザーウィンドウは開きません。

この録画は [`scripts/record_demo.ps1`](scripts/record_demo.ps1)（Windows、OBS、ffmpeg、gifski）で再現できます。左右分割表示を含むその他の形式：**[docs/DEMOS.md](docs/DEMOS.md)**。

## ドキュメント

[**docs/INDEX.md**](docs/INDEX.md) が全ドキュメントの総合案内です。主なリンク：

**利用データ：** gflow はローカルに利用回数のカウンターを保存し、対話形式の通知の後（EU/EEA では明示的な同意の後）、識別子を含まない週次の集計値をアップロードします。[プライバシー通知](https://ffroliva.github.io/gflow-cli/docs/TELEMETRY/)と[無効にする方法](https://ffroliva.github.io/gflow-cli/docs/TELEMETRY/#turn-usage-uploads-off-or-on)を参照してください。

| トピック | 参照先 |
|---|---|
| 🎯 **はじめに** | [User Guide](https://ffroliva.github.io/gflow-cli/docs/USER_GUIDE/) · [Usage](https://ffroliva.github.io/gflow-cli/docs/USAGE/) · [Configuration](https://ffroliva.github.io/gflow-cli/docs/CONFIGURATION/) |
| **ストレージとカタログ** | [External Storage](https://ffroliva.github.io/gflow-cli/docs/EXTERNAL_STORAGE/) · [Data Layer](https://ffroliva.github.io/gflow-cli/docs/DATA_LAYER/) |
| 🎭 **キャラクター** | [Characters](https://ffroliva.github.io/gflow-cli/docs/CHARACTER/)、再利用できる被写体（`gflow character`） |
| 🤖 **エージェントと自動化** | [Instructions](https://ffroliva.github.io/gflow-cli/docs/INSTRUCTIONS/)（`gflow instructions`、永続的な指示カード） · [Movie](https://ffroliva.github.io/gflow-cli/docs/MOVIE/)（`gflow movie`、複数シーンのマニフェスト） · [Tools](https://ffroliva.github.io/gflow-cli/docs/TOOLS/)（`--tool`、プロンプトの書き換え） · [MCP server](https://ffroliva.github.io/gflow-cli/docs/MCP/)（`gflow mcp run` / `gflow serve`） |
| 🔐 **認証とセッション** | [Authentication](https://ffroliva.github.io/gflow-cli/docs/AUTHENTICATION/) · [Known issues](KNOWN_ISSUES.md) |
| 📣 **インストール元** | [Marketplaces](docs/MARKETPLACES.md)（各配布チャネルと実際の提供内容） · [Container](docs/CONTAINER.md)（コンテナイメージが内部情報の確認はできても生成はできない理由） |
| 🏗️ **内部構造** | [Architecture](https://ffroliva.github.io/gflow-cli/docs/ARCHITECTURE/) · [Security](https://ffroliva.github.io/gflow-cli/docs/SECURITY/) · [Usage data notice](https://ffroliva.github.io/gflow-cli/docs/TELEMETRY/) · [Debugging](https://ffroliva.github.io/gflow-cli/docs/DEBUGGING/) |
| 📦 **リリース** | [Changelog](CHANGELOG.md) · [Roadmap](ROADMAP.md) · [Release protocol](RELEASE.md) · [Project status](docs/PROJECT_STATUS.md) |
| 🤝 **コントリビューション** | [Contributing](CONTRIBUTING.md) · [Development](https://ffroliva.github.io/gflow-cli/docs/DEVELOPMENT/) · [GitHub workflow](docs/GITHUB.md) |

## AI エージェントと LLM 向け

gflow-cli には、エージェント向けの入口が 4 つあります。お使いのツールが最初に読み込むものを選んでください。

| ファイル | 対象 | ツール |
|---|---|---|
| [**AGENTS.md**](AGENTS.md) | 汎用のコーディングエージェント仕様 | Cursor · Codex · Aider · Antigravity · Jules · Devin · Windsurf · Zed · Warp · opencode · Copilot |
| [**CLAUDE.md**](CLAUDE.md) | Claude Code が自動的に読み込むメモリ | Claude Code |
| [**llms.txt**](llms.txt) | LLM 向けの要約（llmstxt.org 形式） | ChatGPT、Claude、Gemini に貼り付けてモデルに内容を把握させます |
| [`skills/gflow-cli/SKILL.md`](skills/gflow-cli/SKILL.md) | Claude Code Skill | `~/.claude/skills/` にシンボリックリンクを作成 |

エージェントは、CLI から直接コマンドツリー全体を読み取ることもできます：`gflow --help --json`。セッションごとに一度、`gflow docs overview` を読む必要があります（MCP サーバーは同じ概要を初期化時の指示として送信します）。MCP クライアントは、公開されているすべてのページ（または個々の `##` セクション）をリソース `gflow://docs`、`gflow://docs/{topic}`、`gflow://docs/{topic}/{section}` として読み取れます。各エラーの `docs` メンバーは、次に読むべきトピックを示します。

MCP クライアントの接続方法は、[Claude Code、Cursor、Codex を Google Flow に接続するには？](#claude-codecursorcodex-を-google-flow-に接続するには)を参照してください。

どのエージェントも 1 行で導入できます。お使いのエージェントに次の文を貼り付けてください。

> *"[AGENTS.md](https://github.com/ffroliva/gflow-cli/blob/main/AGENTS.md) と [docs/INDEX.md](https://github.com/ffroliva/gflow-cli/blob/main/docs/INDEX.md) を読んでから、私の Flow のバッチ作業を手伝ってください。"*

## アーキテクチャと現在の制限

```text
gflow CLI / MCP server
   ├─ measured shapes ─→ headless Chrome mints the reCAPTCHA token ─→ direct HTTP ─→ Flow
   └─ other surfaces  ─→ headed Chrome drives Flow's interface (ui_automation)    ─→ Flow
```

**現在の通信方式。** 計測済みのリクエスト形式では、gflow-cli は reCAPTCHA トークンを発行するためだけに Chrome をヘッドレスで起動し、直接 HTTP でリクエストを Flow に送信します。対象は、テキストから画像、計測済みの画像参照形式または保存済みキャラクター 1 体を使う画像から画像、参照を持たない `gflow run` の画像の行、計測済みの設定でのテキストから動画、ローカルの開始フレームからの画像から動画、1080p の動画アップスケール、2K の画像アップスケールです。`gflow serve` と `gflow mcp run` も同じルールに従います。Flow は一部の送信を、課金せずに異常なアクティビティとして拒否します。このような拒否は、新しいヘッドレスブラウザープロセスから 1 回だけ再試行します（`auto` の画像アップスケールではヘッド付き）。`GFLOW_CLI_BROWSER_VISIBILITY`（`auto`、`headless`、`headed`。既定は `auto`）または `--browser-visibility headed` でウィンドウを表示できます。コマンドごとの一覧は [BROWSER_MODES](https://ffroliva.github.io/gflow-cli/docs/BROWSER_MODES/) にあり、根拠は[直接動画生成とヘッドレスでのトークン発行の調査](https://github.com/ffroliva/gflow-cli/blob/main/docs/superpowers/spikes/2026-11-27-direct-video-and-headless-mint.md)（[#1371](https://github.com/ffroliva/gflow-cli/issues/1371)）です。v0.108.0 より前の動作方式は、[ARCHITECTURE § Before v0.108.0](https://ffroliva.github.io/gflow-cli/docs/ARCHITECTURE/#before-v01080-a-headed-browser-for-generation) にのみ記録しています。

**2 つの Flow フロントエンド：** Google は、アカウントを `labs.google` から `flow.google.com` へ移行しています（[#639](https://github.com/ffroliva/gflow-cli/issues/639)）。製品は同じですが、ウィジェットツールキットと通信プロトコルが異なります（`aisandbox-pa` ではなく `batchexecute`）。移行先向けドライバーの対応範囲は次のとおりです。

- テキストから動画、ローカルの開始/終了フレームまたは同じ `--project` のカタログに登録されたキャプション付き画像 UUID を使った画像からの動画生成、ローカルファイルを参照とする動画生成。
- テキストから画像、ローカルファイルからの画像から画像。
- 1 セグメントの `video extend`。

画像生成は Nano Banana 2.1（`nano2`、[#958](https://github.com/ffroliva/gflow-cli/issues/958)）、2 Lite、3（`nano3`、[#1922](https://github.com/ffroliva/gflow-cli/issues/1922)）に対応しています。5 つの標準アスペクト比（16:9、4:3、1:1、3:4、9:16）に加え、アスペクト比ドロップダウンの追加の 9 つの比率（8:1、4:1、21:9、3:2、5:4、1:8、1:4、2:3、4:5、[#1967](https://github.com/ffroliva/gflow-cli/issues/1967)。UI 経路を使い、Flow のドロップダウンがないアカウントでは終了コード 11 で拒否されます）と、1～4 の枚数に対応します。通信層では既存のプロジェクトが必要です。画像では `@Name` でキャラクターを指定できます。参照から動画では、`--reference-entity` と `--reference-entity-name` で名前付きのキャラクターを指定します（[#723](https://github.com/ffroliva/gflow-cli/issues/723)）。**エージェント専用**のコンポーザー（[#799](https://github.com/ffroliva/gflow-cli/issues/799)）が提供されるアカウントでは、テキストから画像とテキストから動画のみ利用できます。画像の `--ref <uuid>`（[#995](https://github.com/ffroliva/gflow-cli/issues/995)）と、動画の `i2v` の `--initial-frame` / `--end-frame <uuid>`（[#1542](https://github.com/ffroliva/gflow-cli/issues/1542)；キャプションは #2280 以降任意）は、同じ `--project` に Flow のキャプション付きでカタログに記録されている場合、アップロードせずにその場で指定されます。別のプロジェクトの画像、または gflow がカタログに登録していない画像の `--ref <uuid>` は、直接 HTTP で id を指定して送信する方法に限られます。既定の `nano2` モデルでは、計測済みの 5 つの標準アスペクト比（16:9、4:3、1:1、3:4、9:16）のいずれかで参照 1 つ、または 9:16、枚数 1 でキャプション付きの参照を最大 4 つ指定できます。`nano3` では、3:4、枚数 1 でキャプション付きの参照を 2～5 つ指定できます。`nano2-lite`、`nano3` では、9:16、枚数 1、`--thinking-level` なしの場合に限り参照 1 つを指定できます（[#933](https://github.com/ffroliva/gflow-cli/issues/933)、[#1906](https://github.com/ffroliva/gflow-cli/issues/1906)、[#1922](https://github.com/ffroliva/gflow-cli/issues/1922)）。ドロップダウンの比率では、このような UUID は拒否されます（終了コード 36）。

次の機能は、移植されるまで labs ドライバーを使います：その他の UUID メディア参照、名前のないエンティティ id、指示カード、および対応表の残りの項目（`GFLOW_CLI_FLOW_HOST`、[CONFIGURATION](https://ffroliva.github.io/gflow-cli/docs/CONFIGURATION/#gflow_cli_flow_host) を参照）。

**残っている制限事項。**

- 初回の `auth login` は対話形式で、ディスプレイが必要です。
- ローカル画像 2 枚以上を参照とする動画生成、`video edit`、終了フレーム付きの画像から動画、直接経路の対象外となるクリップの 1080p アップスケール、`scene create`、`character create`、`instructions`、キャラクターまたは指示カードを含む `movie run`、および計測済みキーを明示したテキストから動画を除く、クレジット上限（`--max-credits`、MCP の `max_credits`）を指定したその他の動画実行は、引き続きヘッド付きブラウザーで Flow の画面を操作します。flow.google.com の `video extend` はヘッドレスで操作し、`media trash`/`restore` はブラウザーなしまたはヘッドレスで実行し、既存のプロジェクトでローカルの `--ref` ファイル 1 つから行う画像から画像は、リクエストが本来直接経路になる場合はヘッドレスで実行し、ローカル画像 1 枚を参照とする動画生成と単純な `movie run` はヘッドレスで実行し、720p、GIF、（未計測の）4K の動画アップスケールはヘッドレスで実行します。各 UI 操作は [#1554](https://github.com/ffroliva/gflow-cli/issues/1554) でヘッドレスでの動作を計測しました。ヘッド付きのままの操作の根拠は [BROWSER_MODES](https://ffroliva.github.io/gflow-cli/docs/BROWSER_MODES/) にあります。
- 計測していないリクエスト形式は、画面操作の経路にフォールバックします。
- ヘッドレスでのトークン発行は、Windows 上で、flow.google.com が提供されるアカウントでのみ計測しました。macOS、Linux、および labs.google の Flow が提供されるアカウントは未計測です。
- ヘッドレスブラウザーは自身を `HeadlessChrome` と名乗ります。これはステルス技術ではなく、今後 Google が異なる扱いをする可能性があります。

## プロジェクトの状況

**ベータ版です。** 次の機能は `ui_automation` でエンドツーエンドに動作します。

- 画像：t2i、i2i、upload、upscale、batch。
- 動画：t2v、i2v、r2v、chain、extend、upscale。
- 入力に応じてモードを選択する `image generate` と `video generate`。
- 6 種類の動画モデルからの選択（Veo 3.1 と Omni）と、`--duration`、`--count`。

単発の生成以外の機能：

- `gflow movie` は複数シーンのマニフェストをレンダリングします。
- `gflow instructions` は永続的な Agent Mode の指示カードを管理します（クレジット不要）。
- `gflow character` は再利用できる被写体を扱います。
- `gflow scene` はクレジット不要のサーバー側結合を行います。
- `--tool` はプロンプト書き換えツールを適用します。

MCP サーバー（stdio は `gflow mcp run`、Streamable HTTP は `gflow serve`）は、主要な機能を AI エージェントに提供します。CI で強制する CLI と MCP の整合性の取り決めにより、両者の機能の一致が保たれます。

マイルストーンの全履歴は [CHANGELOG.md](CHANGELOG.md)、プロジェクトの今後の方向性は [ROADMAP.md](ROADMAP.md) を参照してください。

## gflow-cli を支援する

gflow-cli は 1 人で保守しています。すべてのリリースは実際の Google Flow で検証しており、実際の AI クレジットを消費します。スポンサーシップはこの検証の費用に充てられます。

[![Sponsor $5 one-time](https://img.shields.io/badge/☕_sponsor-$5_one--time-ea4aaa?logo=githubsponsors&logoColor=white)](https://github.com/sponsors/ffroliva/sponsorships?frequency=one-time&amount=5)
[![Sponsor $5 a month](https://img.shields.io/badge/💖_sponsor-$5_a_month-ea4aaa?logo=githubsponsors&logoColor=white)](https://github.com/sponsors/ffroliva/sponsorships?frequency=monthly&amount=5)

業務で gflow-cli を利用している方、または利用者に情報を届けたい方へ。企業は、このページに注目バナーやスポンサー行を掲載するスポンサーになれます。いずれも計測用リンク付きです。詳細：[docs/SPONSORS.md](https://ffroliva.github.io/gflow-cli/docs/SPONSORS/)。

フォークで gflow-cli を修正しましたか？ ぜひ [Issue を作成](https://github.com/ffroliva/gflow-cli/issues)するか、プルリクエストを送ってください。本家に取り込まれた修正は、すべての利用者の役に立ちます。

### 殿堂

まだスポンサーはいません。<a href="https://github.com/sponsors/ffroliva/sponsorships?frequency=one-time&amp;amount=5">最初のスポンサーになりませんか</a>。公開スポンサーは全員ここに掲載されます。

## ライセンスと法的事項

[MIT License](LICENSE) © 2026 Flavio Oliva (`ffroliva`)。MIT ライセンスが対象とするのは `gflow-cli` のコードのみです。Flow、Veo モデルの出力、その他の Google サービスに関する権利は一切付与しません。生成物には Google 自体の規約（Labs 追加利用規約と、プラン固有のサブスクリプション規約）が適用されます。[DISCLAIMER](DISCLAIMER.md) を参照してください。

## 謝辞

- [`edge-tts`](https://github.com/rany2/edge-tts)：非公開のクラウド API を利用するコミュニティ SDK の設計の参考にしました。
- [`googleapis/python-genai`](https://github.com/googleapis/python-genai)：公式の Veo SDK。今後のプロバイダー版リリースで対応する可能性があります。
- [Keysight, *Google Labs – Flow AI with Veo3: A Network Traffic Analysis*](https://www.keysight.com/blogs/en/tech/nwvs/2025/08/04/google-flow-ai-har-analysis)：経路パターンの検証に役立った、独立した通信キャプチャです。

---

## 統計

[![GitHub stars](https://img.shields.io/github/stars/ffroliva/gflow-cli?style=social&cacheSeconds=3600)](https://github.com/ffroliva/gflow-cli/stargazers)
[![GitHub forks](https://img.shields.io/github/forks/ffroliva/gflow-cli?style=social&cacheSeconds=3600)](https://github.com/ffroliva/gflow-cli/network/members)
[![GitHub watchers](https://img.shields.io/github/watchers/ffroliva/gflow-cli?style=social&cacheSeconds=3600)](https://github.com/ffroliva/gflow-cli/watchers)
[![GitHub issues](https://img.shields.io/github/issues/ffroliva/gflow-cli?cacheSeconds=3600)](https://github.com/ffroliva/gflow-cli/issues)
[![GitHub pull requests](https://img.shields.io/github/issues-pr/ffroliva/gflow-cli?cacheSeconds=3600)](https://github.com/ffroliva/gflow-cli/pulls)
[![GitHub last commit](https://img.shields.io/github/last-commit/ffroliva/gflow-cli?cacheSeconds=3600)](https://github.com/ffroliva/gflow-cli/commits/main)
[![GitHub repo size](https://img.shields.io/github/repo-size/ffroliva/gflow-cli?cacheSeconds=3600)](https://github.com/ffroliva/gflow-cli)
[![PyPI downloads](https://static.pepy.tech/badge/gflow-cli/month)](https://pepy.tech/project/gflow-cli)

### プロジェクトの品質

[![Quality Gate Status](https://sonarcloud.io/api/project_badges/measure?project=ffroliva_gflow-cli&metric=alert_status)](https://sonarcloud.io/summary/new_code?id=ffroliva_gflow-cli)
[![Release](https://github.com/ffroliva/gflow-cli/actions/workflows/release.yml/badge.svg)](https://github.com/ffroliva/gflow-cli/actions/workflows/release.yml)
[![Type checked: pyright](https://img.shields.io/badge/type%20checked-pyright-blue.svg)](https://github.com/microsoft/pyright)
[![Code style: ruff](https://img.shields.io/badge/code%20style-ruff-000000.svg)](https://github.com/astral-sh/ruff)
[![Tests: TDD](https://img.shields.io/badge/tests-TDD-brightgreen.svg)](CONTRIBUTING.md)
[![Platforms: macOS · Windows · Linux](https://img.shields.io/badge/platforms-macOS%20%C2%B7%20Windows%20%C2%B7%20Linux-lightgrey.svg)](https://ffroliva.github.io/gflow-cli/docs/CONFIGURATION/)
[![Ask DeepWiki](https://img.shields.io/badge/Ask-DeepWiki-1f6feb.svg)](https://deepwiki.com/ffroliva/gflow-cli)

### Star の推移

<!-- DO NOT strip `sealed_token` from the URLs below. GitHub restricted the public
     /stargazers endpoint (2026-06-30), so star-history can only build this chart from a
     token-authenticated request. Its per-repo cache expires in <3 days, so a tokenless
     URL renders a "GitHub restricted access to star data" placard — served as HTTP 200,
     which is why nothing catches it. `.github/workflows/star-history-watch.yml` probes
     for exactly that. The token is sealed with star-history's key and grants metadata
     read on a public repo; it is safe in a public README, and they recommend it. -->
<picture>
  <source media="(prefers-color-scheme: dark)" srcset="https://api.star-history.com/chart?repos=ffroliva/gflow-cli&type=date&theme=dark&legend=top-left&sealed_token=7kTiE_HExjjY2aT7O-_hMxY_Mf6n-ET17mi_RXcRjCSS5rHSBDMd7xFYCzT_yaXhAXrgF8AGTQc6mny_qfuJc7473KGqb-5U41Dpu-tpZIS1IYl-xVQR9ziGJtL0KWQVyWZU1IoUmLWwo43PhgVTo4MJfmWOvluFJq2zlGxE_iLl9wMRgpwQaiC4ufOK" />
  <img alt="Star history chart for ffroliva/gflow-cli" src="https://api.star-history.com/chart?repos=ffroliva/gflow-cli&type=date&legend=top-left&sealed_token=7kTiE_HExjjY2aT7O-_hMxY_Mf6n-ET17mi_RXcRjCSS5rHSBDMd7xFYCzT_yaXhAXrgF8AGTQc6mny_qfuJc7473KGqb-5U41Dpu-tpZIS1IYl-xVQR9ziGJtL0KWQVyWZU1IoUmLWwo43PhgVTo4MJfmWOvluFJq2zlGxE_iLl9wMRgpwQaiC4ufOK" />
</picture>

`gflow-cli` が時間の節約に役立った場合は、リポジトリに ⭐ を付けてください。最も手軽にプロジェクトを支援できる方法です。
