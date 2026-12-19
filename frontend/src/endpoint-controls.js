export function element(tag, cls, ...children) {
  const node = document.createElement(tag)
  node.className = cls
  node.append(...children)
  return node
}

export function button(text, click, cls = '') {
  const node = element('button', cls, text)
  node.type = 'button'
  node.addEventListener('click', click)
  return node
}

export function copyField(title, value, copyText, multiline = false) {
  const code = element('code', '', value)
  const copy = button('复制', async () => {
    if (await copyText(code.textContent)) copy.textContent = '已复制'
    else {
      window.getSelection().selectAllChildren(code)
      copy.textContent = '请手动复制'
    }
  })
  copy.setAttribute('aria-label', `复制 ${title}`)
  const heading = element('h3', '', title)
  if (multiline) return element('div', 'ep-snippet', element('div', 'ep-between', heading, copy), code)
  return element('div', 'ep-copy-field', heading, element('div', 'ep-url', code, copy))
}
