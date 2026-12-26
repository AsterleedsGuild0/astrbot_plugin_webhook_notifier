# AstrBot Webhook Notifier

AstrBot Webhook 通知插件：将 GitHub 仓库动态、Oh My Pi（OMP）和 OpenCode 任务通知、通用 Markdown 消息推送到 QQ 私聊或普通 QQ 群。

[![Release](https://img.shields.io/github/v/release/AsterleedsGuild0/astrbot_plugin_webhook_notifier?display_name=tag&sort=semver)](https://github.com/AsterleedsGuild0/astrbot_plugin_webhook_notifier/releases) [![License](https://img.shields.io/github/license/AsterleedsGuild0/astrbot_plugin_webhook_notifier)](LICENSE) [![Python](https://img.shields.io/badge/Python-%3E%3D3.10-3776AB?logo=python&logoColor=white)](pyproject.toml) [![AstrBot Plugin](https://img.shields.io/badge/AstrBot-Plugin-6C5CE7)](https://docs.astrbot.app/)

支持 `aiocqhttp` 与 QQ 官方 WebSocket；文本模式无需图片渲染服务，HTML 卡片依赖 AstrBot `html_render` / T2I。

**[安装与配置](#快速开始) · [把 GitHub 仓库动态发到 QQ 群](#接入-github) · [接入 Coding Agent](#接入-coding-agent) · [支持范围](#支持范围) · [提交问题](https://github.com/AsterleedsGuild0/astrbot_plugin_webhook_notifier/issues)**

## 效果图

<p><img src="https://raw.githubusercontent.com/AsterleedsGuild0/astrbot_plugin_webhook_notifier/main/tests/visual/baselines/simple-1.png" width="420" alt="OMP 浅色完成卡：状态、会话、模型与耗时"> <img src="https://raw.githubusercontent.com/AsterleedsGuild0/astrbot_plugin_webhook_notifier/main/tests/visual/baselines/dark/simple-1.png" width="420" alt="OMP 深色完成卡"></p>

<details>
<summary>展开查看多代理与等待时间线</summary>

![OMP 多代理与交互观察时间线](https://raw.githubusercontent.com/AsterleedsGuild0/astrbot_plugin_webhook_notifier/main/tests/visual/baselines/timeline-2.png)

</details>

以上为合成数据的实际渲染基准图，不含真实会话或凭据。

---

## 能做什么

| 场景 | 用法 |
| --- | --- |
| Coding Agent 通知 | OMP 运行收束时区分正常、失败、中止和未知，并提醒待处理交互；OpenCode 支持完成、失败、权限与问题通知 |
| 通用 Markdown 推送 | 从脚本或服务发送构建结果、运维摘要等受限 Markdown 消息 |
| [个人 GitHub 收件箱](https://github.com/AsterleedsGuild0/astrbot_plugin_webhook_notifier/tree/main/integrations/github_inbox) | 在个人设备上单独运行客户端，用专用 Markdown 入口把参与或被提及的 Issue 和 PR 更新发到本人私聊或指定的可信群。无需仓库 Webhook |
| [GitHub 仓库通知](#接入-github) | 接收版本发布、CI 失败与恢复、推送、分支和标签变动、Issue、PR、讨论与评论；从 QQ 官方 Bot 卡片直达原文 |

- 不必一直盯着终端，在 QQ 中查看结果或等待处理的事项。
- 按 Endpoint 绑定推送目标，Token 可独立轮换、撤销，不允许调用方任意指定收件人。
- 过滤短时成功任务与成功子任务通知，减少打扰；失败和待处理事件不按时长过滤。
- OMP 卡片可选浅色／深色主题；HTML 图片链路异常时自动降级为文本。
- 在 [Endpoint 管理](#在插件页管理-endpoint) 中按 Bot 和目标查找入口，复制完整 URL，查看投递历史、排查未收到通知的原因并修改设置。
- 在认证后的 Plugin Page 复制、编辑、预览、保存、应用或删除自定义 HTML 模板。

---

## 快速开始

### 1. 安装

需要已运行的 AstrBot >= 4.26.8、上述受支持平台及 Python >= 3.10。AstrBot 4.26.0–4.26.7 用户须先升级 AstrBot。依赖见 [pyproject.toml](pyproject.toml)。

| 方式 | 操作 |
| --- | --- |
| 从插件市场安装（推荐） | 插件市场搜索 Webhook Notifier 进行安装 |
| Release ZIP | 从 [最新 Release](https://github.com/AsterleedsGuild0/astrbot_plugin_webhook_notifier/releases/latest) 下载插件 ZIP，在 WebUI 选择“从文件安装” |
| WebUI 仓库 URL | 在 URL 安装入口填写 `https://github.com/AsterleedsGuild0/astrbot_plugin_webhook_notifier` |
| 源码安装 | 执行下方命令，将插件放入 `AstrBot/data/plugins` |

```bash
git clone https://github.com/AsterleedsGuild0/astrbot_plugin_webhook_notifier.git \
  AstrBot/data/plugins/astrbot_plugin_webhook_notifier
```

安装后在 WebUI 加载或重载插件，确认插件列表显示已加载。升级前查看[公共契约](docs/public-contract.md)与[发布说明](https://github.com/AsterleedsGuild0/astrbot_plugin_webhook_notifier/blob/main/CHANGELOG.md)。

**从 v2.10.0 升级到 v2.11.0**：无需重建入口或更新 OMP、OpenCode 客户端。升级前确认 `server.public_base_url` 可以向入口所有者公开。私聊原 Bot 发 `whn list` 找入口，再发 `whn info <名称>` 查投递结果和地址。图片模式会将会话名称、头像和设置交给 T2I；需要纯文本时可设 `render_mode: text`。已收到请求 ID 和验证码的群申请仍按[原命令](docs/command-reference.md#qq-常用短命令)验证。

### 2. 配置通知入口

- 进入 **AstrBot WebUI → 插件管理 → Webhook Notifier → 配置**，保持 `enabled: true`。`render_mode` 新安装默认 `html_image`（图片卡片，失败降级纯文本）；未自建 T2I 时图片由 AstrBot 默认的公共渲染服务生成，介意内容外发可改为 `text`。
- `server` 默认监听 `127.0.0.1:18080`，`base_path` 为 `/webhook`。按部署方式设置 `host`、`port` 与含 base path 的 `public_base_url`；同机可直连，跨主机或公网建议 HTTPS 反向代理。步骤见[端到端部署](docs/end-to-end-setup.md)。
- 只向群里推送，无需开启私聊主动通知。要向私聊推送，先确认平台允许，再设 `enable_private_notifications: true` 并重载。

**按消息来源选择下一步：** [GitHub 仓库](#接入-github) 或 [OMP / OpenCode](#接入-coding-agent) 直接跳到对应章节，不用创建下面的 `demo`。

### 3. 用脚本发送 Markdown 消息

在与 Bot 的私聊中执行（`<唤醒词>` 默认是 `/`）：

```text
<唤醒词>whn private markdown demo
```

私聊允许免唤醒时可直接发 `whn private markdown demo`。保存返回的 `Endpoint Path` 和单独发来的 Token。管理员已配置公开 HTTPS `server.public_base_url` 时，私聊创建摘要会附完整地址；否则从 **Plugin Page** 复制 Base URL。

新建路径为 `u/<UUIDv4>`。请原样复制 `Endpoint Path`，不要按名称拼接 URL。旧地址即使以原名称结尾，改名后也继续使用，不用更新客户端。

将以下占位值替换为自己的配置；Token 只放 Header，不拼入 URL：

```bash
export WHN_BASE_URL='https://example.invalid/webhook'
export WHN_ENDPOINT_PATH='<endpoint-path>'
export WHN_TOKEN='<token>'
curl --fail-with-body --silent --show-error \
  -X POST "${WHN_BASE_URL}/${WHN_ENDPOINT_PATH}" \
  -H 'Content-Type: application/json' \
  -H "Authorization: Bearer ${WHN_TOKEN}" \
  --data-binary @- <<'JSON'
{"event":"markdown.message","id":"readme-demo-1","title":"Webhook 通知","markdown":"## 接入完成\n\n这是一条 **Markdown** 通知。"}
JSON
```

预期：私聊开关开启时返回 HTTP 200、`code: 0`、`message: "ok"`，Bot 私聊收到通知；默认关闭时返回 HTTP 200、`message: "skipped"`，不投递、不应重试。每条新消息使用不同 `id`，同一消息重试保持 `id` 不变。异常见 [FAQ](#faq)。

内置卡片会按实际排版把长文分成多张图，每页保留标题并标明页码。默认只在最后一张图外附一行预览文字。要让每页都只发图片，在这条 `markdown.message` 的 JSON 中加上 `"show_caption": false`。纯文本通知和图片渲染失败时的文本回退不受此选项影响，长文本会分条发送。详见[分页与回退规则](docs/public-contract.md#markdown-长消息)。

---

## 在插件页管理 Endpoint

用 **AstrBot Dashboard 管理员账号**登录 WebUI，在侧栏打开 **Webhook Notifier → Endpoint 管理**。页面直接列出各 Bot 下所有用户的可管理入口，无需在聊天中授权。通知模板管理和 Webhook Base URL 仍可直接使用。

**新建**：选择 Bot 实例、Provider 和接收会话。名称留空会自动生成。GitHub 仅支持 QQ 官方 Bot（WebSocket），可填要忽略的 GitHub 用户名或 `id:数字`；OMP 可选浅色或深色卡片。创建后分别复制完整 Webhook URL 和凭据（GitHub 用 Webhook Secret，其他用 Bearer Token）。**凭据只显示一次**，关闭或刷新后不能再查。

展开「接入示例」，可直接复制 OMP、OpenCode 的安装配置、GitHub Webhook 设置或 Markdown 测试命令。入口详情里也能找到这些示例。示例使用当前入口的真实地址，但凭据始终是占位符。跨机器接入前，在 `server.public_base_url` 填好外部可访问的地址（含基础路径），重载后重新复制。

- 按会话名或标识搜索，同名时核对 Bot、群聊或私聊标识。没有目标时，先在目标会话里唤醒对应 Bot（如 `whn status`），等它回复后点「刷新会话」。QQ 官方只列当前实例识别的普通群和单聊，不支持频道及频道私信。OneBot 开启会话隔离时，同一群不同成员的会话合并为一个群目标。没有历史记录的会话在重启后可能需要重新互动。
- QQ 官方 Bot 有同名群时，可在同一 AstrBot（4.30.5 起）安装 [QQ 群身份映射](https://github.com/AsterleedsGuild0/astrbot_plugin_qq_group_bridge)。在官方 Bot 和 OneBot 的目标群会话都启用映射插件，原生 @ 官方 Bot 验证群申请，或按映射插件说明发一次随机标记。等 8 秒再刷新，新建、迁移、列表和详情会补全已识别的群号和头像，支持按群号搜索。未安装、不可用或未匹配时仍按原会话选择。群号不用于授权或投递。
- 列表和详情优先显示会话别名或名称。浏览器按需从 QQ 头像服务加载 OneBot 头像和已映射的官方群头像，请求中包含群号或 QQ 号。QQ 官方单聊只使用当前 Bot 收到且能核对应用和用户身份的头像。没有可信头像或加载失败时显示群聊或私聊图标。请以 Bot、会话类型和完整标识为准，不要只凭头像判断。
- 网页创建无需绑定 QQ 账号或群验证，入口归 Dashboard 管理。私聊主动通知开关、群主动消息权限和各平台发送限制仍然生效。
- **迁移目标**：在已启用的单目标入口里，对照原目标和同一 Bot 下的新会话后保存。URL、凭据和通知设置不变。**轮换凭据**：确认后旧值立即失效，URL 和目标不变，请立即更新发送端。两项操作都保留原所有者，并取消尚未验证的迁移申请。

1. 按名称、Bot、所有者或目标搜索，再按 Provider、入口状态或投递结果筛选。同名入口要核对 **Bot、所有者和群聊／私聊目标**。启用中的入口可直接复制完整 URL，地址不含凭据，改名也不会改变地址。
2. Dashboard 管理员可以跨所有者改名、切换 OMP 卡片主题，也可按用户名（不含 `@`）管理已启用的 GitHub 入口的忽略名单。新增用户名会解析为数字 ID，账号改名后规则仍有效。纯 ID 和旧用户名规则可单独移除。页面和原 Bot 的聊天命令共用设置，点击「刷新」可查看最新改动。
3. **只想暂时静音**：点「暂停」，恢复后沿用原地址、目标和凭据。暂停期间不发通知，也不能发测试消息。已交给平台的消息无法撤回，恢复后不会补发。
4. **只想收部分 OMP 通知**：在「OMP 通知策略」中点「调整」。例如，值守群只选「失败」和「待处理」，个人入口保留全部类型。成功子任务是否通知、成功运行的最短时长可以分别设置，其他项继续跟随全局。详见[过滤规则](docs/end-to-end-setup.md)。
5. **撤销**会停用地址和凭据，保留记录和名称，不能恢复。**永久删除**会移除记录并释放名称，无需先撤销；同名重建也不能复用原地址或凭据。确认前请核对具体入口，因为管理员也能删除他人的记录。

暂停或设置独立通知策略后，旧插件无法再读取整份入口记录。需要降级时，先按[回装说明](docs/security-and-operations.md#github-secret-与备份)处理。

网页权限不改变聊天权限。聊天里的管理命令仍限原 Bot 下的所有者，接收人不会自动获得管理权；AstrBot 超级管理员可查询和撤销他人的入口，不能代改或代删。

在详情里点「查看投递历史」，可查看当前目标最近 20 条业务通知的结果、事件类型和排查建议。按处理开始顺序从新到旧排列，时间是每条结果最后更新的本地时间。每次展开都会读取最新结果；要同步列表和筛选，请点「刷新」。

记录保存在插件数据目录 `delivery_history/`，不含消息正文、凭据、请求 ID 或原始错误。重载、改名和轮换凭据后仍可查看；迁移到其他目标或永久删除入口时清除，不提供重发。

- **已跳过**：按提示核对通知策略、GitHub 事件或目标会话权限。没有记录时，请先核对地址、鉴权和请求格式；重复请求命中去重时不会新增记录。
- **发送失败**：按提示检查模板、渲染服务、Bot 连接或平台权限。**未完全确认**：发送超时、部分目标或分页未全部成功，或重载前没能记录最终结果。请先核对目标会话，避免重复发送。
- **已入队**不代表已发送；**已交给 AstrBot**不等于平台确认；**平台已受理**也不能证明收件人已收到通知。

**想先确认 Bot 能否发消息？** 在已启用的 Endpoint 详情里点「发送测试通知」，或由所有者私聊原 Bot 发送 `<唤醒词>whn test <名称>`。Bot 会向当前绑定的会话发送标明「测试通知」的示例，遵守现有发送策略，可能消耗平台额度。测试结果单独显示，不计入业务投递历史。它只检查插件到接收会话这一段，不验证外部 Webhook 地址、凭据或签名。

## 接入 GitHub

**在 QQ 里选接收通知的群，在 GitHub 里选仓库和事件。** 下文的 `repo` 是你给 Endpoint 起的名字，可以换成项目简称。创建时不用填仓库地址，也不需要 GitHub 访问令牌。

### 1. 确认群和仓库权限

- GitHub 通知只支持 **QQ 官方 Bot（WebSocket）**，不支持 OneBot 或 QQ 频道。把 Bot 加入目标群，允许它主动发消息。Bot 还需具备 [`bot_state` 接口权限](https://bot.q.qq.com/wiki/develop/api-v2/autogen/api/v2_groups_group_openid_bot_state.get.html)。
- 确认 Bot 的私聊和目标群都启用了 Webhook Notifier。群里实际 @ 机器人发送 `whn status`，应能看到插件状态。没回复时先检查该群在 AstrBot 中绑定的配置。
- 你需要有权在目标仓库添加 Webhook。请 AstrBot 管理员确认 GitHub 能访问插件的公网 HTTPS 地址，首次接入前[备份 Registry 和密钥](docs/security-and-operations.md#github-secret-与备份)。私仓的标题、议题摘录、评论、审查意见和提交摘要会发到群里。图片模式会把卡片内容（含头像）交给 T2I 服务渲染，评论和审查正文不进图片。

### 2. 绑定 QQ 群

Dashboard 管理员可在[插件页新建](#在插件页管理-endpoint) GitHub 入口，选好群聊并保存 URL 和 Webhook Secret 后直接前往第 3 步。以下是通过聊天申请的方式。

示例中私聊免唤醒，群唤醒词为 `!`。如果你的 Bot 用 `/`，就写成 `/whn …`。**从申请到群验证共 10 分钟**，过期需重新申请。

1. **申请人私聊 Bot**，不填群号。保存 **Endpoint Path** 和另一条私聊消息里的 **GitHub Secret**。群里只发验证命令，切勿转发整条摘要或 Secret。

   ```text
   whn group github repo
   ```

2. **群主或管理员在目标群**用 QQ 的 @ 功能选中同一个 Bot，再发送以下命令。把尖括号和里面的文字一起换成上一步收到的值。在哪个群验证，就绑定哪个群。

   ```text
   whn verify <短码>
   ```

原生 @ 后也可以发 `!whn verify <短码>`。验证通过后 Secret 立即生效，无需回私聊确认。若绑错群，私聊发送 `whn token revoke repo` 停止投递。要复用原名，再执行 `whn delete repo` 并重新申请，配置时使用新的 Path 和 Secret。

**只想收私聊？** 开启私聊主动通知后，在官方 Bot 单聊发送 `whn private github repo`，无需群验证。群聊和私聊都要收时，用不同名称分别创建 Endpoint，在 GitHub 分别添加 Webhook。

### 3. 在目标仓库添加 Webhook

使用私聊创建摘要里的完整 Webhook URL，或请 Dashboard 管理员在 [Endpoint 管理](#在插件页管理-endpoint) 中核对 Bot、所有者和目标后复制。如果只看到本机地址，请管理员先[配置公网入口](docs/end-to-end-setup.md#配置-webhook-notifier)。

打开要监控的 GitHub 仓库，进入 **Settings → Webhooks → Add webhook**：

| GitHub 字段 | 填写方式 |
| --- | --- |
| Payload URL | 粘贴刚复制的完整 URL，例如 `https://hooks.example.invalid/webhook/u/<路径标识>`。不要重复加 `/webhook`，也不要用 `repo` 猜路径 |
| Content type | 选择 `application/json` |
| Secret | 粘贴创建时页面显示的 Webhook Secret 或私聊中 `GitHub Secret:` 后面的值，不含标签，不放进 URL |
| SSL verification | 保持 **Enable SSL verification** |
| Which events would you like to trigger this webhook? | 选择 **Let me select individual events**，按下表勾选 |
| Active | 保持勾选，点击 **Add webhook** 保存 |

| 想收到的通知 | 勾选的事件 |
| --- | --- |
| 默认分支的新提交，不含其他分支和标签 | **Pushes** |
| Issue 新建、关闭、重开 | **Issues** |
| Issue 和 PR 下的新对话评论 | **Issue comments** |
| PR 新建、关闭、合并、重开 | **Pull requests** |
| 提交 PR 审查、在代码行上新增评论 | **Pull request reviews** 和 **Pull request review comments** |
| 发布正式版或预发布版，不含草稿和编辑 | **Releases** |
| CI 失败、超时及失败后的首次成功 | **Workflow runs** |
| 讨论新建、关闭、重开 | **Discussions** |
| 讨论下的新评论 | **Discussion comments** |
| PR 审查讨论解决或重新打开 | **Pull request review threads** |
| 创建分支或标签 | **Branch or tag creation** |
| 删除分支或标签 | **Branch or tag deletion** |
| 提交下的新评论 | **Commit comments** |

只订阅原有事件的 Webhook 无需改动。想加通知，在 GitHub 编辑原 Webhook 即可，不用重建 Endpoint。若之前选了全部事件，升级后也会收到新增通知。

### 4. 确认群里收到了通知

保存后 GitHub 会发送 `ping`。群里应出现带仓库名的「已连通」通知。再用未被忽略的账号给已有 Issue 新增一条带链接的评论。默认模式下，标题图下方显示评论正文，文中链接可直接点开。长文截断时会提示查看原文。「查看评论」定位到这条评论，「查看议题」打开整个 Issue。**自己的账号也能测**，前提是勾选了 **Issue comments**。

没收到时，在该 Webhook 的 **Recent Deliveries** 打开对应请求，查看 **Response**：

- `401`：核对 Secret。如果遗失，私聊发送 `whn token rotate repo`，立即把新值填回 GitHub，旧值随即失效。
- `200 skipped`：查看 `data.skip_reason`。常见原因是推送到非默认分支、CI 成功但此前未失败、事件动作不支持、忽略名单命中或重复投递。
- `202 accepted`：插件已排队，不代表 QQ 已收到。检查群里是否允许主动消息、Bot 是否有 `bot_state` 权限。排障后可用 **Redeliver** 手动重投；同一投递完成后有 [10 分钟去重期](docs/public-contract.md#github-仓库-webhook)。

更多选项见[订阅与排障](docs/end-to-end-setup.md#github-仓库通知)和[命令参考](docs/command-reference.md#qq_official-普通群双通道流程)。

### 提到 GitHub 用户时在 QQ 群里提醒

例如，评论中写了 `@octocat`，希望同一条群通知也能提醒他：

1. 打开已启用的 GitHub 群入口，在「GitHub 用户映射」中核对 Bot 和目标群。
2. 输入 GitHub 用户名 `octocat`（不带 `@`），点「核对账号」。按头像、用户名和数字 ID 确认身份，不要按显示名称猜测。
3. 选择对应的群成员并保存。找不到人时，请对方在该群原生 @ 这个 QQ 官方 Bot，再点「刷新成员」。不需要私聊配对，不能用 QQ 号或私聊标识代替。

同一个 Bot 在同一群里的 GitHub 入口共用这份映射。列表表示曾经互动过，不保证仍在群内；成员退群后请移除映射。映射不授予管理权限。

只处理本次 Issue、PR 正文、评论和审查中的个人提及。代码、引用和团队名不触发提醒。同一条通知每人至多提醒一次，不为编辑单独发消息。每次最多核对前 10 个不同的用户名；账号无法核对或未配置映射时，普通通知照发。已被忽略的事件不会额外提醒。

## 接入 Coding Agent

先升级并重载 AstrBot 服务端，再更新客户端；旧服务端可能拒绝新客户端字段。

### Oh My Pi（OMP）

1. 在 Bot 私聊执行 `<唤醒词>whn token new private my-omp --provider omp`；要深色卡片可追加 `--theme dark`。
2. 在 OMP 依次执行 `/marketplace add AsterleedsGuild0/astrbot_plugin_webhook_notifier`、`/marketplace install omp-webhook-notifier@astrbot-webhook-notifier`。
3. 在启动 OMP 的环境中分别设置 `OMP_SESSION_WEBHOOK_URL`（Base URL 与 Endpoint Path 组合）和 `OMP_SESSION_WEBHOOK_TOKEN`，然后重启 OMP。
4. 在允许通知的目标上运行超过默认 15 秒阈值的任务，确认收到结果。整包手动安装、旧 Hook 迁移、历史环境变量和排障见[客户端接入](docs/client-integration.md)；服务端设置见[端到端部署](docs/end-to-end-setup.md)。

**会话费用**：「本次运行用量」里的费用包含本轮已关联的子任务，「会话累计」只算主会话，恢复会话后沿用 OMP 的累计值。两项不要相加。费用是估算值，不等于实际扣款；无法确定时不显示。[只有本次运行费用，没有会话累计？](docs/client-integration.md#只有本次运行费用没有会话累计)

**需要人决定，但其他工作还能继续？** 设置 `OMP_SESSION_WEBHOOK_ATTENTION=1` 后重启 OMP。根会话可调用 `request_attention` 发送「需要你决定」提醒，不用停下来等回答。默认不开启；不会扫描聊天内容，也不能在 QQ 上直接批准操作。提醒按「待处理」过滤，入队不代表送达。敏感项目建议同时设置 `OMP_SESSION_WEBHOOK_ACTION_CONTENT=strict`，省略摘要和问题正文。

项目 `AGENTS.md` 可写入以下约定：

> When a decision needs the user but other work can continue, call `request_attention` once with a stable key, a short summary and the concrete decisions. Continue independent work. Use `ask` if the current turn must wait for an answer. Never include secrets.
>
> 需要用户决定、但其他工作可以继续时，用稳定的事项标识、简短背景和具体问题调用一次 `request_attention`，然后继续独立工作。当前回合必须等答复时用 `ask`。不要写入秘密。

参数、限流和隐私范围见[客户端接入](docs/client-integration.md)。

### OpenCode

1. 在 Bot 私聊执行 `<唤醒词>whn token new private my-opencode --provider opencode`，分别保存 Base URL、Endpoint Path 与 Token。
2. 将 [`webhook-notifier.ts`](integrations/opencode/webhook-notifier.ts) 放到 OpenCode 所在机器，合并 [`opencode.jsonc`](integrations/opencode/opencode.jsonc) 的 `plugin` tuple，用 `{env:...}` 或 `{file:...}` 分别提供 URL 与 Token。
3. 完全重启 OpenCode Desktop 或 CLI，触发完成、失败和权限请求，核对目标通知。默认 `actionContentMode: strict` 只发送交互类别／计数；内容模式、实例名、时间线、版本前提及排障见 [OpenCode 集成](docs/opencode-integration.md)。

---

## 支持范围

以下为已有验证范围，不表示允许无限制主动发送；其他 adapter 未验证，不承诺支持。

由于日常 Coding 基本都是多开 AGENT 协同工作因此私聊消息会很多，不建议使用 `aiocqhttp` 大量主动发送私聊消息， 用官方的 WebSocket Bot 更合适。

| 平台 / 场景 | 状态 | 当前边界 |
| --- | --- | --- |
| `aiocqhttp` | 已验证 | 命令、普通 QQ 群通知与 HTML 图片卡片 |
| `qq_official` WebSocket 私聊**(🌟推荐🌟)** | 已验证 | 私聊命令、Webhook 鉴权、主动通知与 OMP 图片卡片 |
| `qq_official` WebSocket 普通 QQ 群 | 已验证 | 群验证、主动 Webhook 与 OMP HTML 图片卡片 |
| `qq_official` WebSocket QQ 频道（Guild） | 无支持计划 | 当前身份与群验证流程不覆盖 QQ 频道 |
| `qq_official_webhook` | 无支持计划 | 与 `qq_official` WebSocket 是不同接入方式，插件未声明、未适配 |

私聊开关不影响群通知；主动消息规则与多 Bot 边界见[平台投递策略](docs/platform-delivery-policy.md)。

---

## 常用命令

除帮助和群验证外，下表命令均在私聊执行，只管理当前 Bot 下自己的 Endpoint。同名入口互不影响。旧 `whn token …` 命令仍可用；高级参数、在途旧申请和管理员命令见[命令参考](docs/command-reference.md)。

| 场景 | 命令 |
| --- | --- |
| 查看帮助 | `<唤醒词>whn help` |
| 创建私聊 Endpoint | `<唤醒词>whn private <provider> <名称>` |
| 申请群聊 Endpoint | QQ 官方：`<唤醒词>whn group <provider> <名称>`；OneBot：`<唤醒词>whn group <provider> <数字群号> <名称>` |
| 验证新建或迁移 | 群主或管理员在目标群 @ 同一 Bot 发 `whn verify <短码>`；OneBot 必须由申请人本人验证 |
| 按接收会话找自己的入口 | `<唤醒词>whn list`（加 `--text` 可复制） |
| 查看设置、最近投递和地址 | `<唤醒词>whn info <名称>`（地址单独私聊发送） |
| 向当前绑定会话发送测试通知 | `<唤醒词>whn test <名称>` |
| [管理 GitHub 忽略名单](docs/command-reference.md#github-忽略名单) | 在原 Bot 单聊发送 `<唤醒词>whn token ignore repo add example-user another-user`；用 `info repo` 查看用户名和数字 ID |
| [改名](docs/command-reference.md#改名) | 在原 Bot 私聊发送 `<唤醒词>whn rename <原名称> <新名称>`，URL 和凭据不变 |
| [转群或换群](docs/command-reference.md#迁移-endpoint) | `<唤醒词>whn token move <名称> group current`（OneBot 把 `current` 换成数字群号），目标群验证通过即切换 |
| 迁回本人私聊 | `<唤醒词>whn token move <名称> private`，URL 和凭据不变 |
| 轮换 Token 或 GitHub Secret | `<唤醒词>whn token rotate <名称>` |
| 切换 OMP 卡片主题 | `<唤醒词>whn token theme <名称> <light或dark>` |
| 暂停或恢复 | 私聊原 Bot 发送 `<唤醒词>whn pause <名称>` 或 `<唤醒词>whn resume <名称>`，保留原地址与凭据 |
| 撤销 Endpoint | `<唤醒词>whn token revoke <名称>`，停用并保留名称和撤销时间 |
| [永久删除](docs/command-reference.md#永久删除) | 所有者私聊原 Bot 发送 `<唤醒词>whn delete <名称>`，直接删除并释放名称，无需先撤销，不再确认 |

---

## 配置摘要

| 配置 | 默认值 | 作用 |
| --- | --- | --- |
| `enabled` | `true` | 启用插件；创建可投递 Endpoint 后自动启动 HTTP 服务 |
| `render_mode` | `html_image` | 选择 `html_image` 或 `text`，使用 HTML 图片卡片或纯文本；已安装旧版的实例保留原值 |
| `notification_mode` | `focused` | 仅抑制成功完成的子代理／辅助会话；`all` 发送全部通知 |
| `min_completion_duration_seconds` | `15` | 可靠耗时低于阈值的成功任务不通知；`0` 关闭过滤 |
| `enable_private_notifications` | `false` | 是否允许 Webhook 主动投递到私聊目标 |
| `fallback_to_text` | `true` | HTML 图片链路失败时降级为文本 |
| `server` | 本地监听 | 配置监听地址、端口、base path、公开 Base URL 与请求体上限 |

以上均有默认值；外部接入须按网络环境调整 `server`。全量配置以 [`_conf_schema.json`](_conf_schema.json) 为准；HTML 模板与 Plugin Page 操作见[模板变量](docs/template-variables.md)。

---

## 安全提示

- 公网入口使用 HTTPS，优先由反向代理转发到本地监听；URL 与 Token 分开保存，泄露后立即 `token rotate`。
- AstrBot >= 4.29.2 的 `trace_enable` 默认关闭；开启后，独立交付的 Token 会明文进入 Trace SQLite／Dashboard，插件不会检查或阻止。排障后关闭 Trace，并轮换开启期间交付的 Token；完整边界见[安全与运维](docs/security-and-operations.md#astrbot-trace-风险)。
- 开启私聊前核对 QQ 官方主动消息规则或 OneBot 风控边界；Token 只授权 Endpoint 已绑定的目标，不能传入任意收件人。
- OMP 名称和默认待处理摘要仍可能含业务信息；OpenCode 的 `summary`／`full` 模式可能外发业务文本或目标路径，启用前评估。
- `html_image` 模式会把通知内容（含会话名与待处理摘要）发给 AstrBot 配置的 T2I 服务渲染；使用非自建 T2I 时内容会离开本机，隐私敏感场景改用 `text` 或自建 T2I。
- Markdown 不执行原始 HTML、模板语法或外部资源，仅允许普通 HTTP(S) 链接；自定义 HTML 模板需另行审查。
- 公开 Issue、日志和截图须清理凭据、完整 Webhook URL、Endpoint Path、账号、群标识、消息正文及部署拓扑。更换平台实例标识须按 [rebind runbook](docs/platform-id-rebind-runbook.md) 操作，不直接编辑数据文件。

字段白名单、匿名关联、投递与重试边界见[安全与运维](docs/security-and-operations.md)。

---

## 文档索引

- 使用与配置：[命令参考](docs/command-reference.md) · [端到端部署](docs/end-to-end-setup.md) · [配置 schema](_conf_schema.json) · [HTML 模板](docs/template-variables.md)
- 客户端：[OMP 接入](docs/client-integration.md) · [OpenCode 接入](docs/opencode-integration.md)
- 安全与迁移：[安全与运维](docs/security-and-operations.md) · [平台投递策略](docs/platform-delivery-policy.md) · [公共契约与升级兼容](docs/public-contract.md) · [平台 ID rebind](docs/platform-id-rebind-runbook.md)
- 开发与发布：[发布流程](docs/release.md) · [CHANGELOG](https://github.com/AsterleedsGuild0/astrbot_plugin_webhook_notifier/blob/main/CHANGELOG.md) · [PRD](docs/PRD.md) · [FSD](docs/FSD.md)

---

## FAQ

- **Endpoint 创建成功却没通知？** 先检查私聊开关与响应的 `message` / `skip_reason`；成功短任务、成功子任务和重复请求也可能被跳过，规则见[安全与运维](docs/security-and-operations.md)。
- **HTML 图片失败怎么办？** 保持 `fallback_to_text: true`，检查响应中的 `fallback_reason`、AstrBot `html_render` / T2I 服务和模板；见[渲染排障](docs/t2i-rendering-notes.md)。
- **选错 Provider 能只轮换 Token 吗？** 不能。Provider 创建后不可变，须新建正确类型的 Endpoint 并更新调用方 URL／Token；旧默认值迁移见[公共契约](docs/public-contract.md)。

---

## 反馈与 License

缺陷、使用问题与贡献建议请提交 [GitHub Issue](https://github.com/AsterleedsGuild0/astrbot_plugin_webhook_notifier/issues)，附脱敏后的复现步骤与版本。本项目采用 [MIT License](LICENSE)。

---
