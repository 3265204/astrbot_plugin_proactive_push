# 多入口 Webhook 通知推送

> [!IMPORTANT]
> 首次使用请阅读“快速配置”，尤其注意复制**完整 API Key**，不要使用列表中
> 显示的 12 位前缀。

每个外部系统使用独立的 URL、Token 和一组目标会话，可以分别路由、停用或
轮换密钥。同一个 Webhook 请求会依次推送到该入口配置的全部目标 UMO。插件
支持 JSON、UTF-8 纯文本、网络图片及 Base64 图片。

在 AstrBot 侧栏打开「扩展功能 → 主动推送中心 → 设置 → Webhook 入口」，可添加、编辑入口或查看
URL、请求头和消息体模板。概览页不会加载 Webhook 入口或凭据。只用 Webhook
时，无需设置设备接收器。

从「多入口 Webhook 通知推送」升级到「主动推送助手」时，请先备份并[覆盖安装一次](../README.md#从旧版升级)，不要先卸载。原入口 ID、URL 和推送目标均可沿用。

## 快速配置

1. 在 AstrBot「设置 → API Keys」创建 API Key，仅勾选 `plugin` scope，并立即
   复制创建页面显示的完整 Key。
2. 打开「主动推送中心 → 设置 → Webhook 入口 → 访问地址与密钥」。选择或填写发送方能访问的
   AstrBot 对外地址，例如 `https://astrbot.example.com`，再粘贴完整的 API Key。
3. 添加入口，选择一个或多个推送目标。入口 ID 和 Webhook Token 会自动生成，可按需修改。
   如果列表里没有目标，在目标聊天发送 `/sid` 获取 UMO，点「手动添加」，核对后保存。
4. 点已保存入口的「调用示例」，复制 Webhook URL 和消息体模板。点「查看请求头」可复制 JSON 或逐行格式的请求头。
   Webhook URL 使用 AstrBot 对外访问地址，设备同步的监听端口不接收 Webhook。

修改已有入口时，直接编辑并保存即可。未更换的密钥沿用原值。更改入口 ID 或轮换密钥后，
记得同步更新发送方使用的 URL 或请求头。

旧版配置中的单个 `target_umo` 会在插件加载时自动迁移为 UMO 列表，原目标
无需重新填写。

### 获取 AstrBot API Key

按照图中的 1 → 2 → 3 → 4 操作：

![获取 AstrBot API Key](images/api-key-setup.png)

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
- 单张 Base64 图片默认允许解码后最大 20 MiB，可在「设置 → Webhook 入口」
  调整单张图片大小上限（`max_base64_image_mib`），范围 1–100 MiB。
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

原 Webhook 模块来自 3265204 的 [astrbot_plugin_webhook_receiver](https://github.com/3265204/astrbot_plugin_webhook_receiver)，保留 [MIT 许可文本](../LICENSE.webhook)。主动推送助手整合版采用 [AGPL-3.0](../LICENSE) 发布。
