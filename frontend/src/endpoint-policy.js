import { button, element } from './endpoint-controls'

const names = {
  completed: '成功完成', failed: '失败', action_required: '待处理', aborted: '已中止', unknown: '结果未知',
}
const modes = { focused: '略过成功子任务', all: '包含成功子任务' }
const duration = seconds => seconds ? `成功至少 ${seconds} 秒` : '不限成功时长'

function checkbox(label, checked) {
  const box = element('input', '')
  box.type = 'checkbox'
  box.checked = checked
  return element('label', 'ep-check', box, label)
}

export function policySection({ policy, effective_policy: current }, defaults, save) {
  const custom = Object.keys(policy).length > 0
  const types = current.types.length === Object.keys(names).length ? '全部类型' : current.types.map(key => names[key]).join('、')
  const summary = [types]
  if (current.types.includes('completed')) summary.push(modes[current.notification_mode], duration(current.min_completion_duration_seconds))
  const title = element('h3', '', 'OMP 通知策略', element('small', 'ep-badge', custom ? '自定义' : '继承全局'))
  const toggle = button('调整', () => {
    form.hidden = !form.hidden
    toggle.textContent = form.hidden ? '调整' : '收起'
    toggle.setAttribute('aria-expanded', String(!form.hidden))
  })
  toggle.setAttribute('aria-expanded', 'false')
  const section = element('section', 'ep-policy', element('div', 'ep-between', title, toggle), element('p', '', summary.join(' · ')))
  const inherit = checkbox('沿用全部通知类型', !policy.types)
  const choices = element('div', 'ep-choices')
  const inputs = Object.entries(names).map(([key, name]) => {
    const choice = checkbox(name, current.types.includes(key))
    choices.append(choice)
    const input = choice.firstChild
    input.value = key
    return input
  })
  const mode = element('select', '', new Option(`继承全局（${modes[defaults.notification_mode]}）`, ''),
    ...Object.entries(modes).map(([key, label]) => new Option(label, key)))
  mode.value = policy.notification_mode ?? ''
  const seconds = element('input', '')
  seconds.type = 'number'
  seconds.min = 0
  seconds.max = 3600
  seconds.placeholder = `继承全局（${defaults.min_completion_duration_seconds} 秒）`
  seconds.value = policy.min_completion_duration_seconds ?? ''
  const problem = element('p', 'ep-danger')
  problem.setAttribute('role', 'alert')
  const commit = element('button', 'button button-primary', '保存策略')
  const controls = element('div', 'ep-buttons')
  if (custom) controls.append(button('全部恢复继承', () => save({}), 'button button-secondary'))
  controls.append(commit)
  const form = element('form', 'ep-policy-form', element('fieldset', '',
    element('legend', '', '通知类型'), inherit, choices),
  element('label', '', '成功子任务', mode), element('label', '', '成功任务最短时长（秒）', seconds),
  element('p', '', '留空继承，填 0 不限时长，最多 3600 秒。只对成功任务生效。'), problem, controls)
  form.hidden = true
  function update() {
    const all = inherit.firstChild.checked
    choices.hidden = all
    const empty = !all && !inputs.some(input => input.checked)
    problem.textContent = empty ? '请至少选择一种通知。暂时都不想收，可暂停入口。' : ''
    commit.disabled = empty
  }
  form.onchange = update
  update()
  form.onsubmit = event => {
    event.preventDefault()
    if (commit.disabled) return
    const next = {}
    if (!inherit.firstChild.checked) next.types = inputs.filter(input => input.checked).map(input => input.value)
    if (mode.value) next.notification_mode = mode.value
    if (seconds.value !== '') next.min_completion_duration_seconds = seconds.valueAsNumber
    save(next)
  }
  section.append(form)
  return section
}
