# 把个人 GitHub 收件箱通知发到 QQ

在自己的电脑或可信主机上运行 `client.py`。不需要在对方仓库安装 Webhook，也不要创建 `github` Provider。客户端只读 GitHub.com，向现有 `markdown` Endpoint 发送「讨论有更新」、仓库名、标题和网页链接。

## 先选一个接收目标

**推荐本人私聊。** 私仓名、标题和链接会经过 AstrBot、QQ，以及可能的日志和渲染服务。建议管理员设置 `render_mode=text`，便于直接打开链接；图片模式只用可信 T2I，图片内链接可能无法点击。不要把私仓信息交给公共渲染服务。

### 本人私聊（推荐）

1. 请管理员确认平台允许主动私聊，评估风控和额度后开启 `enable_private_notifications`（默认关闭）并重载。用本人 QQ 与目标 Bot 建立好友关系或在官方 Bot 单聊（C2C，不是频道私信）允许主动消息。参见[平台限制](../../docs/platform-delivery-policy.md)。
2. 在该私聊发送 `/whn token new private inbox --provider markdown`（按实际唤醒词调整）。只用这次新建的专用入口。从管理员提供的 HTTPS Base URL 和原样复制的 Endpoint Path 拼出完整地址，如 `https://example.invalid/webhook/u/<UUID>`；独立消息中的 `whn_` Token 仅用于该入口。
3. 把完整地址设为 `WHN_PRIVATE_URL`。不要把这个入口迁到群里。

### 管理员指定的可信通知群（可选）

只有账号本人确认**所有群成员都可以看到该账号参与的讨论信息**时，才选择群。客户端不按仓库筛选，今后参与的新仓库也在范围内。即使成员无权打开私仓链接，仍可看到仓库名、标题和讨论编号，也能保存或转发消息。无法确认时请用私聊。

请 Dashboard 管理员在[Endpoint 管理](../../README.md#在插件页管理-endpoint)中新建专用 `markdown` 入口，明确选择一个允许主动消息的普通 QQ 群，核对 Bot 和群标识。用安全渠道把完整 HTTPS 地址和 Bearer Token 交给账号本人，不要发到群里。仅发群无需开启私聊主动通知。客户端不查询群列表、不自动选群，也不会在私聊失败时改发群。

### 核对绑定

启动前按[Markdown 快速开始](../../README.md#3-用脚本发送-markdown-消息)用无敏感内容的消息确认只有预期会话收到。客户端只向一个入口的 `default` 目标发送；**私聊和群的别名都可能是 `default`**，HTTP 接口和环境变量名不能证明实际收件人。迁移保留 URL 和 Token，误配会泄露标题。变更目标或群成员范围前先停客户端，重新核对授权。绑定不确定时请管理员撤销入口；本人创建的私聊入口也可在原 Bot 私聊执行 `/whn token revoke inbox`。撤销后原名仍被占用，重建时换新名称，更新地址和 Token。

## 在个人侧运行

用 Python 3.10+，在本目录执行（Bash）：

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install 'aiohttp>=3.9,<4'
unset WHN_TRUSTED_GROUP_URL
export WHN_PRIVATE_URL='https://example.invalid/webhook/u/<UUID>'
read -rsp 'Markdown Bearer Token: ' WHN_TOKEN; echo
read -rsp 'GitHub classic PAT: ' WHN_GITHUB_PAT; echo
export WHN_TOKEN WHN_GITHUB_PAT
python client.py
```

如已确认使用可信通知群，把上面设置地址的两行替换为 `unset WHN_PRIVATE_URL` 和 `export WHN_TRUSTED_GROUP_URL='https://example.invalid/webhook/u/<群入口 UUID>'`，配套使用群入口 Token。两个地址都填或都不填，客户端会拒绝启动。

在 GitHub **Settings → Developer settings → Personal access tokens → Tokens (classic)** 创建有期限的 `ghp_` PAT，只勾 `notifications`，不需要 `repo`，不支持 fine-grained PAT。该权限本身允许管理通知，客户端只发 GET。不把 PAT 交给管理员、Bot 或群成员，也不要写入 Endpoint URL、命令参数或仓库；无人值守时用个人服务管理器安全注入这三个环境变量。退出后可执行 `unset WHN_TOKEN WHN_GITHUB_PAT`。

首次完整同步只建立基线，空收件箱也算完成。以 GitHub 首次完整同步首页的服务器时间为界，因翻页错位而遗漏的旧讨论也不补发；同一秒首次出现的更新可能一并略过。保持进程运行，Ctrl+C 停止。默认 `~/.whn-inbox/state.sqlite3` 保存基线时间、讨论串 ID、更新时间、条件请求和下次轮询时间，不保存标题或凭据。每个账号和目标单独使用一个 `--state /绝对路径/inbox.sqlite3`，同一份状态只运行一个进程。轮换同一账号的凭据时保留状态；丢失状态会重新建立基线，不补发。

## 收到什么

- 按 [Notifications API](https://docs.github.com/en/rest/activity/notifications?apiVersion=2022-11-28#list-notifications-for-the-authenticated-user) 请求 `GET /notifications?participating=true&per_page=50&page=1`，依 [Link 的 next](https://docs.github.com/en/rest/using-the-rest-api/using-pagination-in-the-rest-api) 翻页。默认只看未读、本人参与或被提及的通知。不标已读、不移到 Done、不抓评论。只发能从 `subject.url` 构造网页地址的 Issue 和 PR，排除 CI。`reason` 是订阅原因，不能据此判断本次是谁回复、提及或执行了什么操作。
- 至少间隔 60 秒，遵守 `X-Poll-Interval`；完整处理后把首页 `Last-Modified` 原样用于下一次首页的 `If-Modified-Since`，304 不发送。按讨论串 ID 和 `updated_at` 去重。停机期间仍在 API 结果中的新更新可以提醒；多次回复可能合并，轮询前已读、分页期间列表变化或 GitHub 未返回的更新可能漏掉，不保证实时。
- GitHub 分页未完整读完时不发送、不推进基线或条件请求。配额耗尽时停止翻页，等 `X-RateLimit-Reset` 过后重新扫描。其他 403 或 429 按[二级限流](https://docs.github.com/en/rest/using-the-rest-api/rate-limits-for-the-rest-api#exceeding-the-rate-limit)处理，依次至少等 1、2、4、8、16 分钟。连续第六次失败后停止，保留至少 30 分钟的等待时间，请核对权限和配额后重启。完整读取成功或收到 304 后清除退避计数。
- GitHub 和 Markdown 入口返回的 `Retry-After` 都会延长等待时间，以最长的限制为准，重启不会提前重试。Markdown 入口返回 429 时整批暂停，已处理的讨论不会重发。
- HTTP 200 仍要看业务结果。`ok` 且 `delivered=true` 只代表服务端报告送达；策略跳过、幂等重放和部分失败不会自动补发。检查目标绑定、私聊开关、主动消息授权和配额。单条投递超时或内容被拒不会阻塞其他讨论；入口鉴权错误、重定向或限流会中止这一批。HTTP 或网络失败不会推进本轮条件请求，后续轮询仍看到该更新时复用相同消息 ID；核对 401 的对应凭据和 403 的权限或限流。远端幂等缓存有限，发送成功后响应丢失或本地落盘前崩溃仍可能重复。

## 验证

仓库根目录运行 `uv run --frozen python -m pytest -q integrations/github_inbox/test_client.py`。测试使用本地 HTTP 回环、合成 GitHub 通知和记录发送结果的 QQ 替身，不代表真实收件。真实验收需另获授权：基线完成后，由另一账号分别在 Issue 或 PR 中提及本人、更新本人已参与的另一讨论；核对本人私聊中的两条通知和各自网页链接，并检查 GitHub 未读状态。
