// Citation tags written by the assistant: [[msg:<session username>|<message id>]]
// (same format as agent_api.registry.MESSAGE_REF_RE on the backend).

export const MESSAGE_REF_PATTERN = /\[\[msg:([^|\]\s]+)\|([^\]\s]+)\]\]/g

export const citationKey = (session, id) => `${session}|${id}`

// Index citations from the backend list ({index, session, id, snippet}).
export const indexCitations = (items) => {
  const map = new Map()
  for (const item of Array.isArray(items) ? items : []) {
    if (!item?.session || !item?.id) continue
    map.set(citationKey(item.session, item.id), item)
  }
  return map
}

// Order of first use in a text; matches the backend's numbering.
export const citationOrder = (text) => {
  const order = new Map()
  for (const match of String(text || '').matchAll(MESSAGE_REF_PATTERN)) {
    const key = citationKey(match[1], match[2])
    if (!order.has(key)) order.set(key, order.size + 1)
  }
  return order
}

// While streaming, hide a tag that has started but not closed yet.
export const stripOpenTag = (text) => {
  const value = String(text || '')
  const start = value.lastIndexOf('[[')
  if (start === -1) return value
  if (value.indexOf(']]', start) !== -1) return value
  return value.length - start <= 240 ? value.slice(0, start) : value
}

// Route to the chat page positioned at a message.
export const chatLocation = (session, id) => ({
  path: `/chat/${encodeURIComponent(String(session || ''))}`,
  query: { msg: String(id || '') }
})
