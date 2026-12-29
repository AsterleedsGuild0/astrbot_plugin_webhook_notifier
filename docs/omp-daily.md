# OMP 用量日报

日报统计每台设备上 OMP 已索引的请求，不累加聊天里的运行通知。短任务、跨午夜的任务和子代理都按各条消息的时间归入对应的自然日。只用普通通知的用户不用改配置，启动 OMP 也不会自动运行采集命令。

内置日报卡片跟随入口的浅色或深色主题。上方显示报告日用量和相对前一天的变化，下方展示七日趋势。多台设备共用入口时会列出各自用量。只有七天数据齐全且已结算时才显示七日均值和排名。费用是估算值，不代表实际扣款。图片渲染失败时，启用文本降级的入口会收到文字日报。

## 先在一台设备上试跑

用平时运行 OMP 的账号，在插件仓库根目录执行下面的命令。需要 Bun（示例使用 1.3.14）和本机 OMP 的 `~/.omp/stats.db`。也可以单独复制 `integrations/omp/daily.ts` 到设备上运行。

```bash
export OMP_SESSION_WEBHOOK_DAILY=1
export OMP_SESSION_WEBHOOK_INSTANCE=Mac
export OMP_SESSION_WEBHOOK_DAILY_TIMEZONE=Asia/Shanghai
bun integrations/omp/daily.ts --dry-run
```

`--dry-run` 不需要入口凭据，也不向入口提交数据。它在本机打印将要发送的 JSON，包括设备名、时区、采样时间 `observedAt`、最近一条已索引消息的时间 `latestAt` 和每天的汇总。两个时间戳以 UTC 表示，日期按指定时区划分。试跑输出含用量，分享前请脱敏。

- `OMP_SESSION_WEBHOOK_DAILY` 必须明确设为 `1`。只设变量不会启动定时任务。
- `OMP_SESSION_WEBHOOK_INSTANCE` 是日报识别设备的依据。用 1–32 个汉字、英文字母、数字或 `._-`，不要写路径、账号或密钥。同一入口下每台设备取不同的固定名字。重名会互相覆盖，改名会被当作新设备。不要把同一份同步的统计库用两个名字重复上报。
- `OMP_SESSION_WEBHOOK_DAILY_TIMEZONE` 默认 `Asia/Shanghai`，应与服务端 `display_timezone` 一致。不要用设备的本地时区猜测日期。

### 索引是否够新？

默认只读本机统计库。`latestAt` 是消息时间，不是同步成功时间；长时间没有请求也会让这个时间显得很早。如果刚跑完的请求还没入库，可以显式刷新后再试：

```bash
bun integrations/omp/daily.ts --refresh --dry-run
```

`--refresh` 会在本机执行 `omp stats --json`。这一步由 OMP 读取会话、更新统计索引，即使搭配 `--dry-run` 也会写本机索引。命令输出直接丢弃，不作为上报内容。请确保 `PATH` 指向可信的 OMP；刷新失败或超过两分钟时停止，不用旧数据或零值代替。即使刷新成功，日报仍只代表已入库的部分。

## 上报到同一个 OMP 入口

使用已有的 `omp` 入口；没有时，按[接入步骤](end-to-end-setup.md)私聊 Bot 创建，例如 `whn token new private demo --provider omp`。在每台设备的受控环境里注入[普通客户端使用的 URL、Token 和可选超时](client-integration.md#环境变量)：`OMP_SESSION_WEBHOOK_URL`、`OMP_SESSION_WEBHOOK_TOKEN`、`OMP_SESSION_WEBHOOK_TIMEOUT_MS`。不要把 Token 拼到 URL、命令行或定时任务里。推荐使用 HTTPS。

```bash
bun integrations/omp/daily.ts
```

看到 `omp.daily_usage: stored` 表示服务端已接收快照，并不表示 Bot 已推送消息。每次上报会重算今天和之前七天，有记录才提交该日。同一设备同一天以新快照覆盖旧值，不累加。离线后重跑即可补报窗口内的日期，超过窗口的日期不会自动补齐。

每天的请求数包含错误请求；Token 按 `total_tokens` 求和。费用按 OMP 的美元估算值求和，不是实际账单。当天有未定价请求时，费用为未知，不能当成免费。普通通知的降噪规则不影响这些统计。上报正文不含会话内容、项目路径或凭据，Token 只用于请求头鉴权。

## 采集和推送分开定时

**设备负责上报。** 例如在每台设备上用 `crontab -e` 添加下面一行，每小时第 10 分钟上报一次。把 Bun 和脚本换成实际绝对路径。示例中的环境文件由当前用户维护，仅自己可读写（权限 `600`），内容为上面各变量的 `export` 语句，不要提交到仓库。

```cron
10 * * * * . "$HOME/.config/omp-daily.env" && /absolute/path/to/bun /absolute/path/to/daily.ts
```

如果设备没有其他索引同步任务，可在命令末尾加 `--refresh`，并在环境文件中设置包含 `omp` 的 `PATH`。休眠或关机期间不会采集。希望早上看到完整的昨日用量，应让每台设备在统计时区午夜之后、推送之前至少成功上报一次。

**服务端负责推送。** 在插件配置中把 `omp_daily_time` 设为 `HH:MM`（默认 `09:00`），按 `display_timezone` 推送昨天的日报。设为空字符串只关闭定时推送，不会停掉设备上的采集。入口所有者也可以私聊创建该入口的原 Bot 查询，把 `demo` 换成入口名：

```text
whn daily demo
whn daily demo today
whn daily demo yesterday
```

前两条查今天，最后一条查昨天。查询只读取已收到的快照，不会唤醒设备。缺报不等于零用量；查看变化和趋势时，先核对统计日期、设备和数据时效。

每个入口同一时区最多记录 16 台设备。设备名单按报告日及前六天内的记录确定，从未上报的设备无法识别。插件在采集和推送时清理 30 天以前的汇总。更名、轮换凭据保留统计，迁移目标后按新目标重新统计。

推送时间过后，插件重载或收到补报时也会检查昨天的日报。每个入口每天只尝试发送一次，晚到的数据可私聊查询，不会再发一份。暂停入口会暂停推送，不会停止采集。若只想私聊查用量，请把 `omp_daily_time` 留空。

## 停用和排错

要停止上报，移除设备定时任务并取消 `OMP_SESSION_WEBHOOK_DAILY`。如果还要停止推送，将服务端 `omp_daily_time` 清空。无需卸载普通通知扩展。

| 提示 | 排查方法 |
| --- | --- |
| `daily_disabled`、`device_invalid`、`timezone_invalid` | 检查定时任务实际加载的开关、设备名和时区，而不是交互式终端里的变量。 |
| `stats_unavailable`、`no_indexed_data` | 检查运行账号、主目录、统计库权限和 OMP 版本。前者表示无法读取有效汇总，后者表示八天内没有已索引记录；两者都不提交。 |
| `refresh_failed` | 检查定时任务的 `PATH` 和 OMP 是否能正常同步。不要将完整统计输出贴到聊天或 Issue。 |
| `configuration_invalid`、`http_…` | 检查 URL、Token、入口类型和状态、时区及服务端版本。使用最终地址，采集器不跟随重定向。 |
| `transport_unknown`、`not_stored` | 没有拿到明确的入库确认。检查网络、超时和服务端日志，再重新上报；不要公开完整 URL 或凭据。 |
