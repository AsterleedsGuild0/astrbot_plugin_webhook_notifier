# Webhook Notifier 命令参考

本文面向使用 Webhook Notifier 创建和管理 Endpoint 的普通用户与 AstrBot 管理员。所有示例均使用安全占位符，不包含真实 Token、Endpoint Path、平台身份、群标识或目标 UMO。

---

## 唤醒词与命令根

本文统一用 `<唤醒词>` 表示当前会话的 AstrBot `wake_prefix`，短命令根为 `<唤醒词>whn`，长命令根为 `<唤醒词>webhook_notifier`。

- 默认配置 `wake_prefix=["/"]`：使用 `/whn ...`。
- 自定义为 `wake_prefix=["!"]`：使用 `!whn ...`。
- 私聊未要求唤醒词时，可直接发送 `whn list`。群内用 QQ 原生 @ 选中同一 Bot 后，既可写 `whn verify <短码>`，也可写完整的 `!whn verify <短码>`（假设该群配置了 `!`）。手打昵称不等于 @。
- 不 @ 时须满足目标群的唤醒配置，而且平台必须向 Bot 下发这条消息。空列表本身不会唤醒群聊，空字符串前缀则可匹配裸命令。
- 配置多个前缀时，帮助和提示采用列表中的第一个前缀。
- 若配置缺失、类型错误、元素不是字符串、包含控制字符或读取失败，运行时帮助使用 `<AstrBot唤醒词>whn` 安全占位符，并提示检查 AstrBot 配置和插件日志；不会擅自回退为 `/`。

本文后续示例使用静态占位符 `<唤醒词>`，不要把异常占位符 `<AstrBot唤醒词>` 当作实际命令输入。

---

## QQ 常用短命令

以下示例假设私聊免唤醒。管理命令只认当前 Bot 和申请人，区分名称大小写。创建时必填 provider 和名称；名称以英文字母或数字开头、结尾，中间还可用 `-`、`_`、`.`。高级选项仍用下表的 `token new`。

| 操作 | 短命令 | 原写法（仍可用） |
| --- | --- | --- |
| 私聊创建 | `whn private markdown work` | `whn token new private work --provider markdown` |
| QQ 官方 Bot 单聊申请群通知 | `whn group github repo` | `whn token new group current repo --provider github` |
| OneBot 私聊申请群通知 | `whn group omp <数字群号> work` | `whn token new group <数字群号> work --provider omp` |
| OneBot 申请 GitHub 群通知 | `whn group github <数字群号> repo` | `whn token new group <数字群号> repo --provider github` |
| 按目标找入口 | `whn list`、`whn list --text` | `whn token list` 保留原文本格式 |
| 查设置、最近投递和地址 | `whn info work` | — |
| 向当前目标实际发送测试通知 | `whn test work` | 不变 |
| 查看今天或昨天的 OMP 用量 | `whn daily work` 或 `whn daily work yesterday` | 需先[启用采集](omp-daily.md) |
| 暂停、恢复 | `whn pause work`、`whn resume work` | `whn token pause work`、`whn token resume work` |
| 改名 | `whn rename work team` | `whn token rename work team` |
| 永久删除，不再确认 | `whn delete team` | `whn token delete team` |

**群验证**：新建和迁移都只需原生 @ 同一 Bot，发送 `whn verify <短码>`。短码为 8 位英文字母和数字（不含 I、O、0、1），接受半角小写。只把这条命令交给目标群管理员，不转发整条私聊摘要。有效期 10 分钟，成功即失效，不用回私聊确认。同一 Bot、群、发送者共用验证限额：一分钟内连续尝试 5 次未通过，请稍后再试。升级前已收到请求 ID 和验证码的，仍用 `whn token verify <请求ID> <验证码>`。

## 命令总览

“全局超级管理员”指 AstrBot 的全局超级管理员，不是普通群管理员。除 `verify` 外，Token 创建与用户管理命令均应在私聊执行。

| 命令 | 执行场景 | 权限 | 支持 adapter | 作用 |
| --- | --- | --- | --- | --- |
| `<唤醒词>whn` | 私聊、群聊 | 所有人 | `aiocqhttp`、`qq_official` | 查看状态 |
| `<唤醒词>webhook_notifier` | 私聊、群聊 | 所有人 | `aiocqhttp`、`qq_official` | 查看完整状态 |
| `<唤醒词>whn status` | 私聊、群聊 | 所有人 | `aiocqhttp`、`qq_official` | 查看状态 |
| `<唤醒词>whn help` | 私聊、群聊 | 所有人 | `aiocqhttp`、`qq_official` | 查看图片或纯文本帮助 |
| `<唤醒词>whn token new private [名称] [--provider <provider>] [--theme <主题>] [--ignore-sender <账号>]` | 仅私聊 | 当前用户 | `aiocqhttp`、`qq_official` | 绑定当前私聊；QQ 官方 Bot 仅限单聊（C2C），不支持频道私信 |
| `<唤醒词>whn token new group <数字群号> [名称] [--provider <provider>] [--theme <主题>] [--ignore-sender <账号>]` | 仅私聊 | 当前用户 | 仅 `aiocqhttp` | 发起预绑定数字群号的群验证 |
| `<唤醒词>whn token new group current [名称] [--provider <provider>] [--theme <主题>] [--ignore-sender <账号>]` | 仅单聊（C2C） | 当前用户 | 仅 `qq_official` | 发起“验证时绑定当前群”的群验证，不支持频道私信 |
| `<唤醒词>whn token move <名称> group <数字群号>` | 仅私聊 | Endpoint owner | 仅 `aiocqhttp` | 申请迁往指定群 |
| `<唤醒词>whn token move <名称> group current` | 仅单聊（C2C） | Endpoint owner | 仅 `qq_official` | 申请迁往执行验证的普通群 |
| `<唤醒词>whn token move <名称> private` | 仅私聊 | Endpoint owner | `aiocqhttp`、`qq_official` | 立即迁回本人私聊 |
| `<唤醒词>whn token verify <request_id> <code>` | 仅目标群 | 群主或群管理员；`aiocqhttp` 还必须是原申请者 | `aiocqhttp`、`qq_official` | 新建时完成群管理员验证；迁移时直接切换目标 |
| `<唤醒词>whn token list` | 仅私聊 | 当前用户 | `aiocqhttp`、`qq_official` | 列出当前平台 scope 内可见 Endpoint |
| `<唤醒词>whn token pause <名称>` | 原 Bot 私聊（QQ 官方限 C2C） | Endpoint owner | `aiocqhttp`、`qq_official` | 暂停通知和测试，保留凭据和设置 |
| `<唤醒词>whn token resume <名称>` | 原 Bot 私聊（QQ 官方限 C2C） | Endpoint owner | `aiocqhttp`、`qq_official` | 恢复接收新通知，不补发 |
| `<唤醒词>whn test <名称>` | 仅私聊 | Endpoint 所有者 | `aiocqhttp`、`qq_official` | 向已启用入口绑定的会话发送测试通知；QQ 官方仅限原 Bot 单聊（C2C） |
| `<唤醒词>whn daily <名称> [today\|yesterday]` | 仅私聊 | OMP 入口所有者 | 原 Bot，QQ 官方仅限 C2C | 默认查询今天的已上报用量，不向目标群发送 |
| `<唤醒词>whn token ignore <名称> <add\|remove\|list\|clear> [规则 ...]` | 原 Bot 私聊（QQ 官方限 C2C） | Endpoint owner | `aiocqhttp`、`qq_official` | [管理 GitHub 忽略名单](#github-忽略名单) |
| `<唤醒词>whn token rename <原名称> <新名称>` | 仅私聊（QQ 官方限 C2C） | Endpoint owner | `aiocqhttp`、`qq_official` | 只改管理名称，URL 和凭据不变 |
| `<唤醒词>whn token rotate <名称>` | 仅私聊 | Endpoint owner | `aiocqhttp`、`qq_official` | 生成新 Token，并立即使旧 Token 失效 |
| `<唤醒词>whn token theme <名称> <light|dark>` | 仅私聊 | Endpoint owner | `aiocqhttp`、`qq_official` | 切换 OMP 或 OneBot GitHub 入口的通知卡片主题 |
| `<唤醒词>whn token revoke <名称>` | 仅私聊 | Endpoint owner | `aiocqhttp`、`qq_official` | 软撤销并保留审计记录 |
| `<唤醒词>whn token delete <名称>` | 仅私聊（QQ 官方限 C2C） | Endpoint owner | `aiocqhttp`、`qq_official` | 直接永久删除并释放名称，不再确认 |
| `<唤醒词>whn admin token list` | 仅私聊 | 全局超级管理员 | `aiocqhttp`、`qq_official` | 查看 managed Endpoint 的最小管理元数据 |
| `<唤醒词>whn admin token revoke-path <endpoint-path>` | 仅私聊 | 全局超级管理员 | `aiocqhttp`、`qq_official` | 按完整 Path 精确撤销，包括 quarantine kill switch |
| `<唤醒词>whn admin token revoke-owner <platform_id> <owner_user_id> <名称>` | 仅私聊 | 全局超级管理员 | `aiocqhttp`、`qq_official` | 按平台、owner 与名称精确撤销 managed Endpoint |
| `<唤醒词>whn admin config min-duration` | 仅私聊 | 全局超级管理员 | `aiocqhttp`、`qq_official` | 查询当前最短完成通知时长阈值（默认 15 秒） |
| `<唤醒词>whn admin config min-duration <0..3600>` | 仅私聊 | 全局超级管理员 | `aiocqhttp`、`qq_official` | 设置最短完成通知时长阈值（0 关闭过滤） |
| `<唤醒词>whn admin config min-duration reset` | 仅私聊 | 全局超级管理员 | `aiocqhttp`、`qq_official` | 恢复默认 15 秒 |

---

## 发送测试通知

私聊创建入口时使用的 Bot，发送 `<唤醒词>whn test <名称>`。即使是超级管理员，也只能测试自己的入口。Dashboard 创建的入口请在管理页测试。

- Bot 会向当前绑定的全部会话发送带有「测试通知」标记的示例，不接受目标或消息正文参数。迁移待验证期间仍使用原目标。
- Markdown 使用示例正文，GitHub 使用示例议题，OMP 和 OpenCode 使用耗时 60 秒的示例任务。私聊开关、完成通知时长阈值、平台权限和渲染设置仍然生效。
- 测试不验证外部接入，也不更新业务投递记录。若结果未确认，请先查看接收会话，避免重复发送。

## Provider 选择

创建 Endpoint 时可以显式选择 provider：

```text
<唤醒词>whn token new private <名称> --provider omp
<唤醒词>whn token new private <名称> --provider opencode
<唤醒词>whn token new private <名称> --provider markdown
<唤醒词>whn token new private repo --provider github --ignore-sender example-user --ignore-sender example-app[bot]
<唤醒词>whn token new group current team --provider github
```

- 运行时支持集合以 `ProviderRegistry` 为权威；当前注册 `github`、`markdown`、`omp` 与 `opencode`。后三者使用 Bearer Token。
- `github` 支持 OneBot 和 QQ 官方 Bot（WebSocket）。私聊发起申请，OneBot 用 `new group <数字群号>`，官方 Bot 在单聊（C2C）用 `new group current`，不支持频道私信。凭据单独显示为 `GitHub Secret: <SECRET>`。官方 Bot 的普通群还需 `bot_state` 接口白名单；私聊主动通知需开启 `enable_private_notifications`。
- 创建 GitHub Endpoint 时可重复加 `--ignore-sender`，每次填一个用户名或 `id:数字`。与 [`token ignore add`](#github-忽略名单) 一样，用户名会先解析为数字 ID；查询失败时不创建 Endpoint 或群验证申请。事件、按钮、私仓隐私和投递限制见[GitHub 配置](end-to-end-setup.md#github-仓库通知)。
- 自 `v2.0.0` 起，未提供 `--provider` 时默认 `markdown`。成功创建私聊 Endpoint 或两种平台的群待验证申请后，公开说明会提醒默认 `markdown`、`event=markdown.message`，以及 OMP/OpenCode 需显式 `--provider`；该提醒不进入独立 Token 消息，创建失败也不会提示成功。历史 `v1.3.0` 的默认行为不同，迁移边界见[公共契约](public-contract.md)。
- 只要出现 `--provider`，就必须紧跟一个独立的非 flag 值；不支持的值、缺值、重复指定、`--provider=value` 或值以 `--` 开头都会明确拒绝，不会静默回退到默认值。
- `--provider` 只用于 `token new`；move、rotate、revoke、delete、和 verify 不接受切换 provider 的参数。
- provider 在 Endpoint 创建时写入记录并保持不可变；不能通过 rotate、直接编辑 Registry 或管理员选择器原位修改。
- OpenCode 的 tuple、env/file 凭据、三事件和 CLI/Desktop smoke 见 [OpenCode 集成指南](opencode-integration.md)。
- Markdown Endpoint 只接受 `event=markdown.message`；调用方不能提交任意 UMO，`target_alias` 必须属于 Endpoint 已绑定的目标别名。
- 旧记录仅在 `provider` key 缺失时按 `markdown` 读取；显式空字符串或 `null` 仍非法。显式历史 Provider 保留，不自动覆盖、不按 payload 猜协议；依赖缺失字段的旧 OMP 调用应新建 `--provider omp` 的 Endpoint 并更新 URL/Token。
- Provider 决定请求协议，`render_mode=text|html_image` 决定展示方式，二者独立。以下省略 `--provider` 的通用创建流程均使用 Markdown；用于 OMP 或 OpenCode 时须分别追加 `--provider omp` 或 `--provider opencode`。

---

## GitHub 忽略名单

在创建 Endpoint 的 Bot 私聊中操作，QQ 官方仅限 C2C。只有所有者能管理已激活的 GitHub Endpoint。私聊和群各有一个 Endpoint 时，分别设置。改名单不需要重建 Webhook，URL、Secret 和接收会话不变。

用户名是 GitHub 主页地址中 `github.com/` 后面的 `login`，不是可重名的显示名 `name`。不要带 `@`。添加时，插件通过 [GitHub 公开用户接口](https://docs.github.com/en/rest/users/users#get-a-user) 查询用户名，保存数字 ID 和当时的登录名，不需要 GitHub Token。每批最多查询 10 个不同的用户名，不区分大小写。

```text
<唤醒词>whn token ignore repo add example-user another-user
<唤醒词>whn token ignore repo list
<唤醒词>whn token ignore repo remove another-user
<唤醒词>whn token ignore repo add example-app[bot] id:12345
<唤醒词>whn token ignore repo remove example-app[bot] id:12345
<唤醒词>whn token ignore repo remove login:example-user
<唤醒词>whn token ignore repo clear
```

**查询失败时**，消息会指出账号和原因。找不到用户、网络超时或遇到限流时，整批不写入，包括同批直接填写的 ID。可以在仓库 **Settings → Webhooks → 对应 Webhook → Recent Deliveries** 打开该用户触发的请求，找到 `sender.id`，改发 `<唤醒词>whn token ignore repo add id:12345`，把 `12345` 换成实际 ID。`id:` 后填不带前导零的正整数，不查询 GitHub。裸写 `12345` 则是用户名。

- `info <名称>` 和 `token list` 显示保存的用户名和 ID，例如 `example-user（id:12345）`。新规则只按 `sender.id` 过滤；改名后仍有效，别人接手旧用户名不会被误拦。再次添加同一 ID 的新用户名可更新显示。
- `remove` 按保存的用户名或 `id:数字` 移除。若同一个名字对应多个 ID，整批不改，请按提示指定 ID。只有 ID 的条目也用 `id:数字` 移除。已有的 `login:` 规则仍按 `sender.login` 匹配，不自动改绑；用 `remove login:example-user` 单独移除。
- 可一次添加或移除多个账号。参数格式有误时整批不改。`clear` 清空当前 Endpoint 的全部规则。查看、移除、清空和接收事件都不查询 GitHub。
- 新名单对后续请求生效，重载后保留。除 `ping` 外，触发者命中任一规则就跳过整条通知。自己推送别人的提交也会跳过，别人推送你的提交或回复你的 Issue 仍会通知，除非对方也在名单里。

---

## 卡片主题

OMP 和 OneBot GitHub 入口可以选择浅色（`light`）或深色（`dark`）通知卡片。创建时指定：

```text
<唤醒词>whn token new private <名称> --provider omp --theme dark
<唤醒词>whn token new group <数字群号> <名称> --provider github --theme dark
```

创建后切换：

```text
<唤醒词>whn token theme <名称> dark
<唤醒词>whn token theme <名称> light
```

- 主题按 Endpoint 保存，没有全局主题配置。不写 `--theme` 时为 `light`；`v2.3.0` 之前创建的 Endpoint 没有主题字段，按 `light` 处理，无需迁移。
- 只有 `light` 和 `dark` 两个值，按原样小写书写。图片是静态的，不提供跟随接收端系统主题的 `auto`。
- QQ 官方 GitHub、OpenCode、Markdown 入口使用 `--theme`（包括 `--theme light`）或 `token theme` 都会被拒绝，不写入 Registry。`--theme` 的书写规则与 `--provider` 相同：缺值、重复、`--theme=dark` 或以 `--` 开头的值都会拒绝。
- `token theme` 只能由 owner 在私聊中对 `active` 或 `pending_verification` 的 Endpoint 执行；其他平台或其他 owner 的同名记录按不存在处理。非法取值、不支持主题的入口和终态记录均拒绝且不修改 Registry。切换不影响 Token、Path 与目标。
- OneBot GitHub 使用内置卡片。OMP 主题同时作用于主卡和时间线附图；纯文本模式与文本降级不受影响。自定义模板通过 `event.theme` 读取主题，是否提供深色由模板自行决定，见 [HTML 模板变量](template-variables.md)。
- `token list` 对支持主题的入口显示“卡片主题”；状态命令显示 active OMP Endpoint 按主题的数量，不显示具体 Endpoint。

---

## 状态与帮助

### 状态命令

以下命令均可查看插件状态：

```text
<唤醒词>whn
<唤醒词>whn status
<唤醒词>webhook_notifier
```

状态包括插件启用状态、HTTP 服务状态、可投递 Endpoint 数量、渲染模式、active OMP Endpoint 按卡片主题的数量、文本降级、私聊通知开关、监听 IP、端口和基础路径。状态命令不显示完整 Base URL。

### 帮助命令

```text
<唤醒词>whn help
<唤醒词>whn 帮助
```

帮助优先渲染为插件内置图片卡片，不读取 Webhook 通知的 active 模板。HTML/T2I 不可用时自动回退为结构化纯文本。普通用户只看到用户命令；全局超级管理员会额外看到管理员命令。

帮助卡采用与通知卡相同的 780px 卡宽、字体栈、22px 圆角和品牌黄强调色，按分组展示命令与说明的双栏字段表。命令按空格换行，根命令浅灰、固定子命令加粗、参数中灰；管理员工具以黄色标识。帮助命令不绑定 Endpoint，只有浅色版本。

---

## 私聊 Endpoint

在与 Bot 的私聊中执行：

```text
<唤醒词>whn token new private <ENDPOINT_NAME>
```

名称可省略，插件会使用默认名称。成功后：

1. 私聊创建摘要给出名称和 `Endpoint Path`。若管理员明确配置了公开 HTTPS `server.public_base_url`（含基础路径，不带用户信息、查询串或片段），还会附完整 Webhook URL。群通知的私聊申请也一样。
2. 插件通过当前私聊事件单独发送一次只含 Bearer Token 或 GitHub Secret 的纯文本消息。
3. 若没有完整地址，从 Plugin Page 复制 Base URL，在后面加 `/` 并原样粘贴 Endpoint Path。新建路径为 `u/<UUIDv4>`，不能按名称拼接 URL。凭据单独配置。

若管理员未开启 `enable_private_notifications`，Endpoint 和 Token 仍会创建且可鉴权，但 Webhook 私聊状态通知会被安全跳过。该开关不影响命令回复和 Token 交付。

---

## aiocqhttp 群聊流程

`aiocqhttp` 使用数字群号预绑定目标群。

### 1. 原申请者私聊发起申请

```text
<唤醒词>whn token new group <NUMERIC_GROUP_ID> <ENDPOINT_NAME>
```

- 群号必须全部为数字。
- 私聊回复包含 Endpoint Path 和一次性验证命令，另发一条消息给出 Bearer Token。
- 此时 Endpoint 为 `pending_verification`，尚无可用 Token。

### 2. 原申请者到预指定群验证

```text
<唤醒词>whn verify <短码>
```

执行者必须同时满足：

- 是原私聊申请者；
- 当前群就是预指定群；
- 在当前群具有群主或群管理员身份。

申请后 10 分钟内向同一 Bot 验证。通过后，私聊收到的 Token 立即生效。不要将凭据转发到群里。

---

## qq_official 普通群双通道流程

`qq_official` 不接受数字群号或手工填写的群标识。短命令默认绑定验证所在群，旧写法需填 `current`。

### 1. 原 C2C 申请者私聊发起申请

```text
<唤醒词>whn token new group current <ENDPOINT_NAME>
```

私聊回复包含 Endpoint Path 和一次性验证命令，另发一条消息给出 Bearer Token 或 GitHub Secret。请妥善保存，切勿转发凭据。

### 2. 目标群管理员批准当前群

目标群内任一群主或群管理员可执行：

```text
<唤醒词>whn verify <短码>
```

- 批准者不要求是原 C2C 申请者。
- 插件只依据当前 QQ 官方群事件中的群标识与 `owner` / `admin` 角色进行校验；缺失或未知角色会拒绝验证。
- 申请后 10 分钟内向同一 Bot 验证。在哪个普通群验证，就绑定哪个群。验证通过后，私聊收到的凭据立即生效。群里只回复结果，Bot 不会再私聊补发。

**绑错群怎么办？** 私聊原 Bot 执行 `<唤醒词>whn token revoke <名称>` 停止投递。要复用名称，再执行 `<唤醒词>whn token delete <名称>` 并重新申请，更新调用方的 Path 和凭据。

---

## 迁移 Endpoint

如果只想换个地方收通知，不必新建 Endpoint。只有所有者能私聊原 Bot 迁移已激活、已领取凭据的单目标 Endpoint。名称、URL、Bearer Token 或 GitHub Secret、Provider、目标别名、卡片主题和过滤设置都不变，客户端不用改配置或重启。

以名为 `omp` 的 Endpoint 为例，私聊转群和换群的步骤相同：

1. 私聊原 Bot。QQ 官方 Bot 在单聊（C2C）发送 `<唤醒词>whn token move omp group current`；OneBot 发送 `<唤醒词>whn token move omp group <数字群号>`。
2. 在 10 分钟内到目标群 @ 同一 Bot 执行 `whn verify <短码>`。OneBot 必须由本人以群主或管理员身份在指定群验证；QQ 官方 Bot 允许任一群主或管理员验证，**在哪个普通群通过验证，就迁到哪个群**，不要把验证命令转给无关人员。

验证前、验证失败或申请过期时，仍绑定原会话。验证通过后，新通知只发往新群。迁回本人私聊只需私聊发送 `<唤醒词>whn token move omp private`，立即生效，不能指定其他人。同一 Endpoint 再次迁移或撤销后，旧验证命令失效。迁移不会恢复已暂停的通知。

迁移不改变主动消息权限。未开启 `enable_private_notifications` 时，迁回私聊后通知会跳过。GitHub 只允许同一 Bot 内迁移，QQ 官方群投递仍需 `bot_state` 接口权限；转群前请确认群成员可以查看仓库内容。

---

## 用户管理命令

以下命令均仅限私聊，并严格限制在当前 `platform_id + owner + 名称` scope 内。

### 列表

```text
<唤醒词>whn list
<唤醒词>whn list --text
<唤醒词>whn info work
```

私聊原 Bot（QQ 官方 Bot 用 C2C），只查本人名下的入口。已撤销、已过期和隔离记录不可见。`list` 按页发图，每页约 6 条，顶部统计全部入口。按群名、私聊名称或脱敏标识找到目标，照抄入口名（区分大小写）。红色“投递失败”只指最近一次投递，不代表入口已暂停。要复制名称，用 `list --text`。

同名群可按尾号或短标识区分。私聊查询不使用其他成员的隔离会话别名。旧版 OneBot 的 `group_数字群号` 名称在图片上会遮住群号，用 `list --text` 复制原名再查详情。显示“未领凭据”的旧入口还不能投递，请在原 Bot 私聊执行 `whn token rotate <名称>`。

`info work` 查看 `work` 的接收目标、创建时间、通知设置和最近投递结果。平台受理或提交给 AstrBot 不等于会话已收到。Webhook 地址另发一条私聊文本；没有可信的公开 HTTPS 地址时，按提示从 Plugin Page 复制 Base URL，拼接 `/` 和返回的完整 Path。不要按入口名拼接，也不要转发地址。查询不会重发 Token 或 Secret。

图片模式下，会话名称、可用的 QQ 头像和卡片上的设置等会交给 AstrBot 的 T2I 服务。头像沿用面板的 QQ 来源，取不到时显示首字。无需重新配对。`render_mode: text` 或图片渲染失败时，列表和详情都用文本回复。旧命令 `<唤醒词>whn token list` 仍按原文本格式列出 Path、别名和时间等信息。

### 暂停和恢复

只想暂时停收通知时，私聊创建入口的 Bot（QQ 官方 Bot 使用单聊 C2C）。例如，暂停名为 `work` 的入口，查看列表，之后再恢复：

```text
<唤醒词>whn token pause work
<唤醒词>whn token list
<唤醒词>whn token resume work
```

- 只有所有者能在聊天中操作。管理员也可以在 Dashboard 的 Endpoint 管理页操作。入口必须已激活且已领取凭据。暂停后列表显示“已暂停”，重载后仍然有效。
- 暂停不改变名称、目标、URL、凭据和通知设置。请求仍须通过鉴权和格式校验。因暂停跳过时返回 HTTP 200、`message=skipped`、`data.skip_reason=endpoint_paused`、`data.delivered=false` 和 `data.retryable=false`，发送端无需重试。暂停时不能发送测试通知。
- 已排队但未发送的 GitHub 通知会丢弃，已经提交给平台的消息无法撤回。恢复后只处理新事件，不补发。改名、迁移、轮换凭据或修改通知设置都不会自动恢复。若另行轮换过凭据，请使用新凭据。
- 如果凭据泄露，请用 [撤销](#撤销) 让凭据失效，不能用 `resume` 恢复。要释放名称并清除记录，请用 [永久删除](#永久删除)。

### 改名

所有者私聊原 Bot（QQ 官方 Bot 使用单聊 C2C），例如：

```text
<唤醒词>whn token rename omp coding-agent
<唤醒词>whn token list
```

列表和管理命令从此使用 `coding-agent`。改名不改变 URL、Bearer Token 或 GitHub Secret、Provider、接收会话、卡片主题或过滤设置。旧地址即使以 `omp` 结尾，也不要改写。可以立即用 `omp` 新建另一个 Endpoint，它有独立的地址和凭据。

- 原名称照列表填写。新名称仅用英文字母、数字、点、下划线和短横线，首尾须为字母或数字。区分大小写，同一用户在同一 Bot 下不能重名。
- 已激活的 Endpoint 和有效期内的群创建申请可以改名。原验证命令和有效期不变；验证后如需 `rotate`，请用新名称。迁移申请过期不影响已激活的 Endpoint 改名。
- 群创建申请超过 10 分钟后不再显示，也不能改名。要释放名称，可直接用 `<唤醒词>whn token delete <名称>` 永久删除。迁移申请过期不影响原入口和接收会话。
- 已撤销或已过期的记录不能改名，仍占用原名称。要释放名称，须先[永久删除](#永久删除)该记录。

### 轮换

```text
<唤醒词>whn token rotate <ENDPOINT_NAME>
```

成功后旧凭据立即失效，新凭据通过独立纯文本消息交付。GitHub Endpoint 须同步更新仓库 Webhook 的 Secret，不要改 URL。该命令也用于：

- 旧版已验证但尚未领取 Token 的 aiocqhttp 群 Endpoint；
- 私聊 Endpoint 创建或上次轮换时未收到凭据。

### 切换卡片主题

```text
<唤醒词>whn token theme <ENDPOINT_NAME> <light|dark>
```

仅适用于 OMP 和 OneBot GitHub 入口，规则见[卡片主题](#卡片主题)。

### 撤销

```text
<唤醒词>whn token revoke <ENDPOINT_NAME>
```

需要停用入口并留下记录时，用 `revoke`。撤销后不能恢复使用，普通列表不再显示该 Endpoint，但仍保留原名称和撤销时间。名称会一直占用，直到所有者删除记录。

### 永久删除

```text
<唤醒词>whn token delete <ENDPOINT_NAME>
```

所有者私聊原 Bot（QQ 官方 Bot 使用单聊 C2C），例如 `<唤醒词>whn token delete demo`。请填写准确名称，区分大小写。**立即永久删除，不再确认，也无法恢复。** 不必先撤销；已激活、待群验证、已撤销和已过期的 Endpoint 均可删除。

- 删除同时取消该 Endpoint 的创建或迁移申请。旧 `verify` 命令失效，不会影响同名新记录。
- 原地址返回 404，旧凭据失效。名称立即释放；同名重建后，调用方须同时更新 URL 和 Bearer Token 或 GitHub Secret。旧 GitHub 通知不会转投新目标。
- `delete` 只按名称查找你在当前 Bot 上的 Endpoint。名称尚未复用时，重复删除会提示不存在；**同名重建后，重发旧删除命令会删除新记录。**
- 群聊不能删除，管理员也不能代删他人记录。无法确定归属的隔离记录（quarantine）不接受此命令。

---

## 管理员 Registry 命令

管理员命令仅限 **AstrBot 全局超级管理员** 在私聊执行。普通群管理员没有此权限。

### 列出 managed Endpoint

```text
<唤醒词>whn admin token list
```

单次最多显示 50 条 managed Endpoint 的最小管理元数据。输出不会显示 Token 明文、Token hash、验证码或完整目标 UMO，也不会列出 quarantine。

### 按 Path 精确撤销

```text
<唤醒词>whn admin token revoke-path <ENDPOINT_PATH>
```

- 必须提供完整 Endpoint Path；可省略开头的一个 `/`。
- 只做精确匹配，不支持前缀、包含或其他模糊匹配。
- 这是关闭 quarantine legacy Endpoint 的管理员 kill switch。

### 按 owner 精确撤销

```text
<唤醒词>whn admin token revoke-owner <PLATFORM_ID> <OWNER_USER_ID> <ENDPOINT_NAME>
```

选择器由 `platform_id + owner_user_id + 名称` 共同组成。名称按普通 Endpoint 名称规则规范化；命令不会跨平台猜测 owner，也不支持模糊匹配。

管理员命令的审计日志使用安全摘要或不可逆标识，避免记录 Token、hash、验证码和完整目标 UMO。运维工单仍应主动替换真实平台身份、Path 与群信息。

### 查询/设置最短完成通知时长

```text
<唤醒词>whn admin config min-duration
<唤醒词>whn admin config min-duration <0..3600>
<唤醒词>whn admin config min-duration reset
```

- **查询**：显示当前有效阈值（默认 15 秒），以及配置值是否异常（已安全关闭）或已关闭。
- **设置**：接受 `0`–`3600` 的整数。`0` 关闭过滤，恢复旧行为（所有成功完成通知均发送）。
- **reset**：恢复默认 `15` 秒。
- 持久化到 `_conf_schema.json` 中的 `min_completion_duration_seconds`，保存成功后立即更新运行时 Server。保存失败时回滚内存值，Server 保持旧值。
- 缺失配置默认 15 秒；非法历史配置（非 int、bool、负数、超界）归一化为 `0`（安全关闭）。
- 该设置仅影响 `canonical completed` 状态的 Webhook 事件；`failed`、`action_required`、`unknown` 不受影响。`notification_mode` 过滤在 duration 之前独立判断。
- 受支持 Provider 中，仅可靠耗时参与过滤：OMP 使用 `round.durationMs` 或 `startedAt`/`endedAt` 差值；OpenCode 使用 payload `durationMs`。不可靠或缺失耗时始终放行。

---

## 常见错误与恢复

| 现象 | 原因 | 恢复方式 |
| --- | --- | --- |
| 已激活的 Endpoint 未收到凭据 | 发送失败或送达状态不确定 | 在同一 Bot 私聊执行 `<唤醒词>whn token rotate <ENDPOINT_NAME>` |
| 群申请时未收到凭据或申请已过期 | 申请无法完成，不会主动补发 | 在同一 Bot 私聊执行 `<唤醒词>whn token delete <ENDPOINT_NAME>` 后重新申请 |
| `endpoint 不存在` 或管理员选择器未命中 | 当前平台、owner 或名称 scope 不一致，或记录已删除 | 回到创建 Endpoint 的同一 Bot/adapter；核对精确名称，不要尝试跨 scope 猜测 |
| `验证请求不存在或已过期` | request 不属于当前 `platform_id`，已消费，或超过有效期 | 重新发起群聊申请；旧验证码不能复用 |
| aiocqhttp verify 被拒绝 | 群不匹配、执行者不是原申请者，或不是群主/管理员 | 由原申请者在预指定群以正确角色重新执行 |
| QQ 官方 verify 被拒绝 | 不是普通群事件，或群身份字段/角色无法安全校验 | 确认使用受支持的 `qq_official` WebSocket 普通群，并由群主/管理员执行 |

---

## 安全占位符示例

以下仅演示参数位置：

```text
<唤醒词>whn token new private <ENDPOINT_NAME> [--provider <github|omp|opencode|markdown>]
<唤醒词>whn token new group <NUMERIC_GROUP_ID> <ENDPOINT_NAME> [--provider <omp|opencode|markdown>]
<唤醒词>whn token new group current <ENDPOINT_NAME> [--provider <github|omp|opencode|markdown>]
<唤醒词>whn verify <短码>
<唤醒词>whn token rename <OLD_NAME> <NEW_NAME>
<唤醒词>whn token rotate <ENDPOINT_NAME>
<唤醒词>whn admin token revoke-path <ENDPOINT_PATH>
```

不要把真实 Token、完整 URL、Endpoint Path、平台身份、群标识或 UMO 粘贴到公开聊天、截图、日志、Issue 或文档中。

---

## 相关文档

- [安全与运维指南](security-and-operations.md)
- [OpenCode 集成](opencode-integration.md)
- [平台投递策略](platform-delivery-policy.md)
- [platform_id 离线 Rebind Runbook](platform-id-rebind-runbook.md)
