# OMP 客户端集成指南

## 文档信息

- 服务端协议：运行收束、交互观察、主动提醒和凭据停用告警使用 V2，保留 V1 接收
- 客户端维护源：[`integrations/omp/`](../integrations/omp/)，带 `package.json#omp.extensions` 的 extension 包，入口 `index.ts`
- 事件 API 研究基线：OMP `18.12.6`；会话累计费用和主动提醒工具实测版本：OMP `19.8.4`
- 发布状态：v2.1.0 起随插件 Release ZIP 分发；v2.2.0 起由单文件 Hook 改为整个客户端包

本文说明如何将 OMP 通知发送到 Webhook Notifier。维护源只发送 V2，不自动降级。历史 V1 基线来自 [`ParticleG/omp-config`](https://github.com/ParticleG/omp-config/blob/main/agent/hooks/post/onebot.ts)；V1 接收兼容和状态纠错见[公共契约](public-contract.md#v1-接收兼容与纠错)。

macOS 开发环境可以通过[本地开发同步](#本地开发同步)部署包目录副本。仓库中的源码存在不等于本机已经加载；切换入口和启动同步需单独执行。

首次从 AstrBot 服务端、HTTPS 反向代理一路部署到真实 OMP 会话时，请先阅读[端到端部署教程](end-to-end-setup.md)。本文负责客户端安装、环境变量、HTTP 契约与数据边界；插件服务端配置、Endpoint 创建和 Caddy 参考部署以端到端教程为准。

---

## OMP 原生机制与客户端的边界

OMP 原生提供 ExtensionAPI 事件和加载机制，HTTP 协议由本仓库维护。`session_stop` 可能被其他扩展要求续跑，并不证明最终成功；Hook 等待维护路由后的 `agent_end`，结合 `willContinue`、重试结果和结构化 assistant 状态判断。子代理不依赖 `session_stop`。

V2 使用公开代理身份设置 `root|subagent|unknown`；服务端只过滤规范 `completed` 的成功短任务。审批、计划审阅和 ask 只观察公开事件，不修改工具输入／结果、不返回阻断值。源码依据不等于原生 OMP 场景已验收。

---

## 前提与获取方式

- 已部署可加载 extension 的 OMP 环境。
- 已显式创建 OMP Endpoint，例如 `<唤醒词>whn token new private my-omp --provider omp`，并分别取得 Base URL、Endpoint Path 和 Bearer Token。群 Endpoint 同样追加 `--provider omp`，按[命令参考](command-reference.md)完成验证。自 `v2.0.0` 起省略此 flag 默认 `markdown`，不能发送本指南的 OMP payload；错误 flag 不回退默认值。旧记录缺失 `provider` 也按 Markdown 读取，显式历史 Provider 保留、不自动覆盖、不按 payload 猜协议；依赖缺失字段的旧 OMP 调用应创建新的显式 OMP Endpoint 并更新 URL/Token。发布边界见[公共契约](public-contract.md)。
- 从本仓库或 Release ZIP 取得整个 `integrations/omp/` 目录。客户端由 `package.json`、入口 `index.ts` 和同目录模块组成，只复制 `index.ts` 无法加载；`*.test.ts` 是开发测试，不需要部署。
- 确认现有入口。曾手动复制单文件 `webhook-notifier.ts` 或 `onebot.ts` 的环境，按下方[从单文件 Hook 迁移](#从单文件-hook-迁移)删除旧入口。

OMP 自带 Bun/TypeScript 运行能力，客户端包没有运行依赖，不需要执行 `npm install`、`bun install` 或手动编译。本文不声明未经验证的最低 OMP 版本。

---

## 安装客户端包

### 包结构

| 文件 | 职责 |
| --- | --- |
| `package.json` | `omp.extensions` 声明唯一入口 `./index.ts`；`version` 与插件版本一致 |
| `index.ts` | 订阅公开事件，判定运行收束与待处理交互，按需注册主动提醒工具，组装 V2 事件 |
| `daily.ts` | 可选的[日报采集器](omp-daily.md)，启用后由扩展在主会话运行结束时调用；需在 PATH 中提供 `bun` 和 `omp` |
| `transport.ts` | 读取环境变量配置；有界队列、并发、重试和 HTTP／业务结果分类 |
| `state.ts` | 运行、交互与会话绑定状态，最终状态映射，子代理父子关联 |
| `timeline.ts` | 根运行收束时的子代理观察段与用户等待区间 |
| `sanitize.ts` | 名称与交互内容的清洗、截断、匿名化，以及 `ask`（`questions[]` 与 HTML `<form>`）提取 |
| `wire.ts` | V2 出站字段类型 |

模块之间只用相对路径导入，不依赖仓库其他位置；整个目录复制到任何位置都能独立加载。

### 通过 OMP marketplace 安装（推荐）

本仓库根目录的 `.omp-plugin/marketplace.json` 是一个只含本客户端的 marketplace，名为 `astrbot-webhook-notifier`，插件名 `omp-webhook-notifier`，版本取自 `integrations/omp/package.json`，与插件发布版本一致。在 OMP 中执行：

```text
/marketplace add AsterleedsGuild0/astrbot_plugin_webhook_notifier
/marketplace install omp-webhook-notifier@astrbot-webhook-notifier
```

命令行等价写法为 `omp plugin marketplace add AsterleedsGuild0/astrbot_plugin_webhook_notifier` 与 `omp plugin install omp-webhook-notifier@astrbot-webhook-notifier`。安装只写磁盘：OMP 把客户端包缓存到 `~/.omp/plugins/cache/plugins/`，并在 `~/.omp/plugins/node_modules/omp-webhook-notifier` 建立链接；**安装后要重启 OMP 才会加载**。配置仍是下文的环境变量，包内不含也不保存任何凭据。

| 操作 | 命令 | 说明 |
| --- | --- | --- |
| 升级 | `/marketplace update astrbot-webhook-notifier`，再 `/marketplace upgrade omp-webhook-notifier@astrbot-webhook-notifier` | `update` 重新拉取本仓库的目录与客户端文件，`upgrade` 按 `package.json` 版本判断并重装；省略插件名会升级全部有新版本的插件。先升级 AstrBot 服务端，升级后重启 OMP |
| 禁用 | `/plugins disable omp-webhook-notifier@astrbot-webhook-notifier` | 保留安装，`/plugins enable …` 恢复；重启 OMP 后生效 |
| 卸载 | `/marketplace uninstall omp-webhook-notifier@astrbot-webhook-notifier` | 删除缓存与链接；重启 OMP 后不再发送 |

marketplace 从本仓库默认分支读取；客户端版本只在插件发版时变化，`upgrade` 因此只会在新版本发布后更新。marketplace 安装、手动复制与[本地开发同步](#本地开发同步)三种方式只选一种，同时存在会重复发送。

### 手动复制到扩展目录

不使用 marketplace 时，可以把客户端包复制到 OMP 扩展目录。OMP 会加载扩展目录下一级子目录中 `package.json#omp.extensions` 声明的入口。二选一安装：

- 用户级：`~/.omp/agent/extensions/webhook-notifier/`，对该用户启动的 OMP 生效。
- 项目级：`<项目根>/.omp/extensions/webhook-notifier/`，只在以该目录为 cwd 启动的 OMP 中生效。

在插件仓库根目录（或解压后的插件根目录）执行用户级安装：

```bash
dest="$HOME/.omp/agent/extensions/webhook-notifier"
rm -rf "$dest" && mkdir -p "$dest"
for file in integrations/omp/*; do
  case "$file" in *.test.ts) ;; *) install -m 600 "$file" "$dest/" ;; esac
done
```

先删除再复制，避免升级后残留已经移除的模块。目录名可以自定，建议保留 `webhook-notifier`：需要临时停用时，可在 `disabledExtensions` 中写 `extension-module:webhook-notifier`。

不要用符号链接或 `omp plugin link` 指向外置盘上的仓库。OMP 18.12.6 发现扩展目录时会跳过悬空链接（`discovery/helpers.ts` 的 `discoverExtensionModulePaths`），盘未挂载时客户端会静默失效；复制的目录不引用源路径，不受影响。开发期需要随源码更新时使用[本地开发同步](#本地开发同步)。

### 从单文件 Hook 迁移

v2.1.0 及更早版本以单文件 `webhook-notifier.ts` 放在 `hooks/post/` 中。新旧入口同时存在时，两份客户端都会加载，每次运行发送两条通知。迁移步骤：

1. 退出正在运行的 OMP 会话。
2. 删除旧入口：`~/.omp/agent/hooks/post/webhook-notifier.ts`、项目级 `.omp/hooks/post/webhook-notifier.ts`，以及更早的 `onebot.ts`；如需保留，移到自动发现目录之外。若在 `settings.json` 或 `config.yml` 的 `extensions` 中显式写过旧文件路径，一并删除。
3. 按上文通过 marketplace 安装，或手动复制客户端包，二者只选一种。
4. 自检只剩一个入口：

   ```bash
   ls ~/.omp/agent/hooks/post/ ~/.omp/agent/extensions/
   omp plugin list
   ```

   `hooks/post/` 中不应再有 `webhook-notifier.ts` 或 `onebot.ts`；marketplace 安装时 `extensions/` 中不应再有客户端目录，手动复制时 `omp plugin list` 中不应有 `omp-webhook-notifier`。
5. 重启 OMP。`/reload-plugins` 不会重新加载扩展模块，必须新开 OMP 进程。执行一次超过最短完成时长的任务，确认只收到一条通知。

环境变量沿用原有设置，无需修改。

### 配置启动进程环境变量

在受控环境中将 Base URL、`/` 和原样复制的 Endpoint Path 组合成完整 URL，不要按名称拼接。Endpoint 改名后继续用原 URL 和 Token。把以下变量放入启动 OMP 的进程环境：

```bash
export OMP_SESSION_WEBHOOK_URL='<Base URL与Endpoint Path组合后的完整Endpoint URL>'
export OMP_SESSION_WEBHOOK_TOKEN='<创建Endpoint时单独返回的Bearer Token>'
export OMP_SESSION_WEBHOOK_TIMEOUT_MS='30000'
```

可以把变量配置在 shell 启动配置、受控包装启动脚本或服务管理器的环境配置中。环境变量必须实际传入启动 OMP 的进程；设置后需要重启 OMP。当前没有上游确认的 OMP 自动加载 `.env` 约定，不要仅创建 `.env` 后假设变量已经生效。

URL 或 Token 未配置时，客户端只记录 `configuration_missing` 分类并静默不发送。本插件 Endpoint 强制要求 Bearer Token，必须使用创建 Endpoint 时单独返回的 Token，并与 URL 分开保存。

### 重启并验证加载

重启 OMP 后执行一次超过最短完成时长（默认 15 秒）的任务，确认目标聊天收到通知。没有收到时检查 `~/.omp/logs/` 中 `OMP webhook` 的固定分类日志（例如 `configuration_missing`、`permanent_error`），并确认扩展目录中有 `package.json` 与 `index.ts`、文件可读。

### 显式加载与一次性诊断

可以在用户级 `~/.omp/agent/config.yml`（YAML 中的 `extensions:` 列表）或项目级 `.omp/settings.json` 的 `extensions` 数组中显式注册包目录。以下是 `settings.json` 的结构片段，必须合并到已有 `extensions` 数组，不要覆盖其他扩展；同时不要再在扩展目录中放一份副本：

```json
{
  "extensions": [
    "/absolute/path/to/webhook-notifier"
  ]
}
```

也可以一次性指定包目录启动，用于区分自动发现与客户端本身的问题：

```bash
omp -e /path/to/integrations/omp
```

`-e` 会与自动发现的副本同时加载；诊断时加 `--no-extensions` 只保留显式路径，避免重复发送。

### 触发并分层验证

1. 先在独立配置与回环测试目标执行下方本地 smoke；不得仅因默认同步器暂停就启动带真实环境变量的 OMP。
2. 获得相应授权后，用隔离 HOME、独立扩展入口与测试凭据执行原生场景（工具见 `scripts/omp_native/`，用法见[验收记录](omp-v2-acceptance.md#原生验收工具)）。客户端在最终 `agent_end` 收束时发送；`willContinue=true` 的重试、维护和后台等待不提前完成。
3. 只有 URL、Token 同时有效才发送；缺失／非法时记录固定配置分类。客户端日志 `OMP webhook` 只含分类、HTTP 状态、尝试次数和匿名事件引用。
4. 同时检查 HTTP 和受限业务结果；`delivered` 表示服务端报告送达，`replayed` 不能作为实际消息证明。线上还需核对测试目标消息。

### 更新策略

先升级服务端，再更新客户端；协议新增字段（如多选题标记 `interaction.questions[].multi`）时旧服务端会拒绝，不自动回退。升级客户端时整目录替换（先删除旧目录再复制），然后重启 OMP。保留单一生效入口，不恢复旧 `onebot.ts` 或单文件 `webhook-notifier.ts` 为第二入口。测试包、切换门禁及客户端回滚步骤见[发布流程](release.md)。

---

## 配置步骤

1. 在已认证的 AstrBot Plugin Page 获取 Base URL。
2. 私聊 Bot 创建或查看 Endpoint，取得 Endpoint Path。创建或轮换时，Token 会单独发送一次。群通知的 Token 在群验证通过后生效。
3. 在受控环境中组合 Base URL 与 Endpoint Path，避免在聊天、Issue、截图或 shell history 中公开完整 URL。
4. 将完整 URL 配置到客户端的 URL 环境变量，将 Token 配置到独立 Token 环境变量。
5. 如需调整请求超时，设置毫秒值；未设置时默认 30 秒。服务端同步渲染图片并投递，单图约 10 秒、主卡加时间线附图约 20 秒；超时过短会在已送达后触发重试，只得到幂等回放。
6. 按本文安装客户端包并重启 OMP，再触发验证。

安全占位示例：

```bash
export OMP_SESSION_WEBHOOK_URL='<受控环境中组合的完整URL>'
export OMP_SESSION_WEBHOOK_TOKEN='<独立保存的Bearer Token>'
export OMP_SESSION_WEBHOOK_TIMEOUT_MS='30000'
```

不要把 Token 拼入 URL，也不要在公开材料中替换占位符为真实值。

---

## 环境变量

| 主变量 | fallback | 用途 |
| --- | --- | --- |
| `OMP_SESSION_WEBHOOK_URL` | `ONEBOT_WEBHOOK_URL` | Webhook Notifier 的完整 Endpoint URL |
| `OMP_SESSION_WEBHOOK_TOKEN` | `ONEBOT_WEBHOOK_TOKEN` | 创建 Endpoint 时单独返回的 Bearer Token；本插件鉴权必需 |
| `OMP_SESSION_WEBHOOK_TIMEOUT_MS` | `ONEBOT_WEBHOOK_TIMEOUT_MS` | 100–30000 的整数毫秒，默认 30000 |
| `OMP_SESSION_WEBHOOK_INSTANCE` | 无 | 显式实例别名，清洗控制字符并限制 96 字符 |
| `OMP_SESSION_WEBHOOK_DAILY` | 无 | `1` 开启[运行结束时上报用量](omp-daily.md)，需填写唯一设备名 `OMP_SESSION_WEBHOOK_INSTANCE`（1–32 个汉字、字母、数字或 `._-`） |
| `OMP_SESSION_WEBHOOK_DAILY_TIMEZONE` | `Asia/Shanghai` | 统计时区，与插件展示时区一致 |
| `OMP_SESSION_WEBHOOK_ATTENTION` | 无 | 仅设为 `1` 且已配置有效的 Endpoint URL 与 Token 时，注册根会话主动提醒工具 `request_attention`。默认不注册 |
| `OMP_SESSION_WEBHOOK_ACTION_CONTENT` | 无 | `summary`（默认）可发送 ask 题干与选项、计划标题、审批工具名、主动提醒的摘要和待决事项；`strict` 不发这些内容。无法识别的取值按 `strict` 处理并记录 `action_content_invalid` |

主变量优先；`ONEBOT_*` 仅保留已承诺的配置兼容。URL、Token 取首个非空值，URL 必须为 http(s)，不得含用户信息、查询或 fragment；Token 不得含换行。timeout 取首个有效值，否则使用默认值。凭据不读文件、不写日志。

---

## 主动提醒：需要你决定

**先升级 AstrBot 服务端，再升级 OMP 客户端。** 旧服务端拒收 `omp.attention_required`，客户端不会改发 ask 或运行完成事件。已有 OMP Endpoint 可直接复用。在启动 OMP 的环境中设置 `OMP_SESSION_WEBHOOK_ATTENTION=1`，重启 OMP 后生效。关闭时移除该变量并重启。未开启时工具列表和提示词不变。

根 Agent 只有显式调用 `request_attention` 才会触发提醒。比如，请用户选定发布窗口时，后台的回归检查仍可继续。它不等待 HTTP 或用户回答，不会自动批准任何操作，也不能在 QQ 上答复。必须得到回答才能继续当前回合时仍用 `ask`。扩展不扫描回复、子代理输出或其他工具的参数来推断待决事项。

调用参数示例（五项均必填）：

```json
{
  "key": "release-window",
  "summary": "回归检查正在进行，发布窗口尚未确定",
  "decisions": ["今晚发布，还是等到明天例行维护？"],
  "urgency": "normal",
  "blocksProgress": false
}
```

- `key` 在会话内标识同一事项，最多 64 字符，不外发。`summary` 最多 200 字符，`decisions` 含 1–8 条非空文本，每条最多 200 字符。
- `urgency` 取 `normal` 或 `urgent`，只影响显示。`blocksProgress` 是布尔值，表明相关后续工作是否在等待，不会暂停任何任务。
- `queued` 仅表示已入队，**不代表送达**。同一会话中，同一 `key` 与上次入队内容相同返回 `deduplicated`，内容改变可再次入队。每个会话在任意 60 秒内最多入队 5 条，超出返回 `rate_limited`。队列已满、无法取得当前运行，或已有 8192 个不同事项键时再提交新键，返回 `unavailable`。子会话若调用则返回 `unsupported`，应把问题交给根会话。状态只保留在会话内存中，不提供撤回、催办或重启补发。
- `strict` 模式下 `attention` 只有紧急程度、是否等待、事项数；`summary` 另发清洗后的摘要和事项。任何一项清洗后无可用文本，整条提醒仅发上述三个属性。清洗无法识别所有秘密，**敏感场景请设 `OMP_SESSION_WEBHOOK_ACTION_CONTENT=strict`**。两种模式都会发送会话名和工作目录名等运行元数据。

本地复验：在插件源码目录执行 `bun scripts/omp_native/attention.ts`（需要 PATH 上有 `omp`）。脚本为子进程创建临时 HOME，使用脚本化模型和回环 HTTP，不读取个人模型配置或访问真实接收端。收到提醒且根会话已取得工具结果后才断开 HTTP 连接并允许后台子代理结束，随后检查同一周期的运行收束事件。

## 生命周期与 HTTP 契约

完整字段、状态、大小、匿名引用、运行／交互边界和重试语义以[OMP V2 公共契约](public-contract.md#v210omp-v2-运行收束与交互观察)为准。

- 客户端发送 `omp.run_finished`、`omp.action_required`、`omp.credential_disabled` 和可选的 `omp.attention_required`，整数 `version=2`，Header 与 body 事件一致。
- `completed` 是运行正常结束，不证明业务验收成功；最终失败、中止、待处理和未知分别表达。
- 仅交互观察按请求配对、去重与撤销；150ms 内解决不产生过期提醒，队列发送和重试前再次检查。ask 是调用观察，审批不证明已呈现 UI，计划审阅区间可能包含处理耗时。主动提醒不受该窗口影响，也不计为等待区间。
- 观察 handler 快速返回，不 await 网络；发送并发 2、队列 64、最多 3 次尝试，重试 ID 不变。退出不阻塞。
- HTTP 401/403 不重试；429/5xx／网络失败有界重试。策略跳过、部分失败和幂等重放不换 ID 重发；HTTP 200 不自动视为送达。
- 默认卡片复用现有文本／HTML 链路；时间统一按全局 `display_timezone` 展示，不改变传输时间。
- OMP 根通知使用共用时间线，但保留观察语义：审批、计划审阅、ask、后台等待分轨，worker 的周期／续跑段分开。显示已观测覆盖并集，缺口不显示为精确零；未分类时间不等于主代理执行时间。
- 实际模型／thinking 来自公开元数据边界采样，观察到变化后省略单一值。附图失败保留主卡；主卡图片失败按已有配置回退文本，不读取 raw 补正文。

## 数据与隐私

只发送有界实例／会话／代理名称、cwd basename、匿名引用、结构化状态、时间及公开模型／实际 thinking。名称不从 prompt、问题或回答截取；路径形态名称舍弃。名称本身仍可能包含业务信息。

v2.2.0 起另外发送（全部可选，取不到时省略）：子代理所属主会话名称、会话创建时间、按 HTTP 状态码／`stopReason`／自动重试结果得出的错误类型、上下文占用、自动压缩次数、模型降级的源与备用模型、本次运行用量、Goal 目标与状态、最后一次 todo 提醒时未完成的条目，以及凭据被自动停用时只含 provider 的告警。Goal 目标与 todo 条目是用户为自己的任务写的内容，清洗 URL 与绝对路径后发送；对隐私敏感的场景使用私聊 Endpoint。字段与上限见[公共契约](public-contract.md)。

v2.4.0 起本次运行用量另带估算费用与速度，默认发送、没有开关：

- 费用只读 OMP 自己的估算值（`sessionManager.getUsageStatistics()` 的 `cost`／`subagentCost`，与 OMP 界面 `$… this turn` 同源，按模型目录价格计算），插件不维护价格表，也不读取 CPA 或 Keeper 的价格。主会话通知合计主会话与已关联子代理（task、eval `agent()`、workpool）的费用；关联不完整时整体不发，不发部分合计。目录没有定价的模型费用为 0，不发送。
- 速度来自 OMP 在每条助手消息上记录的 `ttft`、`duration` 与输出 token：首字延迟取中位数，输出速度按首字之后的生成时间计算。首字延迟是客户端测得的时间，含到 CPA 等代理的连接开销；OpenAI Codex 传输优先走 WebSocket，回退 HTTP 前的握手超时也会计入。

主会话收束时，卡片和纯文本还会单列「会话累计：约 $0.38（仅主会话）」。**先升级并重载 AstrBot 服务端，再升级客户端并重启 OMP**，否则旧服务端会拒收带 `signals.usage.sessionCostUsd` 的通知。旧客户端不显示这一行。

- 「本次运行用量」里的费用包含已关联子代理；「会话累计」只看 OMP 记在主会话自身的费用。子代理用量较大时，前者可能比后者高，不能把两项相加。
- 累计值取收束时 `sessionManager.getUsageStatistics()` 的 `cost − subagentCost`。在 OMP 19.8.4 的本地测试中，无论用 `wait` 同步等待任务还是让后台任务完成后自动续跑，主会话 `cost` 都计入了辅助请求，但不含子代理会话自身的费用，`subagentCost` 均为 0。若 OMP 将子代理费用并入 `cost` 并单列 `subagentCost`，则扣除该项。恢复会话时沿用 OMP 保留的累计值，不从通知历史补算。
- 不足一美分显示 `<$0.01`。统计缺失、口径不明或数值无效时省略；估算取决于模型定价与用量记录，不代表实际扣款。自定义模板可读取 `event.session_cost_usd`，详见[公共契约](public-contract.md#信封与隐私)。

`ask` 待处理提醒兼容 OMP 18.18.3 之前的 `questions[]` 参数与 OMP ≥ 18.18.3 的 HTML 表单 `{ html }`（调用宿主对应版本的表单解析模块）：发送最多 4 道带名字段的题干、最多 8 个去重选项标签、唯一预选项的推荐标记，以及多选题的 `multi: true`（旧参数 `questions[].multi === true`，HTML 表单的 checkbox 组与 `<select multiple>` 且选项多于一个）；单选题省略 `multi`。表单说明段落、表格、图片、隐藏／未命名字段、默认值、占位文字、选项 `value`、自动 “Other” 与用户回答均不发送。启用带 `multi: true` 的新客户端前必须先升级 AstrBot 服务端。

不发送回复正文、完整路径、原始 ID、上述明确允许的字段之外的工具参数、计划正文、原始错误、凭据身份（邮箱、账号、组织、凭据行 ID）和原始对象。提醒内容不写入通知日志。OMP Sender 只记录固定失败分类，不保留异常正文与 traceback。V1 继续接收，但标准化不再透出旧完整路径、raw 元数据或原始 ID；`error`／`aborted` 纠正，普通 `stop` 缺最终证据时为 `unknown`。

## 本地验证与层级

在仓库根目录执行：

```bash
bun test integrations/omp integrations/opencode
bun test --tsconfig-override tmp/omp-types/tsconfig.json integrations/omp  # 本地已提取 OMP >= 18.18.3 包时运行 HTML 表单测试
# 指定隔离测试用的 OMP 二进制；Windows 上路径之间使用分号
OMP_COMPAT_BINARIES="/path/to/omp-18.18.3:/path/to/omp-19.3.0" bun test integrations/omp/compat.test.ts
./tmp/omp-types/node_modules/.bin/tsc -p tmp/omp-types/tsconfig.json       # 本地类型检查（tmp/ 不入库）
uv run pytest -q
uv run ruff check .
uv run python scripts/smoke_omp_hook.py
```

smoke 在已有 `tmp/` 下创建临时 HOME、脚本与 Registry，退出清除。它按 `package.json#omp.extensions` 解析客户端包入口，经真实回环 HTTP、真实 Endpoint 鉴权、Adapter、策略、文本及 Sender，到内存消息接收器；不是线上 AstrBot。`--package <测试ZIP提取的integrations/omp>` 可验证打包副本，不默认使用真实部署文件。

本地行为回归、HTTP、原生 OMP 和线上投递必须分别留证，详见[验收记录](omp-v2-acceptance.md)。历史 2026-10-22 的 293 项 Bun／1226 项 Python 和旧 ZIP smoke 仅属于 V1 维护基线，不证明 V2。

---

## 排障

### URL 拼接错误

确认 Base URL 已包含部署所需的基础路径，组合时只追加聊天返回的 Endpoint Path，避免重复或遗漏 `/webhook`，并检查多余斜杠。

### Token 或鉴权失败

Token 必须放在独立环境变量中。轮换后旧 Token 立即失效；不要从 Registry、日志或历史聊天中恢复旧明文。

### 私聊默认关闭

私聊 Endpoint 可以完成鉴权，但 `enable_private_notifications=false` 时返回 HTTP 200 `skipped`。确认平台规则与风险后再由管理员显式开启。

### 网络或 timeout

确认受控目标网络和 TLS，timeout 配置范围为 100–30000ms。最多 3 次有界尝试，超时属于结果未知，不能推断服务端未发送；重放结果也不证明送达。

### payload 变更

新版必须使用 V2 独立事件名与整数 version 2；错误版本、未知字段、超限结构拒绝。V1 调用不自动升级，具体兼容值与状态纠错见公共契约。

### 只有本次运行费用，没有会话累计

「会话累计」从 Webhook Notifier v2.10.0 起由发送端上报。旧扩展也能显示会话开始时间、已持续时长和本次费用，不能据此判断扩展已经更新。

1. 先升级并重载 AstrBot 插件，再在**运行该会话的机器**上更新 OMP 扩展。用 [marketplace](#通过-omp-marketplace-安装推荐) 安装的，依次执行 `/marketplace update astrbot-webhook-notifier` 和 `/marketplace upgrade omp-webhook-notifier@astrbot-webhook-notifier`。手动安装的替换整个扩展目录，不要再装第二份。
2. 等当前任务结束，退出旧 OMP 进程。在原项目目录运行 `omp --resume`，选回原会话。只同步文件或执行 `/reload-plugins` 不会替换已加载的扩展。无需重建 Endpoint 或新建会话。
3. 查看下一条主会话运行结果，已发出的卡片不会更新。若使用自定义模板，请检查是否展示 `event.session_cost_usd`。OMP 没有提供可靠的正数累计值时，内置卡片也会省略这一行，不会把本次费用当成累计值。

### Hook 或 OMP 升级

升级本仓库 Hook 或 OMP 后，重新核对环境变量、Hook 加载目录、payload 和日志行为。文件同步成功不证明 OMP 生命周期兼容，也不证明 AstrBot 已投递。

---

## 兼容性与责任边界

- OMP 原生负责事件 producer 和扩展绑定；Hook 不改造上游调度。
- 本仓库维护源负责 V2 白名单、观察状态、匿名关联和有界 HTTP 投递。
- Webhook Notifier 负责鉴权、V1/V2 解析、规范策略、共用渲染和 AstrBot 投递。
- 各层验收独立；未验证原生或线上场景不得记为通过。
- 主通知汇总已加载实例的观察时间线；正常子代理完成不逐条发送，异常／需处理不因此静默。多个根实例仅在 parent 身份与快照证据唯一时关联；无法证明时明确不完整。段、后台等待和交互各保留原义，不代表完整调度或纯人工等待；字段与上限见[公共契约](public-contract.md#多代理与交互观察时间线)。
- OMP 原生 API 后续变化仍需独立验证；历史社区源码链接用于来源追溯，不是自动更新源。

---

## 本地开发同步

`scripts/sync_omp_hook.py` 是 macOS 开发工具，不属于 AstrBot 运行插件，不进入插件 ZIP。它用 Python 标准库把客户端包目录单向复制到 OMP 扩展目录，不执行客户端、不推送、不重启 OMP；默认不操作 Git，安装时加 `--git-commit` 才会在版本号变化时提交（见[版本变更自动提交](#版本变更自动提交)）。复制的副本不引用源路径，仓库所在外置盘未挂载时 OMP 仍按最后一次同步的版本加载。

### 前提与首次安装

- 使用主硬盘上的 Python 3.10 或更新版本，不通过外置仓库的 `.venv` 启动安装命令；解释器的真实路径位于 `/Volumes/` 时安装会拒绝。
- 源目录必须存在且含 `package.json`；同步的是源目录第一层的普通文件，跳过隐藏文件、子目录和 `*.test.ts`，与插件 ZIP 的打包规则一致。最多 64 个文件、合计 4 MiB。
- 目标是扩展目录下的包目录（如 `~/.omp/agent/extensions/webhook-notifier`），父目录必须存在，目录名不能以 `.` 开头；源、目标及其路径组件不能是符号链接，两端不能相同或互相包含。
- 首次安装时，目标应不存在或与源的同步文件集完全相同。已有不同内容返回 `initial_target_conflict`，不覆盖；先人工核对并移到自动发现目录之外。
- 同步器不处理旧入口。从单文件 Hook 切换时，先按[从单文件 Hook 迁移](#从单文件-hook-迁移)移走 `hooks/post/` 中的旧文件。

在插件仓库根目录执行：

```bash
python3 scripts/sync_omp_hook.py install \
  --source "$PWD/integrations/omp" \
  --target "$HOME/.omp/agent/extensions/webhook-notifier"
python3 scripts/sync_omp_hook.py sync
python3 scripts/sync_omp_hook.py start
python3 scripts/sync_omp_hook.py status
```

`install` 只安装，不启动或立即复制。首次 `sync` 确认部署结果后再 `start`；后台启动也会自行完成首次稳定观察与同步。

### 管理与数据归属

默认实例为 `default`。源码入口或主硬盘运行副本均可管理同一实例：

```bash
SYNC="$HOME/Library/Application Support/WebhookNotifier/omp-hook-sync/default/sync_omp_hook.py"
python3 "$SYNC" status
python3 "$SYNC" stop
python3 "$SYNC" start
python3 "$SYNC" sync
python3 "$SYNC" sync --overwrite-target
python3 "$SYNC" uninstall
```

| 动作 | 行为 |
| --- | --- |
| `install` | 安装／更新主硬盘运行副本和 LaunchAgent；更新前先 `stop`，同一实例不能改绑源或目标。旧的单文件绑定需先 `uninstall` 并移走实例目录中的 `config.json`／`state.json` 后再安装 |
| `start` | 启用并加载用户级 LaunchAgent；登录会话中运行，意外退出由 launchd 重启 |
| `stop` | 禁用并卸载任务，保留部署文件；再次 `start` 才恢复后台同步 |
| `status` | 输出是否安装、是否已加载、最后同步时间／摘要、冲突标记和当前两端内容是否一致；成功查询退出 0，即使同步处于冲突状态 |
| `sync` | 立即尝试同步；需要稳定观察时等待 2 秒，未完成或存在冲突时退出 2 |
| `sync --overwrite-target` | 显式处理冲突；现存目标先备份，再以稳定源覆盖，目标已删除时不伪造备份 |
| `uninstall` | 停止任务，删除 plist 和运行脚本；保留目标、配置、状态和备份，不清理用户文件 |

运行目录为 `~/Library/Application Support/WebhookNotifier/omp-hook-sync/<实例>/`，包含 `config.json`、`state.json`、运行脚本和锁文件；冲突备份位于其中的 `backups/<时间戳>-<随机串>/`，是冲突时目标目录的完整副本。正文不进入状态文件，状态只记录路径、摘要、时间和固定状态码；备份本身包含目标原文，应按本机私密资料保管，工具不自动清理备份。

默认 LaunchAgent 为 `~/Library/LaunchAgents/io.github.asterleedsguild0.webhook-notifier.omp-hook-sync.plist`。`--instance <小写字母数字连字符名称>` 放在子命令之前，可创建隔离验收实例；非默认实例在 LaunchAgent label 后追加实例名。不要让多个实例管理同一目标。

更新同步器本身需停止后，从插件仓库重新运行相同绑定的 `install`，再 `start`。它不会自行更新运行脚本。卸载后配置与冲突标记仍保留，相同绑定重新安装不会清除冲突；卸载后如需重新安装，应使用仓库脚本入口。

### 版本变更自动提交

目标目录位于 Git 仓库中（例如 `~/.omp` 本身是配置仓库）时，可在 `install` 时加 `--git-commit`：

```bash
python3 scripts/sync_omp_hook.py install \
  --source "$PWD/integrations/omp" \
  --target "$HOME/.omp/agent/extensions/webhook-notifier" \
  --git-commit
```

- 只有同步后 `package.json` 的 `version` 与部署前不同时才提交；版本号不变的同步只更新文件，不提交。
- 只提交目标目录：`git add -A` 限定在目标目录，再以 `git commit --only` 提交，仓库中其他已暂存内容保持暂存，不进入该提交。不推送。
- 提交信息格式固定为 `config🔧: <目标目录名> update <旧版本> -> <新版本>`；首次部署（目标原先没有版本号）为 `config🔧: <目标目录名> install <新版本>`。
- 目标不在 Git 仓库、被 `.gitignore` 忽略、Git 失败或没有可提交内容时，部署照常完成，结果以固定状态码记入 `state.json` 的 `commit_status`（`committed`、`commit_not_repository`、`commit_target_ignored`、`commit_nothing`、`commit_failed`），`status` 可查看。
- 该选项保存在实例 `config.json` 中；重新 `install` 时不带 `--git-commit` 即关闭。

### 同步与故障语义

- 每 2 秒读取一次包目录；相邻两次整包摘要一致才复制，因此通常在稳定保存后约 2–4 秒同步。连续保存、原子保存或分支切换都会重新核对内容，不依赖旧 inode。
- 先在目标同级的隐藏暂存目录写好完整包，再以两次 rename 换入并删除旧目录；OMP 自动发现跳过隐藏条目，不会加载暂存目录。部署文件权限为 `0600`，内容不变时不重写目标。新增或删除模块时整包替换，不残留旧模块。
- 源缺失、外置盘断开、源目录为空或缺少 `package.json` 时，保留最后部署副本；恢复有效源后自动继续。该稳定观察不是 TypeScript 编译或功能验证，保存的开发版本仍可能不可用。
- 目标目录内容与上次成功部署摘要不同（修改、增删文件）或目标被删除时，锁存 `target_conflict`，即使进程重启或后来内容偶然一致也不会自动恢复。检查后显式使用 `sync --overwrite-target`；源不可用时不会强行覆盖。
- 源／目标为符号链接、含非普通文件、超限或发生 I/O 错误时，不继续写目标，状态显示固定错误码；状态损坏时不猜测基线。
- 单实例锁阻止重复后台进程；同步操作锁协调后台检查和手动同步。工具在替换前再次检查两端，但不与外部编辑器共享锁，不能保证消除检查与替换间极短的竞争窗口。不要同时编辑部署副本和开发源。
- 替换目标后、写状态前若进程崩溃，下次会保守识别为目标冲突，需要人工核对恢复，不静默重新建立基线。
- `loaded=true` 表示 launchd 已加载任务，不是 OMP 已加载新客户端的证明；后台故障时还应检查该 label 的 `launchctl print`。文件同步不保证当前 OMP Session 热更新，应新开 OMP 进程验收。

### 验收范围

2026-10-22 已完成 26 项同步器回归、全仓 1226 项 Python 测试及 Ruff 检查。真实 macOS 用户级 LaunchAgent 使用外置盘临时源和主硬盘临时目标，验证了自动同步、原子保存、重复进程拒绝、崩溃重启、冲突跨重启保留、备份覆盖、源消失恢复、停止、单次同步和卸载保留数据。临时服务、plist 与实例文件已清理，原 `onebot.ts` 内容未改变。

2026-10-22 已完成本机真实入口切换：旧 `onebot.ts` 移至默认实例的 `backups/onebot-before-cutover-20261022.ts.bak`，SHA-256 与切换前一致；新入口为 `~/.omp/agent/hooks/post/webhook-notifier.ts`，是权限 `0600` 的普通文件，与外置盘维护源内容一致。默认 LaunchAgent 已启动，检查时进程运行且状态为 `in_sync`、无冲突；OMP 配置仓库的忽略规则已放行新文件。

该验收只覆盖部署文件、备份及同步服务，不证明当前 OMP Session 已重新加载 Hook。

2026-10-25 已把本机默认实例迁移到包目录同步：旧单文件入口与旧绑定状态移入实例 `backups/20261025-v2.1.0-file-binding/`，新目标 `~/.omp/agent/extensions/webhook-notifier/` 与 v2.2.0 Release 资产中的客户端包逐字节一致，LaunchAgent 已启动、状态 `in_sync`。包目录同步器的回归（30 项）与隔离实测（源缺失、目标被独立修改、外置盘未挂载）见 [验收记录](omp-v2-acceptance.md#32omp-客户端改为-extension-包)。OMP 原生加载、线上投递、登录重启恢复和物理磁盘拔插未执行；此前源消失恢复使用临时路径操作模拟。

---

## 相关链接

- [端到端部署教程](end-to-end-setup.md)
- [项目 README](../README.md)
- [安全与运维指南](security-and-operations.md)
- [仓库维护的 OMP 客户端包](../integrations/omp/)
- [OMP 官方 Extension Loading 文档](https://github.com/can1357/oh-my-pi/blob/main/docs/extension-loading.md)
- [OMP 官方 Hooks 文档](https://github.com/can1357/oh-my-pi/blob/main/docs/hooks.md)
