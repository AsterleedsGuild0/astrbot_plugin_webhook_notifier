import './endpoints.css'
import { connectBridge } from './api'
import { endpointEditor } from './endpoint-form'
import { recipient, recipientLabel, refreshAvatars } from './recipient'

const states = { '': '全部', active: '已启用', pending_verification: '待验证', revoked: '已撤销', expired: '已过期' }
const providers = { github: 'GitHub', omp: 'OMP', opencode: 'OpenCode', markdown: 'Markdown' }
const results = {
  none: '暂无记录', queued: '已入队', processing: '处理中', submitted: '已交给 AstrBot',
  accepted: '平台已受理', skipped: '已跳过', uncertain: '未完全确认', failed: '发送失败',
}
const compact = matchMedia('(max-width: 1060px)')
const $ = id => document.getElementById(`ep-${id}`)
const target = row => row.targets.map(recipientLabel).join('、') || (row.status === 'pending_verification' ? '等待群验证' : '未绑定群聊')
const label = row => `${row.bot} / ${row.name} / ${target(row)} / 所有者：${row.owner}`
const result = row => row.delivery?.state ?? 'none'
const timestamp = new Intl.DateTimeFormat('zh-CN', {
  year: 'numeric', month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', second: '2-digit', hourCycle: 'h23',
})

function element(tag, cls, ...children) {
  const node = document.createElement(tag)
  node.className = cls
  node.append(...children)
  return node
}

function button(text, click, cls = '') {
  const node = element('button', cls, text)
  node.type = 'button'
  node.addEventListener('click', click)
  return node
}

function options(select, entries) {
  const current = select.value
  select.replaceChildren(...entries.map(([key, value]) => new Option(value, key)))
  if (entries.some(([key]) => key === current)) select.value = current
}

function outcome(row, full = false) {
  const state = result(row)
  const box = element('span', 'ep-result', element('strong', `ep-${state}`, results[state]))
  if (row.delivery) {
    const date = timestamp.format(new Date(row.delivery.at))
    box.append(element('time', '', full ? date : date.slice(5, -3)))
  }
  return box
}

function copyIcon() {
  const icon = element('span', 'ep-copy')
  icon.setAttribute('aria-hidden', 'true')
  return icon
}

export function mountEndpoints({ copyText, confirmAction, showNotice, setTheme }) {
  const detail = $('detail'), search = $('search'), bot = $('bot'), provider = $('provider'), outcomeFilter = $('outcome')
  const panes = document.querySelector('.ep-panes'), loading = document.querySelector('.ep-loading')
  let data, bridge, selected, busy = false, state = ''
  const editor = endpointEditor({
    providers, label, copyText, request,
    sessions: bot => bridge.apiPost('endpoints', { action: 'sessions', bot }),
  })

  function clearFilters() {
    state = search.value = bot.value = provider.value = outcomeFilter.value = ''
    render()
  }

  async function request(action, params = {}, feedback = '', chosen = null) {
    if (busy) return
    busy = true
    document.getElementById('endpoint-page').inert = true
    try {
      if (!bridge) {
        const connection = await connectBridge()
        bridge = connection.bridge
        bridge.onContext(setTheme)
      }
      const response = await bridge.apiPost('endpoints', { action, ...params })
      const { issued, ...snapshot } = response
      if (action === 'list') refreshAvatars()
      else {
        // Reuse only presentation data, never the old route or owner. Refresh replaces it all.
        const profiles = new Map()
        for (const row of data.endpoints) for (const item of row.targets) profiles.set(item.key, item)
        if (chosen) profiles.set(chosen.key, chosen)
        for (const row of snapshot.endpoints) for (const item of row.targets) {
          const saved = profiles.get(item.key)
          if (saved) Object.assign(item, { name: saved.name, avatar: saved.avatar, group_number: saved.group_number })
        }
      }
      data = snapshot
      loading.hidden = true
      $('base').textContent = data.base_url
      $('base').parentElement.hidden = false
      $('base-label').textContent = data.configured ? 'Base URL' : 'Base URL · 本地监听'
      panes.hidden = false
      const bots = [...new Set(data.endpoints.map(e => e.bot))].sort()
      options(bot, [['', '全部 Bot'], ...bots.map(id => [id, id])])
      const available = [...new Set(data.endpoints.map(e => e.provider))]
      options(provider, [['', 'Provider'], ...available.map(key => [key, providers[key] ?? key])])
      if (action === 'delete') panes.classList.remove('reading')
      if (issued) selected = issued.path
      if (action === 'move') selected = params.path
      if (['create', 'move', 'rename'].includes(action)) clearFilters()
      else render()
      if (issued || action === 'move') {
        editor.close()
        panes.classList.add('reading')
        if (issued) editor.reveal(data.endpoints.find(row => row.path === issued.path), issued.credential, action, data)
        else detail.focus()
      }
      if (feedback) showNotice(feedback)
    } catch (error) {
      if (action === 'list' || error.status === 403 || error.message.includes('Dashboard 管理员')) {
        editor.close()
        panes.hidden = true
        $('rows').replaceChildren()
        $('bots').replaceChildren()
        detail.replaceChildren()
        loading.hidden = false
        loading.replaceChildren(error.message, button('重新载入', () => request('list'), 'button button-secondary'))
      } else if (editor.open) editor.error(error.message)
      else showNotice(error.message, 'error')
    } finally {
      busy = false
      document.getElementById('endpoint-page').inert = false
    }
  }

  function select(row) {
    selected = row.path
    panes.classList.add('reading')
    render()
    if (compact.matches) {
      detail.focus({ preventScroll: true })
      panes.scrollIntoView()
    }
  }

  async function copy(row) {
    const value = row ? row.url : data.base_url
    if (await copyText(value)) return showNotice(row ? `已复制 ${row.bot} / ${row.name} 的完整 URL` : '已复制 Base URL')
    if (row) select(row)
    const code = row ? detail.querySelector('code') : $('base')
    const range = document.createRange()
    range.selectNodeContents(code)
    const selection = window.getSelection()
    selection.removeAllRanges()
    selection.addRange(range)
    showNotice('浏览器限制了剪贴板，请手动复制选中的地址。', 'error')
  }

  function renderRow(row) {
    const sub = element('small', '', providers[row.provider] ?? row.provider)
    if (row.status !== 'active') sub.append(` · ${states[row.status]}`)
    const open = button(element('span', '', element('strong', '', row.name), sub), () => select(row), 'ep-open')
    const route = element('span', 'ep-route', ...row.targets.map(recipient))
    if (!row.targets.length) route.append(element('strong', '', target(row)))
    const owner = row.targets.length && row.targets.every(t => t.kind === 'private' && t.id === row.owner)
      ? '' : ` · 所有者：${row.owner}`
    route.append(element('small', 'ep-owner', `${row.bot}${owner}`))
    open.append(route, outcome(row))
    const item = element('div', 'ep-row', open)
    item.setAttribute('aria-current', String(row.path === selected))
    if (row.url) {
      const copyButton = button(copyIcon(), () => copy(row), 'ep-copy-row')
      copyButton.title = `复制完整 URL：${label(row)}`
      copyButton.setAttribute('aria-label', copyButton.title)
      item.append(copyButton)
    } else item.append(element('span', 'ep-unavailable', '—'))
    return item
  }

  function render() {
    const text = search.value.trim().toLowerCase()
    const matches = data.endpoints.filter(e => (!provider.value || e.provider === provider.value)
      && (!outcomeFilter.value || result(e) === outcomeFilter.value) && label(e).toLowerCase().includes(text))
    const scoped = matches.filter(e => !bot.value || e.bot === bot.value)
    const rows = scoped.filter(e => !state || e.status === state)
    $('count').textContent = `${rows.length} 条`
    $('bots').replaceChildren(element('small', '', 'Bot 实例'), ...Array.from(bot.options, option => {
      const node = button(option.text, () => { bot.value = option.value; render() })
      node.append(element('small', '', String(matches.filter(e => !option.value || option.value === e.bot).length)))
      node.setAttribute('aria-pressed', String(option.selected))
      return node
    }))
    $('tabs').replaceChildren(...Object.entries(states).map(([key, title]) => {
      const count = scoped.filter(e => !key || key === e.status).length
      const node = button(`${title} ${count}`, () => { state = key; render() })
      node.setAttribute('aria-pressed', String(state === key))
      return node
    }))
    const active = rows.find(e => e.path === selected) ?? rows[0]
    if (selected !== active?.path) panes.classList.remove('reading')
    selected = active?.path
    detail.hidden = !active
    if (active) {
      $('rows').replaceChildren(...rows.map(renderRow))
      renderDetail(active)
    } else {
      const empty = element('div', 'ep-empty', data.endpoints.length ? '没有符合条件的 Endpoint。' : '暂无 Endpoint。点击「新建」，选择 Bot 和接收会话。')
      if (data.endpoints.length) empty.append(button('清空筛选', clearFilters, 'button button-secondary'))
      $('rows').replaceChildren(empty)
      detail.replaceChildren()
    }
  }

  function renderDetail(row) {
    const can = action => row.actions.includes(action)
    const update = (action, value, message) => request(action, { path: row.path, revision: row.revision, value }, message)
    const back = button('‹ 返回列表', () => {
      panes.classList.remove('reading')
      $('rows').querySelector('[aria-current=true] .ep-open')?.focus()
    })
    const mobileNav = element('div', 'ep-mobile ep-between', back,
      button('刷新', () => request('list', {}, '已刷新')))
    const title = element('div', 'ep-between', element('h2', '', row.name, element('small', `ep-badge ep-${row.status}`, states[row.status])))
    const header = element('section', '', title,
      element('p', '', `${row.bot} · ${providers[row.provider] ?? row.provider} · 所有者：${row.owner}`),
      ...row.targets.map(recipient))
    detail.replaceChildren(mobileNav, header)
    if (can('rename')) title.append(button('改名', () => {
      const field = element('input', '')
      field.value = row.name
      field.required = true
      field.setAttribute('aria-label', '新名称')
      const form = element('form', '', field, element('button', 'button button-primary', '保存'), button('取消', () => renderDetail(row)))
      form.onsubmit = e => { e.preventDefault(); update('rename', field.value, '名称已保存，原地址不变') }
      title.replaceChildren(form)
      field.select()
    }))
    if (row.url) {
      const control = button('复制', () => copy(row))
      control.prepend(copyIcon())
      header.append(element('h3', '', '完整 Webhook URL'), element('div', 'ep-url', element('code', '', row.url), control))
      if (!data.configured) header.append(element('p', 'ep-warning', '当前为本地监听地址，外部系统通常无法直接访问。'))
      if (row.credential_unclaimed) header.append(element('p', 'ep-warning',
        `尚未领取凭据，请所有者私聊原 Bot 执行 whn token rotate ${row.name}`))
    } else header.append(element('p', '', row.status === 'pending_verification' ? '群验证通过后才能使用此入口。' : '原地址已失效，名称仍被占用。'))
    const delivery = element('section', '', element('h3', '', '最近一次投递'), outcome(row, true))
    const hint = { accepted: '平台受理不代表收件人已收到通知。', submitted: 'AstrBot 已接手发送，尚无平台回执。', queued: '等待后台处理，尚无发送结果。', none: '本次插件运行期间，当前目标暂无投递记录。' }
    const reason = row.delivery?.reason || hint[result(row)]
    if (reason) delivery.append(element('p', '', reason))
    detail.append(delivery)
    if (row.ignored) {
      const list = element('section', '', element('h3', '', `GitHub 忽略名单 · ${row.ignored.length}`),
        element('p', '', '只影响当前 Endpoint。新增用户名将解析为数字 ID，账号改名后仍有效。'))
      if (can('add')) {
        const field = element('input', '')
        field.placeholder = '不含 @，也可填 id:数字'
        field.required = true
        field.id = 'ep-login'
        const caption = element('label', '', 'GitHub 用户名 (login)')
        caption.htmlFor = field.id
        const form = element('form', '', field, element('button', 'button button-primary', '添加'))
        form.onsubmit = e => { e.preventDefault(); update('add', field.value.trim(), '忽略名单已保存') }
        list.append(caption, form)
      }
      for (const account of row.ignored) {
        const entry = element('div', 'ep-ignore', account.login || '仅数字 ID', element('code', '', account.id ? `ID ${account.id}` : '旧用户名规则'))
        if (can('remove')) entry.append(button('移除', () => update('remove', account.id ? `id:${account.id}` : `login:${account.login}`, '已移除忽略规则'), 'ep-danger'))
        list.append(entry)
      }
      detail.append(list)
    }
    if (row.theme) {
      const themes = element('div', 'ep-buttons')
      for (const [key, name] of [['light', '浅色'], ['dark', '深色']]) {
        const choice = button(name, () => update('theme', key, '卡片主题已保存'), 'button button-secondary')
        choice.disabled = !can('theme')
        choice.setAttribute('aria-pressed', String(row.theme === key))
        themes.append(choice)
      }
      detail.append(element('section', '', element('h3', '', 'OMP 卡片主题'), themes))
    }
    const manage = element('div', 'ep-buttons')
    if (can('move')) manage.append(button('迁移目标', () => editor.show(row), 'button button-secondary'))
    if (can('rotate')) manage.append(button('轮换凭据', async () => {
      const kind = row.provider === 'github' ? 'Webhook Secret' : 'Bearer Token'
      const pending = row.move_pending ? '待验证的迁移申请也会取消。' : ''
      if (await confirmAction({ title: `轮换 ${kind}？`, confirmLabel: '确认轮换', danger: true,
        message: `${label(row)}。旧凭据立即失效，URL 和接收目标不变。${pending}新凭据只显示一次，请及时更新发送端。` })) {
        await update('rotate')
      }
    }, 'button button-secondary'))
    if (manage.childElementCount) header.append(manage)
    const actions = element('div', 'ep-buttons')
    for (const action of ['revoke', 'delete']) {
      if (!can(action)) continue
      const remove = action === 'delete'
      const verb = remove ? '永久删除' : '撤销入口'
      const impact = remove ? '记录将永久删除，名称立即释放。原地址和凭据失效，无法恢复。' : '原地址和凭据将停用，无法恢复。记录和名称保留。'
      actions.append(button(verb, async () => {
        if (await confirmAction({ title: `${verb}？`, message: `${label(row)}。${impact}`, confirmLabel: verb, danger: true })) {
          await update(action, '', remove ? '已永久删除并释放名称' : '入口已撤销，记录和名称保留')
        }
      }, `button button-secondary ${remove ? 'ep-danger' : ''}`))
    }
    detail.append(element('section', '', element('h3', '', '入口操作'),
      element('p', '', '撤销后停用入口，保留记录并占用名称。永久删除会释放名称，无法恢复。'), actions))
  }

  $('copy-base').append(copyIcon())
  $('copy-base').onclick = () => copy()
  $('refresh').onclick = () => request('list', {}, '已刷新')
  $('create').onclick = () => editor.show()
  options(outcomeFilter, [['', '投递结果'], ...Object.entries(results)])
  for (const control of [search, bot, provider, outcomeFilter]) control.oninput = render
  request('list')
}
