# OMP 用量日报

日报统计每台设备上 OMP 已索引的请求，不累加聊天里的运行通知。短任务、跨午夜的任务和子代理都按各条消息的时间归入对应的自然日。只用普通通知的用户不用改配置，启动 OMP 也不会自动运行采集命令。

内置日报卡片跟随入口的浅色或深色主题。上方显示报告日用量和相对前一天的变化，下方展示七日趋势。多台设备共用入口时会列出各自用量。只有七天数据齐全且已结算时才显示七日均值和排名。费用是估算值，不代表实际扣款。图片渲染失败时，启用文本降级的入口会收到文字日报。

## 开启扩展上报

使用 v2.12.0 或更新的服务端，安装[含自动上报功能的 OMP 扩展](client-integration.md)。如果原来用 v2.12.0 的独立脚本，请先更新整个扩展目录并移除旧的 cron 或 LaunchAgent。无需更换入口或凭据。

在启动 OMP 的环境中确认 `bun` 和 `omp` 都在 `PATH` 中，保留原有 Webhook URL 和 Token，再设置：

```bash
export OMP_SESSION_WEBHOOK_DAILY=1
export OMP_SESSION_WEBHOOK_INSTANCE=Mac
export OMP_SESSION_WEBHOOK_DAILY_TIMEZONE=Asia/Shanghai
```

重新启动 OMP。每次主会话运行结束后，扩展在后台刷新统计并上报。子代理结束、等待后台工作和中途续跑不重复触发。上次上报还在运行时，后续触发合并为一次补报。上报失败不影响普通通知。

- 每台电脑使用不同的固定设备名，限 1–32 个汉字、英文字母、数字或 `._-`。沿用之前的设备名可延续历史。不要用不同名称重复上报同一份统计库。
- 时区默认 `Asia/Shanghai`，必须与插件的 `display_timezone` 一致。
- **没有运行就没有新快照。** 如果午夜后到推送前没有完成过运行，昨天的用量可能标为未结算。每次上报只包含当天和此前七天内已索引的用量，已发送的日报不重发。

## 可选：在本机检查统计索引

在插件仓库根目录执行 `bun integrations/omp/daily.ts --dry-run`，只读本机统计库并输出每日汇总，不发送请求。`latestAt` 是消息时间，不是同步成功时间。如果刚跑完的请求还没入库，可以像扩展一样先刷新索引：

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

## 设置推送时间

在插件配置中把 `omp_daily_time` 设为 `HH:MM`（默认 `09:00`），按 `display_timezone` 推送昨天的日报。设为空字符串只关闭定时推送，不会停掉设备上的采集。入口所有者也可以私聊创建该入口的原 Bot 查询，把 `demo` 换成入口名：

```text
whn daily demo
whn daily demo today
whn daily demo yesterday
```

前两条查今天，最后一条查昨天。查询只读取已收到的快照，不会唤醒设备。缺报不等于零用量；查看变化和趋势时，先核对统计日期、设备和数据时效。

每个入口同一时区最多记录 16 台设备。设备名单按报告日及前六天内的记录确定，从未上报的设备无法识别。插件在采集和推送时清理 30 天以前的汇总。更名、轮换凭据保留统计，迁移目标后按新目标重新统计。

推送时间过后，插件重载或收到补报时也会检查昨天的日报。每个入口每天只尝试发送一次，晚到的数据可私聊查询，不会再发一份。暂停入口会暂停推送，不会停止采集。若只想私聊查用量，请把 `omp_daily_time` 留空。

## 停用和排错

要停止上报，取消 `OMP_SESSION_WEBHOOK_DAILY` 并重新启动 OMP。如果还要停止推送，将服务端 `omp_daily_time` 清空。无需卸载普通通知扩展。

| 提示 | 排查方法 |
| --- | --- |
| `daily_start_failed`、`daily_report_failed` | 检查 OMP 进程能否找到 Bun 和完整扩展目录。手动运行上面的命令查看具体失败原因。 |
| `daily_disabled`、`daily_device_invalid`、`device_invalid`、`timezone_invalid` | 检查启动 OMP 时的开关、设备名和时区。 |
| `stats_unavailable`、`no_indexed_data` | 检查运行账号、主目录、统计库权限和 OMP 版本。前者表示无法读取有效汇总，后者表示八天内没有已索引记录；两者都不提交。 |
| `refresh_failed` | 检查 OMP 进程的 `PATH` 和统计索引是否能正常同步。不要将完整统计输出贴到聊天或 Issue。 |
| `configuration_invalid`、`http_…` | 检查 URL、Token、入口类型和状态、时区及服务端版本。使用最终地址，采集器不跟随重定向。 |
| `transport_unknown`、`not_stored` | 没有拿到明确的入库确认。检查网络、超时和服务端日志，再重新上报；不要公开完整 URL 或凭据。 |
