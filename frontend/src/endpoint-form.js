import { recipient, recipientLabel } from './recipient'
import { copyField } from './endpoint-controls'
import { accessGuide } from './endpoint-access'

const $ = id => document.getElementById(`ep-${id}`)

function textNode(tag, value, cls = '') {
  const node = document.createElement(tag)
  node.className = cls
  node.textContent = value
  return node
}

export function endpointEditor({ providers, label, sessions, request, copyText }) {
  const editor = $('editor'), form = $('form'), issued = $('issued')
  const instance = $('instance'), protocol = $('protocol'), find = $('find'), targets = $('targets')
  let source, choices, selected, adapter, generation = 0

  function error(message) {
    $('problem').textContent = message
    if (message) $('problem').scrollIntoView({ block: 'nearest' })
  }

  function select(item) {
    selected = item
    $('submit').disabled = !item
    const note = item?.kind === 'private' && !choices.private_enabled ? ' · 私聊通知已关闭，开启后才能投递。' : ''
    $('selection').textContent = item ? `${source ? '新目标' : '已选择'}：${recipientLabel(item)}${note}` : ''
  }

  function filter() {
    select(null)
    const query = find.value.trim().toLowerCase()
    const rows = []
    for (const item of choices.sessions) {
      if (item.key === source?.targets[0].key || !recipientLabel(item).toLowerCase().includes(query)) continue
      const row = document.createElement('label')
      const radio = document.createElement('input')
      radio.type = 'radio'
      radio.name = 'destination'
      radio.onchange = () => select(item)
      row.append(radio, recipient(item))
      rows.push(row)
    }
    targets.replaceChildren(...rows)
    if (!rows.length) targets.append(textNode('p', query ? '没有匹配的会话。' : '暂无可选会话。'))
    targets.scrollTop = 0
  }

  function setProvider() {
    $('ignore-field').hidden = protocol.value !== 'github'
    $('theme-field').hidden = protocol.value !== 'omp' && !(protocol.value === 'github' && adapter === 'aiocqhttp')
  }

  async function load(bot) {
    const current = ++generation
    select(null)
    error('')
    find.value = ''
    find.disabled = true
    targets.textContent = '正在读取会话…'
    $('guidance').textContent = ''
    try {
      const result = await sessions(bot)
      if (current !== generation || !editor.open) return
      if (source) describeSource(source)
      instance.replaceChildren(...result.bots.map(b => new Option(`${b.id} · ${b.adapter === 'aiocqhttp' ? 'OneBot' : 'QQ 官方'}`, b.id)))
      instance.value = result.bot
      if (!result.bot) {
        targets.textContent = '请先在 AstrBot 启用 QQ 官方 WebSocket 或 OneBot 实例。'
        return
      }
      adapter = result.bots.find(b => b.id === result.bot).adapter
      if (source?.github_adapter && source.github_adapter !== adapter) {
        targets.textContent = 'Bot 适配器已变更。请恢复原适配器后再迁移 GitHub 入口。'
        return
      }
      choices = result
      if (source) {
        const old = source.targets[0]
        const profile = result.sessions.find(item => item.key === old.key)
        if (profile) describeSource({ ...source, targets: [{ ...profile, alias: old.alias }] })
      }
      const previous = protocol.value || (adapter === 'aiocqhttp' ? 'omp' : 'github')
      protocol.replaceChildren(...Object.entries(providers).map(([id, title]) => new Option(title, id)))
      if ([...protocol.options].some(o => o.value === previous)) protocol.value = previous
      setProvider()
      find.disabled = false
      $('guidance').textContent = adapter === 'qq_official'
        ? '找不到会话？请在目标私聊或普通群里唤醒此 Bot，等它回复后刷新会话。不支持频道和频道私信。'
        : '找不到会话？请在目标私聊或群聊里唤醒此 Bot，再刷新会话。'
      filter()
    } catch (e) {
      if (current !== generation) return
      targets.replaceChildren()
      error(e.message || '会话加载失败，请刷新会话。')
    }
  }

  function describeSource(row) {
    $('source').textContent = row
      ? `原目标：${label(row)}。更换接收会话后清除原目标的投递历史，URL 和凭据不变。${row.move_pending ? '保存后取消待验证的迁移申请。' : ''}`
      : '由 Dashboard 管理，接收人不会获得管理权限。'
  }

  function show(row) {
    form.reset()
    source = row
    $('editor-title').textContent = row ? `迁移目标 · ${row.name}` : '新建 Endpoint'
    $('submit').textContent = row ? '保存迁移' : '创建入口'
    $('target-label').textContent = row ? '选择新目标' : '接收会话'
    $('fields').hidden = instance.disabled = protocol.disabled = Boolean(row)
    describeSource(row)
    protocol.replaceChildren()
    instance.replaceChildren()
    setProvider()
    editor.showModal()
    load(row?.bot)
  }

  instance.onchange = () => load(instance.value)
  protocol.onchange = setProvider
  find.oninput = filter
  $('load-sessions').onclick = () => load(source?.bot || instance.value || undefined)
  $('cancel').onclick = () => editor.close()
  editor.oncancel = event => { if (form.inert) event.preventDefault() }
  editor.onclose = () => {
    generation++
    choices = selected = source = null
    targets.replaceChildren()
    form.reset()
  }
  form.onsubmit = async event => {
    event.preventDefault()
    if (!selected || form.inert) return
    error('')
    form.inert = true
    try {
      if (source) {
        await request('move', { path: source.path, revision: source.revision, value: selected.key }, '接收目标已更新，原 URL 和凭据不变', selected)
      } else {
        const params = { bot: instance.value, provider: protocol.value, name: $('name').value.trim(), target: selected.key }
        if (!$('theme-field').hidden) params.theme = $('theme').value
        if (protocol.value === 'github') {
          params.github_adapter = adapter
          params.ignored = $('logins').value.split(/[\s,，]+/).filter(Boolean)
        }
        await request('create', params, '', selected)
      }
    } finally {
      form.inert = false
    }
  }

  function dismiss() {
    issued.replaceChildren()
    issued.close()
  }
  issued.oncancel = dismiss
  window.addEventListener('pagehide', dismiss)

  function reveal(row, credential, action, data) {
    const title = textNode('h2', action === 'create' ? 'Endpoint 已创建' : '凭据已轮换')
    title.id = 'ep-issued-title'
    issued.append(title, textNode('p', label(row)))
    if (!data.listening) issued.append(textNode('p', 'HTTP 服务未启动，请检查监听端口和插件日志。', 'ep-danger'))
    else if (!data.configured) issued.append(textNode('p', '当前为本地监听地址，外部系统通常无法直接访问。', 'ep-warning'))
    issued.append(copyField('完整 Webhook URL', row.url, copyText),
      copyField(row.provider === 'github' ? 'Webhook Secret' : 'Bearer Token', credential, copyText),
      textNode('p', '凭据只显示这一次。关闭后无法查看，遗失请轮换。', 'ep-warning'),
      accessGuide(row, data.configured, copyText))
    const done = textNode('button', '关闭', 'button button-primary')
    done.onclick = dismiss
    issued.append(done)
    issued.showModal()
  }

  return { show, reveal, error, close: () => editor.close(), get open() { return editor.open } }
}
