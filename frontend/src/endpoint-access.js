import { copyField, element } from './endpoint-controls'

const githubEvents = [
  'Pushes（默认分支）', 'Issues', 'Issue comments', 'Pull requests',
  'Pull request reviews', 'Pull request review comments', 'Pull request review threads',
  'Releases', 'Workflow runs（失败和恢复）', 'Discussions', 'Discussion comments',
  'Branch or tag creation', 'Branch or tag deletion', 'Commit comments',
]

function shell(value) {
  return `'${value.replaceAll("'", "'\\''")}'`
}

function env(prefix, url) {
  return `export ${prefix}_URL=${shell(url)}\nexport ${prefix}_TOKEN='<BEARER_TOKEN>'`
}

function examples(provider, url) {
  switch (provider) {
    case 'github':
      return [
        '在仓库 Settings → Webhooks → Add webhook 填写以下设置。Secret 取自创建或轮换时单独显示的 Webhook Secret，不是 GitHub 访问令牌。',
        ['Webhook 设置', `Payload URL: ${url}\nContent type: application/json\nSecret: <WEBHOOK_SECRET>\nSSL verification: Enable SSL verification\nActive: 勾选`],
        '选择 Let me select individual events，只勾选需要的事件。',
        ['支持的事件', githubEvents.join('\n')],
        '保存后在 Recent Deliveries 检查 ping，并在接收会话查看「已连通」通知。',
      ]
    case 'omp':
      return [
        ['首次安装 · 终端', 'omp plugin marketplace add AsterleedsGuild0/astrbot_plugin_webhook_notifier\nomp plugin install omp-webhook-notifier@astrbot-webhook-notifier'],
        ['启动环境 · sh', env('OMP_SESSION_WEBHOOK', url)],
        '完整退出 OMP，从设置了变量的终端重新启动。用符合此入口通知策略的任务验证。',
      ]
    case 'opencode':
      return [
        '从插件仓库复制 integrations/opencode/webhook-notifier.ts，放到 opencode.jsonc 同级目录。将下面的条目合并到 plugin 数组，不要覆盖其他插件。',
        ['opencode.jsonc', JSON.stringify({ plugin: [['./webhook-notifier.ts', {
          url: '{env:OPENCODE_WEBHOOK_URL}', token: '{env:OPENCODE_WEBHOOK_TOKEN}', timeoutMs: 15000,
        }]] }, null, 2)],
        ['启动环境 · sh', env('OPENCODE_WEBHOOK', url)],
        '完全退出 OpenCode，从设置了变量的环境重新启动，完成一次任务后核对接收会话。',
      ]
    case 'markdown': {
      const payload = JSON.stringify({ event: 'markdown.message', title: '接入测试', markdown: '**Webhook** 已连通。' })
      return [
        '两种示例任选一种。运行一次就会向绑定的会话发送一条测试消息。',
        ['curl · sh', `WHN_TOKEN='<BEARER_TOKEN>'
curl --fail-with-body --silent --show-error --globoff \\
  -H "Authorization: Bearer $WHN_TOKEN" \\
  -H 'Content-Type: application/json' \\
  --data-binary ${shell(payload)} \\
  ${shell(url)}`],
        ['Python 3', `import json
from urllib.request import Request, urlopen

url = ${JSON.stringify(url)}
token = '<BEARER_TOKEN>'
body = ${payload}
request = Request(url, json.dumps(body).encode(), {
    'Content-Type': 'application/json',
})
request.add_unredirected_header('Authorization', 'Bearer ' + token)
with urlopen(request, timeout=30) as response:
    print(json.load(response))`],
        '返回 skipped 表示已跳过，请到「投递历史」查看原因。',
      ]
    }
  }
}

export function accessGuide({ provider, url }, configured, copyText) {
  const guide = element('details', 'ep-guide', element('summary', '', '接入示例'))
  guide.ontoggle = () => {
    if (!guide.open || guide.childElementCount > 1) return
    if (!configured) guide.append(element('p', 'ep-warning',
      '当前为本地监听地址。跨机接入请在插件配置 server.public_base_url 填写含基础路径的可访问地址，重载插件后重新复制。'))
    if (provider !== 'github') guide.append(element('p', '',
      '将 <BEARER_TOKEN> 换成单独保存的凭据，不含 Bearer 前缀。勿把填写后的命令或文件发到群里或提交到仓库。'))
    for (const line of examples(provider, url)) {
      guide.append(typeof line === 'string' ? element('p', '', line) : copyField(line[0], line[1], copyText, true))
    }
  }
  return guide
}
