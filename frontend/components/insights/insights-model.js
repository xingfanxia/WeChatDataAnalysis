// Logic for the insights page (pages/insights.vue): API client, filter -> query
// params, formatting. Kept free of Vue so tests/insights-model.test.js can cover it.

const DAY = 86400

export const TABS = [
  { value: 'contacts', label: '联系人' },
  { value: 'groups', label: '群聊' },
  { value: 'changes', label: '变化' },
  { value: 'calls', label: '通话' },
  { value: 'moments', label: '朋友圈互动' },
]

// --------------------------------------------------------------------------- filter options

export const CONTACT_KIND_OPTIONS = [
  { value: 'friend', label: '好友' },
  { value: 'former', label: '曾经的好友' },
  { value: 'blocked', label: '已拉黑' },
]

export const RECENCY_OPTIONS = [
  { value: '', label: '最近联系：不限' },
  { value: 'active30', label: '30 天内聊过' },
  { value: 'idle90', label: '超过 3 个月没聊' },
  { value: 'idle180', label: '超过半年没聊' },
  { value: 'idle365', label: '超过 1 年没聊' },
  { value: 'idle730', label: '超过 2 年没聊' },
  { value: 'never', label: '从未聊过' },
]

export const MESSAGE_RANGE_OPTIONS = [
  { value: '', label: '消息数：不限' },
  { value: '1-9', label: '1 到 9 条' },
  { value: '10-99', label: '10 到 99 条' },
  { value: '100-999', label: '100 到 999 条' },
  { value: '1000-', label: '1000 条以上' },
]

export const REMARK_OPTIONS = [
  { value: '', label: '备注：不限' },
  { value: 'yes', label: '有备注' },
  { value: 'no', label: '没有备注' },
]

export const COMMON_OPTIONS = [
  { value: '', label: '共同群聊：不限' },
  { value: '0-0', label: '没有共同群' },
  { value: '1-', label: '至少 1 个' },
  { value: '3-', label: '至少 3 个' },
  { value: '10-', label: '至少 10 个' },
]

export const ADDED_OPTIONS = [
  { value: '', label: '添加时间：不限' },
  { value: 'within30', label: '最近 30 天' },
  { value: 'within365', label: '最近一年' },
  { value: 'before1095', label: '3 年以前' },
  { value: 'unknown', label: '未记录' },
]

export const GROUP_STATE_OPTIONS = [
  { value: '', label: '状态：不限' },
  { value: 'never_spoke', label: '我从未发言' },
  { value: 'silent90', label: '我超过 3 个月没发言' },
  { value: 'dead180', label: '沉寂超过半年' },
  { value: 'dead365', label: '沉寂超过 1 年' },
  { value: 'active30', label: '30 天内有人说话' },
]

export const GROUP_SIZE_OPTIONS = [
  { value: '', label: '人数：不限' },
  { value: '0-9', label: '10 人以下' },
  { value: '10-99', label: '10 到 99 人' },
  { value: '100-399', label: '100 到 399 人' },
  { value: '400-', label: '400 人以上' },
]

export const GROUP_SCOPE_OPTIONS = [
  { value: 'member', label: '我在群内' },
  { value: 'all', label: '包括已退出' },
  { value: 'owner', label: '我是群主' },
]

export const PERIOD_OPTIONS = [
  { value: 'last_7_days', label: '最近 7 天' },
  { value: 'last_30_days', label: '最近 30 天' },
  { value: 'last_90_days', label: '最近 90 天' },
  { value: 'this_month', label: '本月' },
  { value: 'last_month', label: '上个月' },
  { value: 'this_year', label: '今年' },
  { value: 'last_year', label: '去年' },
]

export const CHANGE_OPTIONS = [
  { value: '', label: '全部变化' },
  { value: 'appeared', label: '新出现' },
  { value: 'disappeared', label: '从列表消失' },
  { value: 'type', label: '类型变化' },
  { value: 'renamed', label: '改名' },
  { value: 'labels', label: '标签变化' },
  { value: 'membership', label: '群身份变化' },
]

export const CALL_STATUS_OPTIONS = [
  { value: '', label: '结果：不限' },
  { value: 'answered', label: '已接通' },
  { value: 'answered_elsewhere', label: '在其他设备接听' },
  { value: 'missed', label: '未接通' },
  { value: 'cancelled', label: '已取消' },
  { value: 'declined', label: '已拒绝' },
  { value: 'busy', label: '忙线' },
  { value: 'other', label: '其他' },
]

export const CALL_MEDIA_OPTIONS = [
  { value: '', label: '类型：不限' },
  { value: 'voice', label: '语音' },
  { value: 'video', label: '视频' },
]

export const CALL_DIRECTION_OPTIONS = [
  { value: '', label: '方向：不限' },
  { value: 'out', label: '我打出' },
  { value: 'in', label: '打给我' },
]

export const TIME_OPTIONS = [
  { value: '', label: '时间：全部' },
  { value: 'last_30_days', label: '最近 30 天' },
  { value: 'last_90_days', label: '最近 90 天' },
  { value: 'this_year', label: '今年' },
  { value: 'last_year', label: '去年' },
]

export const MOMENTS_MODE_OPTIONS = [
  { value: 'people', label: '按人汇总' },
  { value: 'recent', label: '最近通知' },
]

export const MOMENTS_KIND_OPTIONS = [
  { value: 'all', label: '点赞和评论' },
  { value: 'like', label: '只看点赞' },
  { value: 'comment', label: '只看评论' },
]

export const MOMENTS_SCOPE_OPTIONS = [
  { value: 'mine', label: '我的动态' },
  { value: 'others', label: '别人的动态' },
  { value: 'all', label: '全部通知' },
]

export const EXPORT_FORMAT_OPTIONS = [
  { value: 'xlsx', label: 'Excel' },
  { value: 'csv', label: 'CSV' },
  { value: 'json', label: 'JSON' },
]

export const CHANGE_LABELS = {
  appeared: '新出现',
  disappeared: '从列表消失',
  type: '类型变化',
  renamed: '改名',
  labels: '标签变化',
  membership: '群身份变化',
}

export const TYPE_LABELS = {
  friend: '好友',
  enterprise_friend: '企业微信',
  group: '群聊',
  enterprise_group: '企业微信群',
  former_friend: '曾经的好友',
  blocked: '已拉黑',
  official: '公众号',
}

export const FIELD_LABELS = { remark: '备注', nickname: '昵称', alias: '微信号', type: '类型', labels: '标签', in_group: '在群内' }

export const CALL_STATUS_LABELS = Object.fromEntries(CALL_STATUS_OPTIONS.filter((o) => o.value).map((o) => [o.value, o.label]))

export const defaultFilters = () => ({
  contacts: { mode: 'filter', kind: 'friend', recency: '', messages: '', remark: '', label: '', source: '', common: '', added: '', period: 'last_30_days', sort: 'last', order: 'desc' },
  groups: { mode: 'filter', state: '', size: '', scope: 'member', period: 'last_30_days', sort: 'last', order: 'desc' },
  changes: { change: '', time: '' },
  calls: { status: '', media: '', direction: '', time: '' },
  moments: { mode: 'people', kind: 'all', scope: 'mine', time: '' },
})

const range = (value, minKey, maxKey, out) => {
  const text = String(value || '')
  if (!text) return
  const [lo, hi] = text.split('-')
  if (lo !== '' && lo !== undefined) out[minKey] = Number(lo)
  if (hi !== '' && hi !== undefined) out[maxKey] = Number(hi)
}

const dateText = (ts) => {
  const d = new Date(ts * 1000)
  const pad = (n) => String(n).padStart(2, '0')
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`
}

// Query parameters for the current tab. `now` is epoch seconds (for added-time presets).
export const buildParams = (tab, filters, q = '', now = Math.floor(Date.now() / 1000)) => {
  const f = filters?.[tab] || {}
  const out = {}
  const query = String(q || '').trim()
  if (query) out.q = query
  if (tab === 'contacts') {
    out.kind = f.kind || 'friend'
    if (f.mode === 'rank') {
      out.period = f.period || 'last_30_days'
      return { ...out, kind: 'friend' }
    }
    const recency = String(f.recency || '')
    if (recency === 'never') out.never = true
    else if (recency.startsWith('idle')) out.inactive_days = Number(recency.slice(4))
    else if (recency.startsWith('active')) out.active_days = Number(recency.slice(6))
    range(f.messages, 'min_messages', 'max_messages', out)
    if (f.remark === 'yes') out.has_remark = true
    if (f.remark === 'no') out.has_remark = false
    if (f.label === 'none') out.no_label = true
    else if (f.label !== '' && f.label != null) out.label = Number(f.label)
    if (f.source !== '' && f.source != null) out.source = Number(f.source)
    range(f.common, 'min_common', 'max_common', out)
    const added = String(f.added || '')
    if (added.startsWith('within')) out.added_after = dateText(now - Number(added.slice(6)) * DAY)
    else if (added.startsWith('before')) {
      out.added_before = dateText(now - Number(added.slice(6)) * DAY)
      out.added_after = '1971-01-01'
    } else if (added === 'unknown') out.added_before = '1970-01-02'
    out.sort = f.sort || 'last'
    out.order = f.order || 'desc'
    return out
  }
  if (tab === 'groups') {
    if (f.mode === 'rank') return { period: f.period || 'last_30_days', kind: 'group' }
    const state = String(f.state || '')
    if (state === 'never_spoke') out.never_spoke = true
    else if (state.startsWith('silent')) out.silent_days = Number(state.slice(6))
    else if (state.startsWith('dead')) out.dead_days = Number(state.slice(4))
    else if (state.startsWith('active')) out.active_days = Number(state.slice(6))
    range(f.size, 'min_members', 'max_members', out)
    if (f.scope === 'all') out.member_only = false
    if (f.scope === 'owner') out.owner_only = true
    out.sort = f.sort || 'last'
    out.order = f.order || 'desc'
    return out
  }
  if (tab === 'changes') {
    if (f.change) out.change = f.change
    if (f.time) out.period = f.time
    return out
  }
  if (tab === 'calls') {
    for (const key of ['status', 'media', 'direction']) if (f[key]) out[key] = f[key]
    if (f.time) out.period = f.time
    return out
  }
  if (tab === 'moments') {
    out.mode = f.mode || 'people'
    out.kind = f.kind || 'all'
    out.scope = f.scope || 'mine'
    if (f.time) out.period = f.time
    return out
  }
  return out
}

// Which endpoint and export view serve a tab in its current mode.
export const endpointFor = (tab, filters) => {
  const f = filters?.[tab] || {}
  if ((tab === 'contacts' || tab === 'groups') && f.mode === 'rank') return { path: '/insights/ranking', view: 'ranking' }
  if (tab === 'moments') return { path: '/insights/moments', view: f.mode === 'recent' ? null : 'moments' }
  return {
    contacts: { path: '/insights/contacts', view: 'contacts' },
    groups: { path: '/insights/groups', view: 'groups' },
    changes: { path: '/insights/changes', view: 'changes' },
    calls: { path: '/insights/calls', view: 'calls' },
  }[tab]
}

// Rows in these views are people or groups that can be selected, copied and exported.
export const selectable = (tab, filters) => {
  if (tab === 'contacts' || tab === 'groups') return true
  return tab === 'moments' && (filters?.moments?.mode || 'people') === 'people'
}

// --------------------------------------------------------------------------- formatting

export const formatCount = (value) => {
  const n = Number(value || 0)
  return Number.isFinite(n) ? n.toLocaleString('zh-CN') : '0'
}

export const formatDate = (ts) => {
  const n = Number(ts || 0)
  return n > 0 ? dateText(n) : ''
}

export const formatDateTime = (ts) => {
  const n = Number(ts || 0)
  if (!(n > 0)) return ''
  const d = new Date(n * 1000)
  const pad = (v) => String(v).padStart(2, '0')
  return `${dateText(n)} ${pad(d.getHours())}:${pad(d.getMinutes())}`
}

export const relativeDays = (ts, now = Math.floor(Date.now() / 1000)) => {
  const n = Number(ts || 0)
  if (!(n > 0)) return '从未'
  const days = Math.floor((now - n) / DAY)
  if (days < 1) return '今天'
  if (days < 2) return '昨天'
  if (days < 14) return `${days} 天前`
  if (days < 60) return `${Math.floor(days / 7)} 周前`
  if (days < 365) return `${Math.floor(days / 30)} 个月前`
  const years = days / 365
  return years < 10 ? `${years.toFixed(1).replace(/\.0$/, '')} 年前` : `${Math.floor(years)} 年前`
}

// How stale a last-contact time is, for colouring: fresh / cooling / cold / never.
export const recencyTone = (ts, now = Math.floor(Date.now() / 1000)) => {
  const n = Number(ts || 0)
  if (!(n > 0)) return 'never'
  const days = (now - n) / DAY
  if (days <= 30) return 'fresh'
  if (days <= 365) return 'cooling'
  return 'cold'
}

export const formatDuration = (seconds) => {
  const s = Math.max(0, Math.floor(Number(seconds || 0)))
  if (!s) return ''
  const h = Math.floor(s / 3600)
  const m = Math.floor((s % 3600) / 60)
  const sec = s % 60
  const pad = (v) => String(v).padStart(2, '0')
  return h ? `${h}:${pad(m)}:${pad(sec)}` : `${m}:${pad(sec)}`
}

export const formatHours = (seconds) => {
  const h = Number(seconds || 0) / 3600
  if (h >= 10) return `${Math.round(h).toLocaleString('zh-CN')} 小时`
  if (h >= 1) return `${h.toFixed(1)} 小时`
  return `${Math.round(Number(seconds || 0) / 60)} 分钟`
}

export const formatShare = (value) => `${(Number(value || 0) * 100).toFixed(Number(value || 0) >= 0.1 ? 0 : 1)}%`

// Bars for a 12-month strip: heights 0..1 on a square-root scale so small months stay visible.
export const trendBars = (trend) => {
  const values = Array.isArray(trend) ? trend.map((v) => Math.max(0, Number(v) || 0)) : []
  const peak = Math.max(0, ...values)
  return values.map((v) => (peak ? Math.sqrt(v) / Math.sqrt(peak) : 0))
}

export const rankMove = (row) => {
  const before = row?.previousRank
  if (before == null) return { tone: 'new', text: '新上榜' }
  const diff = before - row.rank
  if (diff > 0) return { tone: 'up', text: `升 ${diff} 位` }
  if (diff < 0) return { tone: 'down', text: `降 ${-diff} 位` }
  return { tone: 'same', text: '持平' }
}

// One name per line, the way people paste lists into notes or WeChat itself.
export const namesText = (rows) => (Array.isArray(rows) ? rows : [])
  .map((row) => String(row?.name || row?.username || '').trim())
  .filter(Boolean)
  .join('\n')

// --------------------------------------------------------------------------- API client

const errorMessage = async (response) => {
  try {
    const data = await response.json()
    const detail = data?.detail
    if (typeof detail === 'string' && detail.trim()) return { message: detail.trim(), detail }
    if (detail && typeof detail === 'object') return { message: String(detail.message || detail.code || ''), detail }
  } catch {}
  if (response.status === 403) return { message: '没有权限访问联系人洞察接口（只对本机界面开放）。' }
  return { message: `请求失败（HTTP ${response.status}）` }
}

const toQuery = (params) => {
  const search = new URLSearchParams()
  for (const [key, value] of Object.entries(params || {})) {
    if (value === undefined || value === null || value === '') continue
    search.set(key, typeof value === 'boolean' ? String(value) : String(value))
  }
  const text = search.toString()
  return text ? `?${text}` : ''
}

export const createInsightsApi = (baseURL, fetchImpl = (...args) => globalThis.fetch(...args)) => {
  const base = String(baseURL || '/api').replace(/\/+$/, '')

  const request = async (path, { method = 'GET', params, body, signal } = {}) => {
    let response
    try {
      response = await fetchImpl(`${base}${path}${toQuery(params)}`, {
        method,
        signal,
        headers: body !== undefined ? { 'Content-Type': 'application/json' } : undefined,
        body: body !== undefined ? JSON.stringify(body) : undefined,
      })
    } catch (error) {
      if (error?.name === 'AbortError') throw error
      throw new Error('无法连接到本机后端，请确认应用正在运行。')
    }
    if (!response.ok) {
      const { message, detail } = await errorMessage(response)
      const error = new Error(message)
      error.status = response.status
      error.code = detail && typeof detail === 'object' ? detail.code : undefined
      error.build = detail && typeof detail === 'object' ? detail.build : undefined
      throw error
    }
    return response
  }

  const json = async (path, options) => (await request(path, options)).json()

  return {
    status: (account, signal) => json('/insights/status', { params: { account, start: true }, signal }),
    refresh: (account, full = false) => json('/insights/refresh', { method: 'POST', params: { account, full } }),
    list: (path, params, signal) => json(path, { params, signal }),
    facets: (account) => json('/insights/labels', { params: { account } }),
    speakers: (account, username, params = {}) => json('/insights/groups/speakers', { params: { account, username, limit: 30, ...params } }),
    announcement: (account, username) => json('/insights/groups/announcement', { params: { account, username } }),
    exportRows: (body) => json('/insights/export', { method: 'POST', body }),
    download: async (downloadUrl) => {
      const path = String(downloadUrl || '').replace(/^\/api/, '')
      const response = await request(path)
      return await response.blob()
    },
  }
}

export const isNotReady = (error) => error?.status === 409 && (error?.code === 'index_not_ready' || !error?.code)
