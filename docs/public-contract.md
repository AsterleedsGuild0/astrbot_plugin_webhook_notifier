# Webhook Notifier 公共契约

## 文档状态

- 本文描述默认分支的当前契约；各章节标题标注引入该契约的版本。
- 状态：2.x 契约，保留 1.x 历史契约。
- 正式版本与资产以 [GitHub Releases](https://github.com/AsterleedsGuild0/astrbot_plugin_webhook_notifier/releases) 为准；源码版本号不单独证明远端发布或生产部署已完成。

`v1.3.0` 历史发布范围与证据保留在对应章节，不将 2.0 新默认倒灌为历史 ZIP 的行为。各版本的验收范围见 [CHANGELOG](../CHANGELOG.md) 与[发布流程](release.md)；插件市场安装／更新尚未验证。

## Endpoint 名称与地址

新建 Endpoint 的路径为 `u/<UUIDv4>`，不含管理名称。请复制完整 Endpoint Path，不能按名称拼接 URL。已有路径逐字保留。[改名](command-reference.md#改名)只改变同一 Bot 下所有者使用的管理名称，不改变 HTTP 路由、凭据、Provider、目标或通知设置。原名称可立即复用，新建的同名 Endpoint 有独立地址和凭据。

所有者可以私聊原 Bot [直接永久删除](command-reference.md#永久删除)任意状态的 Endpoint，立即释放名称并取消关联申请。旧地址返回 404，旧凭据失效。若需保留原名称与撤销时间，请用 `revoke` 停用入口。

## 暂停与通知策略

暂停保留原有 URL、凭据与目标，不绕过鉴权和入站校验。因暂停跳过的请求返回 HTTP 200、`message=skipped`、`data.skip_reason=endpoint_paused`、`data.delivered=false`、`data.retryable=false`。未发送的排队通知不会在恢复时补发；已提交给平台的部分无法撤回。

已激活的 OMP 入口可分别覆盖通知类型、降噪模式和成功时长，未设置的项继承全局。通知类型不匹配返回 `notification_type_filtered`，然后才判断成功子任务和时长。等待交互、主动提醒和凭据停用均属于 `action_required`，不受成功时长限制。接收平台原有的发送限制仍然有效。

## GitHub 仓库 Webhook

`github` 支持 `aiocqhttp`（OneBot v11 反向 WebSocket）和 `qq_official` WebSocket 私聊和普通群。一个仓库 Webhook 使用一个 Endpoint，不绑定仓库 ID，接收事件不需要 GitHub 访问令牌。忽略名单、群提及映射和提醒时的账号核对可查询 GitHub 公开用户 API。公私仓共用以下规则。请求体中的 `provider`、`target`、`target_alias` 不参与路由。

群内原生提及只使用当前 Bot 实例、账号（OneBot 的 QQ 号或官方 Bot 的应用 ID）和群的已核实映射，以 GitHub 数字 ID 匹配。Webhook 不接受指定 QQ 成员的参数。无法核实身份时不点名，普通通知不因此取消。未确认平台是否已受理时，不自动重发。

| `X-GitHub-Event` | 投递条件与内容 | 跳转 |
| --- | --- | --- |
| `ping` | 验签后通知「已连通」，不检查忽略名单 | 仓库 |
| `push` | 仅默认分支、非删除；推送人、分支、提交数、最多 10 条短 SHA 与首行，剩余显示「另有 N 条」 | 比较变更 |
| `issues` | `opened`、`closed`、`reopened`；编号、标题、动作、操作者 | 议题 |
| `issue_comment` | `created`；Issue 或 PR 编号、标题、评论人、评论正文 | 评论、议题或 PR |
| `pull_request` | `opened`、`closed`、`reopened`；编号、标题、动作、操作者。合并关闭只发一条「已合并」，另收到默认分支推送时单独通知 | PR |
| `pull_request_review` | `submitted`；审查人和结论。图片及图片失败后的降级消息另附审查意见（如有），显式纯文本模式不附正文 | 审查、PR |
| `pull_request_review_comment` | `created`；文件路径、评论人、评论正文。区分文件评论与代码行评论，有行号时尽量保留 | 评论、PR |
| `release` | `published` 且非草稿；正式版或预发布版、版本名、标签、发布人。无版本名时显示标签。QQ 官方 Bot 和 OneBot 的图片卡片均附最多六行更新说明，取自原文开头，保留小标题、列表和行内代码，不加载正文图片；无说明时省略。纯文本及降级消息不附更新说明 | 发布页 |
| `workflow_run` | `completed`；工作流、来源分支、失败或恢复 | 本次运行 |
| `discussion` | `created`、`closed`、`reopened`；编号、标题、动作、操作者 | 讨论 |
| `discussion_comment` | `created`；讨论编号、标题、评论人、评论正文 | 评论、讨论 |
| `pull_request_review_thread` | `resolved`、`unresolved`；PR 编号、标题、解决或重开讨论的账号，有文件位置时一并显示 | 优先定位审查评论，无定位链接时打开 PR |
| `create` | 创建分支或标签；名称、操作者，不限默认分支 | 新分支或标签 |
| `delete` | 删除分支或标签；名称、操作者 | 仓库 |
| `commit_comment` | `created`；短 SHA、评论人、评论正文 | 评论、提交 |

**CI 失败与恢复**：每个 Endpoint 按仓库、工作流 ID、来源仓库和来源分支分别记录。每次 `failure` 或 `timed_out` 都报失败，之后首次 `success` 报恢复。其他结果（包括 `cancelled`、`skipped`）不通知也不改变状态。只按收到的事件顺序判断，不查 GitHub 历史。被忽略、重复或入队失败的事件不改变状态；通知入队后即生效，不等 QQ 回执。改名和轮换凭据保留记录；更换目标、重建 Endpoint 或重载插件后从头记录，不补报。

每个 Endpoint 的当前目标最多保留 2048 条待恢复记录。同一组合再次失败会刷新顺序；超出上限时，先移除距上次失败最久的记录。记录被移除后，直接收到成功不会通知，需再次失败后才会报恢复。

- `POST` 支持 `application/json` 和 `application/x-www-form-urlencoded` 的单个 `payload`，使用 UTF-8、无压缩。按 Endpoint Secret 对**解码前的完整字节**计算 HMAC-SHA256，以恒定时间比较 `X-Hub-Signature-256: sha256=<hex>`。不接受 Bearer、PAT 或仅 SHA-1。验签先于解析和事件过滤。缺签名或错误签名 `401`；不支持的媒体类型 `415`；超过 `server.body_limit_bytes`（默认 256 KiB）`413`；签名通过但正文、事件名或投递 ID 无效 `400`。
- 每个 Endpoint 的[忽略名单](command-reference.md#github-忽略名单)默认空。`--ignore-sender` 和 `token ignore add` 将用户名解析为数字 ID，也可直接填写 `id:数字`。除 `ping` 外，新规则只匹配顶层 `sender.id` 的整数值；旧登录名规则仍按 `sender.login` 忽略大小写匹配。接收事件时不查询 GitHub。只看触发者，不看显示名、邮箱、提交作者、推送人字段或议题作者。任一规则命中即跳过整条事件。
- 忽略账号、不支持的动作或事件、非默认分支的 `push`、无需通知的 CI 结果、仅私聊且开关关闭均返回 `200 skipped`。Secret 通过创建者私聊或 Dashboard 管理员的创建、轮换结果一次性交付，不单独保存明文；轮换立即作废旧 Secret，删除后同名重建须同时更新 URL 和 Secret。
- `202 accepted` 仅表示进入进程内队列（最多等待 64 条），不等待渲染、关系查询和 QQ 投递。满队列 `503`，不占用本次去重记录，可手工重投。按 Endpoint 实例和 `X-GitHub-Delivery` 去重；并发重复与缓存命中返回 `200 skipped`，不等待首条。完成后缓存 10 分钟，最多 2048 项，满时淘汰最久未使用的已完成项。轮换不改变实例。撤销或删除后不再向 QQ 提交旧任务，即使同名重建也不会转投。
- 进程重启会丢失队列和去重记录；不持久化、不自动补发。[GitHub 不自动重投失败请求](https://docs.github.com/en/webhooks/testing-and-troubleshooting-webhooks/redelivering-webhooks)。投递失败或策略跳过不改变已返回的 `202`。
- GitHub 卡片顶部显示仓库与动作，底部显示操作者和时间。新建 Issue 显示正文摘录，关闭时按实际原因说明；新建 PR 显示提交、文件和增删行统计，合并时显示分支和合并人。缺少的字段省略，过长的标题、分支和提交首行会折叠。审查通过、要求修改、提出意见分别用绿、红、蓝色。
- 图片模式从 `avatars.githubusercontent.com` 获取操作者头像，遵循 AstrBot 的 HTTPS 代理和直连例外设置，下载超时为 5 秒。下载失败时，插件只记录错误类别、HTTP 状态码（未收到响应时为 0）和耗时，不记录头像地址、代理地址或异常原文。
- 插件把校验后的 PNG 缩略图保存在数据目录的 `github_avatars/` 下，最多 500 张，优先淘汰最久未使用的图片。不同仓库和 Endpoint 共用同一完整地址的头像，重载后仍可使用；版本参数改变时重新下载。
- 头像下载后 7 天内直接复用。过期后的通知先用旧图，插件在后台刷新，失败仍保留旧图。没有缓存且下载失败时，卡片显示账号首字符；1 分钟后再收到同一地址的通知才会重试。
- OneBot 只向已确认的好友或 Bot 所在的群发送；当前实例必须只有一个可识别的账号。`html_image` 先单发浅色或深色卡片，再自动发送首个原文链接，不另发摘要。评论和审查意见截取最多 240 字交给 T2I，卡片最多显示三行。渲染失败时按 `fallback_to_text` 改发纯文本或停止整次投递。`text` 不渲染，正文和链接合为一条。命中群成员映射时，原生 `at` 放在文字消息开头，绝不单发。文字不解析为 CQ 码。任一条被拒绝或回执不明时，停止向该目标发送后续消息，不自动补发。
- QQ 官方 Bot 的评论和审查意见在同一条消息里依次显示标题图、QQ Markdown 正文和一排跳转按钮。正文保留换行、加粗、列表和引用，行内代码用「」标出。HTTP(S) 文内链接保留文件行号等定位信息；评论图片只显示说明，不加载原图。不支持的格式可能按文字显示。转换后的 Markdown 正文超过 1800 字符时截断并提示，可通过按钮查看原文。纯文本模式不作此截断；讨论评论和提交评论在图片渲染或上传失败时也保留完整正文，消息能否送达仍以 QQ 受理为准。
- 时间按 `display_timezone` 显示到分钟，取自版本发布、评论创建、审查提交、讨论或 Issue/PR 的创建、关闭及 PR 合并时间。重投历史评论仍显示原评论时间。`ping`、`push`、重开及缺少可靠时间的载荷标注「接收时间」，不用提交时间或最后更新时间推断。
- `html_image` 使用内置卡片，只嵌入插件生成的 PNG，不加载评论图片。按获准会话的 T2I 配置渲染。仅 QQ 官方 Bot 使用素材库，同一 Bot 同次投递共用一份 QQ 素材，最后一个目标处理完再删除，部分失败也会清理。清理失败不重发；渲染地址不一致、旧版无法使用目标地址、渲染或上传失败时 `fallback_to_text=true` 降级为带按钮的 QQ Markdown，关闭则不发送。QQ 发送失败不重试。`text` 是带链接的纯文本，不渲染、不上传。私仓隐私、群接口白名单与操作步骤见[配置教程](end-to-end-setup.md#github-仓库通知)。
- 含 GitHub 记录的 Registry 至少使用 v3。暂停或使用独立通知策略时至少使用 v4。存在 OneBot GitHub 入口时使用 v5。旧版无法识别时会拒绝整库加载。首次申请（包括群验证）前请阅读[备份与回装限制](security-and-operations.md#github-secret-与备份)。

## v2.6.0：默认渲染模式改为 `html_image`

- `_conf_schema.json` 的 `render_mode` 默认值由 `text` 改为 `html_image`；配置缺少该键时服务端同样按 `html_image` 处理，非法值仍按 `text` 处理。`fallback_to_text` 仍默认开启，图片渲染或发送失败时降级为纯文本。
- 图片由 AstrBot 文转图服务渲染。未自建 T2I 时，AstrBot 使用其默认的公共渲染服务，通知内容（会话名、项目目录名、交互摘要等）会发送到该服务；需要内容不出本机时，自建 T2I 或改用 `text`。
- 只影响新安装：AstrBot 首次加载插件时会把当时的默认值写入插件配置文件，之后只补充缺失的键、不改已有值，因此已加载过旧版本的实例保留 `text`，需要时在插件配置中手动改为 `html_image`。

## v2.0.0：默认 Provider 与通用定位

- 运行时支持集合由 `ProviderRegistry` 决定，当前注册 `markdown`、`omp`、`opencode`、`github`。命令校验查询实际注册表，帮助中的 Provider 选项按注册名称排序生成，不以单独的固定白名单为准。
- `token new private`、`token new group <数字群号>` 和 `token new group current` 仅在未提供 `--provider` 时使用默认 `markdown`。成功创建私聊 Endpoint 或群待验证申请后，公开说明提醒默认 `markdown`、`event=markdown.message`，以及 OMP/OpenCode 需显式 `--provider`；独立 Token 消息不追加该提醒，创建错误也不提示成功。
- 显式 flag 的不支持值、缺值、重复指定、`--provider=value` 或 flag 形式的值必须拒绝，不静默回退。OMP 使用 `--provider omp`，OpenCode 使用 `--provider opencode`；显式三种 Provider 均保持原有协议、鉴权、渲染与发送边界。
- 旧持久化 Endpoint 记录仅在 **`provider` key 缺失**时按 `markdown` 读取；显式空字符串或 `null` 仍非法。显式历史 Provider 保留、不自动覆盖、不根据 payload 猜协议。依赖缺失字段的旧 OMP 调用必须创建显式 OMP Endpoint 并更新调用方 URL/Token。
- 加载缺失 `provider` 的旧记录时会记录不含 Endpoint/Token 私密值的 warning，提醒核对调用方协议；该日志不意味着记录已自动迁移到 OMP，也不替代调用方更新。
- Endpoint Provider 不可变，不能通过 rotate 或编辑 Registry 原位切换。`provider=markdown` 决定输入协议；`render_mode=text|html_image` 决定输出展示，Markdown 请求同样可以使用 HTML 图片与文本降级。
- 此变更使用新的主版本号表达兼容性边界，Webhook payload 版本与 Registry 格式版本不变。测试、部署与发布证据分别记录，不将本地回归或测试包投递扩大为全部生产路径通过。

## Markdown 长消息

- 内置卡片按渲染服务的实际排版分页，尽量让小标题与下文同页，优先在段落和列表项之间换页。单个段落、列表项或代码块放不下时按行续排。多页时每张图保留通知标题和页码，图外预览只随末页发送一次；`show_caption=false` 时每页都只发图片。自定义模板仍按原样渲染一张图，失败后再尝试内置卡片。
- 较长的正文会先交给 T2I 测量一次，再按页截图。测量与每页截图都包含完整正文，需要同一套 Chromium 排版和字体；多页会增加渲染时间和消息用量。一次最多生成 33 页，超出或无法确认末页时按渲染失败处理。
- 所有图片准备好才开始发送。测量、截图或图片构造失败时，`fallback_to_text=true` 会改发完整纯文本，关闭则不发送。文本模式和降级文本都优先在换行处分段，每条最多 1800 个 UTF-16 码元，不按图片页数拆分。
- 各目标按顺序接收各页或各段。某个目标中途失败就停止向该目标发送，不再补发全文，其他目标继续。已尝试发送的请求仍按同一 `id` 去重；`partial_failure` 不代表之前的页都没送到。

## OMP 内置图片分页与预览

- 短卡按内容收尾。问题、选项或运行信息较多时，先收紧间距，再按内容分页。题干与选项尽量同页；一题跨页时，续页标明题号，选项接续编号，保留多选和推荐标记。完成、失败卡按字段和观察项分页。页码不含独立时间线附图。
- 预览只随主卡末页发送一次，例如 `【待回答】发布检查`。长会话名按中英文显示宽度估算后省略，完整名称仍在主卡上。自定义模板不分页，沿用原预览规则。
- 所有主卡页都在发送前渲染。任一页渲染失败时按 `fallback_to_text` 决定是否发送文本；时间线附图渲染失败不影响主卡。多页会增加渲染耗时和消息用量，见[官方群投递规则](platform-delivery-policy.md)。

## v2.3.0：OMP Endpoint 卡片主题

- Registry 记录新增可选字段 `theme`，取值只有 `light`、`dark`。缺少该字段的旧记录按 `light` 读取，无需迁移；主题设置本身不改变格式版本。新服务端写回时为每条记录保存 `theme`；仅在 v2 快照回退到不支持主题的旧服务端时，旧版本忽略该字段，深色设置随下一次写回丢失，卡片恢复浅色。
- OMP 和 OneBot GitHub 记录可以使用 `dark`。其他入口若出现非 `light` 主题，或任何记录出现其他取值，Registry 加载按损坏处理，不静默改写。
- 创建时可指定 `--theme <light|dark>`，之后由所有者用 `token theme <名称> <light|dark>` 切换。Dashboard 管理员也可以在入口管理中调整。没有全局主题配置项，不提供 `auto`。
- 内置主卡与时间线附图按 Endpoint 主题渲染同一套颜色变量；页面外层背景随主题取色，截图裁切只去掉多余背景，深色卡片外不留浅色边。`light` 与此前版本逐像素一致。纯文本模式与文本降级不受主题影响。
- 模板上下文新增 `event.theme`（`light` 或 `dark`），内置模板和自定义模板都能读取；不使用该变量的自定义模板输出不变。WebUI 预览不自动注入，需要时在预览 JSON 中提供 `theme`。
- Webhook 请求、响应与 OMP 客户端协议不变；主题只由服务端 Registry 决定，调用方无法在请求中指定。

## v2.1.0：OMP V2 运行收束与交互观察

客户端发送 `omp.run_finished`、`omp.action_required`、`omp.credential_disabled` 和可选的 `omp.attention_required`。`version` 必须是整数 `2`；`X-OMP-Event` 如提供，必须与 body 完全相同。仍使用显式 `provider=omp` Endpoint、Bearer 和既有目标别名白名单，不自动降级为 `omp.session_stop`。

### 信封与隐私

运行收束与交互观察必填：`event`、`version`、`id`、`emittedAt`、`session`、`cycle`、`status`。按事件另有：`instance`、`interaction`、`target_alias`、`subagentTimeline`、`userWaitTimeline`、`error`、`signals`。各层未知字段拒绝，整个 JSON 至多 64 KiB。`error`、`signals`、`session.rootName`、`session.createdAt` 与凭据告警事件自 v2.2.0 起提供，全部可选：不带这些字段的旧 V2 客户端照常被接收；v2.1.0 及更早的服务端会拒绝带有这些字段的请求，必须先升级服务端。`signals.usage` 的 `costUsd`、`ttftMs`、`outputTps` 自 v2.4.0 起提供，v2.3.0 及更早的服务端会拒绝带有它们的请求。`interaction.questions[].multi`（多选题标记）同样可选，仅在值为布尔 `true` 时发送；旧服务端会拒收带该字段的请求，升级顺序必须为**先升级服务端，再升级客户端**。

- `id` 是每条通知生成一次的随机 32 位小写十六进制标识；重试不得更换。
- `session` 必须有 `ref`（32 位匿名引用）、`scope`（`root|subagent|unknown`），可选 `name`、`cwdName`、`agent`、`rootName`、`createdAt`。名称不超过 96 个 Unicode 字符；子代理会话没有标题时，客户端用 OMP 展示的任务名（`ctx.agent.id`，如 `ReleaseManagementSmoke`）作为名称；仍缺失时显示 `OMP Session <ref前12位>`。`rootName` 是子代理所属主会话的名称，只在 `scope=subagent` 且父子关联已由公开身份与快照证明时发送，无法关联时省略，卡片显示“所属主会话”。`createdAt` 是会话创建时间（OMP 会话头的 `timestamp`，恢复旧会话时保留原值），不晚于 `emittedAt` 与 `cycle.startedAt`；卡片显示“会话开始时间”，并由服务端派生“会话已持续”（创建至今的时间，不是活跃运行时长），缺失时两者都省略。
- `cycle` 必须有随机 `ref`、`partial`（布尔）、`reasons`（去重枚举列表），可选 `startedAt`、`endedAt`、`durationMs`、`model`、`thinking`、`metadataChanged`、`timeBasis`。新 Hook 的 `timeBasis=receipt_monotonic`，耗时来自公开事件接收的单调时钟，非负整数且至多 24 小时；ISO 时间仅作墙钟展示，墙钟偏差超过 10ms 标记 `clock_changed`。省略 timeBasis 的早期 V2 请求仍按 ISO 差值校验。缺开始不提供耗时；`endedAt` 只用于收束事件。`model` 至多 128 字符，实际 `thinking` 至多 32 字符；运行中变化则省略单一模型／档位，缺失则不补造对应字段。
- `instance` 是显式配置的实例别名，至多 96 字符；`target_alias` 至多 128 字符。
- `interaction` 仅用于待处理事件，必填匿名 `ref` 与 `kind=approval|plan_review|ask`。ask 可选 `questionCount`（1–99）与 `questions`（1–4 题），每题必填 `text`（至多 300 字符），可选 `header`（40）、`multi: true`（仅允许布尔 `true`，缺省按单选处理；`false` 或非布尔值拒绝）与 `options`（1–8 个，`label` 至多 80 字符且互不重复，可选 `description` 至多 200 字符，至多一个 `recommended: true`）。客户端兼容 OMP 18.18.3 之前的 `questions[]` 参数与 OMP ≥ 18.18.3 的 HTML 表单 `{ html }`（复用宿主的表单解析器提取带名字段题干、选项标签、唯一预选推荐项与多选标记，跳过隐藏／未命名字段、说明段落、表格、图片、默认值、占位文字、选项 `value` 与自动追加的 “Other”）。审批与计划审阅可选 `title`（至多 200 字符），分别是工具名和计划标题。摘要固定为“等待问题回答／等待工具审批／等待计划审阅”；纯文本沿用 OpenCode 问题卡字段，默认图片卡与 OpenCode 待处理卡共用同一布局：状态条显示摘要与已运行时长，会话名作标题，题目、标题与编号选项（含描述与推荐标记）分块展示；仅多选题额外显示“可多选”标识与方框样式选项标记，单选题与 OpenCode 问题卡保持不变。不发送答案、计划正文、审批原因或工具参数。对应区间是请求观察区间，不是精确人工等待。客户端 `OMP_SESSION_WEBHOOK_ACTION_CONTENT=strict` 时 `interaction` 只含 `ref` 与 `kind`，卡片只显示等待类型；默认 `summary` 发送上述内容。
- `reasons` 允许 `missing_start`、`session_changed`、`shutdown`、`expired`、`capacity`、`unpaired_interaction`、`incomplete_metadata`、`clock_changed`。恢复不读取私有历史；缺失起点不得补造。
- `error` 只用于 `status=failed|unknown` 的 `omp.run_finished`，必填 `category`，可选 `retried: true`。分类只来自结构化字段：最终 assistant 的 `errorStatus`（401/403 → `auth`，429 → `rate_limit`，5xx → `server`，其他 4xx → `request`）、`stopReason=length`（`truncated`）、`auto_retry_end.success=false` 且无状态码（`retry_exhausted`）；有状态码且自动重试失败时加 `retried`。没有结构化依据时不发送，卡片不显示错误类型。不发送、不解析错误原文。OMP 18.12.6 的 `after_provider_response` 实测只在请求成功时触发，不作为错误来源。
- `signals` 只用于 `omp.run_finished`，至少含一项，取不到的项省略，不发精确的 0：
  - `context`：`tokens` 与 `window`（整数，`tokens ≤ window`），收束时 `ctx.getContextUsage()` 的当前窗口占用，不是累计用量；
  - `compaction`：`count`（0–999）与可选 `failed`（1–999）。一次压缩可能依次尝试多种方法，链条中有一种成功即计一次成功，整条链失败或被中止计一次失败；两者不能同时为 0；
  - `fallback`：`from`、`to`（按模型名规则校验）与 `succeeded`（之后是否收到 `retry_fallback_succeeded`）；`reason` 不发送；
  - `usage`：`input`、`output`、`cacheRead`、`cacheWrite`、`total`，为本次运行开始与收束时会话累计用量之差（恢复旧会话从非零基数起算，压缩不重置累计值）；`total` 为 0 或任一项回退时省略。下列字段可选，取不到或不可信时省略，从不以 0 表示：
    - `costUsd`：按 OMP 模型目录价格（即官方价格，含时段定价）估算的美元费用，有限正数，至多 100000。只在主会话通知中出现：主会话与已关联子代理各自 `cost − subagentCost` 的差值之和（子代理从 `session_start` 起算，同步 task 的 `subagentCost` 不重复计入）。子代理关联不完整（加载缺口、截断、父子图无效）、任一会话缺少快照或未收束、合计不大于 0 时整体省略；目录没有定价的模型合计为 0，因此省略。卡片显示“费用约 $…（按官方价格估算，含子代理）”，不足 0.01 美元显示 `<$0.01`；它不是代理商或订阅的实际扣费；
    - `sessionCostUsd`：仅 `session.scope=root` 的 `omp.run_finished` 可带，美元有限正数，至多 100000。它是收束时主会话 `getUsageStatistics()` 的 `cost − subagentCost`，含 OMP 归入主会话的辅助请求，不另加子代理或本次运行费用。恢复后沿用原生累计值，不跨会话汇总。任一统计项缺失、非有限、为负、`subagentCost` 超过 `cost`、自身累计回退或结果不在范围内时客户端省略。它与 `costUsd` 可独立出现，二者统计范围不同，累计值可能低于本次运行费用。纯文本和内置卡片单列「会话累计：约 $0.38（仅主会话）」，不足一美分显示 `<$0.01`。估算依赖 OMP 模型目录定价和用量记录，不是账单。自定义模板用 `{% if event.session_cost_usd is defined %}{{ event.session_cost_usd }}{% endif %}` 读取数值。旧客户端不带此字段，输出不变；旧服务端拒收新字段，必须**先升级并重载服务端，再升级客户端并重启 OMP**；
    - `ttftMs`：本会话本次各请求首字延迟（OMP 消息上的 `ttft`，从发出请求到首个流式事件，含连接开销）的中位数，整数 1–3600000；
    - `outputTps`：首字后输出速度 `Σoutput ÷ Σ(duration − ttft)`（tokens/s，输出含推理 token），有限正数，至多 1000000；生成时长合计不足 1 秒时省略。卡片显示“首字 … s · 输出 … tok/s（客户端测得）”。
  - `goal`：`objective`（至多 200 字符）、`status`（`active|paused|budget-limited|complete|dropped`）、`tokensUsed`、`timeUsedSeconds`，可选 `tokenBudget`；仅在 Goal 处于进行中／暂停／预算耗尽或本次运行中更新过时发送；
  - `todo`：最后一次 `todo_reminder` 的 `reminders`／`maxReminders`（1–99）、未完成条数 `pendingCount` 与至多 8 条未完成条目文字 `pending`（每条至多 120 字符）。提醒达到上限后 OMP 静默放行结束，卡片只写“结束时可能仍未完成”。
  Goal 目标与 todo 条目是用户为自己的任务编写的内容，按名称规则清洗（URL 与绝对／用户目录路径替换为 `…`，相对路径保留）；todo 的详情、备注与阻塞原因不读取。
- `omp.credential_disabled` 是独立告警事件：必填 `event`、`version=2`、`id`、`emittedAt`、`provider`（至多 64 字符），可选 `instance`、`target_alias`，没有 `session`／`cycle`／`status`。卡片按待处理展示“OMP 凭据已停用”。OMP 事件中的原因原文、邮箱、账号 ID、组织与凭据行 ID 不读取、不发送；客户端在同一进程内对同一 provider 只告警一次。旧服务端以 `unsupported_version` 拒绝该事件。

原始会话／请求 ID 只在有界进程内存中关联，匿名会话引用使用每次加载随机密钥的 HMAC；运行／交互引用使用随机数，不依赖正文。子代理任务名是 OMP 界面展示的可读名称，按名称规则发送。不发送 prompt、回答、计划正文、完整路径、原始错误或事件／details 对象。名称与交互内容清除控制字符、压缩空白并限长；其中的 URL 与绝对／用户目录路径替换为 `…`，相对路径保留，只剩占位时整项省略；cwd 只取 basename。可读名称和题干可能含业务信息，隐私敏感的场景应使用私聊 Endpoint。

模型名称可以是 `provider/model` 或 `provider/org/model`，但绝对路径、用户目录路径及 Windows 路径不会因加上 provider 前缀而变成可公开名称；客户端舍弃，V2 接收端拒绝。

### `omp.attention_required`：需要你决定

这是根会话显式发出的独立事件。**先升级服务端，再升级客户端**，旧服务端会拒收，客户端不改发其他事件。客户端只有已配置 OMP Endpoint 且 `OMP_SESSION_WEBHOOK_ATTENTION=1` 时才注册 `request_attention`；不扫描回复正文、子代理输出或其他工具参数。调用示例见[主动提醒](client-integration.md#主动提醒需要你决定)。

- 必填 `event=omp.attention_required`、`version=2`、`id`、`emittedAt`、`session`（仅 `scope=root`）、`cycle`（发出时的运行快照，不得含 `endedAt`）、`status=action_required`、`attention`。仅另允许 `instance` 和 `target_alias`。引用、时间和长度沿用上述 V2 规则。不接受 `interaction`、时间线、错误、资源统计、样式或未知字段。
- `attention` 必填 `urgency`（`normal` 或 `urgent`）、`blocksProgress`（布尔）、`decisionCount`（整数 1–8）。`OMP_SESSION_WEBHOOK_ACTION_CONTENT=strict` 时仅有这三个属性。默认 `summary` 模式另有 `summary` 和 `decisions`，两者必须同时出现或同时省略。`summary` 和每个事项都是 1–200 字符的文本，`decisions` 数组长度须等于 `decisionCount`。沿用客户端 `text()` 清洗，清洗后任一项不可用时不发这两个字段。清洗不能识别所有秘密，敏感场景请用 `strict`。
- 工具的 `key` 仅供会话内去重，任何模式都不外发。同一键和内容不重复入队，内容更新可重发；单会话滚动 60 秒内最多入队 5 条。运行过期不会重置活跃会话的限额和去重记录。单会话最多记录 8192 个不同事项键，达到上限后新键返回 `unavailable`，旧键仍可更新。入队就返回，不等 HTTP、不等回答、不暂停任务；只尽力投递，不持久化或补发，不增加交互区间，不改变运行收束时机。
- 普通和紧急提醒都使用待处理卡片的黄色标题栏，显示会话名与项目名。紧急时，标题前加粗显示“紧急”，纯文本加 `【紧急】` 前缀。`blocksProgress` 仅区分“相关后续工作在等待”和“其他工作可继续”。主动提醒不受成功子任务降噪或最短完成时长过滤，仍受私聊主动通知开关和平台投递策略约束。

### 运行与状态

`agent_start` 建立观察周期，维护／重试／后台恢复的再次开始沿用尚未收束的周期。`session_stop` 仅保存结构化结果，不投递；最终依据维护路由后的 `agent_end`，`willContinue=true` 时不收束，`awaitingAsyncWork=true` 单独表示后台等待。子代理同样依据 `agent_end`，不依赖缺失的 `session_stop`。工具失败不直接升级为任务失败。

| 状态 | 证据与含义 |
| --- | --- |
| `completed` | 最终 `agent_end`，无重试未决／失败证据，最后 assistant 的结构化 `stopReason=stop`。子代理成功调用 `yield` 后以 `toolUse`（eval `agent()`）或 `aborted`（workpool 提交全部条目后由 OMP 中止）结束，同样计为完成。表示本次运行正常结束，不证明业务目标通过验收。 |
| `failed` | 最终 assistant `stopReason=error`，或重试已报告失败且运行最终收束。 |
| `aborted` | 最终 assistant `stopReason=aborted`；优先于重试失败分类。有 UI 的根运行暂缓 150ms 发送，耗时按 `agent_end` 计；同会话随即打开计划评审时不发送（OMP 计划模式提交计划即以 aborted 收束本轮），取消该评审时才按 aborted 报告。 |
| `action_required` | `omp.action_required` 表示有 UI 的可观察交互请求仍未解决，ask 事件不证明 UI 已呈现；`omp.attention_required` 表示根会话主动提醒，无需 UI。 |
| `unknown` | 缺少可靠结果、其他 stopReason、会话切换／退出等未完成观察。不得显示为完成。 |

重试失败事件没有结构化“取消／耗尽”判别字段；不能解析 `finalError` 文本猜测原因。没有最终 `agent_end` 时不凭重试结果补造完成。会话切换只在已发生的 switch／branch／tree 后隔离旧周期，不在可取消的 before 事件中提前终结；计划评审选择后紧随的切换视为把计划交给新会话执行，旧周期静默收束，不发送 unknown。

交互用本地 session + agent + 请求 ID 配对去重。150ms 后及每次发送前再次检查；已解决／取消／无 UI 不补发提醒。审批 requested 早于上游 UI 检查，计划 review resolved 表示界面关闭且可能包含处理时间；ask 只看公开 `tool_call/tool_result`，主调用与标准 eval 间接调用沿用同一边界，不扫描 eval 代码。请求无对应结束时保留不完整语义。已发出的提醒不能撤回；解决后不再重试。

### 多代理与交互观察时间线

可选 timeline 只允许出现在 root `omp.run_finished`，并要求 `cycle.timeBasis=receipt_monotonic`。仍标准化到既有 `subagent_timeline`／`user_wait_timeline`，不新增传输事件或第二套状态机。缺失 timeline 表示没有资料，不等于可靠的零。

关联使用同一模块内各已加载工厂的公开 `ctx.agent` 身份和 parent 关系；父实例的公开 `getAsyncJobSnapshot()` 必须能唯一证明 agent／owner 边。相同 Main 身份可能出现在多个根实例，不能只凭 parentId 猜根会话。多候选歧义保持不关联，不因某根先退出而猜剩余根；后到的唯一证据可补关联尚在有界内存中的记录。快照只辅助身份／加载缺口判断，不使用 label、command、startTime 或 endTime 制造生命周期。

- 每个 run 使用随机 `cycleRef`，worker 身份复用会产生新 cycle。每次 `agent_start` → `agent_end` 为独立观察段；续跑段为 `continued`，不是最终成功。等待后台工作的间隙不扩大子代理覆盖。没有 workpool item 调度的公开证据时只记录 worker 运行，不宣称 item 级追踪。
- 常规子代理完成只汇总到根通知；failed／aborted／unknown 和需处理提醒仍独立投递。缺开始不改写明确 error／aborted 证据，但不把无起点的 stop 推为 completed。
- root 保存已关联的同一 Run 引用；child shutdown 不删除已收束观察。每根最多保留 64 个 child run、每 run 最多 64 段和 128 个交互；导出最多 64 段／64 个交互，深度 8；观察计数饱和于 4096。24 小时 TTL 在下一次公开事件到达时清理，不为保留数据启动常驻轮询。重启不恢复历史；根结束后的迟到结果不修改已发通知，也不并入新根周期。

#### 组件字段

两组件均必填整数 `version=1`、`timeBasis`、布尔 `partial`／`truncated`、`partialReasons`。原因按以下固定顺序去重：`missing_parent`、`ambiguous_parent`、`missing_start`、`missing_end`、`loading_gap`、`invalid_parent_graph`、`depth_limit`、`truncated`、`clamped`、`clock_changed`。`partial` 与原因非空一致，`truncated` 与同名原因一致；观察／展示计数是当前有界资料，不是完整调度计数。

`subagentTimeline`：

- `timeBasis=omp_agent_observation`；`observedItemCount` 为 0–4096，`displayedItemCount` 与 `items` 长度相同且不大于观察计数；组件至多 24 KiB。
- 每项必填匿名 `ref`、`cycleRef`、`parentRef`、`depth`（1–8）、`attempt`（1–4096，本 cycle 的观察段序号，**不是重试次数**）、`status`（`running|continued|completed|failed|aborted|unknown`）、`timingQuality`（`observed|partial|unknown`）。第一段 ref 等于 cycleRef，后续段使用新 ref。parentRef 指向父 cycle，根为顶层 cycle.ref。重复段、非法父图／深度和自环拒绝。
- 可选 `name`、`agent`（各 96 字符）、`model`（128）、实际 `thinking`（32）、`metadataChanged`、`startOffsetMs`／`endOffsetMs`／`durationMs`。时间相对根观察开始，严格非负整数且不越可靠根边界。只有完整可靠段允许 duration，等于 end−start；缺端点或裁剪段不补精确时长。name 来自公开显式名称；不从 task 参数、输出或原始 ID 提取可读任务名。

`userWaitTimeline`：

- `timeBasis=omp_interaction_observation`；`observedIntervalCount` 为 0–4096，`displayedIntervalCount` 与 `intervals` 长度相同且不大于观察计数；组件至多 12 KiB。字段名沿用共用结构，**不代表全部都是等待用户**。
- 每项必填匿名 `ref`、所属 cycle 的 `agentRef`、`kind`（`approval|plan_review|ask|background_wait`）、`intervalState`。`complete` 必须有 start／end／duration／result；`right_censored` 只有 start；`left_censored` 只有 end／result；`unknown` 没有时间和 result。result 为 `resolved|cancelled|unknown`，只表达公开调用解决结果，不表示答案正文或业务成功。
- 审批记录 requested→resolved；计划记录 review opened→resolved；ask 记录实际工具边界，不扫描 eval 源码；background_wait 记录 awaitingAsyncWork→下一次 agent_start。含处理时间或无 UI 的区间仍保留其原义。缺端点不参与精确统计。

覆盖率复用共有 renderer 的可靠区间并集算法，分母仅用可靠根窗口。子代理观察与后台／交互不跨语义相加；同类或汇总观察区间重叠按并集去重。根窗口减去覆盖率的剩余时间不得标为“主代理执行”。不完整资料只能展示已观测量／下界，不能声称完整计时。

公开来源：[身份与工厂绑定](https://github.com/can1357/oh-my-pi/blob/v18.12.6/packages/coding-agent/src/sdk.ts#L2785-L2805)、[身份注入](https://github.com/can1357/oh-my-pi/blob/v18.12.6/packages/coding-agent/src/sdk.ts#L3494-L3510)、[owner scoped snapshot](https://github.com/can1357/oh-my-pi/blob/v18.12.6/packages/coding-agent/src/session/agent-session.ts#L3060-L3068)。不使用 `task:subagent:*` 私有通道。跨模块副本、跨进程或未加载实例没有历史补全保证；相同实例在新开始后收到没有 cycle ID 的旧事件也无法凭公开字段恢复其原始归属。

### 共用卡片与降级

- OMP root `omp.run_finished` 直接进入共有主卡／时间线入口，不改写为 OpenCode 事件。简单流程在主卡摘要，复杂或缺失边界的流程使用同一个时间线附图、布局计算和图片投递链路。
- 主卡展示实例、会话、cwd basename、规范结果、公开模型／实际 thinking、当前运行耗时及子代理统计；缺失名称匿名回退，其他缺失元数据自然省略。模型与 thinking 在 `agent_start`、`turn_start`、`before_provider_request`、`agent_end` 边界采样，只读公开元数据，不读取请求 payload。观察到切换后即使恢复原值，也不把该周期显示为单一模型／档位。
- 子代理条目用“周期／段”区分复用和续跑。OMP 标签明确为“观察”，审批、计划审阅、ask、后台等待各有独立轨道；汇总按并集，不称为纯人工等待。不完整组件显示已观测量、下界或不可用；没有可靠区间时不显示精确的零覆盖率。
- 精简规则：没有子代理、交互或后台等待且观察完整时，不显示时间线区域、不生成附图；成功卡不附固定说明语；默认 `main` 代理不显示；实际 thinking 与 OpenCode 的 variant 一样合并为 `模型(thinking)`，缺少模型时才单独显示 `thinking`；字段使用“开始时间”“耗时”；页脚只保留事件时间。主卡的时间线只保留一行摘要和交互汇总，详细指标仅在附图中出现。范围说明只在缺口、截断或降级时显示。名称中的私用区图标字符（如 Nerd Font）在展示前移除，全为图标时按缺失处理。
- 文本使用相同规范字段、观察统计和等待分类。图片生成失败沿用文本降级；仅附图失败时仍发送有效主卡。没有从 raw、正文、上下文占用或模型请求参数补充展示数据。
- OpenCode 保留 Question／Permission 与既有时间线语义，Markdown 保留原有内容渲染及目标路由。OMP 的观察语义不覆盖其他 Provider 的契约。

### 资源与投递结果

所有观察 handler 同步返回 `undefined`，不 await 网络，不更改事件或返回控制值。进程内至多 128 个会话、每周期 128 个交互去重项，保留至多 24 小时；到限停止保留并记录固定诊断，不建立持久队列。发送队列至多 64 条、并发 2、每条最多 3 次，重试间隔 250ms／1000ms；429 的 Retry-After 最多延长到 5 秒。超时默认 30 秒，配置限制 100–30000ms；受限响应正文至多 8 KiB。退出只尽力移交，不阻塞退出：进程退出时尚未发出的通知（例如 RPC 模式在运行中途直接结束进程时的 `unknown`）可能丢失，客户端不为此延迟退出或持久化补发。

| 客户端结果分类 | 判定及重试 |
| --- | --- |
| `delivered` | HTTP 2xx、`code=0`、`message=ok`、`data.delivered=true`；只代表接收端报告送达。 |
| `policy_skipped` | 有效 `skipped`，非重放；不重试。 |
| `partial_delivery` / `partial_failure` | 受限业务结果；不自动补齐目标，不换 ID 重试。服务端可能已终结幂等记录。 |
| `replayed` | `skip_reason=idempotency_replay`；不证明本次或原请求实际送达，不重试。 |
| `permanent_error` | 401/403 及其他非暂态 4xx；不重试。 |
| `transient_error` / `transport_unknown` | 429、5xx、网络错误或超时，有界重试且保持同一 ID。超时不能推断服务端未发送。 |
| `unknown` | 非 JSON、超限、错误 shape、200 缺少有效业务确认；不视为送达，不盲目重发。 |

URL 与 Token 任一缺失／非法均不发送，日志只含固定分类、HTTP 状态、尝试次数及匿名事件引用，不含 URL、Token、响应正文、异常原文。拒绝重定向，避免凭据跨目标转发。有限内存投递不是 exactly-once 保证。

### V1 接收兼容与纠错

`omp.session_stop`／`session_stop` 的 body／header 兼容形式继续接收；省略 version、`1` 与历史 `"1.0"` 允许，其他 version 拒绝。V1 `lastAssistant.stopReason=error|aborted` 分别修正为 `failed|aborted`；`stop` 及其他缺证据情形为 `unknown`，因为 V1 没有最终 `willContinue` 证据。原始请求的字段继续解析，但不将完整路径、原始 ID 或 raw 元数据带入默认展示。

仅规范 `completed` 参与最短完成时长过滤；V2 可靠短成功任务现在会被默认 15 秒阈值过滤，失败／中止／待处理／未知不受此过滤。V1 不伪造最终成功，因此不因上述纠错新增时长过滤；它没有 V2 的运行／交互／thinking 元数据。

### API 与验收层级

依据 OMP `v18.12.6` 的 [公开事件](https://github.com/can1357/oh-my-pi/blob/v18.12.6/packages/coding-agent/src/extensibility/shared-events.ts)、[收束 producer](https://github.com/can1357/oh-my-pi/blob/v18.12.6/packages/coding-agent/src/session/agent-session.ts#L4698-L4914)、[审批与工具包装](https://github.com/can1357/oh-my-pi/blob/v18.12.6/packages/coding-agent/src/extensibility/extensions/wrapper.ts#L233-L520)、[计划审阅](https://github.com/can1357/oh-my-pi/blob/v18.12.6/packages/coding-agent/src/modes/interactive-mode.ts#L6910-L6973)。本地事件回归、真实 HTTP、原生 OMP、线上 AstrBot 分别记录，源码调查不代替运行验收。先部署支持 V2 的服务端，再独立授权切换客户端；同步暂停不等于真实 Hook 停用。

---

## 公共契约范围

以下行为属于 v1.0 公共契约：

- `_conf_schema.json` 暴露的配置字段、类型、默认值及默认安全语义，特别是 `enable_private_notifications=false`、Endpoint 级 Bearer 鉴权与本地监听默认值。`render_mode` 默认值的变化见上文 v2.6.0 一节。
- `<唤醒词>whn` 命令族的行为、owner scope、私聊限制、群验证流程及全局超级管理员权限边界。
- Registry v2 的持久化格式版本、managed/pending scope、v1 透明迁移、quarantine、原子提交、fail-closed 和离线 rebind 语义。
- Webhook HTTP JSON 请求、Bearer Token、OMP version 1 兼容解析，以及 `ok`、`skipped`、`partial_delivery`、`partial_failure`、`targets`、可选 `send_results`、`delivered`、`rendered`、`retryable` 与 `skip_reason` 响应语义。
- `aiocqhttp`、`qq_official` WebSocket 私聊与普通 QQ 群的支持边界，以及 QQ 频道和 `qq_official_webhook` 不受支持的声明。
- GitHub Release ZIP 的可安装结构：顶层插件目录包含运行所需源码、配置、静态资源、模板和随包文档，可由 AstrBot WebUI 上传安装。

---

## v1.1.0 新增范围

以下能力经 `v1.1.0-rc.1` 候选阶段验证后纳入 `v1.1.0` 稳定公共契约：

- #18：Provider Adapter / Registry 与依赖注入边界，`omp` / `opencode` provider 选择及 Endpoint provider 不可变。
- #19：OpenCode Server Adapter 与四类 V1 envelope。
- #20：OpenCode V1 Client Plugin、正确 `plugin` tuple、env/file 凭据、状态机、timeout/retry 和 at-least-once 语义。
- #21：严格白名单、匿名 session ref/name fallback、Bun/Python/CLI smoke 和集成文档。
- OpenCode 丰富通知字段：实例标识 `instanceDisplayName`、客户端自动推导的 `projectName`、会话名、agent、`provider/model`、会话开始时间、busy→idle 任务时间（无可靠周期时间时 fallback 到 Assistant 元数据）与可读耗时/低敏计数，以及默认 strict、显式 opt-in 的 `actionContentMode`；项目名只在详细字段中显示。
- OpenCode 可选模型档位字段 `modelVariant`：优先来自 Assistant `info.variant`，缺失时来自 `session.model.variant`；仅在同时存在 `model` 时于展示副本中原样追加到模型值，例如 `cpa/gpt-6-sol(max)`，不单独显示。该字段不保证等同于 provider 原始 `reasoning_effort`/`reasoningEffort`，不根据 provider/model 推断。
- OpenCode V1 `session.scope`（`root|subagent|auxiliary|unknown`）与 Client scope 判断；`parentID` 不是公共字段，绝不发送。默认精确识别 `smartfetch-secondary`，非空 `parentID` 始终优先为 `subagent`。
- OpenCode root `session_idle` 的可选 `subagentTimeline`。它只允许出现在 `event=opencode.session_idle` 且 `session.scope=root` 的 envelope；其他 event 或 scope 携带该字段会被 Python strict adapter 拒绝。该能力无新增配置项，仍是 root completion 的可选数据。
- OpenCode Permission/Question 瞬时聚合：同一 Session、同一类型固定 150ms debounce；Permission 与 Question 不合并，不同 Session 不合并；回复在 flush 前撤销。Permission envelope 使用 `permission: {count, items[]}`，Question 保持 `question: {count, optionCount, summary?, items?}`。
- 全局 `notification_mode` 仅允许 `focused`（默认）和 `all`；`focused` 只抑制 `subagent` 与 `auxiliary` 的 `completed`，unknown scope/status fail-open。策略过滤返回 HTTP 200、`message=skipped`、`scope`、`reason=notification_mode_filtered`、`skip_reason=notification_mode_filtered`、`rendered=false`、`delivered=false`、`retryable=false`，且不进入 renderer、T2I 或 sender。
- Webhook retry 幂等：Envelope 顶层 `id` 参与幂等键；相同 endpoint/provider、event、id、session scope 与 target selector 在进程内 10 分钟、最多 2048 项 single-flight。重复请求返回 HTTP 200、`message=skipped`、`skip_reason=idempotency_replay`、`deduplicated=true`，过滤和全私聊策略 skip 不占用幂等 cache。

- #24：全局 `min_completion_duration_seconds`（最短完成通知时长）：成功完成的 Webhook 事件耗时低于阈值时跳过通知（默认 15 秒），减少短任务噪音。0 关闭过滤恢复旧行为。仅 `canonical completed` 状态参与；notification_mode 过滤在 duration 之前判断。task_duration_ms 仅来自 Provider 的可靠任务耗时（OMP round.durationMs / startedAt→endedAt 差值，OpenCode payload durationMs），不对外暴露。通过 `admin config min-duration` 命令查询/设置/reset。保存失败时回滚内存值，Server 保持旧值。缺失配置默认 15；非法历史配置归一化为 0（fail-open）。skip 响应返回 HTTP 200、`message=skipped`、`skip_reason=completion_below_duration_threshold`、`rendered=false`、`delivered=false`、`retryable=false`。

`actionContentMode` 与 `notification_mode` 正交：前者只控制 Question/Permission 内容隐私，后者只控制通知是否发送。

聚合 bucket 只存在客户端进程内存，raw session ID 仅作本地 key；request ID 仅用于去重/撤销，不出站。`strict` 的 Permission item 仅允许 `category`，不会发送正文；`summary`/`full` 仍按 allowlist 和上限处理。

这些能力的 RC 与正式版验证证据应按实际执行结果分别记录；不得将源码契约、RC 验收、正式资产验证或插件市场安装/更新验证相互替代。

---

## v1.2.0 新增范围

以下向后兼容能力纳入 `v1.2.0` 稳定公共契约：

- anomaly 元数据诊断：`metadataDiagnostics=anomaly` 只观测既有 `session.get` 与 outgoing envelope 链路中的 root/unknown fallback 候选，不增加额外 API 或 HTTP 调用。输出必须有界、匿名、去重并 fail-closed；它只提供取证信号，不表示已经定位 fallback 根因。
- #25：Subagent Timeline 覆盖统计。总任务时长来自可靠 root busy→idle 周期；覆盖时长只合并 `observed`/`fallback` 且起止完整、已裁剪到 root 周期的 subagent 区间，重叠区间按并集计算。数据不完整时必须标记观测受限，不得把未覆盖时间归因给 root 或其他执行。
- #26：root `opencode.session_idle` 可携带独立可选的 `userWaitTimeline`；旧客户端可以完全省略该字段，且它不修改 `subagentTimeline.version=1`。其他 event 或非 root scope 携带该字段会被 strict adapter 拒绝。
- `userWaitTimeline` 只汇总 root session 自身 Question/Permission asked→resolved 的插件接收时间。`complete` 区间包含可靠起止与 duration 并参与等待并集；`left_censored`/`right_censored` 只保留已知边界，不伪造 duration、不参与并集。
- Renderer 在同一张完整 root-cycle 甘特图中展示固定“等待用户”轨道与 subagent 区间。等待区间不计入子任务数、峰值并发或 subagent 覆盖率；“未分类时间 / 占比”使用总任务时长减去可靠 subagent 与等待区间并集，不把剩余时间归因给主 agent。
- raw session/request ID、Question/Permission 正文、答案、pattern/target、URL 与 Token 不得进入 `userWaitTimeline`、诊断日志或渲染输出；request ID 只在 Client 内存中用于去重/撤销。
- 部署必须先升级并重载 AstrBot 服务端，再部署并完全重启 OpenCode Client；旧服务端严格 allowlist 不接受新增 `userWaitTimeline`。
- 新增 `markdown` provider：不新增公开路由，仍使用现有 Endpoint Path、Bearer Token、目标别名白名单、幂等、Sender、`text`/`html_image`/fallback 链路。创建后 provider 仍不可变。
- `markdown` provider 只接受 `event=markdown.message`。`markdown` 为必填非空字符串，最多 32768 个 Unicode 字符且 UTF-8 不超过 64 KiB；可选 `title` 最多 200 字符、`id` 最多 128 字符、`target_alias` 最多 128 字符。未知字段、错误类型、空值、错误事件或超限输入按既有 JSON 错误结构返回 4xx。
- `show_caption` 可选，必须是 JSON 布尔值，默认 `true`。设为 `false` 时，只有本次成功发送的图片不附带图外预览文字。卡片内的标题、纯文本通知和渲染失败时的文本回退都不变。同一 Endpoint 的其他请求不受影响。
- 受限 Markdown 子集包括标题、段落、无序/有序列表、粗体/斜体、inline code、fenced code 和普通 `http(s)` 链接。Raw HTML、图片、Jinja/模板执行与远程资源加载不受支持；相关输入按文本显示。HTML 图片继续复用内置卡片、sandbox、CSP、T2I 与文本 fallback。

最小请求示例：

```json
{
  "event": "markdown.message",
  "id": "cpa-update-stable-id",
  "title": "CPA 自动更新",
  "markdown": "## 更新完成\n\n- CPA：`x → y`\n- 状态：成功",
  "target_alias": "default"
}
```

---

## v1.3.0 新增范围

以下向后兼容能力已纳入 `v1.3.0` 稳定公共契约；正式 tag、GitHub Release 与远端正式 ZIP 已验证，插件市场安装/更新与生产 AstrBot 远端资产 smoke 仍待验证：

- 修复 OpenCode Desktop 会话元数据回退路径中的标题回退行为；该修复不把 anomaly 诊断信号表述为已经确认的 Desktop 内部根因。
- 通用 `markdown` provider 使用现有 Endpoint Path 与 Bearer 鉴权提供信息推送：只接受 `event=markdown.message`，允许字段为 `event`、`id`、`title`、`markdown`、`target_alias`、`show_caption`；`markdown` 必须为非空字符串并受 32,768 字符与 64 KiB 限制，可选字段有界校验，未知字段拒绝，内容只由受限 Markdown parser 渲染，不执行 Jinja 或远程资源。
- OpenCode 根会话上下文保持向后兼容：子会话卡片保留当前会话并显示“所属主会话”，完整 root-cycle 时间线显示“所属会话”。出站只允许安全清洗后的 `session.rootName`；父链使用匿名 `parentRef` 且最多解析 16 层，缺失、环路或超深时省略，不传 raw ID、`parentID`、`rootRef`、路径或原始对象；未携带该可选字段的旧 payload 继续接受。
- 兼容部署顺序保持为：先升级并重载 AstrBot 服务端，再部署并完全重启 OpenCode Client；旧服务端 strict allowlist 可能拒绝新增的 `session.rootName`。

---

## `subagentTimeline` 精简契约

Wire JSON 使用 camelCase。以下是精简 shape，不代表可省略其中的必填字段：

```json
{
  "event": "opencode.session_idle",
  "session": {"scope": "root"},
  "subagentTimeline": {
    "version": 1,
    "timeBasis": "root_cycle",
    "partial": false,
    "partialReasons": [],
    "observedItemCount": 1,
    "displayedItemCount": 1,
    "truncated": false,
    "items": [
      {
        "ref": "<匿名 hash 引用>",
        "parentRef": "<匿名 hash 引用>",
        "status": "completed",
        "timingQuality": "observed",
        "depth": 1,
        "attempt": 1
      }
    ]
  }
}
```

- `subagentTimeline` 的字段为 `version`、`timeBasis`、`partial`、`partialReasons`、`observedItemCount`、`displayedItemCount`、`truncated` 与 `items`。item 必须有 `ref`、`parentRef`、`status`、`timingQuality`、`depth`、`attempt`，可选 `name`、`agent`、`model`、`modelVariant`、`startOffsetMs`、`endOffsetMs`、`durationMs`。
- `model` 与 `modelVariant` 是经过清洗和 128 字符限制的可选安全文本；展示统一使用 `agent · model(variant)`，仅非 `default` variant 追加括号，缺失字段时自然降级。`modelVariant` 只表示 OpenCode runtime variant，不命名或解释为 `reasoning_effort`。它们不改变时间、状态、排序或截断语义。
- `partialReasons` 使用受限值：`missing_parent`、`missing_start`、`missing_end`、`invalid_parent_graph`、`truncated`、`clamped`；`timingQuality` 表示 `observed`、`fallback`、`partial` 或 `unknown` 的时间可信度。
- `ref`/`parentRef` 是匿名 hash 图引用，仅用于建立父子关系，不是 raw Session ID；默认用户输出不展示它们。
- offset 是相对 root busy→idle cycle 的毫秒偏移；它描述观测到的时间关系，不声明调度依赖。区间重叠只表示任务同时运行。
- `partial` 必须反映缺失、校正或其他不完整原因；`truncated` 表示记录受上限截断。Python adapter 对未知字段、错误 scope/event、错误 shape 和超限 payload fail-closed。
- 限制为 `items` 不超过 64 项、timeline JSON 不超过 24 KiB、整个 request body 不超过 64 KiB、`depth` 不超过 8；新增字段计入已有序列化大小边界。超限、缺失或截断时应保留 `partial`/`truncated` 语义，不把不完整数据表述为完整执行记录。

该字段不进入 `session_error`、`permission_asked`、`question_asked` 或非 root session 通知。`auxiliary`（包括 `smartfetch-secondary`）不进入 timeline；`focused` 仍独立过滤成功完成的 `subagent`/`auxiliary` 通知，但 root completion 可以汇总 timeline。

---

## Webhook retry 幂等

- OpenCode Envelope 顶层 `id` 是 HTTP retry 幂等键的组成部分；同一 key 的并发请求只允许一个 owner 进入渲染/发送，其他请求等待 owner 终态。
- 幂等 store 仅为当前进程内存中的 10 分钟 TTL、2048 项 LRU；TTL 从 owner 完成后开始，重放不会续期。
- 服务重启、进程崩溃或未来多实例部署之间不保证共享幂等状态。幂等不是远端 exactly-once 交付保证。
- notification policy filtered 与 all-private preflight 的 skip 在 claim 之前返回，因此不占用 cache。
- duplicate replay 使用当前 HTTP request_id 返回兼容的 `skipped` 200，不复用原请求的 aiohttp response，也不在响应或幂等日志中暴露 event id、endpoint path 或 payload。

---

## 非公共实现细节

以下内容不构成兼容承诺，可在不改变公共行为的前提下调整：

- 中文提示的具体措辞、标点和排版。
- Plugin Page 页面布局、视觉层级和内部交互实现。
- `core/` 下的模块路径、函数拆分和内部类。
- Plugin Page Bridge API 及其他仅供当前页面实现使用的内部接口。
- JSON 对象字段顺序。
- 未在公共文档中声明的内部类、辅助函数、日志实现和测试夹具。

---

## 1.x 兼容政策

- 1.x 可以向后兼容地新增配置、命令选项、响应字段、平台适配或修复错误。
- 调用方必须忽略未知 JSON 字段，不依赖字段顺序或中文提示全文匹配。
- 破坏现有公共契约的变更进入 2.0；若安全或平台变化必须在 1.x 调整，应提供明确迁移说明、兼容层或合理弃用周期。
- 安全修复可以收紧未承诺的内部行为，但不得无说明地恢复已废弃凭据、扩大 Token 权限或绕过默认安全策略。

---

## 契约依据

- [PRD](PRD.md)
- [FSD](FSD.md)
- [命令参考](command-reference.md)
- [OMP 客户端接入](client-integration.md)
- [OpenCode 集成](opencode-integration.md)
- [安全与运维](security-and-operations.md)
- [发布流程](release.md)
