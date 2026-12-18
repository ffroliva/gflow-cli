---
description: "gflow-cli 中文快速上手：安装并登录后，用命令行或 AI 助手（MCP）调用 Google Flow 生成 Veo 视频和 Nano Banana 图片。包含安装步骤、文生图与图生视频示例、Claude Desktop 和 Cursor 的接入方法，以及账号与地区要求。"
---

# 中文快速上手：Google Flow 命令行工具与 MCP 服务器

gflow-cli 是一个开源的非官方工具，用于在终端、脚本或 AI 助手中使用 Google Flow。
它可以生成 Veo 3.1 / Omni 视频和 Nano Banana 图片。生成费用计入你自己 Google 账号的 Flow 额度。

## 使用条件（Requirements）

- 一个可以访问 Google Flow 的 Google 账号。Flow 并非在所有国家和地区提供，请先查看
  [Google 官方的可用地区列表](https://support.google.com/flow/answer/16353544)。
- [`uv`](https://docs.astral.sh/uv/)（用于安装）。
- 已安装 Google Chrome（登录在其中进行），首次登录需要图形界面。

## 安装与登录（Install）

```bash
uv tool install gflow-cli
uv tool run --from gflow-cli playwright install chromium
gflow auth login --browser chrome
```

## 生成图片和视频（Generate）

```bash
# 文生图
gflow image t2i "水墨风格的山间清晨"

# 图生视频（消耗 Flow 积分；把 your-image.png 换成你自己的图片）
gflow video i2v ./your-image.png "镜头缓缓推进，树叶随风摆动"
```

如果命令以退出码 46 停止，请先在 Flow 网页上手动上传一张图片并接受确认，然后重新运行。

更多图生视频参数见 [图生视频](IMAGE_TO_VIDEO.md)（英文）。

## 接入 AI 助手（MCP）

```bash
gflow mcp setup                  # 配置本机检测到的所有客户端
gflow mcp setup --target cursor  # 仅 Cursor
```

详见 [MCP 服务器文档](MCP.md)（英文）。

## 更多资料（Links）

- [完整的中文 README](https://github.com/ffroliva/gflow-cli/blob/main/README.zh-CN.md)
- [命令参考](USAGE.md)（英文）
- [账号安全](ACCOUNT_SAFETY.md)（英文）
