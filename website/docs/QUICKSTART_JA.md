---
description: "gflow-cli 日本語クイックスタート：インストールとサインインのあと、コマンドラインや AI アシスタント（MCP）から Google Flow を使い、Veo の動画と Nano Banana の画像を生成します。インストール手順、生成の例、Claude Code と Codex の接続方法を掲載しています。"
---

# Google Flow の MCP サーバーとコマンドラインツール：クイックスタート

Google Flow の MCP サーバー兼コマンドラインツールである gflow-cli は、オープンソースの非公式ツールです。
ターミナル、スクリプト、AI アシスタントから Google Flow を使い、Veo / Omni の動画と Nano Banana の
画像を生成できます。ご自身の Google アカウントを使います。動画の生成には Flow クレジットを消費し、画像には 1 日あたりの
上限があります。

## 必要なもの（Requirements）

- Google Flow を利用できる Google アカウント。Flow を利用できない国や地域もあるため、
  [Google の公式な提供地域一覧](https://support.google.com/flow/answer/16353544)を確認してください。
- [`uv`](https://docs.astral.sh/uv/)（インストールに使います）。
- Google Chrome（サインインに使います）。初回のサインインには画面が必要です。

## インストールとサインイン（Install）

```bash
uv tool install gflow-cli
uv tool run --from gflow-cli playwright install chromium
gflow auth login --browser chrome
```

## 画像と動画の生成（Generate）

```bash
# テキストから画像を生成
gflow image t2i "朝もやの山、水墨画風"

# 画像から動画を生成（Flow クレジットを消費します。your-image.png は手元の画像に置き換えてください）
gflow video i2v ./your-image.png "カメラがゆっくり寄り、木の葉が風に揺れる"
```

コマンドが終了コード 46 で止まった場合は、Flow のウェブ画面で画像を 1 枚手動でアップロードして確認画面に
同意してから、もう一度実行してください。

画像から動画を生成するその他のオプションは、[Image to video](IMAGE_TO_VIDEO.md)（英語）を参照してください。

## AI アシスタントへの接続（MCP）

```bash
gflow mcp setup                  # このマシンで見つかったすべてのクライアントを設定
gflow mcp setup --target cursor  # Cursor のみ
```

クライアントごとの手順（いずれも英語）：[Claude Code](GOOGLE_FLOW_CLAUDE_CODE.md)、
[Codex](GOOGLE_FLOW_CODEX.md)、[Antigravity](GOOGLE_FLOW_ANTIGRAVITY.md)。

## 関連ページ（Links）

- [日本語の README](https://github.com/ffroliva/gflow-cli/blob/develop/README.ja.md)
- [コマンドリファレンス](USAGE.md)（英語）
- [アカウントの安全性](ACCOUNT_SAFETY.md)（英語）
