// View model for the chat search panel's 按意思找 mode (pure; see
// composables/chat/useChatSemanticSearch.js, components/chat/SemanticSearchPanel.vue
// and GET /api/semantic-search/query).
import { dateToUnixSeconds } from './formatters'

export const SEMANTIC_RESULT_LIMIT = 20

// Error codes from /api/semantic-search/query that mean "not set up yet", not "failed".
export const NOT_READY_CODES = ['model_missing', 'index_missing', 'index_model_mismatch', 'building']

export const SEMANTIC_SETTINGS_HINT = '在「设置 → 语义搜索」里下载模型、构建索引。'

// Query parameters for /api/semantic-search/query from the search panel's filters.
// Returns { params, error }; params is null when nothing should be sent.
export const buildSemanticQuery = ({
  query,
  account,
  scope,
  contactUsername,
  rangeDays,
  startDate,
  endDate,
  sender,
  nowSeconds,
} = {}) => {
  const q = String(query || '').trim()
  if (!q) return { params: null, error: '' }
  const params = { q, mode: 'hybrid', k: SEMANTIC_RESULT_LIMIT }
  if (account) params.account = String(account)

  if (scope === 'conversation') {
    const username = String(contactUsername || '').trim()
    if (!username) return { params: null, error: '请选择一个会话再搜索' }
    params.usernames = username
  }

  const range = String(rangeDays || '')
  if (range === 'custom') {
    const start = dateToUnixSeconds(startDate, false)
    const end = dateToUnixSeconds(endDate, true)
    if (start != null && end != null && start > end) {
      return { params: null, error: '时间范围不合法：开始日期不能晚于结束日期' }
    }
    if (start != null) params.start_time = start
    if (end != null) params.end_time = end
  } else {
    const days = Number(range || 0)
    if (days > 0 && Number.isFinite(days)) {
      const end = Math.floor(Number(nowSeconds ?? Date.now() / 1000))
      params.start_time = Math.max(0, end - Math.floor(days * 24 * 3600))
      params.end_time = end
    }
  }

  const who = String(sender || '').trim()
  if (who) params.sender = who
  return { params, error: '' }
}

const pad = (n) => String(n).padStart(2, '0')

const timeParts = (epochSeconds) => {
  const d = new Date(Number(epochSeconds) * 1000)
  return {
    year: String(d.getFullYear()),
    day: `${pad(d.getMonth() + 1)}-${pad(d.getDate())}`,
    clock: `${pad(d.getHours())}:${pad(d.getMinutes())}`,
  }
}

// "2024-05-01 14:03–14:40", "2024-05-01 23:50 – 05-02 00:20", or with the year on both ends.
export const formatExcerptTime = (firstTime, lastTime) => {
  const first = Number(firstTime || 0)
  if (!first) return ''
  const a = timeParts(first)
  const start = `${a.year}-${a.day} ${a.clock}`
  const last = Number(lastTime || 0)
  if (!last || last <= first) return start
  const b = timeParts(last)
  if (a.year === b.year && a.day === b.day) return b.clock === a.clock ? start : `${start}–${b.clock}`
  if (a.year === b.year) return `${start} – ${b.day} ${b.clock}`
  return `${start} – ${b.year}-${b.day} ${b.clock}`
}

// Indexed lines are written as "发送者: 内容".
export const splitExcerptLine = (text) => {
  const value = String(text ?? '')
  const at = value.indexOf(': ')
  if (at > 0 && at <= 40) return { sender: value.slice(0, at), body: value.slice(at + 2) }
  return { sender: '', body: value }
}

const MATCH_LABELS = { semantic: '意思', keyword: '关键词' }

export const describeMatch = (matchedBy) => {
  const list = Array.isArray(matchedBy) ? matchedBy : []
  return list.map((m) => MATCH_LABELS[m]).filter(Boolean).join(' + ')
}

export const toExcerptCards = (response) => {
  const results = Array.isArray(response?.results) ? response.results : []
  return results.map((r, index) => {
    const snippet = Array.isArray(r?.snippet) ? r.snippet.map((line) => String(line ?? '')) : []
    const citeAt = Number.isInteger(r?.citationLine) && r.citationLine >= 0 && r.citationLine < snippet.length
      ? r.citationLine
      : -1
    const username = String(r?.username || '')
    const citationMessageId = String(r?.citationMessageId || '')
    return {
      key: r?.chunkId != null ? String(r.chunkId) : `${username}:${index}`,
      username,
      chatName: String(r?.chatName || username),
      isGroup: !!r?.isGroup,
      timeText: formatExcerptTime(r?.firstTime, r?.lastTime),
      matchLabel: describeMatch(r?.matchedBy),
      lines: snippet.map((text, i) => ({ ...splitExcerptLine(text), cited: i === citeAt })),
      truncated: !!r?.snippetTruncated,
      messageCount: Number(r?.messageCount || snippet.length),
      citationMessageId,
      canJump: !!(username && citationMessageId),
    }
  })
}

// The object the keyword results' jump (locateSearchHit) expects.
export const toJumpHit = (card) => ({
  id: card.citationMessageId,
  username: card.username,
  conversationName: card.chatName,
})

const errorDetail = (error) => error?.data?.detail ?? error?.detail

export const semanticErrorCode = (error) => {
  const detail = errorDetail(error)
  if (detail && typeof detail === 'object' && detail.code) return String(detail.code)
  return typeof error?.code === 'string' ? error.code : ''
}

export const isNotReadyError = (error) => NOT_READY_CODES.includes(semanticErrorCode(error))

export const semanticErrorText = (error) => {
  const detail = errorDetail(error)
  if (typeof detail === 'string' && detail.trim()) return detail.trim()
  if (detail && typeof detail === 'object' && String(detail.message || '').trim()) return String(detail.message).trim()
  return '按意思找失败，请稍后再试'
}

// What is missing, in one sentence. `status` is GET /api/semantic-search/status (may be null).
export const describeNotReady = (code, status) => {
  const building = String(status?.build?.status || '') === 'building'
  const downloading = String(status?.model?.download?.status || '') === 'downloading'
  let text
  if (code === 'model_missing') {
    text = downloading ? '语义搜索模型正在下载，下载完还需要构建索引。' : '还没有下载语义搜索模型。'
  } else if (code === 'index_model_mismatch') {
    text = building ? '语义索引正在用新模型重建，完成后就能搜索。' : '语义索引是用另一个模型建的，需要重新构建。'
  } else if (code === 'building' || building) {
    text = '语义索引正在构建，第一批完成后就能搜索。'
  } else {
    text = '这个账号还没有构建语义索引。'
  }
  return { code, text, hint: SEMANTIC_SETTINGS_HINT }
}
