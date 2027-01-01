# Webhook Notifier 端到端部署：GitHub 与 OMP

## GitHub 仓库通知

以下流程适用于 QQ 官方 Bot（WebSocket）和 OneBot v11。先确认插件已启用，Plugin Page 的 Base URL 对 GitHub 可达，HTTPS 代理保留路径、原始请求体和 `X-GitHub-*`、`X-Hub-Signature-256` 请求头。详细的监听与代理示例见下方 OMP 教程；GitHub 不用其中的 Bearer 或客户端 Hook。

1. 确认接收权限。私聊需要管理员开启 `enable_private_notifications`，且用户允许主动消息。OneBot 每个实例只接一个账号，需能查询好友列表和 Bot 本人的群成员信息。QQ 官方普通群需 Bot 有 [bot_state 白名单](https://bot.q.qq.com/wiki/develop/api-v2/autogen/api/v2_groups_group_openid_bot_state.get.html)；该接口目前限制 30 QPM，`11253` 表示无权限。群管理员批准 Endpoint 不会授予接口权限。
2. [备份 Registry 和密钥](security-and-operations.md#github-secret-与备份)后，在 Bot 私聊（QQ 官方限 C2C）执行 `/whn token new private repo --provider github`。群通知也从私聊发起：OneBot 改用 `/whn token new group <数字群号> team --provider github`，官方 Bot 改用 `/whn token new group current team --provider github`。保存私聊返回的 Endpoint Path 和独立的 GitHub Secret。10 分钟内由群主或管理员在目标群向同一 Bot 执行 `whn verify <短码>`，OneBot 要求申请人本人验证。误绑先私聊 `whn token revoke team`，需复用名称再 `whn token delete team` 后重建。如需过滤，可在创建命令后重复追加 `--ignore-sender example-user`。私聊和群分别创建 Endpoint 时，在 GitHub 分别配置 Webhook。
3. 在仓库 **Settings → Webhooks → Add webhook** 中，Payload URL 填 Base URL 加 `/` 和原样复制的 Endpoint Path，不要按名称拼接。Content type 推荐 `application/json`，也支持表单 `payload`。Secret 填独立私聊消息中 `GitHub Secret: ` 后的值，不放入 URL。保留 SSL 校验。推荐选择 **Send me everything.**，插件会跳过不支持的事件和动作。若只想让 GitHub 发送指定事件，选择 **Let me select individual events.**，按[事件对照表](../README.md#接入-github)勾选。保持 **Active** 勾选并保存。具体动作见[事件表](public-contract.md#github-仓库-webhook)。
4. 在 Recent Deliveries 核对 `ping`，确认目标会话收到「已连通」。若选择了全部事件或勾选了 **Issue comments**，用未被该 Endpoint 忽略的账号（可以是自己的账号）在已有 Issue 下新增一条带链接的多段评论。核对仓库名、编号和评论人。OneBot 图片模式核对卡内摘要和图外原文链接，官方 Bot 核对「查看评论」与「查看议题」两个按钮。使用图片模式时，可换设备查看原消息，确认标题图仍可见。
5. 更换 Secret：在原 Bot 私聊执行 `/whn token rotate repo`，立即把新 Secret 填回 GitHub。旧值立即失效，轮换期间的失败请求需在 GitHub 手工重投。只改名无需修改 GitHub 配置；删除后同名重建须同时更新 Payload URL 和 Secret。

**验证版本发布和 CI**：在测试仓库勾选 **Releases** 和 **Workflow runs**。发布一个新版本，在 QQ 核对版本名、标签、发布人和发布页；只保存草稿或编辑旧版本不会通知。在同一来源分支上让同一个工作流先失败再成功，分别点开「查看运行」，确认指向对应的两次运行。再次成功不通知。测试期间不要重载插件，确保触发账号未被忽略。

**区分评论**：**Issue comments** 包括 PR 对话，不包括代码行评论、提交评论或 Discussions 的回复。三者分别勾选 **Pull request review comments**、**Commit comments**、**Discussion comments**。要看审查讨论是否解决，另勾选 **Pull request review threads**。

**只忽略自己触发的通知**：在原 Bot 单聊发送 `/whn token ignore repo add example-user`，把 `example-user` 换成 GitHub 主页地址里的用户名，不是显示名。插件查询并保存数字 ID，改名后仍有效。查不到时可用 Recent Deliveries 中的 `sender.id` [直接添加 ID 或管理旧规则](command-reference.md#github-忽略名单)。

**排障**：`401` 先检查 Secret 和代理是否改写正文；`413` 检查 256 KiB 默认上限；`415` 检查格式；`503` 待队列腾出空间后重投。`200 skipped` 表示过滤或重复；`202` 只表示入队，不代表 QQ 已收到。进程重启可能丢失待发消息和去重记录。OneBot 无唯一账号连接、不是好友、无法确认群成员身份或检测到禁言时不发送。官方 Bot 发送前查询[私聊许可](https://bot.q.qq.com/wiki/develop/api-v2/autogen/api/v2_users_user_openid_info.get.html)或群内状态；无好友关系、未授权、超限、状态未知均跳过该目标，不试发、不自动重试。日志中 `bot_state_forbidden` 指群接口无权限，`proactive_messages_disabled` 指接收方关闭主动推送。

**隐私与图片**：私仓的版本名、工作流和分支名、讨论标题、提交信息、议题摘录、评论和审查意见会发给目标会话。图片模式下，官方 Bot 和 OneBot 都会把头像和版本更新说明摘录等卡片内容交给 T2I 服务。OneBot 卡片还包含评论和审查意见的摘录；官方 Bot 的评论和审查正文直接发给 QQ。先确认群成员和服务可信，否则自建 T2I 或选 `text`（纯文本附链接）。AstrBot 4.30.5 按获准接收通知的会话选择 `t2i_endpoint`，未单独配置的会话可能使用公共服务。

AstrBot 4.26.8 只使用启动时的全局 T2I 服务。在 Dashboard 更换默认地址后须重启 AstrBot，仅保存配置或重载插件不会切换渲染服务。只有启动地址、当前默认地址和所有获准目标的地址一致时才渲染；不一致或无法确认启动地址时，按下方规则降级或不发送。

同一 Bot 的获准目标仅在 T2I 地址一致时共用一张卡片。OneBot 先单发图片，再发送原文链接，群成员 @ 与链接同条。图片不上传 QQ 官方素材库。渲染失败时按 `fallback_to_text` 改发一条含链接的文字消息或停止发送，已提交的消息不重试。官方 Bot 的 `html_image` 上传到 [QQ 素材库](https://bot.q.qq.com/wiki/develop/api-v2/server-inter/message/material-management.html)，用 [Markdown](https://bot.q.qq.com/wiki/develop/api-v2/server-inter/message/type/markdown.html) 嵌图和按钮，投递结束后删除。清理失败不重发。目标渲染地址不一致、渲染失败或上传失败时，默认保留 Markdown 正文与按钮，`fallback_to_text=false` 则不发；不会改投默认渲染服务。

## OMP 部署

## 文档信息

- 适用插件版本：v0.3.0 及后续保持兼容的版本
- 原部署链路验证日期：2026-07-20；本次客户端维护入口迁入未重跑线上验证
- 目标读者：首次部署 Webhook Notifier，并希望把 oh-my-pi 会话结束通知发送到 AstrBot 私聊或普通 QQ 群的管理员
- 反向代理说明：本文使用 Caddy 作为参考实现；Nginx、Traefik 或其他能够保留请求路径并提供 HTTPS 的反向代理均可替代

本文从 AstrBot 服务端配置开始，依次完成 Endpoint 创建、HTTPS 反向代理、请求模拟、Hook 配置和真实运行收束验收。操作须分别授权；示例仅使用保留域名与占位符，不读取或使用线上凭据。

---

## 架构与职责

```mermaid
flowchart LR
    OMP[oh-my-pi 会话] --> Hook[OMP 客户端包<br/>integrations/omp]
    Hook --> Proxy[HTTPS 反向代理]
    Proxy --> HTTP[插件 aiohttp<br/>127.0.0.1:18080]
    HTTP --> Auth[Bearer 鉴权<br/>OMP 标准化]
    Auth --> Render[文本或 HTML 图片渲染]
    Render --> AstrBot[AstrBot 发送链路]
    AstrBot --> Private[私聊]
    AstrBot --> Group[普通 QQ 群]
```

职责边界如下：

- oh-my-pi（OMP）提供公开 ExtensionAPI 事件与扩展加载机制；
- 本仓库 [`integrations/omp/`](../integrations/omp/) 客户端包负责把事件转换为 HTTP POST；它不是 OMP 原生 Webhook。
- HTTPS 反向代理负责公网入口、TLS 和访问日志，不负责插件 Token 鉴权。
- Webhook Notifier 负责 Endpoint 查找、Bearer 鉴权、OMP V1/V2 标准化、渲染和 AstrBot 投递。
- AstrBot adapter 负责把通知送往 Endpoint 已绑定的私聊或普通 QQ 群；外部 payload 不能指定任意目标。

---

## 选择部署场景

### 同机或受控内网直连

OMP 与 AstrBot 在同一主机时，可以直接访问 `http://127.0.0.1:18080`。在严格受控的内网中也可以直接使用 HTTP，但插件必须只绑定受控接口，网络访问必须受防火墙或等效策略限制。无论是否使用 HTTPS，都必须配置独立 Bearer Token。

直连适合一次性验证或可信网络，不应把 `127.0.0.1` Base URL 误认为其他主机可以访问的地址。

---

### 跨主机或公网访问

跨主机或公网调用推荐使用 Caddy 与 HTTPS。Caddy 和 AstrBot 在同一主机时，插件保持默认 `127.0.0.1:18080`，只由 Caddy 访问该端口。

Caddy 与 AstrBot 不同机时，插件不能继续只监听 loopback；应绑定 AstrBot 主机的受控私网接口，并用主机防火墙只允许 Caddy 主机访问该端口。不要把插件绑定到 `0.0.0.0` 后直接向公网开放 `18080`。

---

## 前置条件

开始前确认：

- AstrBot 已运行，Webhook Notifier 插件版本为 v0.3.0 或后续兼容版本。
- 已有可用的私聊或普通 QQ 群 adapter，并了解对应平台的主动消息规则。
- 公网部署已有真实 DNS 域名，域名解析指向反向代理入口。
- 公网入口允许 TCP `80`、`443`；插件端口 `18080` 不直接暴露公网。
- 已安装 Caddy 或其他反向代理；Caddy 只是参考实现，不是必需依赖。
- 已有可加载 extension 的 OMP 环境。
- 已取得本仓库或 Release ZIP 中完整的 `integrations/omp/` 目录，并确认旧单文件 `webhook-notifier.ts`／`onebot.ts` 入口的迁移安排，避免重复加载。

生产部署应记录实际使用的插件发布版本；HTTP POST 由客户端实现，不是 OMP 原生 Webhook。

---

## 配置 Webhook Notifier

在 AstrBot WebUI 的插件配置中保持 `enabled: true`。`server` 字段是 JSON 配置，不是 YAML；当前默认值为：

```json
{
  "host": "127.0.0.1",
  "port": 18080,
  "base_path": "/webhook",
  "public_base_url": "",
  "body_limit_bytes": 262144
}
```

字段含义：

- `host`：插件 aiohttp 的监听地址；默认仅本机可访问。
- `port`：插件监听端口，默认 `18080`。
- `base_path`：服务端路由前缀，默认 `/webhook`。插件在该前缀后读取 Endpoint Path。
- `public_base_url`：外部调用方可访问、并且已经包含 `base_path` 的 Base URL，例如 `https://hooks.example.invalid/webhook`。Plugin Page 不会再次自动追加 `base_path`。
- `body_limit_bytes`：请求体上限，默认 `262144` 字节（256 KiB）。

公网部署的配置示意：

```json
{
  "host": "127.0.0.1",
  "port": 18080,
  "base_path": "/webhook",
  "public_base_url": "https://hooks.example.invalid/webhook",
  "body_limit_bytes": 262144
}
```

`example.invalid` 是保留占位域名，不能用于真实 TLS 签发。请只在受控配置中替换为真实域名，不要把真实值贴到公开 Issue。

其他重要默认值：

- `render_mode` 新安装的默认值是 `html_image`，渲染失败按 `fallback_to_text` 降级为纯文本；已安装过旧版本的实例保留原来的 `text`，需要时在插件配置中手动修改。
- `enable_private_notifications` 的实际默认值是 `false`；私聊 Endpoint 可以创建和鉴权，但通知会返回 `skipped`，直至管理员在评估平台风险后显式开启并重载插件。

---

## 配置 Caddy HTTPS 入口

当 Caddy 与 AstrBot 在同一主机时，可使用以下通用配置：

```caddyfile
hooks.example.invalid {
    reverse_proxy 127.0.0.1:18080
}
```

该配置会把原始请求路径完整转发给插件，因此外部的 `/webhook/u/...` 仍以相同路径到达 aiohttp。不要使用会剥离匹配前缀的 `handle_path /webhook/*`，除非已经显式配置并验证了正确的路径重写；前缀被剥离会导致 Endpoint 路由不匹配。

Caddy 自动 TLS 需要真实、可解析且满足签发条件的 DNS 域名。`hooks.example.invalid` 只能作为公开示例，不能获得真实证书。

网络最小暴露原则：

- 公网只开放 `80`、`443`，不直接开放插件端口 `18080`。
- Caddy 与 AstrBot 同机时，插件保持 loopback 监听。
- Caddy 与 AstrBot 不同机时，把 `reverse_proxy` 上游改为 AstrBot 的受控私网地址，并在防火墙中只允许 Caddy 主机访问。
- 反向代理访问日志可能包含 Endpoint Path。应限制日志读取权限，对导出内容脱敏，并设置符合组织要求的保留期。

重载 Caddy 后，先确认 DNS 与 TLS 正常，再继续 Endpoint 验证。不要通过公开截图展示真实域名、上游私网地址或完整访问日志。

---

## 创建 Endpoint 并分离保管凭据

所有创建申请都从与 Bot 的私聊开始。本教程后续发送 OMP payload，必须显式创建 OMP Endpoint：

```text
<唤醒词>whn token new private demo --provider omp
```

普通 QQ 群须在私聊申请后 10 分钟内向同一 Bot 验证。`aiocqhttp` 要求原申请者在指定群以群主或管理员身份验证；`qq_official` 允许目标群任一群主或管理员验证。详见[命令参考](command-reference.md)。

群创建命令也须追加 `--provider omp`。自 `v2.0.0` 起未指定 flag 默认 `markdown`，成功创建会提醒使用 `event=markdown.message`，错误 flag 不回退默认值；不能将默认 Markdown Endpoint 用于本教程。旧记录缺少 `provider` key 也按 Markdown 读取，而显式历史 Provider 不变；依赖缺失字段的旧 OMP 调用应新建显式 OMP Endpoint 并更新 URL/Token，不自动覆盖或根据 payload 猜协议。版本与迁移边界见[公共契约](public-contract.md)。

成功后分别取得：

1. **Base URL**：从已认证的 AstrBot Plugin Page 复制，例如 `https://hooks.example.invalid/webhook`。
2. **Endpoint Path**：直接复制创建回复或 `whn token list` 中的完整路径，不要按名称拼接 URL。新建路径为 `u/<UUIDv4>`，旧路径保持原样。
3. **Bearer Token**：申请或轮换时通过独立私聊消息交付一次。群通知的 Token 在群验证通过后生效。

三者必须分开保管。最终 URL 的组成仅作结构示意：

```text
Base URL:     https://hooks.example.invalid/webhook
Endpoint Path: u/<UUIDv4>
完整 URL:     https://hooks.example.invalid/webhook/u/<UUIDv4>
Token:        <独立保存，不放入 URL>
```

只在受控环境中组合真实值。不要在聊天转发、shell history、截图、工单或公开 Issue 中同时出现完整 URL 与 Token。

### 为不同 OMP 入口选择通知

在 Dashboard 的 Endpoint 管理中打开已激活的 OMP 入口详情，查看生效值。群入口须先完成验证。日常入口可保留全局设置，值守群则只勾选「失败」和「待处理」。每项都能单独恢复继承；保存后对该入口的新请求生效，重载后保留。未单独设置的项目跟随全局配置变化，不会固定为保存时的值。GitHub 事件仍在仓库的 Webhook 订阅中选择。

鉴权、事件解析和目标别名校验通过后，依次检查：

1. **通知类型**：默认全选。按标准化结果区分成功完成、失败、待处理、中止和未知。等待交互、主动提醒和凭据停用都属于「待处理」。没选中的类型返回 `notification_type_filtered`。至少保留一种类型；要停收全部通知，请暂停入口。
2. **成功子任务降噪**：继承全局 `notification_mode`，默认 `focused`，跳过成功完成的子任务（`notification_mode_filtered`）。`all` 仅取消这一步降噪。
3. **成功完成的最短时长**：继承全局 `min_completion_duration_seconds`，默认 15 秒。可设 0–3600 的整数，0 表示不限时长。只有成功任务的可靠耗时低于阈值才跳过（`completion_below_duration_threshold`）；刚好达到阈值或耗时不明都放行。

以上跳过均返回 HTTP 200 `skipped`，不渲染、不发送、无需重试。通过筛选仍须遵守私聊主动通知开关和平台权限。OMP 试发用的是 **60 秒成功主任务**，遵守同一套筛选和投递限制，但不写入真实事件的投递历史。值守群排除了成功通知时，试发被跳过是预期结果。

暂停期间仍可调整通知策略。撤销入口时保留名称，清除该入口的独立策略。有入口单独设置通知策略时，注册表使用 v4，旧版无法读取。降级前请先恢复继承，并确认没有其他需要新版的入口设置。

---

## 分阶段验证服务端链路

### 1. 检查插件状态与 HTTP 服务

在聊天中执行：

```text
<唤醒词>whn status
```

确认插件已启用、HTTP 服务正在运行、监听地址与端口符合部署设计，并且至少存在一个可投递 Endpoint。HTTP 服务会在存在可投递 Endpoint 后启动；只有 pending 或尚未领取 Token 的记录时，不能完成正常鉴权投递。

### 2. 使用 curl 模拟 OMP Hook

按[项目 README](../README.md)设置 Base URL、Endpoint Path 和 Token，但使用**本教程显式创建的 OMP Endpoint**与下方 OMP JSON，不要直接发送 README 快速开始的 Markdown payload。先完成这一阶段，避免同时排查代理、Token、Hook 加载和 OMP 生命周期。

```bash
curl --fail-with-body --silent --show-error \
  -X POST "${WHN_BASE_URL}/${WHN_ENDPOINT_PATH}" \
  -H 'Content-Type: application/json' \
  -H 'X-OMP-Event: omp.run_finished' \
  -H "Authorization: Bearer ${WHN_TOKEN}" \
  --data-binary @- <<'JSON'
{
  "event": "omp.run_finished",
  "version": 2,
  "id": "11111111111111111111111111111111",
  "emittedAt": "2026-10-23T00:00:20Z",
  "status": "completed",
  "session": {"ref": "22222222222222222222222222222222", "scope": "root", "name": "OMP integration check"},
  "cycle": {"ref": "33333333333333333333333333333333", "partial": false, "reasons": [], "startedAt": "2026-10-23T00:00:00Z", "endedAt": "2026-10-23T00:00:20Z", "durationMs": 20000}
}
JSON
```
这是协议模拟，不证明原生 OMP 状态判定。演示 ID 固定，重复发送会触发幂等重放；独立新事件应生成新的随机 32 位十六进制 ID，同一事件的重试必须保持 ID。


响应含义：

- `message=ok` 且 `data.delivered=true`：服务端报告至少一个目标送达，仍需核对实际消息。
- `message=skipped`：策略跳过或幂等重放；`skip_reason=idempotency_replay` 不证明本次送达，均不应换 ID 重试。
- `message=partial_delivery`：部分目标成功，部分目标被跳过；查看脱敏后的逐目标结果。
- `message=partial_failure`：有目标发送失败，服务端可能已终结幂等记录；不承诺自动补齐。
- `401`：通常是 Bearer Token 缺失、格式错误或已经轮换失效。
- `403`：Endpoint 可能被撤销、禁用，或群 Endpoint 尚未验证。
- `404`：通常是 Endpoint Path 不存在，或反向代理与 `base_path` 的路径组合错误。

若 `html_image` 渲染失败且 `fallback_to_text=true`，插件会尝试回退为文本；响应中的 `requested_render_mode`、`render_mode` 和 `fallback_reason` 可用于判断是否发生降级。

### 3. 再部署真实 OMP 客户端

只有 curl 已经成功或得到预期的 `skipped` 后，才继续配置 OMP 客户端。这样可以把后续问题限定在客户端加载、环境变量、网络和 timeout 范围内。

---

## 配置 OMP 客户端

完整命令、显式注册、日志位置和排障步骤见[OMP 客户端集成指南](client-integration.md)。本阶段只按以下顺序执行：

1. 取得完整的 `integrations/omp/` 客户端包；已有单文件 `webhook-notifier.ts` 或 `onebot.ts` 时，先按客户端指南的迁移步骤删除，不能保留两个生效入口。
2. 将包目录复制为用户级 `~/.omp/agent/extensions/webhook-notifier/` 或项目级 `.omp/extensions/webhook-notifier/`，二选一，不要同时部署多份。OMP 自带 TypeScript 运行能力，无需安装依赖或手动编译。
3. 在启动 OMP 的进程环境中设置完整 Endpoint URL、创建 Endpoint 时单独返回的 Token 和可选 timeout；不要假设 OMP 自动加载 `.env`。
4. 重启 OMP（`/reload-plugins` 不重载扩展模块）。若随后没有通知，按客户端指南检查日志或用 `omp --no-extensions -e <包目录>` 诊断。
5. 完成一次超过最短完成时长的主代理任务，客户端在最终 `agent_end` 收束时发送；再按 OMP、反向代理、AstrBot 和 Bot 的顺序检查。

客户端只发送有界的会话／代理名称、cwd basename、匿名引用、结构化状态、时间、模型与 thinking；不发送 prompt、回答、完整路径或原始 ID（见[公共契约](public-contract.md)）。名称本身仍可能包含业务信息，启用前评估接收目标权限以及 OMP、Caddy 和 AstrBot 各层日志留存。

---

## 验收真实会话

使用隔离配置、单一扩展入口和专用测试目标启动受控 OMP，会话正常收束后检查：

1. **OMP**：核对加载入口与固定诊断分类；最终 `agent_end` 才发通知，重试、维护续跑和后台等待不提前完成。
2. **Caddy**：访问日志出现对应 POST 和预期 HTTP 状态；检查时隐藏域名、Endpoint Path、源地址和其他部署标识。
3. **AstrBot**：查看插件脱敏日志中的请求结果、鉴权错误枚举或投递摘要，不复制原始 payload。
4. **Bot**：确认目标私聊或普通 QQ 群收到通知；私聊默认关闭时，确认 HTTP 返回 `skipped` 即可视为策略符合预期。

不要把真实 OMP warn、Caddy 访问日志、AstrBot 完整日志或 payload 直接复制到公开 Issue。公开协作只提供插件版本、错误类型、HTTP 状态码、`message`/`error` 枚举和使用占位符重写的最小复现步骤。

---

## 常见问题排查

| 现象 | 优先检查 | 处理建议 |
| --- | --- | --- |
| DNS 解析失败或 TLS 证书错误 | 域名解析、80/443、防火墙、证书签发条件 | 使用真实域名完成解析；`example.invalid` 不能签发证书 |
| `connection refused` | Caddy 上游地址、插件 HTTP 服务状态、监听接口、主机防火墙 | 同机使用 `127.0.0.1:18080`；跨机使用受控私网地址并仅允许 Caddy 访问 |
| HTTP 404 | Base URL 是否已包含 `/webhook`、Endpoint Path 是否重复或遗漏、代理是否剥离路径 | 保持完整 `/webhook/u/...`；避免未经验证的 `handle_path /webhook/*` |
| 鉴权失败 | `Authorization: Bearer`、Token 是否被轮换、Endpoint 状态 | 从独立变量发送 Token；无法确认旧 Token 时在私聊执行 rotate |
| HTTP 200 `skipped` | 目标是否为私聊、`enable_private_notifications` | 这是默认安全策略，不重试；评估平台风险后再决定是否开启 |
| HTML 图片失败但收到文本 | `render_mode`、`fallback_to_text`、AstrBot T2I/`html_render` | 根据 `fallback_reason` 修复渲染；可先保留文本降级保证通知链路 |
| curl 成功但真实 Hook 没请求 | 独立加载入口、URL/Token 环境、最终 `agent_end` 及 `willContinue` | 按客户端指南核对固定诊断分类；没有报错不等于送达 |
| Hook 报 timeout | Caddy/AstrBot 延迟、渲染耗时、100–30000ms 超时配置 | 有界重试保持同一 ID；超时不证明未发送，重放不证明送达 |
| 升级或迁移后 Endpoint 不可管理 | adapter 实例的 `platform_id` 是否变化 | 不手工改 Registry；按 [platform_id 离线 Rebind Runbook](platform-id-rebind-runbook.md)停服迁移 |

---

## 安全与运维清单

- 公网或跨不可信网络传输必须使用 HTTPS。
- Caddy 与 AstrBot 同机时保持插件 loopback 监听；跨机时只绑定受控私网接口并配置防火墙白名单。
- 不向公网直接开放 `18080`，不依赖“隐藏路径”代替 Token 鉴权。
- 为不同 Endpoint 使用独立 Token；怀疑泄露或交付状态不确定时立即 rotate，并同步更新 OMP 环境。
- 将 Registry 与 `server_secret` 作为同一恢复单元备份；备份不得进入源码仓库、普通日志或公开工单。
- 限制 Caddy 日志权限，对 Endpoint Path 等信息脱敏，并设置合理保留期。
- 固定生产使用的本仓库 Hook commit 或发布版本，不把可变的 `main` 分支或开发同步副本当作固定发布物。
- 插件、OMP、Hook、反向代理或 adapter 升级后，重新执行状态检查、curl 模拟和真实会话验收。
- 遵守私聊与普通 QQ 群的平台主动消息规则；技术可发送不代表平台允许无限发送。

更完整的 Token、Registry、日志和恢复规则见[安全与运维指南](security-and-operations.md)。

---

## 相关文档

- [项目 README](../README.md)
- [OMP 客户端集成指南](client-integration.md)
- [安全与运维指南](security-and-operations.md)
- [平台投递策略](platform-delivery-policy.md)
- [命令参考](command-reference.md)
- [platform_id 离线 Rebind Runbook](platform-id-rebind-runbook.md)
- [仓库维护的 OMP 客户端包](../integrations/omp/)
