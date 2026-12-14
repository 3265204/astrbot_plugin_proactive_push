# 给 DSH 和其他 Agent 接入个人同步

## 让 Agent 配置

1. 在 AstrBot 插件的管理中心启用内置接收器。在「设置 → 设备访问地址」核对 HTTPS 根地址，在「设置 → 接收器连接」核对监听地址。HTTPS 代理需放行 `POST /mcp`，保留 `Host`、`Authorization`、`X-PSync-Client`、`Accept` 和 `MCP-Protocol-Version`。请关闭请求体和凭据日志，无需开放 `/v1/plugin/*`。
2. 到「数据来源 → 允许检索的内容」勾选可用来源。再到「设置 → MCP 连接」选择给助手的权限，点「生成连接配置」。可以先只选「手动记录」。写入需要单独开启。
3. 点「复制令牌」，把裸令牌存入当前用户的本机凭据 `PSYNC_TOKEN`，清理剪贴板。不要发送到聊天或提交到 Git。关闭窗口后无法再复制旧令牌。
4. 根据下面的表格复制指令，发给私人助手。两个按钮都不包含令牌。已有连接可直接复制指令，无需重新生成令牌。

| 你的宿主 | 选择 |
|---|---|
| 使用默认 Web 配置的个人 DSH 宿主 | 「复制 DSH Web 指令」带有完整的 [DSH 插入操作](https://github.com/deepseek-ai/deepseek-harness/blob/master/packages/preset/agent-preset/skills/dsh-doc/templates/mcp/cordis.patch.yml)，无需查找管理页 |
| 其他配置路径、其他 MCP 客户端 | 「复制通用指令」按宿主支持的方式接入，附带同步规则 |

每次复制都会为新连接生成一个随机标识。不同宿主各复制一次。DSH Go 和电脑若连接同一个 DSH 宿主，只配置一次。同名同址沿用原有 `X-PSync-Client`。遇到同名异址、重复连接或共享配置，先核对宿主，不要覆盖。

DSH Web 指令要求助手只核对一次工具列表。按当前权限检查 `mcp__psync__sync_updates` 或 `mcp__psync__save_note`，不调用它们。已注册只表示宿主发现了工具。若会话尚未刷新工具，先确认凭据已保存在宿主，再重新加载连接。新补丁为单次启动设置了 10 秒超时，宿主仍可按自己的策略重连。

也可将 [AGENT_SETUP.md](AGENT_SETUP.md) 的内容交给私人助手。将示例地址替换为管理中心显示的地址，再发送这段话。

> 请按 [AGENT_SETUP.md](AGENT_SETUP.md) 为当前私人助手配置个人同步。服务地址是 `https://sync.example.com/mcp`，令牌引用本机凭据 `PSYNC_TOKEN`。保留已有设置，只验证一次工具列表。

[DSH MCP 客户端](https://github.com/deepseek-ai/deepseek-harness/blob/master/packages/mcp/mcp-client/README.md) 会接收服务端的 `instructions`。支持 MCP 提示词的客户端还可读取 `personal_sync`。若两者都不支持，可将复制内容末尾的「同步规则」单独放进私人助手的指令。安装时只检查连接和工具。已有读取授权时，确认能看到 `sync_updates`。如果只有 `sync_now` 与 `search_records`，检查客户端和反向代理是否传递了 `X-PSync-Client`。

## 主动同步的范围

在本人私聊中，提示词要求主助手首次需要个人近况时主动取一次，默认 5 条。无新记录就继续原任务。群聊、共享会话和子任务跳过。是否调用由客户端、模型和工具权限决定，插件不会启动定时任务或采集助手的聊天历史。同步记录可能会发给客户端使用的模型服务。请只为本人使用的助手启用此连接，提示词不能替代宿主权限控制。

| 工具 | 用途 |
|---|---|
| `sync_updates` | 需读取授权和固定客户端标识。首次取最近片段，之后只返回增量。默认 5 条，上限 20 条。`more` 为真时下次调用可继续 |
| `sync_now` | 回看最近记录，默认 10 条，上限 20 条。也可在处理成功后保存 `cursor`，下次传回自行管理进度。与 `sync_updates` 的进度相互独立 |
| `search_records` | `query` 为 1 至 120 个字符的字面关键词，`days` 为 1 至 30，默认 7 天。每条片段最多 240 字 |
| `save_note` | 仅在授权写入且用户明确要求时使用。`text` 最多 2000 字，每次用独立 `request_id`，建议用 UUID。重试复用相同 ID 和内容 |

可问「我刚才在手机上记了什么？」或「查找近 3 天包含项目名称的记录」。要求助手保存的手动记录通过普通同步投递给订阅「手动记录」的设备，不会触发加急提醒或被 MCP 读回。

接收器按客户端标识的摘要保存进度，重启后继续。每份授权最多 64 个标识，多个客户端共用标识会共用进度。进度随服务端取数提交，若返回途中断线，可用 `sync_now` 回看或按关键词找回。需要客户端确认后再前进时，请使用 `sync_now` 和手动游标。

实际读取范围是 MCP 授权与当前历史检索范围的交集。浏览记录还需开启浏览同步。邮件、完整网页、Webhook 凭据和管理操作没有 MCP 入口。客户端标识仅用于区分进度，所有客户端共用当前授权。重新生成或撤销连接会立即作废旧令牌并清空进度，已发送的数据仍保留在接收方。

## 手动接入

### Streamable HTTP

在支持管理 MCP 服务的 [DSH Go](https://github.com/ccch1mneyyy/dsh-Go/releases) 版本中新增服务，或在其连接的 DSH 主机上配置。管理中心的「手动配置」中可复制 DSH YAML 和 MCP JSON。这两种配置包含令牌，请直接导入客户端。默认按需读取，加入下表的客户端标识后启用主动同步提示。

| 字段 | 值 |
|---|---|
| 名称 | `psync` |
| 传输方式 | Streamable HTTP |
| URL | 管理中心显示的完整地址，例如 `https://sync.example.com/mcp` |
| 请求头 `Authorization` | 「复制 Authorization 值」的内容，已包含 `Bearer ` 前缀 |
| 请求头 `X-PSync-Client` | 可选。每个客户端使用不同的固定随机标识，8 至 64 位英文字母、数字、下划线或短横线。请勿使用设备名、邮箱或令牌 |

### 本地 stdio 代理

使用 Python 3.11 或以上版本，无需额外安装依赖。请使用插件中的 `tools/psync_stdio.py`。宿主可注入凭据时，使用以下 DSH 条目，替换 Python 和脚本路径、服务地址与标识。

```yaml
- insert:
    - id: mcp-psync
      name: '@deepseek-ai/dsh-mcp-client'
      inject: [credentials]
      config:
        serverName: psync
        transport: stdio
        expandTemplates: true
        command: python3
        args: ['<脚本绝对路径>', '--url', 'https://sync.example.com/mcp', '--client-id', '<client-id>']
        env:
          PSYNC_TOKEN: '${credential:PSYNC_TOKEN}'
```

Linux、macOS 等支持 POSIX 文件权限的系统也可用私有文件。在脚本所在目录运行 `python3 psync_stdio.py --configure`，按提示粘贴「复制本地代理配置」的内容。脚本将配置保存到用户配置目录中仅本人可读写的 `mcp.json`。此时从上例移除 `--url` 和对应地址、`expandTemplates` 与 `env`，保留脚本路径和可选的 `--client-id`。仅当代理与接收器在同一网络命名空间时可使用 `http://127.0.0.1:8787/mcp`，跨设备使用 HTTPS。
