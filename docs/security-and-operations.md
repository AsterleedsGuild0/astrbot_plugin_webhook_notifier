# Webhook Notifier 安全与运维指南

本文面向 AstrBot 管理员、插件运维者和需要配置外部 Webhook 调用方的用户，说明凭据交付、Registry、平台边界、故障恢复与公开协作中的脱敏要求。

---

## 安全模型概览

Webhook Notifier 采用 Endpoint 级最小权限模型：每个 Endpoint 绑定 owner、provider 和目标白名单，外部 payload 不能指定任意目标 UMO。一个 Token 泄露时，影响范围被限制在对应 Endpoint 的目标边界内。

GitHub 仓库 Webhook 使用[原始请求体签名](public-contract.md#github-仓库-webhook)，不用 Bearer。Markdown、OMP、OpenCode 使用：

```http
Authorization: Bearer <TOKEN>
```

Token 不从 URL query 读取。公网暴露时应由反向代理或隧道层提供 HTTPS；插件内置 HTTP 服务默认监听本地地址，不负责公网 TLS 证书管理。

首次部署完整链路时请阅读[端到端部署教程](end-to-end-setup.md)。反向代理至少应遵循以下原则：公网只开放 HTTPS 所需入口，不直接暴露插件端口；同机部署保持插件 loopback 监听；跨机部署只绑定受控私网接口，并由防火墙限制为仅反向代理主机可访问；转发时保留完整 `base_path` 与 Endpoint Path；限制可能记录 Endpoint Path 的访问日志权限、导出范围和保留期。Caddy 只是参考实现，其他反向代理满足同等边界即可。

---

## URL、Path 与 Token 的分离交付

QQ 官方 Bot 和 OneBot 的 Endpoint 管理命令都不发送链接，即使已配置 `server.public_base_url`。私聊创建和群申请摘要只给出相对路径。所有者私聊原 Bot 执行 `whn info <名称>` 时，路径通过单独的私聊文本发送，不进入详情图片，也不会重发凭据。GitHub 仓库通知仍保留原文链接。

三类信息分开获取和保管：

- **Base URL**：从已认证的 AstrBot Plugin Page 复制。
- **Endpoint Path**：在创建、申请或列表的安全聊天摘要中展示。
- **Bearer Token 或 GitHub Secret**：通过聊天创建、申请或轮换时，在私聊中独立发送一次；通过 Dashboard 创建或轮换时，只在本次成功结果中显示一次。

Plugin Page 的 Base URL 接口只返回 Base URL 与是否已配置，不返回 Token、Registry、owner、Endpoint、目标 UMO 或服务端密钥。配置了 `public_base_url` 时，该值被视为已经包含所需基础路径语义；页面不会再次自动拼接 `base_path`。

### Endpoint 管理页的权限

只有使用当前 AstrBot Dashboard 管理员账号登录后才能管理 Endpoint。页面每次读取和修改都由服务端核验登录身份。具有 `plugin` 作用域的 API Key、页面资源凭据、普通聊天身份和群管理员身份都不授予这一权限。页面不提供凭据回查，不展示群验证码或 Webhook 请求正文。请勿记录响应正文；复制后注意设备的剪贴板历史。若响应丢失，先刷新确认入口状态，需要时轮换凭据。

**Dashboard 管理员能跨所有者操作**：查看目标和最近投递结果，复制完整 URL，迁移到同一 Bot 的其他已知会话，轮换凭据，改名，修改 GitHub 忽略名单、OMP 或 OneBot GitHub 卡片主题，撤销或永久删除入口。网页创建或迁移无需 QQ 账号配对或群验证。网页新建入口由 Dashboard 管理；迁移或轮换保留原所有者，并取消旧的待验证迁移。请核对接收会话，尤其是私有仓库通知。仅通过受信任的设备和 HTTPS 登录，不共享账号，离开前退出登录。永久删除后即使重新创建同名入口，也需要重新配置地址和凭据。

**不要把官方 Bot 的 `platform_id` 分配给 OneBot。** AstrBot 历史会话不标记适配器，数字 OpenID 可能被误认作 QQ 号或群号。插件启动时若发现同一标识下的官方 GitHub 记录，或运行中已识别该标识的官方会话，OneBot 会话选择器会忽略历史会话和别名。请在目标会话中让当前 OneBot 回复一次 `whn status`，再刷新管理页核对号码。没有保留记录时，插件无法仅凭历史会话判断原适配器。

聊天命令的权限独立判断。原 Bot 下的所有者可以管理自己的入口；AstrBot 超级管理员在私聊中可以查询和撤销他人的记录，但不能代改或代删。

管理员还可暂停和恢复入口、修改 OMP 通知策略、管理 GitHub 群提及。暂停不是撤销：凭据仍然有效，只跳过通知。若怀疑凭据泄露，请轮换或撤销。接入示例不含真实凭据，粘贴后补入凭据的命令、终端历史和配置文件仍须保密。

### GitHub 群提及与成员数据

已启用 GitHub 群入口的 Bot 会记录与它互动过的群成员。OneBot 使用 Bot 和成员的 QQ 号，官方 Bot 使用应用 ID 和群成员 OpenID。插件数据目录中的 `github_mentions.sqlite3` 保存 Bot、应用和群标识、群成员标识、可用昵称和最近互动时间、管理员建立的 GitHub 账号映射及防重复提醒的指纹，不保存聊天正文。按私有数据限制文件与备份的访问权限。停服备份时如需保留映射，一并备份该库。

同一 Bot 和群的入口共用映射。迁移或删除某个入口不会把成员带到新群，也不会清空旧群映射。成员离群、换号或误选时，在原群入口的「GitHub 用户映射」中修改或移除。历史互动不是在群证明。GitHub 用户名查询会访问 GitHub 公开 API；浏览器显示账号头像时会访问 GitHub 头像服务。Webhook 发送方不能指定 QQ 成员标识。

### Token direct send 边界

在私聊中创建、申请群通知或轮换凭据时：

1. 插件先发送不含 Token 的摘要。群申请摘要和迁移验证命令包含短码，通过私聊 `event.send()` 直接发送，避免进入 RespondStage 的回复日志。
2. 随后通过当前事件的 `event.send()` 直接发送一个关闭 T2I 与 Markdown 的 Plain，内容为 `Bearer Token: <TOKEN>` 或 `GitHub Secret: <SECRET>`。下文的 Trace 风险同样适用于 Secret。
3. Token 不进入 `MessageEventResult` 或 RespondStage。
4. 插件不安装临时日志过滤器；插件自身日志不输出 Token，direct send 失败只记录异常类型，不记录异常正文或 traceback。

插件只承诺对 adapter 发起一次 direct send，不承诺网络 exactly-once。若发送抛出异常或送达状态不确定：

- 不自动重试；
- 群申请未收到凭据时不要验证；在原 Bot 私聊执行 `token delete <名称>` 后重新申请；
- 不恢复旧 Token；
- 已激活的 Endpoint 不回滚，在原 Bot 私聊执行 `token rotate <名称>` 生成新凭据。

普通命令、异常和兼容文本若意外包含插件 Token 格式，会被替换为 `[Token 已隐藏]`。

上述保证仅覆盖插件自身的日志与回复处理；adapter／AstrBot core 的标准日志不在插件保证范围内。

### AstrBot Trace 风险

AstrBot >= 4.29.2 提供 `trace_enable`（默认 `false`）。开启后，`event.send()` 交付的凭据、路径和短码可能以明文写入 Trace SQLite，并可在 Dashboard Trace 中查看。群里输入的验证命令也可能出现在框架入站日志中。Trace 写入不经过 Python 标准 `logging`，旧版 direct send 临时日志过滤器也无法保护这条链路。

插件代码既不检查 `trace_enable`，也不会因 Trace 开启而阻止 Token 交付。需要排障时应限制 Trace 数据与 Dashboard 的访问范围；排障结束后关闭 Trace，并轮换开启期间交付的所有 Token。关闭 Trace 不会自动删除已经记录的明文，历史 Trace 数据及其备份仍须按敏感凭据材料管理。

---

## GitHub Secret 与备份

GitHub 对原始请求体签名，不能拿 Bearer 摘要代替签名密钥。插件用 `server_secret`、Endpoint 实例标识与每次轮换生成的随机摘要派生独立 Secret，不单独存储其明文。**同时持有 Registry 和 `server_secret` 就能重建 Secret**，请限制两者及备份的访问权限。丢失 `server_secret` 后需轮换并同步更新各仓库 Webhook。不要记录签名头、原始载荷或 QQ 素材 URL。

**首次申请或使用新版设置前备份**：停服后成对备份 `webhook_tokens.json` 和 `server_secret`。没有 GitHub 记录时使用 v2；有 GitHub 记录时至少使用 v3。暂停入口或设置独立 OMP 通知策略时至少使用 v4。存在 OneBot GitHub 记录（包括待验证、已过期和已撤销）时使用 v5。旧版无法识别时会拒绝整库加载，其他 Provider 也不能启动。请勿手改版本、删字段或让不同版本同时写入。

**回装至不支持 v5 的版本**：先停用上游 Webhook 并备份。如果要保留 OneBot GitHub 入口，请勿降级。确认放弃这些入口后，在新版中永久删除全部 OneBot GitHub 记录；仅暂停或撤销不够。最后一条删除后自动写回 v2、v3 或 v4。核对旧版支持该格式后再回装。重新创建的入口须更新上游地址和 Secret。

**回装至不支持 v4 的版本**：先停止上游发送或隔离入口，以免恢复后重新开始推送。在当前版本恢复全部已暂停入口，并将所有 OMP 入口的独立策略恢复为继承全局。最后一项清除后自动写回 v2 或 v3。确认旧版能读该格式，再停服备份和回装。若误装导致加载失败，保留数据和配套密钥，先装回支持 v4 的版本。旧版不提供暂停和独立策略，重新开放前请核对发送范围。

**回装至旧版**：只支持数字 ID 管理的版本仍按 ID 过滤；v2.7.1 能读写含 `id:` 规则的 v3 快照，但只按旧登录名过滤，单靠 ID 忽略的事件会重新通知。两种旧版重新写入快照时都会保留 ID，但丢失随 ID 保存的用户名。恢复新版后，在原 Bot 单聊用 `token ignore <名称> list` 核对；只有 ID 的条目可用 `remove id:数字` 移除。要补回用户名，先核对当前账号的 ID，再按用户名重新添加。

**回装至仅支持 v2 的版本**：误装后，先停服，装回支持 v3 的插件，保留完好的 v3 快照与配套密钥。若必须运行仅支持 v2 的版本，需恢复申请 GitHub 前的 v2 成套备份；这会丢失备份之后所有 Provider 的变更，可能使早已轮换或撤销的凭据重新生效。恢复前先隔离入口，核对并轮换凭据后再开放。快照缺少 GitHub 实例或过滤名单时不会自动补齐，须从完整备份恢复。

插件直连 QQ API 时校验证书链与主机名。遇到证书错误请检查系统信任库与网络环境，不要关闭证书验证。

## Bearer 鉴权与 Token 持久化

Token 由插件使用安全随机数生成。Registry 持久化只保存基于本地 `server_secret` 的 HMAC-SHA256 hash 与算法标识，不保存 Token 明文；鉴权时重新计算 hash，并使用恒定时间比较。

`server_secret` 与 Registry 数据同属关键恢复材料：只备份其中一个可能导致恢复后的 Token 无法继续验证。两者都不得进入公开仓库、Issue、聊天或普通日志。

### 旧 Token 失效语义

- `rotate` 成功提交后，旧 Token 立即失效，新 Token 成为唯一有效凭据。
- 即使新 Token 的 direct send 失败，旧 Token 也不会恢复；再次 `rotate` 才能恢复可控凭据。
- `revoke` 后 Endpoint 停止鉴权，但记录保留。
- `delete` 后记录被永久移除，原 Path 返回 404，旧 Token 永久无效。
- `rename` 不改变 Path 或凭据。释放的原名称可以立即复用，但新建 Endpoint 有独立的 UUIDv4 路径和凭据。
- 删除后同名重建也会分配新路径和新凭据，须更新调用方的 URL 和凭据。

---

## 私聊主动通知安全默认值

配置项：

```yaml
enable_private_notifications: false
```

默认关闭 Webhook 对 `FriendMessage` 目标的主动状态通知。此开关不影响：

- 聊天命令回复；
- private Endpoint 创建；
- Token 验证与交付；
- rotate、revoke、delete；
- 群申请和群验证；
- 群聊通知。

### 响应语义

- 全部目标都是私聊且开关关闭：HTTP 200，`message=skipped`、`delivered=false`、`rendered=false`、`retryable=false`。
- 群聊与私聊混合且开关关闭：群聊继续发送，私聊标记为 `skipped`，整体 `message=partial_delivery`。
- 只有实际调用发送 API 后发生真实发送失败，才会把相关结果标记为失败并设置 `retryable=true`。

`skipped` 是已按安全策略完成处理，不应触发外部调用方重试。OneBot/NapCat 主动私聊存在账号风控风险；QQ 官方 Bot 的主动消息也受官方规则、额度和授权范围约束。开启前请阅读并遵循[平台投递策略](platform-delivery-policy.md)。

---

## OMP 客户端与数据外发

OMP 原生提供公开事件与扩展加载机制；HTTP POST 与 V2 协议由本仓库 [`integrations/omp/`](../integrations/omp/) 客户端包实现，不是 OMP 内建 Webhook。先部署服务端再更新客户端，步骤见[接入指南](client-integration.md)。

客户端主要环境变量：

| 主变量 | fallback | 安全用途 |
| --- | --- | --- |
| `OMP_SESSION_WEBHOOK_URL` | `ONEBOT_WEBHOOK_URL` | 完整 Endpoint URL；应只在受控环境中组合和保存 |
| `OMP_SESSION_WEBHOOK_TOKEN` | `ONEBOT_WEBHOOK_TOKEN` | 独立 Bearer Token；不得写入 URL |
| `OMP_SESSION_WEBHOOK_TIMEOUT_MS` | `ONEBOT_WEBHOOK_TIMEOUT_MS` | 请求超时毫秒值；默认 30 秒（图片模式下服务端同步渲染，不建议调低） |

当前维护源只外发有界显式名称、cwd basename、匿名关联、时间和结构化状态；不外发正文、完整路径、原始 ID、工具参数、计划或原始错误。名称仍可能含业务信息；不要从正文截取名称。

客户端同时分类 HTTP 与受限业务响应，最多 3 次有界尝试且 ID 不变；策略跳过、部分失败与重放不绕过幂等重发。日志不含 URL、凭据、响应正文或异常原文；OMP Sender 不再保留 traceback。超时或重放不证明实际送达。

维护源和部署副本分离，开发期间保持默认同步器停止并禁用。同步暂停并没有停用已加载的客户端；原生测试必须隔离配置、入口、环境与目标（工具见 `scripts/omp_native/`）。生产切换、恢复同步、凭据使用均需独立授权。历史 V1 payload 仍接收，纠错与隐私变化见公共契约。

---

## OpenCode V1 Plugin 与数据边界

OpenCode 接入使用仓库内的 `integrations/opencode/webhook-notifier.ts`，API 基线为 `v1.17.9`；当前实际本机 CLI/Desktop 目标为 `1.18.4`。配置必须使用 OpenCode V1 的二元 `plugin` tuple：`[模块 URL, options]`，模块默认导出为 `{id, server}`。完整配置、CLI smoke 和 Desktop 安全边界见 [OpenCode 集成指南](opencode-integration.md)。

AstrBot Endpoint 创建时可显式选择：

```text
<唤醒词>whn token new private <名称> --provider opencode
```

自 `v2.0.0` 起省略 `--provider` 时默认 `markdown`，成功创建后会在公开说明中提醒默认协议及 OMP/OpenCode 需显式选择；错误 flag 不会回退默认值。Provider 在 Endpoint 创建后不可变，且不会按 payload 猜协议。旧记录仅在 `provider` key 缺失时按 `markdown` 读取，显式空值或 `null` 仍非法，显式历史 Provider 保留；依赖旧缺失字段的 OMP 调用需新建 `--provider omp` Endpoint 并更新 URL/Token，不能只轮换 Token。`provider=markdown` 与 `render_mode=text|html_image` 分别控制协议和展示方式。此默认切换不适用于历史 `v1.3.0` 资产，见[公共契约](public-contract.md)。OpenCode Plugin 只使用 Endpoint 的 Base URL、Endpoint Path 和 Bearer Token 组合请求，不读取或修改 AstrBot auth/secrets。

### OpenCode 发送白名单

Plugin 只发送 `opencode.session_idle`、`opencode.session_error`、`opencode.permission_asked` 和 `opencode.question_asked` 四类 V1 envelope。原始 session ID 使用带上下文前缀的 SHA-256 截断值作为匿名 `session.ref`；名称会移除危险 Unicode、控制字符并限制长度。title 使用会话名，缺失时使用 `OpenCode Session <匿名 ref>`；`source.name` 按 `instanceDisplayName` > `OpenCode` 选择。项目路径只按 `worktree`、`project.worktree`、`directory` 优先级取最后一级作为 `projectName`，不发送完整路径；卡片详细字段始终包含 `sessionName`，有项目名时增加“项目”行。会话 `time.created` 只形成 `startedAt`；`session_idle` 优先使用本轮 busy→idle 的插件接收时间形成 `taskStartedAt`/`endedAt` 和 task duration，只有缺少可靠 busy 周期时间时才 fallback 到 Assistant 的 `info.time.created/completed`；`session.time.updated` 不参与其中。Permission/Question 在发送前按同一 Session、同一类型固定 150ms 聚合，raw session ID 只作本地内存 key；Permission 与 Question、不同 Session 永不合并。

### `subagentTimeline` 的发送白名单

`subagentTimeline` 与独立可选的 `userWaitTimeline` 都只允许附加在 `opencode.session_idle` 且 `session.scope=root` 的 root completion envelope。其他 event 或 scope 携带它们会被 Python strict adapter 拒绝；它们不是独立通知或独立模板，`userWaitTimeline` 也不修改 `subagentTimeline.version=1`。

允许的 timeline shape 为 `version=1`、`timeBasis=root_cycle`、`partial`、`partialReasons`、`observedItemCount`、`displayedItemCount`、`truncated` 和 `items`。每个 item 使用 `ref`、`parentRef`、可选 `name`/`agent`/`model`/`modelVariant`、`status`、`startOffsetMs`/`endOffsetMs`/`durationMs`、`timingQuality`、`depth`、`attempt`。`ref`/`parentRef` 是匿名 hash 图引用，不是 raw Session ID；默认 renderer 与 Sender 不展示它们。限制为 items≤64、timeline JSON≤24 KiB、body≤64 KiB、depth≤8；新增字符串字段同样计入 timeline 与 body 序列化大小边界。offset 是相对 root busy→idle cycle 的观测偏移，不表示调度依赖；重叠只说明同时运行。

缺失、超限、截断或 clamped 数据必须保留 `partial`/`partialReasons`/`truncated`/timing quality 语义。`auxiliary`（包括 `smartfetch-secondary`）不进入 timeline；`focused` 仍过滤成功完成的 subagent/auxiliary 独立通知，但 root completion 可以汇总 timeline。

`userWaitTimeline` 使用 `version=1`、`timeBasis=root_cycle_receipt_monotonic`、`partial`、`partialReasons`、`observedIntervalCount`、`displayedIntervalCount`、`truncated` 和 `intervals`。interval 只允许 `question|permission`、可选 `replied|rejected` 与 `complete|right_censored|left_censored` 的严格组合；complete 才具有完整 start/end/duration 并参与等待并集，censored 只保留已知边界。限制为 intervals≤64、timeline JSON≤12 KiB、body≤64 KiB。Client 只汇总 root 自身等待，raw session/request ID、正文、答案、pattern/target、URL 与 Token 不进入该字段。

### Timeline 渲染与模板风险

默认渲染按 item 数、depth、峰值并发/重叠和 partial/truncated 综合判断复杂度：simple 主卡最多 8 项阶段卡；complex 或存在可展示等待区间时，主卡摘要加同一 MessageChain 的完整 root-cycle 横向甘特图。附图顶部固定“等待用户”轨道，Question/Permission 与 subagent 区间使用同一时间轴，不增加 root 行；等待不计入子任务数、峰值并发或 subagent 覆盖率。总任务时长只使用 root busy→idle 周期的可靠 `durationMs`；子任务覆盖时长只合并 timing quality 为 `observed`/`fallback` 且具有完整起止 offset 的区间，等待时长只合并 complete interval。两类区间都先裁剪到 `[0, 总任务时长]` 并分别按并集计时；“未分类时间 / 占比”为总任务时长减去两类可靠区间的联合并集，不作 root 或其他执行归因。partial、truncated、unknown timing、clamped、censored 或记录数量不完整时只统计可靠完整区间，并标记观测受限。附图按任务数、名称与跨度在 1440～2400px 内动态布局，统计区使用响应式网格，完整展示 payload 中最多 64 个 subagent item；3000px 是软高度预算。附图强制完整页面并使用有界动态 viewport 高度。start/end 缺失比例过高时不为不可靠 subagent 绘制假 bar；censored 等待只呈现已知边界，不展示假 duration。

Sender 最多发 1～2 张图。附图生成、校验或构造失败只发主卡；实际发送失败后不自动重试主卡，避免造成重复通知。timeline 的身份显示遵循 `agent · model(variant)`：非 `default` variant 才追加括号，缺失字段自然降级。自定义模板如直接访问 `event.subagent_timeline`，不得渲染 `ref`、`parentRef` 或依赖其作为用户可见 ID；应使用 `render_html_data()` 生成的安全派生 `event.subagent_timeline_view`。该 view 与 built-in renderer 一样不暴露 raw Session ID、path、tool args 或 raw JSON。模板作者仍须遵守最小披露原则，不能通过自定义模板绕过服务端 allowlist。

Question/Permission 的 `actionContentMode` 默认为 `strict`，只保留 Permission item 的 category 与 Question 的 count/optionCount 计数；`summary` 只发送清洗、截断摘要；`full` 才发送显式 allowlist 中完整（仍受上限约束）的问题文本、选项 label/description/推荐信息、权限标题/描述/操作目标或 patterns。Permission 使用 `count/items`，最多 16 个 item；Question 最多 8 个问题、每题 12 个选项。回复事件只按 request ID 撤销尚未 flush 的成员，已发送通知不撤回。`full` 必须由调用方明确 opt-in，因为它可能把业务文本和目标路径外发。它与服务端 `notification_mode` 正交，不能混用解释。

服务端 `notification_mode` 只有 `focused` 和 `all`：`focused` 只抑制成功完成的 `subagent` 与 `auxiliary`，root 的 completed/failed/action_required、辅助或 subagent 的 failed/action_required、unknown scope 以及未知未来状态全部放行；`all` 保持全部通知。默认 auxiliary 只精确匹配清洗后的 `smartfetch-secondary`，非空 `parentID` 始终优先为 `subagent`。unknown fail-open。被过滤事件返回 HTTP 200 `message=skipped`，并明确返回 `scope` 与 `reason`，不调用 renderer、HTML/T2I 或 sender。

全局 `min_completion_duration_seconds` 与 `notification_mode` 正交，默认 15 秒；仅当 Provider 提供可靠的当前任务耗时且 canonical status 为 `completed` 时，低于阈值的事件才返回 HTTP 200 `skip_reason=completion_below_duration_threshold`。耗时缺失、非法或语义不可靠时 fail-open；failed、action_required、Permission、Question 和未知状态始终放行。设置为 `0` 可关闭耗时过滤并恢复旧行为。该策略同样在 renderer、HTML/T2I、sender 和幂等 claim 前执行；响应只包含安全的耗时与阈值数值，不包含任务正文或原始 payload。

客户端还支持安全、有界的运行时元数据诊断：`metadataDiagnostics` 默认 `off`，可设为 `once`、`sample` 或 `anomaly`，非法值回退为 `off`。`once` 每阶段每进程最多一条；`sample` 每阶段最多 8 条；`anomaly` 每阶段最多 32 条，只捕获既有链路中的 root/unknown fallback 候选，不增加 `session.get`、`session.messages` 或 HTTP 调用。诊断按安全 payload 去重，可用进程内递增 `sampleSession` 关联同一匿名 session 的不同阶段，但不输出 raw ID、匿名 ref/hash 或 message/parent ID。诊断只记录经过安全键名过滤的 bounded key、短字符串、响应形状、状态枚举、长度和存在性；不记录标题/名称正文、parent ID 值、消息正文、parts、路径、Token、URL、headers、response body 或异常 message。`anomaly` 只提供取证信号，不代表已经定位 fallback 根因。

模型 variant 取证只允许 Assistant `info` 中的 `variant`、`reasoningEffort`、`reasoning_effort`，以及 `session.get` 的 nested model 和顶层对应候选。string 会清洗并限长，number/boolean 原样限界记录，对象/数组只记录类型；`reasoning` 正文、parts、provider options 和未知对象值始终不展开。nested model 的键名最多 24 个，候选字段在日志中明确区分 `model*` 与 `topLevel*`，不会加入 outgoing envelope。

Client 复用已有 `input.client.session.get()` 判断 scope：非空字符串 `parentID` 为 `subagent`；只有 root/unknown 且名称精确匹配 `smartfetch-secondary` 或受限自定义 auxiliary 名称时为 `auxiliary`，明确 `undefined/null` 为 `root`，API 失败、非对象、空字符串或类型异常为 `unknown`。`session.get` 只提供 `time.created` 作为会话开始时间；`session.time.updated` 不用于任务结束或耗时。OpenCode v1.18.4 的 `message.updated.properties.info` 仅在 `role=assistant` 时被消费；清洗后的 `mode` 作为 agent，`providerID/modelID` 作为 model 元数据，`info.time.created/completed` 只在 idle 周期缺少可靠 busy 时间时作为任务时间 fallback，并按匿名 session ref 放入最多 1000 条、触发后保留最近 500 条的 LRU。若 agent/model 或 Assistant 元数据仍缺失，Client 最多调用一次 `session.messages(limit=10)`，逆序读取最后 assistant 的 `info`，不读取 `parts`。`parentID` 只在 Client 内部参与判断；若诊断开启也只记录 `parentIDState`，不记录其值。缓存也不保存 raw ID、message ID、parts、路径、tokens 或 cost；新 busy 周期只清理上一周期的 Assistant 时间缓存，保留必要的 agent/model 元数据。只缓存可靠 enum 和时间值，并对状态/缓存做有界清理。部署顺序必须是服务端先升级并重载，OpenCode Client 后完全重启，因为旧服务端严格 allowlist 不接受新 `session.scope` 或 `userWaitTimeline`。

以下数据不得进入 OpenCode 请求、诊断日志或服务端 `raw`：

- 原始 session ID、cwd、完整本地路径、prompt、消息、tool、command 和 diff；
- `parentID` 值；它只在 Client 内部参与 scope 判断，诊断最多记录 `parentIDState`，不能进入请求、服务端存储或渲染；
- `subagentTimeline` 的 `ref`/`parentRef` 不得当作 raw Session ID、用户账号或可读路径输出；它们只能作为内部匿名图关联值，safe view 也不向用户暴露；
- `userWaitTimeline` 不得包含 raw session/request ID、Question/Permission 正文、答案、pattern/target；censored 区间不得补造 duration；
- strict 模式下 permission 标题、描述、目标路径，以及 question 正文、选项正文；full 模式也不得通过未列入 allowlist 的键绕过边界；
- error message、response body、Token、URL 和未列入 allowlist 的字段。

服务端对未知字段 fail-closed。不要绕过官方 Plugin 直接发送 OpenCode 原始 event object，也不要为了显示调试信息而放宽字段白名单。`session.get` 与 `session.messages` 的异常只产生固定脱敏 warning；不记录异常文本、session/ref、标题、响应正文或其他请求内容，且失败不阻断通知。需要排查运行时结构时，可在受控环境临时开启 `metadataDiagnostics=once`、`sample`，或针对 root/unknown fallback 候选使用 `anomaly`，完成取证后恢复 `off`；诊断输出不得复制到 payload、缓存、Issue 或长期运维记录，`anomaly` 信号也不得表述为已定位根因。

### OpenCode retry 与恢复

单次请求默认 timeout 为 10 秒，最多 3 次尝试。network error、timeout、429 和 5xx 可重试；401、403、413 及其他 4xx 不重试。该链路是 at-least-once 风格的尽力投递，不是 exactly-once；超时发生在服务端已接收之后可能造成重复，调用方应按稳定 `id` 去重。

服务端会把 OpenCode Envelope 顶层 `id` 纳入幂等键，并在严格解析、通知过滤和全私聊 preflight 之后执行进程内 single-flight。幂等状态保留 10 分钟、最多 2048 项；已完成的重复请求返回 HTTP 200 `message=skipped`、`skip_reason=idempotency_replay`、`deduplicated=true`，不会再次渲染或发送。过滤和全私聊 skip 不占 cache。该状态不持久化，服务重启、崩溃或未来多实例之间不保证共享幂等；不要将其理解为远端 exactly-once。

HTML 图片模式建议将客户端 `timeoutMs` 配置为至少 15000 毫秒，以给服务端渲染和平台发送留出余量；TypeScript 插件默认 10000 毫秒，仓库示例使用 15000 毫秒。

Token 失效或 Endpoint 配置错误时不要在 URL 中嵌入新 Token。回到同一平台的 AstrBot 私聊执行 `token rotate <名称>`，并安全更新 OpenCode 的 env/file 配置。OpenCode Plugin 的配置缺少 URL/Token 时会安全禁用，不应通过降低鉴权或扩大白名单恢复。

---

## Registry v2/v3/v4/v5 的用户可见概念

Registry 各版本均按平台实例隔离用户资产，核心 scope 为：

- managed Endpoint：`owner_platform_id + owner_user_id + endpoint_name`；
- pending request：`owner_platform_id + request_id`。

这意味着同一用户在不同 Bot 实例或不同 `platform_id` 下的同名 Endpoint 是不同记录。普通管理命令不会跨平台搜索或猜测归属。

### managed

正常创建并由当前平台 scope 管理的 Endpoint。所有者可以按状态执行 list、rotate、revoke，也可以直接删除任何状态的记录。

### pending

新建群通知时，凭据在私聊申请时单独交付，尚不能用于投递。10 分钟内向同一 Bot 完成群验证后，原凭据立即生效。超时或撤销后，验证码和凭据均不能再用。

**升级提示**：旧版未发放凭据的群申请（含 QQ 官方群已批准、仍待私聊确认的申请）在加载时转为 `expired`。私聊原 Bot 执行 `token delete <名称>` 后重新申请。已交付凭据的新申请重载后仍沿用原截止时间。已激活的 Endpoint 和迁移申请不受影响；旧版 OneBot 群已验证但尚未领取 Token 的，仍可私聊 `token rotate <名称>`。

[迁移](command-reference.md#迁移-endpoint)申请为 `awaiting_move_admin`，原 Endpoint 保持 `active`。验证成功只换目标；超时只清理申请，不停用 Endpoint。重新申请、迁回本人私聊、撤销或离线 rebind 都会使旧申请失效。回装不支持迁移的旧版之前，先完成群验证，或等申请过期后用当前版本重载清理；旧版无法读取含迁移申请的 Registry。

### quarantine

从旧版 Registry 迁移时，无法安全确定平台归属的 legacy 记录会进入 quarantine。它只为旧 Path/Token 保留兼容投递：

- 普通用户不能 list、rotate、revoke、delete、认领或按 owner/name 查找；
- 管理员列表也不展示 quarantine；
- 跨实例的旧 OMP Endpoint 仍可按原别名向已确认的 OneBot 群投递；QQ 官方群要求归属实例与目标一致，无法确定归属时跳过，需在对应 Bot 上新建并验证 Endpoint；
- 全局超级管理员可用精确 `revoke-path` 作为 kill switch 关闭投递。

---

## v1 透明迁移与持久化保证

首次加载无版本号的 v1 Registry 时，插件会透明迁移到 canonical v2：

- 可唯一推断平台归属的记录进入 managed；
- 无法安全归属的记录进入 quarantine；
- v1 pending 不继续作为可验证凭据，相关待验证记录按安全规则终止；
- 原文件先写入私有备份，再发布 v2。

迁移与后续 Registry 写操作遵循：

- **原子**：候选快照完整校验后，通过临时文件、文件同步与原子替换提交；
- **幂等**：canonical v2 重复加载不会重复迁移或覆盖已有迁移备份；
- **fail-closed**：格式、版本、不变量或迁移持久化失败时拒绝发布部分状态；普通写入在替换前失败时也不发布候选快照；
- **内存/磁盘一致**：普通写入的 `os.replace` 成功后，即使目录同步失败，也按已提交处理并发布内存快照。

普通 Registry 写入先同步临时文件，再替换目标文件。非 Windows 系统会尽力同步父目录；若目录同步失败，会记录警告，但不回滚已完成的替换。Windows 原生 Python 无法用这里的 `os.open` 方式打开目录，因此跳过普通写入的目录同步；这不代表目录项已持久化，断电或系统崩溃时最近一次替换可能丢失，应按恢复需求定期备份。

v1 迁移的备份和提交仍严格要求父目录同步，无法满足时迁移不会正常完成；Windows 原生环境可能不支持该操作。不要通过删除 Registry 或备份来绕过迁移失败。

Registry 加载失败不是“忽略坏数据继续服务”的场景。应保持服务关闭或不可用，保留现场并从受控备份恢复，不要手工删字段后直接重启试错。

---

## owner 与管理员操作

### owner 操作

- `rotate`：当前 scope 内轮换 Token，旧 Token 立即失效。
- `revoke`：停用入口，保留原名称、撤销时间和审计记录，不能恢复使用。
- `delete`：所有者私聊原 Bot，直接永久删除自己的 managed Endpoint，取消关联的创建或迁移申请并释放名称。无需先撤销，不再确认，无法恢复。

删除权限不随管理员身份扩大。quarantine 不可通过 owner 命令管理。

### 管理员操作

仅 AstrBot 全局超级管理员可在私聊执行：

- `admin token list`：最多展示 50 条 managed 最小元数据；
- `admin token revoke-path`：按完整 Endpoint Path 精确撤销，并可关闭 quarantine；
- `admin token revoke-owner`：按 `platform_id + owner_user_id + 名称` 精确撤销 managed Endpoint。

所有选择器均为精确匹配，不提供模糊搜索或跨平台推断。聊天输出和审计日志不得包含 Token 明文、完整 hash、验证码或完整目标 UMO。管理员在工单中也应使用不可逆指纹或占位符代替真实选择器值。

---

## 多 Bot 平台隔离与目标边界

`platform_id` 表示具体 adapter 实例的管理边界，不只是 adapter 类型名称。多 Bot 环境中：

- managed、pending、owner 管理和群验证都按 `platform_id` 隔离；
- 其他 Bot 实例中的同名 Endpoint 对当前实例表现为不存在；
- 管理员 `revoke-owner` 必须显式给出平台、owner 与名称，不能只按名称处理；
- target UMO 的平台前缀必须与记录所属 `platform_id` 一致。

目标 UMO 是 Endpoint 白名单边界。外部 payload 不能提交任意 UMO，只能在 Endpoint 已绑定的目标别名范围内选择，因此 Token 不能被用来向任意用户或群发送消息。

---

## platform_id 变化与离线 Rebind

adapter 实例重建或迁移后，`platform_id` 可能变化。不要通过聊天命令、直接编辑 JSON、替换字符串或按 adapter 名称猜测归属。

项目提供独立 helper 迁移 Registry v2/v3/v4/v5 managed 记录。完整步骤见 [platform_id 离线 Rebind Runbook](platform-id-rebind-runbook.md)。关键边界：

- dry-run 为零写入只读操作，但仍建议停服以获得稳定快照；
- execute 与 rollback 必须先停止 AstrBot 和插件；
- 必须显式提供 `--confirm-offline`；
- rebind 保持 Endpoint Path 与 Token hash，不迁移 quarantine；
- execute/rollback 会永久清空全部 pending，并使待验证记录过期；
- 使用 durable backup、manifest 和 digest guard 控制提交与回滚。

未确认完全停服时，不得执行 rebind 写操作。

---

## 故障恢复清单

### Token 未收到

1. 不要要求 Bot 重发旧明文 Token，也不要从日志或 Registry 中寻找明文。
2. 若是待验证群申请，私聊原 Bot 执行 `token delete <名称>` 后重新申请。
3. 若已激活，私聊原 Bot 执行 `token rotate <名称>`。
4. 立即更新外部系统；上一个 Token 已失效或送达状态不可确认。

### Base URL 未配置或不知道在哪里获取

1. 在已认证的 AstrBot Dashboard 中打开插件 Plugin Page。
2. 从页面复制 Base URL，在末尾加 `/` 和私聊返回的 `Endpoint Path`。
3. 若 `public_base_url` 为空，页面会返回由监听配置构成的本地 Base URL；这不代表外部网络可以访问。
4. 需要公网访问时，在部署层配置 HTTPS 反向代理或受控隧道，并把权威 Base URL 配置为包含所需基础路径的值。

### HTTP 服务未运行

1. 使用状态命令确认插件启用状态、HTTP 服务状态和可投递 Endpoint 数量。
2. HTTP 服务仅在存在可投递 Endpoint 时自动启动；pending 或 tokenless Endpoint 不等于可鉴权 Endpoint。
3. 检查监听地址/端口冲突、配置格式、Registry 初始化和启动错误摘要。
4. 不要在 Issue 中粘贴真实监听公网地址、完整请求头或 Endpoint Path。

### HTML/T2I 失败

1. 确认 `render_mode` 与 `fallback_to_text`。
2. 检查 AstrBot `html_render` / T2I 服务是否可用、是否超时、是否返回有效 PNG/JPEG/WebP。
3. active 自定义模板失败时，插件会先尝试内置模板；仍失败时按配置降级为纯文本。
4. 若纯文本可以送达，优先保持服务运行并单独修复模板/T2I，不要通过泄露 payload 的方式排障。

### Registry 加载失败

1. 停止 AstrBot 与插件，阻止新的 Registry 写入。
2. 保留原文件、私有迁移备份和相关错误摘要；不要公开内容。
3. 核对文件版本、JSON 完整性、权限、磁盘空间和最近升级/恢复操作。
4. 从同一时点的受控 Registry 与 `server_secret` 备份恢复，并先在隔离副本验证可加载性。
5. 不要绕过版本或不变量校验，不要把 quarantine 手工改为 managed。

### platform_id 变化

1. 停止创建、轮换和验证操作。
2. 确认旧、新 `platform_id` 与迁移范围，不按 adapter 名称猜测。
3. 按 rebind runbook 先 dry-run，再在停服且带 `--confirm-offline` 的条件下 execute。
4. 验证新 scope 的 list、rotate、revoke 与受控鉴权 smoke，再恢复服务。

---

## 支持边界

当前支持承诺仅覆盖：

- `aiocqhttp`：既有命令、普通群通知和 HTML 图片卡片；主动私聊不建议开启。
- `qq_official` WebSocket 私聊：命令、鉴权和受平台规则约束的私聊通知。
- `qq_official` WebSocket 普通 QQ 群：双阶段群验证和主动 Webhook/OMP 通知。
- OpenCode：通过 V1 Plugin 发送上述四类 envelope；服务端仍受 Endpoint provider、Bearer 鉴权和目标白名单约束。

明确不支持且暂无支持计划：

- QQ 频道（Guild）；
- `qq_official_webhook` 接入方式。

`qq_official` 的 WebSocket 接入方式仍使用标准 adapter key `qq_official`，不要自行使用不存在的 adapter key。已完成的 smoke test 不代表平台允许无限主动发送，仍须遵守官方规则、额度和 Bot 授权范围。

---

## 备份与升级建议

### 备份

- 在停服或确保无并发写入的维护窗口备份插件数据目录中的 Registry、`server_secret`、模板 Registry 与自定义模板文件。
- 备份目录应限制访问权限，并与公开日志、构建产物和源码仓库分离。
- Registry 与 `server_secret` 应作为同一恢复单元保存；恢复后先做离线加载验证。
- 保留 v1 迁移私有备份、rebind manifest 和自动 backup 时，不要修改其内容；按组织保留策略加密归档或安全销毁。

### 升级

1. 升级前记录当前插件版本、配置开关和脱敏状态摘要。
2. 在维护窗口创建受控备份。
3. 阅读版本说明，特别关注 Registry、平台验证和默认安全开关变化。
4. 升级后检查 Registry 加载、Endpoint 数量、HTTP 服务、模板与最小鉴权 smoke。
5. `enable_private_notifications` 默认关闭不会删除现有私聊 Endpoint 或使 Token 失效；确认风险后开启并 reload 即可恢复投递。

---

## 运行时投递日志

Webhook 投递日志用于服务器本地排障。成功、会话不存在和发送异常会记录适用的 `request_id`、`phase=delivery`、Provider、Endpoint 名称、目标别名、稳定结果与 `elapsed_ms`，以便关联同一次请求的解析、渲染和投递阶段。

GitHub 异步投递可按 `delivery`（`X-GitHub-Delivery` 的 SHA-256 前 12 位十六进制字符）关联。`202` 表示已入队；`qq_accepted` 表示 QQ 接口返回了消息 ID，不代表客户端已显示。`send_failed` 时查看 `scene` 和 `qq_error`（数字业务错误码或异常类型）。`material_deleted` 仅表示本次临时素材清理成功。

意外发送异常会保留经过凭据过滤的异常消息与 traceback，包括本地文件路径、行号、函数名和非敏感诊断文本。凭据过滤失败时使用固定安全摘要，不影响原有发送结果或 Webhook 响应。

运行时过滤器会将 Endpoint Token、Bearer/Token 认证值、API Key、密码、认证 Header、Cookie、URL userinfo 和常见敏感查询参数替换为 `[REDACTED]` 或 `[REDACTED_TOKEN]`。投递日志不会新增原始 Header、Webhook payload、消息正文、完整目标 UMO、任务正文、工具参数、二进制或 Base64 内容。

Endpoint 名称、Provider 和目标别名属于运维定位字段，会原样保留。将服务器日志提交到公开 Issue、工单或聊天前，仍应按下方清单进行二次脱敏。

---

## 日志与 Issue 脱敏清单

提交日志、截图、Issue、工单或聊天记录前，删除或替换：

- Bearer Token、Authorization 头和 Token hash；
- `server_secret` 及其文件内容；
- 完整 Base URL、域名、公网 IP、反向代理地址和 Webhook URL 环境变量赋值；
- Endpoint Path；
- `platform_id`、owner/user 身份、群号、群 openid、member openid；
- 完整 target UMO、会话标识和消息来源标识；
- request_id、验证码和 pending 原始内容；
- Registry、备份、manifest 的完整内容；
- 原始 Webhook payload、prompt、工作目录、本地文件路径和可能包含业务数据的模板预览；
- 任何可关联真实 Bot、账号、组织或部署环境的截图元素。

推荐只提供：插件版本、AstrBot 版本、adapter 类型、错误类型、HTTP 状态码、`message` / `error` 枚举、是否可重试、经过检查的最小日志摘要，以及使用 `<PLACEHOLDER>` 替换后的复现步骤。

---

## 相关文档

- [端到端部署教程](end-to-end-setup.md)
- [命令参考](command-reference.md)
- [OMP 客户端集成指南](client-integration.md)
- [OpenCode 集成指南](opencode-integration.md)
- [平台投递策略](platform-delivery-policy.md)
- [platform_id 离线 Rebind Runbook](platform-id-rebind-runbook.md)
