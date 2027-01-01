# AstrBot Webhook Notifier

把 GitHub 仓库动态、Oh My Pi（OMP）/ OpenCode 任务通知和通用 Markdown 消息推送到 QQ 群或私聊。

[![Release](https://img.shields.io/github/v/release/AsterleedsGuild0/astrbot_plugin_webhook_notifier?display_name=tag&sort=semver)](https://github.com/AsterleedsGuild0/astrbot_plugin_webhook_notifier/releases) [![License](https://img.shields.io/github/license/AsterleedsGuild0/astrbot_plugin_webhook_notifier)](LICENSE) [![Python](https://img.shields.io/badge/Python-%3E%3D3.10-3776AB?logo=python&logoColor=white)](pyproject.toml) [![AstrBot](https://img.shields.io/badge/AstrBot-%3E%3D4.26.8-6C5CE7)](https://docs.astrbot.app/)

**[安装与配置](#安装与最小配置) · [日常管理](#日常管理) · [常见问题](#常见问题) · [反馈问题](https://github.com/AsterleedsGuild0/astrbot_plugin_webhook_notifier/issues)**

| 我想收到什么？ | 从这里开始 | 支持的 Bot |
| --- | --- | --- |
| 仓库的提交、Issue、PR、评论、发布和 CI 结果 | [接入 GitHub](#接入-github)，需要仓库 Webhook 管理权限 | QQ 官方、OneBot |
| 只看自己参与或被提及的 Issue、PR | 在个人设备运行 [GitHub 收件箱](https://github.com/AsterleedsGuild0/astrbot_plugin_webhook_notifier/tree/main/integrations/github_inbox)，无需配置仓库 Webhook | QQ 官方、OneBot |
| 编程任务结束、出错或等我做决定 | [接入 Coding Agent](#接入-coding-agent)：OMP 或 OpenCode | QQ 官方、OneBot |
| 自己的脚本发来的构建报告、更新日志 | [用 curl 发一条 Markdown 群通知](#快速开始) | QQ 官方、OneBot |

<p><img src="https://raw.githubusercontent.com/AsterleedsGuild0/astrbot_plugin_webhook_notifier/main/tests/visual/baselines/simple-1.png" width="370" alt="OMP 浅色完成卡：状态、会话、模型与耗时"> <img src="https://raw.githubusercontent.com/AsterleedsGuild0/astrbot_plugin_webhook_notifier/main/tests/visual/baselines/dark/simple-1.png" width="370" alt="OMP 深色完成卡"></p>

<details><summary>展开查看多代理与等待时间线</summary>

![OMP 多代理与交互观察时间线](https://raw.githubusercontent.com/AsterleedsGuild0/astrbot_plugin_webhook_notifier/main/tests/visual/baselines/timeline-2.png)

</details>

## 安装与最小配置

需要 **AstrBot ≥ 4.26.8**、**Python ≥ 3.10**，以及已接入的 QQ 官方 Bot（WebSocket）或 OneBot（`aiocqhttp`）。

1. 在 AstrBot 插件市场搜索 `Webhook Notifier` 安装，或从[最新 Release](https://github.com/AsterleedsGuild0/astrbot_plugin_webhook_notifier/releases/latest) 下载插件 ZIP，在 WebUI 选择「从文件安装」。
2. 在 **插件管理 → Webhook Notifier → 配置** 确认 `enabled` 已开启。私聊 Bot 发送 `whn status`，应看到插件状态。**示例假设私聊免唤醒**；若需要唤醒词，请按实际配置发送 `/whn status` 或 `!whn status`。
3. 确定谁来发请求。插件默认监听 `127.0.0.1:18080`，路径为 `/webhook`。同机脚本可以直连；GitHub 需要[公网 HTTPS 反向代理](docs/end-to-end-setup.md#配置-caddy-https-入口)。把对外地址（如 `https://hooks.example.invalid/webhook`）填入 `server.public_base_url`，修改后重载插件。仅填写这个字段不会打通网络。
4. 确定发到哪里。**只发群通知**不必开私聊推送，确保目标群启用了本插件并允许 Bot 主动发消息。**要收私聊通知**，确认平台允许后开启 `enable_private_notifications` 并重载。

默认发图片卡片，渲染失败时回退为文字。未自建 T2I 时，卡片内容会交给 AstrBot 默认的公共渲染服务；不希望外发时将 `render_mode` 改为 `text`。

**一个通知入口（Endpoint）对应一个消息来源类型和接收目标。** 私聊管理命令只给出 `Endpoint Path`，不发链接。从插件页复制 Base URL，在末尾加 `/` 和原样复制的路径，不要用入口名称拼地址。凭据只在创建或轮换时单独发送，群里只发验证命令。

## 接入 GitHub

以把一个仓库的动态发到 QQ 群为例。**不需要 GitHub 访问令牌**，也不必先跑 curl。使用 QQ 官方 Bot 时，请确认它有 [`bot_state` 接口权限](https://bot.q.qq.com/wiki/develop/api-v2/autogen/api/v2_groups_group_openid_bot_state.get.html)。私仓的标题、评论和提交摘要也会发给群成员，首次接入前请[备份注册表文件与密钥](docs/security-and-operations.md#github-secret-与备份)。

### 1. 绑定 QQ 群

1. 私聊接收通知的 Bot。**OneBot** 发送 `whn group github <数字群号> repo`，**QQ 官方 Bot** 发送 `whn group github repo`。`repo` 是自定名称，不是仓库地址。保存返回的 `Endpoint Path`、8 位短码和另一条消息中的 **GitHub Secret**。
2. **10 分钟内**，在目标群用 QQ 的 @ 功能选中同一个 Bot，发送 `whn verify <短码>`。OneBot 要求申请人本人在指定群以群主或管理员身份验证；官方 Bot 由目标群的群主或管理员验证，在哪个群验证就绑定哪个群。

只想发到私聊？改发 `whn private github repo`，无需群验证。群聊和私聊都要收时，分别创建两个不同名称的入口，在 GitHub 添加两个 Webhook。

管理员也可以在 **Webhook Notifier → Endpoint 管理 → 新建** 中选 Bot、GitHub 和目标会话，保存 URL 与 Secret 后直接进行下一步。

OneBot 每个平台实例只接一个账号。首次创建会写入 [Registry v5](docs/security-and-operations.md#github-secret-与备份)，旧版插件不能读取。图片模式将评论摘要和版本更新说明摘录交给 T2I 渲染，私仓请先确认渲染服务可信。私聊 `whn token theme repo dark` 可以切换深色卡片。

### 2. 添加仓库 Webhook

打开目标仓库 **Settings → Webhooks → Add webhook**：

| 字段 | 填写方式 |
| --- | --- |
| Payload URL | 完整 HTTPS URL（如 `https://hooks.example.invalid/webhook/u/<路径标识>`），勿重复加 `/webhook` |
| Content type | `application/json` |
| Secret | 只填 `GitHub Secret:` 后的值，不含前缀 |
| SSL verification | 保持 **Enable SSL verification** |
| Events | 推荐选择 **Send me everything.**，由插件筛选要推送的事件 |

保持 **Active** 勾选，点击 **Add webhook**。GitHub 会把所有订阅事件发到你的服务器，插件会跳过不支持的事件和动作。升级后，新增支持的事件也能收到，无需重新配置。

<details>
<summary>只想收部分通知？展开查看事件对照表</summary>

选择 **Let me select individual events.**，只勾选需要的事件。例如，只看 Issue 和 PR 下的新对话评论，勾选 **Issue comments** 即可。以后直接编辑 GitHub 上的 Webhook，不用重建入口。

| 想收到的通知 | 勾选事件 |
| --- | --- |
| 默认分支的新提交，不含其他分支和标签 | **Pushes** |
| Issue 新建、关闭、重开 | **Issues** |
| Issue 和 PR 下的新对话评论 | **Issue comments** |
| PR 新建、关闭、合并、重开 | **Pull requests** |
| 提交 PR 审查、在代码行上新增评论 | **Pull request reviews** 和 **Pull request review comments** |
| 发布正式版或预发布版，不含草稿和编辑。官方 Bot 和 OneBot 图片均显示最多六行更新说明 | **Releases** |
| CI 失败、超时及失败后的首次成功 | **Workflow runs** |
| 讨论新建、关闭、重开 | **Discussions** |
| 讨论下的新评论 | **Discussion comments** |
| PR 审查讨论解决或重新打开 | **Pull request review threads** |
| 创建分支或标签 | **Branch or tag creation** |
| 删除分支或标签 | **Branch or tag deletion** |
| 提交下的新评论 | **Commit comments** |

</details>

### 3. 确认收到了什么

保存后 GitHub 会发送 `ping`，目标群或私聊应收到带仓库名的「已连通」通知。若选择了全部事件或勾选了 **Issue comments**，用未被忽略的账号（自己的也行）在已有 Issue 下发一条评论。OneBot 先单发卡片，随后自动发送直达评论楼层的原文链接。需要提醒群成员时，@ 和链接在同一条消息里。官方 Bot 则提供「查看评论」和「查看议题」按钮。

没收到？打开该 Webhook 的 **Recent Deliveries → Response**：`401` 核对 Secret；`200 skipped` 看 `data.skip_reason`；`202 accepted` 只表示已排队，仍要检查群主动消息和 Bot 权限。详见[订阅与排障](docs/end-to-end-setup.md#github-仓库通知)。

## 快速开始

### 用脚本发一条 Markdown 群通知

1. 私聊 QQ 官方 Bot 发送 `whn group markdown demo`；OneBot 则发 `whn group markdown <数字群号> demo`。保存地址和 **Bearer Token**。
2. 10 分钟内由群主或管理员在目标群原生 @ 同一 Bot，发送 `whn verify <短码>`。OneBot 必须由申请人本人以群主或管理员身份验证。
3. 将下面的地址和 Token 换成自己的值。Token 只放请求头；新消息换一个 `id`，重试同一条时保持原值。

```bash
export WHN_BASE_URL='https://example.invalid/webhook'
export WHN_ENDPOINT_PATH='<endpoint-path>'
export WHN_TOKEN='<token>'
curl --fail-with-body --silent --show-error \
  -X POST "${WHN_BASE_URL}/${WHN_ENDPOINT_PATH}" \
  -H 'Content-Type: application/json' \
  -H "Authorization: Bearer ${WHN_TOKEN}" \
  --data-binary @- <<'JSON'
{"event":"markdown.message","id":"demo-1","title":"Webhook 通知","markdown":"## 接入完成\n\n这是一条 **Markdown** 群通知。"}
JSON
```

**预期**：返回 HTTP `200`、`code: 0`、`message: "ok"`，目标群收到通知。长文在图片模式下自动分页，加 `"show_caption": false` 可去掉末页预览文字。

## 接入 Coding Agent

先私聊 Bot，按通知来源和接收位置选一条命令。发到群里还需[完成群验证](#快速开始)；发到私聊需开启私聊主动通知。

| 操作 | 命令 | 说明 |
| --- | --- | --- |
| OMP 发到私聊 | `whn private omp my-omp` | 两种 Bot 均可 |
| OMP 发到群聊 | `whn group omp my-omp` | QQ 官方 Bot，在目标群验证 |
| OMP 发到群聊 | `whn group omp <数字群号> my-omp` | OneBot，先填入目标群号 |
| OpenCode 发到私聊 | `whn private opencode my-oc` | 两种 Bot 均可 |
| OpenCode 发到群聊 | `whn group opencode my-oc` | QQ 官方 Bot，在目标群验证 |
| OpenCode 发到群聊 | `whn group opencode <数字群号> my-oc` | OneBot，先填入目标群号 |

### Oh My Pi（OMP）

在 OMP 中依次执行：

```text
/marketplace add AsterleedsGuild0/astrbot_plugin_webhook_notifier
/marketplace install omp-webhook-notifier@astrbot-webhook-notifier
```

在启动 OMP 的环境中设置 `OMP_SESSION_WEBHOOK_URL`（完整 URL）和 `OMP_SESSION_WEBHOOK_TOKEN`（不含 `Bearer ` 的 Token）。重启 OMP，运行一个超过 15 秒的主任务，检查 QQ 是否收到结果。

- **主动提醒（可选）**：设 `OMP_SESSION_WEBHOOK_ATTENTION=1` 并重启后，根会话可调用 `request_attention` 发待决策提醒；敏感项目建议加 `OMP_SESSION_WEBHOOK_ACTION_CONTENT=strict`。
- **[用量日报](docs/omp-daily.md)（可选）**：设置 `OMP_SESSION_WEBHOOK_DAILY=1` 和设备名 `OMP_SESSION_WEBHOOK_INSTANCE=Mac`。主会话每次运行结束后，扩展用 Bun 在后台上报，不用设本机定时任务。多台电脑使用同一入口、不同设备名。默认每天 09:00 推送昨天的用量，费用为估算值。
- **详细文档**：环境变量、手动安装、费用口径与排障见 [OMP 客户端集成](docs/client-integration.md)。

### OpenCode

1. 把 [webhook-notifier.ts](integrations/opencode/webhook-notifier.ts) 放到 OpenCode 所在机器。将[示例配置](integrations/opencode/opencode.jsonc)的 `plugin` 数组合并到 `opencode.jsonc`，按配置文件所在目录调整脚本相对路径。
2. 设置 `OPENCODE_WEBHOOK_URL` 和 `OPENCODE_WEBHOOK_TOKEN`，完全重启 Desktop 或 CLI。执行一次任务，核对完成或权限请求通知。默认仅发送交互类别和计数，详见 [OpenCode 集成](docs/opencode-integration.md)。

## 日常管理

私聊当初创建入口的 Bot，发送下列命令。你只能管理自己在这个 Bot 下创建的入口。把示例中的 `repo` 或 `my-omp` 换成自己的入口名，注意大小写。

### 查询与测试

| 操作 | 命令 | 说明 |
| --- | --- | --- |
| 查看入口列表 | `whn list` | 按接收目标查找入口 |
| 查看文本列表 | `whn list --text` | 方便复制入口名 |
| 查看入口详情 | `whn info repo` | 查看最近投递、配置和地址 |
| 测试推送 | `whn test repo` | 向接收会话发送一条测试通知，不经过外部服务 |

### 修改入口

| 操作 | 命令 | 说明 |
| --- | --- | --- |
| 暂停通知 | `whn pause repo` | 保留地址和凭据 |
| 恢复通知 | `whn resume repo` | 不补发暂停期间的消息 |
| 修改名称 | `whn rename repo project` | 将 `repo` 改为 `project`，地址和凭据不变 |

<details>
<summary>GitHub：忽略自己或其他账号触发的通知</summary>

仅对指定入口生效。将 `octocat` 换成 GitHub 登录名，不是个人资料里的显示名称。

| 操作 | 命令 | 说明 |
| --- | --- | --- |
| 忽略账号 | `whn token ignore repo add octocat` | 多个登录名用空格分隔 |
| 查看忽略名单 | `whn token ignore repo list` | 核对登录名和数字 ID |
| 取消忽略 | `whn token ignore repo remove octocat` | 恢复该账号后续的通知 |

</details>

<details>
<summary>OMP 和 OneBot GitHub：切换卡片主题</summary>

| 操作 | 命令 | 说明 |
| --- | --- | --- |
| 切换深色 | `whn token theme my-omp dark` | 仅修改这个入口的 OMP 卡片 |
| 切换深色 | `whn token theme repo dark` | 仅修改这个入口的 OneBot GitHub 卡片 |
| 切换浅色 | `whn token theme my-omp light` | 不影响其他入口 |

</details>

<details>
<summary>迁移接收目标：换群或迁回私聊</summary>

迁移只能在同一个 Bot 内进行，地址和凭据不变。迁往群聊时，须在 10 分钟内[完成群验证](#快速开始)。验证通过前，通知仍发往原会话。

| 操作 | 命令 | 说明 |
| --- | --- | --- |
| 迁到 QQ 官方 Bot 所在群 | `whn token move my-omp group current` | 在新群验证，由验证所在群接收 |
| 迁到 OneBot 所在群 | `whn token move my-omp group <数字群号>` | 填入新群号，由本人以群主或管理员身份验证 |
| 迁回本人私聊 | `whn token move my-omp private` | 立即切换，需开启私聊主动通知才能收到消息 |

</details>

### 凭据与删除

| 操作 | 命令 | 说明 |
| --- | --- | --- |
| 轮换凭据 | `whn token rotate repo` | 旧凭据立即失效，请同步更新发送端 |
| 撤销入口 | `whn token revoke repo` | 停用入口，保留记录并占用名称 |
| 永久删除 | `whn delete repo` | 直接释放名称，**不再确认，无法恢复** |

### 管理员操作

**管理员**可在 Dashboard → Webhook Notifier → Endpoint 管理中按 Bot 和接收目标筛选、查看投递历史、迁移目标、调整 OMP 通知策略。网页创建的入口由 Dashboard 管理，接收人不会自动获得管理权。

要把 GitHub 的个人提及变成群内 @，在对应群入口的「GitHub 用户映射」中核对登录名，再选择群成员。找不到人时，请对方先在群里原生 @ 同一 Bot，再刷新成员。OneBot 按群内 QQ 号区分成员。无需私聊配对。

## 常见问题

| 现象 | 排查要点 |
| --- | --- |
| 群验证没反应 | 在目标群用 QQ 的 @ 功能选中同一 Bot，发 `whn status`。没有回复时检查该群单独绑定的 AstrBot 配置是否启用了插件。 |
| 测试通知能收到，外部通知收不到 | `whn test` 只测 Bot 到接收会话。核对发送端使用的完整地址、凭据和入口类型；类型选错需要新建入口。 |
| OMP 有些任务没有推送 | 默认 `focused` 不报成功的子任务，成功主任务短于 15 秒也会跳过。检查 `min_completion_duration_seconds` 和入口单独设置的策略。 |
| 卡片变成纯文本或渲染失败 | 检查响应 `fallback_reason`、AstrBot `html_render` / T2I 服务连通性与自定义模板，详见 [渲染排障](docs/t2i-rendering-notes.md)。 |
| OMP 收到两条通知或未生效 | 检查是否同时保留了 marketplace 与旧 `hooks/post/` 副本；修改环境变量或扩展后需**重启 OMP 进程**，仅 `/reload-plugins` 不会重载扩展。 |

## 更多文档

- **部署与配置**：[端到端部署](docs/end-to-end-setup.md) · [配置 Schema](_conf_schema.json) · [命令参考](docs/command-reference.md) · [HTML 模板变量](docs/template-variables.md)
- **客户端集成**：[OMP 集成](docs/client-integration.md) · [OpenCode 集成](docs/opencode-integration.md)
- **安全与升级**：[安全与运维](docs/security-and-operations.md) · [平台投递策略](docs/platform-delivery-policy.md) · [公共契约与升级兼容](docs/public-contract.md) · [平台 ID rebind](docs/platform-id-rebind-runbook.md) · [发布流程](docs/release.md) · [CHANGELOG](https://github.com/AsterleedsGuild0/astrbot_plugin_webhook_notifier/blob/main/CHANGELOG.md)
- **反馈与 License**：问题与建议请提交 [GitHub Issue](https://github.com/AsterleedsGuild0/astrbot_plugin_webhook_notifier/issues)，附脱敏后的版本与复现步骤（**切勿粘贴 Token、完整 Webhook URL、Endpoint Path、账号/群标识或消息正文**）。本项目采用 [MIT License](LICENSE)。
