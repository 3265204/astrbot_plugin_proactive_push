# 更新日志

## [v2.0.1](https://github.com/3265204/astrbot_plugin_proactive_push/releases/tag/v2.0.1)（2026-12-14）

### 修复

- 同步模块统一使用 AstrBot 日志接口，修复插件审核中的日志导入规范问题。

## [v2.0.0](https://github.com/3265204/astrbot_plugin_proactive_push/releases/tag/v2.0.0)（2026-12-14）

原「多入口 Webhook 通知推送」更名为 **主动推送助手**。作者为 **3265204**。在 AstrBot 侧栏打开「扩展功能 → 主动推送中心」即可管理原有 Webhook 和新增功能。

### 升级前请看

- 需要 AstrBot **4.30.4 或以上版本**。从插件市场 v1.1.0、上一个 GitHub 公开版本 [v1.2](https://github.com/3265204/astrbot_plugin_proactive_push/tree/v1.2) 或原「个人同步与通知」升级时，请先备份，**不要卸载旧插件**。
- 因作者标识变更，旧版的「更新」可能无法通过身份校验。请从原 GitHub 仓库覆盖安装一次，或上传 `astrbot_plugin_proactive_push-v2.0.0.zip`。详见[安装和升级](README.md#安装和升级)。
- 原入口 ID、URL、凭据和通知目标保留。已有设备无需重新配对。首次启动时会复制旧署名下的成员设置和授权，原有数据保留，已有值优先。

### 新功能

- **主动提醒**。统一整理临近日程、邮件和设备加急通知，可按偏好筛选、即时提醒或加入每日简报。也可逐条接管已暂停的 AstrBot 固定提醒。
- **Google 日历**。支持只读主日历或读写全部日历的日程。本人私聊中的查询和直接增删改分别授权，后台提醒只读取主日历。
- **兴趣分享和下一步建议**。可填写公开话题、设置分享时段和频率，也可授权模型参考当前私聊，整理近期兴趣，结合近期活动给出建议。
- **邮件通知**。支持多个邮箱、黑白名单、可选筛选和摘要。原邮件插件用户请先停用旧插件，再按[迁移说明](README.md#已有账号配对和授权)添加邮箱。
- **多人和多设备**。每位成员单独绑定私聊、授权账号和配对设备。支持多台手机采集通知、定向投递、广播、历史检索和 MCP 接入。「免二次确认」默认关闭，仅适用于已授权的设备消息和远程筛选规则。

### 特别感谢

感谢 **gangcaiyoule** 开源 [astrbot_plugin_mail_notify v1.3.4](https://github.com/gangcaiyoule/astrbot_plugin_mail_notify)。邮箱模块改编自该项目。整合版采用 [AGPL-3.0](LICENSE) 发布，保留原 Webhook 的 MIT 许可和字体的 SIL OFL 1.1 许可。详见[来源与许可](README.md#来源与许可)。
