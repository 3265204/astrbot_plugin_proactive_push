<div align="center">
  <img src="./logo.png" alt="AstrBot Webhook Receiver Logo" width="150" />
  <h1>AstrBot 多入口 Webhook 通知推送</h1>
  <p>接收多个外部服务的 Webhook 通知，并安全推送到指定 AstrBot 群聊或私聊</p>
  <p>
    <img src="https://img.shields.io/badge/AstrBot-plugin-5C6BC0" alt="AstrBot Plugin" />
    <img src="https://img.shields.io/badge/version-v1.1.0-00A67E" alt="Version v1.1.0" />
    <img src="https://img.shields.io/badge/AstrBot-%3E%3D4.18-2196F3" alt="AstrBot >=4.18" />
    <img src="https://img.shields.io/badge/Python-3.10%2B-3776AB" alt="Python 3.10+" />
    <a href="./LICENSE">
      <img src="https://img.shields.io/badge/license-MIT-8A2BE2" alt="MIT License" />
    </a>
  </p>
</div>

---

> [!IMPORTANT]
> 首次使用请阅读“快速配置”，尤其注意复制**完整 API Key**，不要使用列表中
> 显示的 12 位前缀。

每个外部系统使用独立的 URL、Token 和一组目标会话，可以分别路由、停用或
轮换密钥。同一个 Webhook 请求会依次推送到该入口配置的全部目标 UMO。插件
支持 JSON、UTF-8 纯文本、网络图片及 Base64 图片。

插件提供独立的管理页面，可直接复制自动生成的 URL、Headers 和消息体模板。

## 安装

可直接在 AstrBot 插件市场安装，也可以在 WebUI 上传 ZIP。手动安装时，将项目
目录复制到：

```text
AstrBot/data/plugins/astrbot_plugin_webhook_receiver
```

安装后重载插件。要求 AstrBot `>=4.18`。

## 快速配置

1. 在 AstrBot “设置 → API Keys”创建 API Key，仅勾选 `plugin` scope，并立即
   复制创建页面显示的完整 Key。
2. 打开插件配置，填写：
   - **AstrBot 对外访问地址**：例如 `https://astrbot.example.com`，必须能被
     Webhook 发送方访问
   - **AstrBot API Key**：上一步复制的完整 Key
3. 新增 Webhook 入口，填写：
   - **入口 ID**：例如 `monitor`
   - **推送目标 UMO**：在目标聊天发送 `/sid` 获取；点击输入框右侧的
     “添加更多”按钮可配置多个目标
   - **Webhook Token**：为该入口设置独立随机密钥
4. 保存并重载插件，然后打开插件详情中的“Webhook 入口”页面，复制 URL、
   Headers 和消息体模板。

已有 v1.0 配置会在插件重载时自动把单个 `target_umo` 迁移为 UMO 列表，原目标
无需重新填写。

### 获取 AstrBot API Key

按照图中的 1 → 2 → 3 → 4 操作：

![获取 AstrBot API Key](./docs/images/api-key-setup.png)

> [!WARNING]
> API Key 列表显示的 12 位内容只是前缀，不能用于鉴权。完整 Key 通常约
> 47 位，并且只在创建时显示一次；如果丢失，请重新创建。除非明确了解风险，
> 不要将有效期设为永久，也不要授予 `plugin` 之外的权限。

## 调用格式

### URL

每个入口使用自己的 `source_id`：

```text
POST https://astrbot.example.com/api/v1/plugins/extensions/astrbot_plugin_webhook_receiver/push/monitor
```

### Headers

JSON 对象格式：

```json
{
  "Content-Type": "application/json",
  "X-API-Key": "完整 AstrBot API Key",
  "X-Webhook-Token": "该入口的 Webhook Token"
}
```

如果调用方要求逐行填写：

```text
X-API-Key: 完整 AstrBot API Key
X-Webhook-Token: 该入口的 Webhook Token
```

两种 Headers 写法含义相同，选择调用方支持的格式即可。

### 消息体

推荐使用 JSON：

```json
{
  "message": "部署已完成",
  "image_urls": [
    "https://example.com/status.png"
  ]
}
```

- 文本字段支持 `message`、`text` 或 `content`
- `image_urls` 可省略，只接受 `http` 或 `https` 图片地址

也可以直接发送 UTF-8 纯文本：

```text
部署已完成
```

支持模板占位符的调用方可以使用：

```json
{"message":"{title}\n{content}\n{time}"}
```

#### Base64 图片（无需图床）

NAS 等服务可以把本地图片编码后直接放入 `image_base64`，支持单个字符串或
字符串数组；可以只发图片，也可以与文字、`image_urls` 一起发送：

```json
{
  "message": "NAS 任务完成",
  "image_base64": ["data:image/png;base64,<图片的完整 Base64 编码>"]
}
```

也支持不带 `data:image/...;base64,` 前缀的纯 Base64 字符串。以上尖括号内容
是占位说明，调用时需替换为实际编码。插件校验编码和大小，图片格式是否可发送
取决于目标平台；无需配置图片存储或访问地址。

例如，Python 脚本可以读取本地图片后调用入口（使用 Python 标准库）：

```python
import base64
import json
from pathlib import Path
from urllib.request import Request, urlopen

payload = {
    "message": "NAS 任务完成",
    "image_base64": base64.b64encode(Path("status.png").read_bytes()).decode("ascii"),
}
request = Request(
    "https://astrbot.example.com/api/v1/plugins/extensions/astrbot_plugin_webhook_receiver/push/nas",
    data=json.dumps(payload).encode("utf-8"),
    headers={
        "Content-Type": "application/json",
        "X-API-Key": "完整 AstrBot API Key",
        "X-Webhook-Token": "该入口的 Webhook Token",
    },
    method="POST",
)
with urlopen(request, timeout=30) as response:
    print(response.read().decode("utf-8"))
```

- `image_urls` 和 `image_base64` 合计受 `max_images` 限制（默认 5 张）。
- 单张 Base64 图片默认允许解码后最大 20 MiB，可在插件配置的“单张 Base64 图片
  大小上限（MiB）”（`max_base64_image_mib`）中调整，范围 1–100 MiB。
  超限返回 HTTP `413`；编码无效返回 `400`。
- 发送顺序为文字、URL 图片、Base64 图片。Base64 请求体约比原图片大三分之一，
  还需满足 AstrBot 和反向代理自身的请求体大小限制。例如，一张 20 MiB 原图
  编码后约为 26.7 MiB；目标聊天平台也可能有独立的图片大小限制。

### 多目标投递结果

插件会按配置顺序尝试全部目标，单个 UMO 失败不会阻止后续目标继续投递。重复
或空白 UMO 会在读取配置时自动忽略。

- 全部成功：HTTP `200`
- 部分成功：HTTP `207`，响应中的 `delivered_umos` 和 `failed_deliveries`
  分别列出成功与失败目标
- 全部失败：HTTP `502`

## 安全建议

- AstrBot API Key 只授予 `plugin` scope。
- 每个外部系统使用不同的 Webhook Token。
- 公网部署使用 HTTPS，并在反向代理中配置限流或 IP 白名单。
- 不要在日志、截图或公开文档中暴露完整 API Key 和 Token。

## 项目结构

```text
main.py                    AstrBot 插件入口、路由、鉴权和消息推送
webhook_payload.py         Webhook 请求体校验
_conf_schema.json          AstrBot WebUI 配置定义
pages/endpoints/           Webhook 入口参数页面
.astrbot-plugin/i18n/      页面中英文元信息
docs/images/               README 使用的安全示意图
tests/                     AstrBot 模拟环境与输入校验测试
```

## 参与贡献

欢迎通过 Issue 报告问题，也欢迎提交 Pull Request 改进插件。

## 许可证

本项目使用 [MIT License](./LICENSE)。
