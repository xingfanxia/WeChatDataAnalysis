// Fork: HTTP helpers for the local-edits overlay (`/api/local-edits/...`).
// See lib/chat/local-editing.js for what these edits are and are not.
//
// Errors are rethrown as Error(detail.message) with `.code` (e.g.
// `financial_record`, `not_editable`) and `.status`, mirroring how
// composables/useApi.js surfaces backend `detail` objects.

const trimBase = (apiBase) => String(apiBase || '/api').trim().replace(/\/+$/, '') || '/api'

const readDetail = (error) => {
  if (!error || typeof error !== 'object') return undefined
  if (error.data && typeof error.data === 'object' && 'detail' in error.data) return error.data.detail
  if ('detail' in error) return error.detail
  const body = error.response?._data
  if (body && typeof body === 'object' && 'detail' in body) return body.detail
  return undefined
}

export const localEditErrorCode = (error) => {
  const detail = readDetail(error)
  if (detail && typeof detail === 'object' && detail.code) return String(detail.code).trim()
  return String(error?.code || '').trim()
}

export const localEditErrorMessage = (error, fallback = '本地修改失败') => {
  const detail = readDetail(error)
  if (typeof detail === 'string' && detail.trim()) return detail.trim()
  if (detail && typeof detail === 'object') {
    const message = String(detail.message || '').trim()
    if (message) return message
  }
  const status = Number(error?.statusCode || error?.status || error?.response?.status || 0)
  if (status) return `${fallback}（${status}）`
  const own = String(error?.message || '').trim()
  return own && !/^\[?(GET|POST)\b/i.test(own) ? own : fallback
}

const toLocalEditError = (error, fallback) => {
  if (error?.name === 'AbortError') return error
  const wrapped = new Error(localEditErrorMessage(error, fallback))
  wrapped.code = localEditErrorCode(error)
  wrapped.status = Number(error?.statusCode || error?.status || error?.response?.status || 0)
  wrapped.detail = readDetail(error)
  wrapped.cause = error
  return wrapped
}

const defaultFetcher = (url, options) => {
  const fetcher = globalThis.$fetch
  if (typeof fetcher !== 'function') throw new Error('$fetch is not available')
  return fetcher(url, options)
}

const withAccount = (account, body) => {
  const value = String(account || '').trim()
  return value ? { account: value, ...body } : { ...body }
}

export const createLocalEditsApi = ({ apiBase = '/api', fetcher = defaultFetcher } = {}) => {
  const base = trimBase(apiBase)

  const post = async (path, body, fallback) => {
    try {
      return await fetcher(`${base}/local-edits/${path}`, { method: 'POST', body })
    } catch (error) {
      throw toLocalEditError(error, fallback)
    }
  }

  const list = async ({ account, username, includeUndone = false } = {}) => {
    const query = new URLSearchParams()
    if (String(account || '').trim()) query.set('account', String(account).trim())
    if (String(username || '').trim()) query.set('username', String(username).trim())
    query.set('include_undone', includeUndone ? '1' : '0')
    try {
      return await fetcher(`${base}/local-edits?${query.toString()}`, { method: 'GET' })
    } catch (error) {
      throw toLocalEditError(error, '读取本地修改失败')
    }
  }

  return {
    list,
    edit: ({ account, username, messageId, content }) =>
      post('edit', withAccount(account, { username, messageId, content }), '修改失败'),
    hide: ({ account, username, messageId }) =>
      post('hide', withAccount(account, { username, messageId }), '隐藏失败'),
    restore: ({ account, username, messageId }) =>
      post('restore', withAccount(account, { username, messageId }), '恢复失败'),
    note: ({ account, username, messageId, note }) =>
      post('note', withAccount(account, { username, messageId, note }), '保存备注失败'),
    add: ({ account, username, content, createTime, isSent, senderUsername }) => {
      const body = withAccount(account, { username, content, createTime: Number(createTime), isSent: !!isSent })
      const sender = String(senderUsername || '').trim()
      if (!isSent && sender) body.senderUsername = sender
      return post('add', body, '补录失败')
    },
    undo: ({ account, opId }) =>
      post('undo', withAccount(account, { opId }), '撤销失败'),
    resetMessage: ({ account, username, messageId }) =>
      post('reset-message', withAccount(account, { username, messageId }), '重置失败'),
    resetChat: ({ account, username }) =>
      post('reset-chat', withAccount(account, { username }), '重置会话失败')
  }
}
