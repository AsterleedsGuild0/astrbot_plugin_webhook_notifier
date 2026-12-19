const kinds = { group: '群聊', private: '私聊', other: '会话' }
const failedImages = new Set()

export function refreshAvatars() {
  failedImages.clear()
}

function groupTitle(item) {
  return [item.name, `群号 ${item.group_number}`].filter(Boolean).join(' · ')
}

export function recipientLabel(item) {
  const title = item.group_number ? groupTitle(item) : item.name
  return [item.alias, title, `${kinds[item.kind]} ${item.id}`].filter(Boolean).join(' · ')
}

export function avatar(item) {
  const frame = document.createElement('span')
  frame.className = 'ep-avatar'
  frame.setAttribute('aria-hidden', 'true')
  frame.innerHTML = '<svg viewBox="0 0 24 24"><path /></svg>'
  const svg = frame.firstElementChild
  const path = svg.firstElementChild
  path.setAttribute('d', item.kind === 'group'
    ? 'M2 20v-1a6 6 0 0 1 12 0v1M11.5 7.5a3.5 3.5 0 1 1-7 0 3.5 3.5 0 1 1 7 0M15 4a3.5 3.5 0 0 1 0 7m2 3a5 5 0 0 1 5 5v1'
    : 'M4 21a8 8 0 0 1 16 0M16 7a4 4 0 1 1-8 0 4 4 0 1 1 8 0')
  if (item.avatar && !failedImages.has(item.avatar)) {
    const img = new Image(32, 32)
    img.alt = ''
    img.loading = 'lazy'
    img.decoding = 'async'
    img.referrerPolicy = 'no-referrer'
    img.onerror = () => {
      failedImages.add(item.avatar)
      img.remove()
    }
    img.onload = () => svg.remove()
    img.src = item.avatar
    frame.append(img)
  }
  return frame
}

export function recipient(item) {
  const root = document.createElement('span')
  root.className = 'ep-recipient'
  const identity = document.createElement('span')
  const primary = document.createElement('strong')
  const title = item.group_number ? groupTitle(item) : item.name
  primary.textContent = title || `${kinds[item.kind]} ${item.id}`
  const secondary = document.createElement('small')
  secondary.textContent = [item.alias, title && `${kinds[item.kind]} ${item.id}`].filter(Boolean).join(' · ')
  identity.append(primary)
  if (secondary.textContent) identity.append(secondary)
  root.append(avatar(item), identity)
  return root
}
