import { describe, expect, it } from 'vitest'

import {
  buildParams, createInsightsApi, defaultFilters, endpointFor, formatDuration, isNotReady, namesText, rankMove, recencyTone,
  relativeDays, selectable, trendBars,
} from '~/components/insights/insights-model'
import { changeDetail, columnsFor, presetActive, presetsFor, shortSource } from '~/components/insights/insights-columns'

const NOW = Date.UTC(2026, 11, 2, 4, 0, 0) / 1000
const DAY = 86400

const withTab = (tab, patch) => {
  const filters = defaultFilters()
  Object.assign(filters[tab], patch)
  return filters
}

describe('filter -> query params', () => {
  it('maps contact presets to API filters', () => {
    expect(buildParams('contacts', defaultFilters(), '', NOW)).toEqual({ kind: 'friend', sort: 'last', order: 'desc' })
    const idle = buildParams('contacts', withTab('contacts', { recency: 'idle365', remark: 'no', common: '3-', messages: '10-99' }), ' 小 ', NOW)
    expect(idle).toEqual({
      kind: 'friend', q: '小', inactive_days: 365, has_remark: false, min_common: 3, min_messages: 10, max_messages: 99, sort: 'last', order: 'desc',
    })
    expect(buildParams('contacts', withTab('contacts', { recency: 'never', label: 'none' }), '', NOW)).toMatchObject({ never: true, no_label: true })
    expect(buildParams('contacts', withTab('contacts', { label: '2', source: '14', recency: 'active30' }), '', NOW)).toMatchObject({ label: 2, source: 14, active_days: 30 })
    const added = buildParams('contacts', withTab('contacts', { added: 'within30' }), '', NOW)
    expect(added.added_after).toMatch(/^2026-11-0[12]$/)
    expect(buildParams('contacts', withTab('contacts', { added: 'unknown' }), '', NOW).added_before).toBe('1970-01-02')
  })

  it('switches contacts and groups to the ranking endpoint in rank mode', () => {
    const rank = withTab('contacts', { mode: 'rank', period: 'this_year', recency: 'idle365' })
    expect(buildParams('contacts', rank, '', NOW)).toEqual({ kind: 'friend', period: 'this_year' })
    expect(endpointFor('contacts', rank)).toEqual({ path: '/insights/ranking', view: 'ranking' })
    const groups = withTab('groups', { mode: 'rank' })
    expect(buildParams('groups', groups, '', NOW)).toEqual({ period: 'last_30_days', kind: 'group' })
  })

  it('maps group states, sizes and scope', () => {
    expect(buildParams('groups', withTab('groups', { state: 'never_spoke', size: '400-', scope: 'all' }), '', NOW))
      .toEqual({ never_spoke: true, min_members: 400, member_only: false, sort: 'last', order: 'desc' })
    expect(buildParams('groups', withTab('groups', { state: 'dead180', scope: 'owner' }), '', NOW)).toMatchObject({ dead_days: 180, owner_only: true })
    expect(buildParams('groups', withTab('groups', { state: 'silent90', size: '0-9' }), '', NOW)).toMatchObject({ silent_days: 90, min_members: 0, max_members: 9 })
  })

  it('maps the record tabs and knows which views can be selected and exported', () => {
    expect(buildParams('calls', withTab('calls', { status: 'missed', time: 'this_year' }), 'a', NOW)).toEqual({ q: 'a', status: 'missed', period: 'this_year' })
    expect(buildParams('moments', defaultFilters(), '', NOW)).toEqual({ mode: 'people', kind: 'all', scope: 'mine' })
    expect(selectable('contacts', defaultFilters())).toBe(true)
    expect(selectable('calls', defaultFilters())).toBe(false)
    expect(selectable('moments', withTab('moments', { mode: 'recent' }))).toBe(false)
    expect(endpointFor('moments', withTab('moments', { mode: 'recent' })).view).toBe(null)
    expect(endpointFor('changes', defaultFilters()).view).toBe('changes')
  })
})

describe('formatting', () => {
  it('describes how long ago in plain Chinese', () => {
    expect(relativeDays(0, NOW)).toBe('从未')
    expect(relativeDays(NOW - 3600, NOW)).toBe('今天')
    expect(relativeDays(NOW - 1.5 * DAY, NOW)).toBe('昨天')
    expect(relativeDays(NOW - 5 * DAY, NOW)).toBe('5 天前')
    expect(relativeDays(NOW - 20 * DAY, NOW)).toBe('2 周前')
    expect(relativeDays(NOW - 100 * DAY, NOW)).toBe('3 个月前')
    expect(relativeDays(NOW - 365 * DAY, NOW)).toBe('1 年前')
    expect(relativeDays(NOW - 800 * DAY, NOW)).toBe('2.2 年前')
    expect(recencyTone(NOW - 10 * DAY, NOW)).toBe('fresh')
    expect(recencyTone(NOW - 200 * DAY, NOW)).toBe('cooling')
    expect(recencyTone(NOW - 500 * DAY, NOW)).toBe('cold')
    expect(recencyTone(null, NOW)).toBe('never')
  })

  it('formats durations, trend bars, rank moves and copied names', () => {
    expect(formatDuration(65)).toBe('1:05')
    expect(formatDuration(3723)).toBe('1:02:03')
    expect(formatDuration(0)).toBe('')
    expect(trendBars([0, 25, 100])).toEqual([0, 0.5, 1])
    expect(trendBars([0, 0])).toEqual([0, 0])
    expect(rankMove({ rank: 2, previousRank: 5 })).toEqual({ tone: 'up', text: '升 3 位' })
    expect(rankMove({ rank: 4, previousRank: 1 })).toEqual({ tone: 'down', text: '降 3 位' })
    expect(rankMove({ rank: 1, previousRank: null }).tone).toBe('new')
    expect(namesText([{ name: '甲' }, { username: 'wxid_x' }, { name: ' ' }])).toBe('甲\nwxid_x')
    expect(shortSource('通过群聊添加')).toBe('群聊')
  })

  it('words contact changes without claiming a deletion', () => {
    expect(changeDetail({ change: 'disappeared' })).toContain('不代表被删除')
    expect(changeDetail({ change: 'renamed', field: 'remark', old: '甲', new: '' })).toBe('备注：甲 → 空')
    expect(changeDetail({ change: 'type', field: 'type', old: 'friend', new: 'former_friend' })).toBe('类型：好友 → 曾经的好友')
    expect(changeDetail({ change: 'membership', field: 'in_group', old: '1', new: '0' })).toContain('不在这个群里')
  })
})

describe('columns and presets', () => {
  it('builds columns per tab and mode', () => {
    const keys = (tab, filters = defaultFilters()) => columnsFor(tab, filters).map((c) => c.key)
    expect(keys('contacts')).toEqual(['person', 'trend', 'last', 'total', 'split', 'common', 'added'])
    expect(keys('contacts', withTab('contacts', { mode: 'rank' }))[0]).toBe('rank')
    expect(keys('groups')).toContain('speakers')
    expect(keys('moments', withTab('moments', { mode: 'recent' }))).toContain('comment')
    expect(columnsFor('contacts', defaultFilters()).filter((c) => c.sort).map((c) => c.sort)).toEqual(['last', 'messages', 'sent', 'common', 'added'])
  })

  it('marks a preset active only when its filters are applied', () => {
    const [idle] = presetsFor('contacts', { 'c-idle365': 12 })
    expect(idle.count).toBe(12)
    expect(presetActive(idle, defaultFilters().contacts)).toBe(false)
    expect(presetActive(idle, { ...defaultFilters().contacts, recency: 'idle365' })).toBe(true)
    expect(presetsFor('calls')).toEqual([])
  })
})

describe('api client', () => {
  const fakeFetch = (handler) => {
    const calls = []
    const fn = async (url, init) => {
      calls.push({ url, init })
      return handler(url, init)
    }
    return { fn, calls }
  }
  const json = (status, body) => ({ ok: status < 400, status, json: async () => body, blob: async () => new Blob(['x']) })

  it('drops empty params and reports a building index as not ready', async () => {
    const { fn, calls } = fakeFetch(() => json(409, { detail: { code: 'index_not_ready', message: '正在建立', build: { status: 'running', done: 3, total: 9 } } }))
    const api = createInsightsApi('http://127.0.0.1:10482/api/', fn)
    const error = await api.list('/insights/contacts', { account: undefined, q: '', never: true, limit: 100 }).catch((e) => e)
    expect(calls[0].url).toBe('http://127.0.0.1:10482/api/insights/contacts?never=true&limit=100')
    expect(isNotReady(error)).toBe(true)
    expect(error.message).toBe('正在建立')
    expect(error.build.total).toBe(9)
  })

  it('posts exports as JSON and downloads by the returned URL', async () => {
    const { fn, calls } = fakeFetch((url) => (url.endsWith('/insights/export')
      ? json(200, { exportId: 'abc', downloadUrl: '/api/insights/exports/abc', fileName: 'insights-contacts.csv', rows: 2 })
      : json(200, {})))
    const api = createInsightsApi('/api', fn)
    const result = await api.exportRows({ view: 'contacts', format: 'csv', usernames: ['a', 'b'] })
    expect(calls[0].init.method).toBe('POST')
    expect(JSON.parse(calls[0].init.body)).toEqual({ view: 'contacts', format: 'csv', usernames: ['a', 'b'] })
    await api.download(result.downloadUrl)
    expect(calls[1].url).toBe('/api/insights/exports/abc')
  })

  it('turns network failures into a readable message', async () => {
    const api = createInsightsApi('/api', async () => { throw new TypeError('Failed to fetch') })
    await expect(api.facets()).rejects.toThrow('无法连接到本机后端')
  })
})
