// HTTP client for /api/ai. JSON helpers plus a streaming chat call that reads
// the SSE body through fetch() (POST bodies are not possible with EventSource).

import { createSseParser } from './sse'

const errorMessage = async (response) => {
  try {
    const data = await response.json()
    const detail = data?.detail
    if (typeof detail === 'string' && detail.trim()) return detail.trim()
    if (detail && typeof detail === 'object' && detail.message) return String(detail.message)
  } catch {}
  if (response.status === 403) return '没有权限访问 AI 助手接口（只对本机界面开放）。'
  return `请求失败（HTTP ${response.status}）`
}

export const createAiApi = (baseURL, fetchImpl = (...args) => globalThis.fetch(...args)) => {
  const base = String(baseURL || '/api').replace(/\/+$/, '')

  const request = async (path, { method = 'GET', body, signal } = {}) => {
    let response
    try {
      response = await fetchImpl(`${base}${path}`, {
        method,
        signal,
        headers: body !== undefined ? { 'Content-Type': 'application/json' } : undefined,
        body: body !== undefined ? JSON.stringify(body) : undefined
      })
    } catch (error) {
      if (error?.name === 'AbortError') throw error
      throw new Error('无法连接到本机后端，请确认应用正在运行。')
    }
    if (!response.ok) {
      const error = new Error(await errorMessage(response))
      error.status = response.status
      throw error
    }
    return await response.json()
  }

  const streamChat = async (body, { onEvent, signal } = {}) => {
    let response
    try {
      response = await fetchImpl(`${base}/ai/chat`, {
        method: 'POST',
        signal,
        headers: { 'Content-Type': 'application/json', Accept: 'text/event-stream' },
        body: JSON.stringify(body)
      })
    } catch (error) {
      if (error?.name === 'AbortError') throw error
      throw new Error('无法连接到本机后端，请确认应用正在运行。')
    }
    if (!response.ok) {
      const error = new Error(await errorMessage(response))
      error.status = response.status
      throw error
    }
    const parser = createSseParser((event) => onEvent?.(event))
    const reader = response.body.getReader()
    const decoder = new TextDecoder()
    for (;;) {
      const { value, done } = await reader.read()
      if (done) break
      parser.feed(decoder.decode(value, { stream: true }))
    }
    parser.feed(decoder.decode())
    parser.end()
  }

  const qs = (params) => {
    const query = new URLSearchParams()
    for (const [key, value] of Object.entries(params || {})) {
      if (value !== undefined && value !== null && value !== '') query.set(key, String(value))
    }
    const text = query.toString()
    return text ? `?${text}` : ''
  }

  return {
    request,
    streamChat,
    status: () => request('/ai/status'),
    tools: () => request('/ai/tools'),
    settings: () => request('/ai/settings'),
    createProvider: (body) => request('/ai/settings/providers', { method: 'POST', body }),
    updateProvider: (id, body) => request(`/ai/settings/providers/${encodeURIComponent(id)}`, { method: 'PUT', body }),
    deleteProvider: (id) => request(`/ai/settings/providers/${encodeURIComponent(id)}`, { method: 'DELETE' }),
    setDefaultProvider: (id) => request('/ai/settings/default', { method: 'PUT', body: { provider_id: id } }),
    setShareFileText: (enabled) => request('/ai/settings/share-file-text', { method: 'PUT', body: { enabled: !!enabled } }),
    testProvider: (id, model) => request(`/ai/settings/providers/${encodeURIComponent(id)}/test`, { method: 'POST', body: { model } }),
    fetchModels: (id) => request(`/ai/settings/providers/${encodeURIComponent(id)}/models`, { method: 'POST' }),
    conversations: (q) => request(`/ai/conversations${qs({ q })}`),
    conversation: (id) => request(`/ai/conversations/${encodeURIComponent(id)}`),
    renameConversation: (id, title) => request(`/ai/conversations/${encodeURIComponent(id)}`, { method: 'PATCH', body: { title } }),
    deleteConversation: (id) => request(`/ai/conversations/${encodeURIComponent(id)}`, { method: 'DELETE' }),
    cancelRun: (runId) => request(`/ai/runs/${encodeURIComponent(runId)}/cancel`, { method: 'POST' }),
    tasks: () => request('/ai/tasks'),
    createTask: (body) => request('/ai/tasks', { method: 'POST', body }),
    updateTask: (id, body) => request(`/ai/tasks/${encodeURIComponent(id)}`, { method: 'PATCH', body }),
    deleteTask: (id) => request(`/ai/tasks/${encodeURIComponent(id)}`, { method: 'DELETE' }),
    runTask: (id) => request(`/ai/tasks/${encodeURIComponent(id)}/run`, { method: 'POST' }),
    taskRuns: (id) => request(`/ai/tasks/${encodeURIComponent(id)}/runs`),
    taskRun: (runId) => request(`/ai/task-runs/${encodeURIComponent(runId)}`),
    sessions: (account) => request(`/chat/sessions${qs({ account, limit: 400 })}`),
    messageAround: (account, username, anchorId) =>
      request(`/chat/messages/around${qs({ account, username, anchor_id: anchorId, before: 0, after: 0 })}`)
  }
}
