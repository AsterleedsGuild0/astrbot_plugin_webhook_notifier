import { button, element } from './endpoint-controls'
import { recipientLabel, avatar } from './recipient'

const date = new Intl.DateTimeFormat('zh-CN', { dateStyle: 'short', timeStyle: 'short' })

function account(user) {
  return element('div', 'ep-recipient', avatar(user), element('span', '',
    element('strong', '', user.login), element('small', '', `GitHub ID ${user.id}`)))
}

function openMappings(row, target, post, hideEndpoints) {
  const onebot = row.github_adapter === 'aiocqhttp'
  const field = onebot ? 'member_qq' : 'member_openid'
  const identifier = id => onebot ? `QQ ${id}` : `OpenID ${id}`
  const scope = element('strong', '', `${row.bot} · ${recipientLabel(target)}`)
  const title = element('h2', '', 'GitHub 用户映射')
  const message = element('p', '')
  message.setAttribute('role', 'status')
  const list = element('div', 'ep-mappings')
  const form = element('form', 'ep-mapping-editor')
  const content = element('div', 'ep-form-content',
    scope,
    element('p', '', '此 Bot 在本群的所有 GitHub 入口共用映射。评论中提到该账号时，Bot 会在群里 @ 对应成员。'),
    list, form, message)
  const close = button('关闭', () => dialog.close(), 'button button-secondary')
  const dialog = element('dialog', 'ep-dialog ep-mapping-dialog', element('header', '', title), content, element('footer', '', close))
  dialog.setAttribute('aria-label', title.textContent)
  dialog.onclose = () => dialog.remove()
  document.getElementById('endpoint-page').append(dialog)
  dialog.showModal()
  let state

  async function call(action, params = {}) {
    content.inert = true
    message.className = ''
    message.textContent = action === 'mention_lookup' ? '正在核对 GitHub 账号…' : '正在更新映射…'
    try {
      const result = await post({ action, path: row.path, revision: row.revision, target: target.key, ...params })
      if (!dialog.open) return
      message.textContent = ''
      return result
    } catch (error) {
      if (!dialog.open) return
      const status = error.status ?? error.statusCode
      if (status === 403 || error.message.includes('Dashboard 管理员')) {
        dialog.close()
        hideEndpoints('请使用 AstrBot Dashboard 管理员账号重新登录。')
        return
      }
      message.className = 'ep-danger'
      message.textContent = status === 409 ? '映射或入口已变更，请关闭窗口并刷新列表后重试。' : error.message
      message.scrollIntoView({ block: 'nearest' })
    } finally {
      content.inert = false
    }
  }

  async function refresh(action = 'mention_list', params) {
    const result = await call(action, params)
    if (!result) return
    state = result
    if (onebot) scope.textContent = `${row.bot} · Bot QQ ${state.bot_qq} · ${recipientLabel(target)}`
    const members = new Map(state.members.map(item => [item[field], item.name]))
    list.replaceChildren()
    for (const mapping of state.mappings) {
      const name = members.get(mapping[field])
      const edit = button('修改', () => editMapping(mapping))
      const remove = button('移除', () => refresh('mention_delete', { id: mapping.id, mapping_revision: state.mapping_revision }), 'ep-danger')
      list.append(element('div', 'ep-mapping', element('div', '', account(mapping),
        element('small', '', `群成员：${name ? name + ' · ' : ''}${identifier(mapping[field])}`)), edit, remove))
    }
    if (!state.mappings.length) list.append(element('p', '', '本群尚未添加映射。'))
    editMapping()
    if (action !== 'mention_list') message.textContent = action === 'mention_delete' ? '映射已移除。' : '映射已保存。'
  }

  function editMapping(previous) {
    message.textContent = ''
    let user = previous
    const login = element('input', '')
    login.type = 'text'
    login.autocomplete = 'off'
    login.required = true
    login.placeholder = 'GitHub 用户名，不含 @'
    login.setAttribute('aria-label', 'GitHub 用户名')
    login.value = previous?.login ?? ''
    const verified = element('div', 'ep-verified')
    const lookup = button('核对账号', async () => {
      if (!login.reportValidity()) return
      const result = await call('mention_lookup', { login: login.value.trim() })
      if (!result) return
      user = result.user
      login.value = user.login
      update()
    }, 'button button-secondary')
    const select = element('select', '')
    select.required = true
    select.setAttribute('aria-label', '群成员')
    function populate(members, selected) {
      select.replaceChildren(new Option('选择与 Bot 互动过的成员', ''))
      for (const item of members) {
        const id = item[field]
        const label = item.name && !onebot ? `${item.name} · ${id.slice(-8)}`
          : [identifier(id), item.name].filter(Boolean).join(' · ')
        select.add(new Option(label, id))
      }
      select.value = selected
      if (select.selectedIndex < 0) select.selectedIndex = 0
    }
    populate(state.members, previous?.[field] ?? '')
    const reload = button('刷新成员', async () => {
      const latest = await call('mention_list')
      if (!latest) return
      if (latest.mapping_revision !== state.mapping_revision) {
        message.className = 'ep-danger'
        message.textContent = 'Bot 账号或映射已变更，请关闭窗口并重新打开。'
        return
      }
      state.members = latest.members
      populate(state.members, select.value)
      update()
      message.textContent = `已刷新，共 ${state.members.length} 名成员。`
    })
    const member = element('small', '', '')
    const submit = element('button', 'button button-primary', previous ? '保存修改' : '添加映射')
    submit.type = 'submit'
    const actions = element('div', 'ep-buttons')
    if (previous) actions.append(button('取消修改', () => editMapping(), 'button button-secondary'))
    actions.append(submit)
    function update() {
      verified.replaceChildren(...(user ? [account(user)] : []))
      submit.disabled = !user || !select.value
      const selected = state.members[select.selectedIndex - 1]
      member.textContent = selected ? `${identifier(selected[field])} · 最近互动 ${date.format(selected.last_seen * 1000)}` : ''
    }
    form.oninput = () => { message.textContent = '' }
    login.oninput = () => { user = undefined; update() }
    login.onkeydown = event => {
      if (event.key === 'Enter' && !event.isComposing) { event.preventDefault(); lookup.click() }
    }
    select.onchange = update
    form.onsubmit = event => {
      event.preventDefault()
      if (!user || !select.value || content.inert) return
      refresh('mention_save', {
        login: user.login, id: user.id, [field]: select.value, mapping_revision: state.mapping_revision,
        ...(previous && { previous_id: previous.id }),
      })
    }
    form.replaceChildren(element('h3', '', previous ? `修改 ${previous.login} 的映射` : '添加映射'),
      element('div', 'ep-buttons', login, lookup), verified,
      element('div', 'ep-between', element('strong', '', '群成员'), reload),
      select, member, element('p', '', '仅列出与 Bot 互动过的成员，可能包含已退群的人。找不到人？请对方在本群 @ 此 Bot 后刷新。'), actions)
    update()
    if (previous) login.focus()
  }
  refresh()
}

export function mentionsSection(row, post, hideEndpoints) {
  const groups = row.targets.filter(item => item.mentions)
  const section = element('section', '', element('h3', '', 'GitHub 用户映射'),
    element('p', '', '把 GitHub 用户名关联到本群成员，收到提及时用 QQ 原生 @ 提醒。'))
  for (const group of groups) {
    const label = groups.length === 1 ? '管理本群映射' : `管理映射 · ${recipientLabel(group)}`
    section.append(button(label, () => openMappings(row, group, post, hideEndpoints), 'button button-secondary'))
  }
  return section
}
