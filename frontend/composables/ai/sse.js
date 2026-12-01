// Incremental parser for a text/event-stream body read via fetch().
// feed() takes decoded text chunks in any split; onEvent receives parsed JSON
// payloads (the backend always sends JSON in `data:`; comments are ignored).

export const createSseParser = (onEvent) => {
  let buffer = ''
  let eventName = ''
  let dataLines = []

  const dispatch = () => {
    if (!dataLines.length) {
      eventName = ''
      return
    }
    const raw = dataLines.join('\n')
    const name = eventName
    eventName = ''
    dataLines = []
    let payload
    try {
      payload = JSON.parse(raw)
    } catch {
      return
    }
    if (payload && typeof payload === 'object' && !payload.type && name) payload.type = name
    onEvent(payload)
  }

  const handleLine = (line) => {
    if (line === '') {
      dispatch()
      return
    }
    if (line.startsWith(':')) return
    const colon = line.indexOf(':')
    const field = colon === -1 ? line : line.slice(0, colon)
    let value = colon === -1 ? '' : line.slice(colon + 1)
    if (value.startsWith(' ')) value = value.slice(1)
    if (field === 'event') eventName = value
    else if (field === 'data') dataLines.push(value)
  }

  return {
    feed(chunk) {
      buffer += String(chunk || '')
      let index
      while ((index = buffer.search(/\r\n|\n|\r/)) !== -1) {
        const line = buffer.slice(0, index)
        const newline = buffer.slice(index).startsWith('\r\n') ? 2 : 1
        buffer = buffer.slice(index + newline)
        handleLine(line)
      }
    },
    end() {
      if (buffer) handleLine(buffer)
      buffer = ''
      dispatch()
    }
  }
}
