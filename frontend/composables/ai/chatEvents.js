// Apply one SSE event from /api/ai/chat to the pending assistant message.
export const applyChatEvent = (pending, event) => {
  switch (event?.type) {
    case 'status':
      pending.statusText = event.text || ''
      break
    case 'text':
      pending.content += event.delta || ''
      break
    case 'note':
      pending.activity.push({ kind: 'note', text: event.text || '' })
      pending.content = ''
      break
    case 'tool_start':
      pending.activity.push({ kind: 'tool', id: event.id, name: event.name, label: event.label, detail: event.detail, running: true })
      pending.statusText = `${event.label || '调用工具'}…`
      break
    case 'tool_end': {
      const item = [...pending.activity].reverse().find((entry) => entry.kind === 'tool' && entry.running && entry.id === event.id)
      const record = { kind: 'tool', id: event.id, name: event.name, label: event.label, detail: event.detail, ok: !!event.ok, refs: event.refs || 0, error: event.error || '', ms: event.ms, running: false }
      if (item) Object.assign(item, record)
      else pending.activity.push(record)
      pending.statusText = '正在整理结果…'
      break
    }
    case 'citations':
      pending.citations = Array.isArray(event.items) ? event.items : []
      pending.meta = { ...(pending.meta || {}), dropped_citations: event.dropped || 0 }
      break
    case 'final':
      pending.content = event.answer || ''
      break
    case 'error':
      pending.error = event.message || '出错了'
      break
    default:
      break
  }
  return pending
}
