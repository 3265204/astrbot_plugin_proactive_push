# 接入个人同步

只在当前用户的私人 MCP 配置里添加 `psync`。使用宿主现有的 Streamable HTTP 入口，无需搜索项目、部署服务或安装依赖。

- 服务地址为 `https://sync.example.invalid/mcp`。若仍是示例地址，先向我确认。
- 请求头 `Authorization` 使用 `Bearer ${credential:PSYNC_TOKEN}`，按宿主语法引用本机凭据。缺少凭据时提示我在本机填写。禁止索取、读取或输出密钥。
- 请求头 `X-PSync-Client` 使用 `<client-id>`。若仍为占位符，新建时生成一次 32 位随机十六进制标识。

同名同址只补缺项，保留原标识、凭据和其他连接。遇到冲突、共享配置或入口不明确时停下，报告所需操作。

若是 DSH Web，请检查本人 Web 配置中的 `cordis.patch.yml`。新连接用顶层 `- insert:` 插入 `@deepseek-ai/dsh-mcp-client`，条目设 `id: mcp-psync` 和 `inject: [credentials]`。在 `config` 里设 `serverName: psync`、`transport: streamable-http`、`expandTemplates: true` 和上述 `url`、`headers`。

仅当宿主明确只支持 stdio 时，使用我提供的 `tools/psync_stdio.py`，以 Python 3.11 以上版本执行脚本绝对路径，参数为 `--url <上述地址> --client-id <上述标识>`，由宿主注入 `PSYNC_TOKEN`。缺少脚本时停止。

只验证一次初始化和工具列表。不要读写记录、反复重连或重启宿主。同步规则供接入后使用，宿主已接收服务端 `instructions` 时无需重复添加。
