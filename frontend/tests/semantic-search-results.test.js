import { describe, expect, it, vi } from 'vitest'
import { ref } from 'vue'
import {
  SEMANTIC_RESULT_LIMIT,
  buildSemanticQuery,
  describeNotReady,
  formatExcerptTime,
  isNotReadyError,
  semanticErrorText,
  toExcerptCards,
  toJumpHit,
} from '~/lib/chat/semantic-results'
import { useChatSemanticSearch } from '~/composables/chat/useChatSemanticSearch'

const at = (y, m, d, hh = 0, mm = 0) => Math.floor(new Date(y, m - 1, d, hh, mm).getTime() / 1000)

// Synthetic response in the shape of GET /api/semantic-search/query.
const response = {
  status: 'success',
  results: [
    {
      chunkId: 41,
      username: 'friend_a',
      chatName: '朋友甲',
      isGroup: false,
      firstTime: at(2024, 5, 1, 14, 3),
      lastTime: at(2024, 5, 1, 14, 40),
      messageCount: 12,
      citationMessageId: 'message_0:Msg_friend_a:7',
      citationLine: 1,
      matchedBy: ['semantic', 'keyword'],
      snippet: ['朋友甲: 周末有空吗', '我: 想找个牙医〔已在本应用编辑〕', '没有发送者的一行'],
      snippetTruncated: true,
    },
    {
      chunkId: 42,
      username: 'team@chatroom',
      chatName: '',
      isGroup: true,
      firstTime: at(2023, 12, 31, 23, 50),
      lastTime: at(2024, 1, 1, 0, 20),
      citationMessageId: '',
      matchedBy: ['semantic'],
      snippet: ['群成员: 新年快乐'],
    },
  ],
}

describe('按意思找 view model: query parameters', () => {
  it('global scope sends hybrid mode and no chat filter', () => {
    const { params, error } = buildSemanticQuery({ query: '  有人推荐过牙医 ', account: 'acc', scope: 'global' })
    expect(error).toBe('')
    expect(params).toEqual({ q: '有人推荐过牙医', mode: 'hybrid', k: SEMANTIC_RESULT_LIMIT, account: 'acc' })
  })

  it('conversation scope limits to the current chat and needs one', () => {
    expect(buildSemanticQuery({ query: 'x', scope: 'conversation', contactUsername: 'friend_a' }).params.usernames).toBe('friend_a')
    expect(buildSemanticQuery({ query: 'x', scope: 'conversation' })).toEqual({ params: null, error: '请选择一个会话再搜索' })
  })

  it('passes the time range and sender filters', () => {
    const now = at(2024, 6, 1, 12)
    const recent = buildSemanticQuery({ query: 'x', scope: 'global', rangeDays: '7', sender: 'friend_a', nowSeconds: now }).params
    expect(recent).toMatchObject({ start_time: now - 7 * 86400, end_time: now, sender: 'friend_a' })

    const custom = buildSemanticQuery({ query: 'x', scope: 'global', rangeDays: 'custom', startDate: '2024-05-01', endDate: '2024-05-02' }).params
    expect(custom.start_time).toBe(at(2024, 5, 1))
    expect(custom.end_time).toBe(at(2024, 5, 2, 23, 59) + 59)

    const bad = buildSemanticQuery({ query: 'x', scope: 'global', rangeDays: 'custom', startDate: '2024-05-03', endDate: '2024-05-02' })
    expect(bad.params).toBe(null)
    expect(bad.error).toContain('开始日期不能晚于结束日期')
  })

  it('empty query sends nothing', () => {
    expect(buildSemanticQuery({ query: '   ', scope: 'global' })).toEqual({ params: null, error: '' })
  })
})

describe('按意思找 view model: excerpt cards', () => {
  it('maps results to cards with the cited line and the jump target', () => {
    const [first, second] = toExcerptCards(response)
    expect(first).toMatchObject({
      key: '41',
      username: 'friend_a',
      chatName: '朋友甲',
      timeText: '2024-05-01 14:03–14:40',
      matchLabel: '意思 + 关键词',
      truncated: true,
      messageCount: 12,
      citationMessageId: 'message_0:Msg_friend_a:7',
      canJump: true,
    })
    expect(first.lines).toEqual([
      { sender: '朋友甲', body: '周末有空吗', cited: false },
      { sender: '我', body: '想找个牙医〔已在本应用编辑〕', cited: true },
      { sender: '', body: '没有发送者的一行', cited: false },
    ])
    expect(toJumpHit(first)).toEqual({ id: 'message_0:Msg_friend_a:7', username: 'friend_a', conversationName: '朋友甲' })

    expect(second.chatName).toBe('team@chatroom')
    expect(second.timeText).toBe('2023-12-31 23:50 – 2024-01-01 00:20')
    expect(second.matchLabel).toBe('意思')
    expect(second.canJump).toBe(false)
    expect(second.lines.every((line) => !line.cited)).toBe(true) // no citationLine from an older backend
  })

  it('time ranges', () => {
    expect(formatExcerptTime(at(2024, 5, 1, 9, 5), at(2024, 5, 1, 9, 5))).toBe('2024-05-01 09:05')
    expect(formatExcerptTime(at(2024, 5, 1, 23, 50), at(2024, 5, 2, 0, 10))).toBe('2024-05-01 23:50 – 05-02 00:10')
    expect(formatExcerptTime(0, 0)).toBe('')
  })

  it('an empty or malformed response gives no cards', () => {
    expect(toExcerptCards({ status: 'success', results: [] })).toEqual([])
    expect(toExcerptCards(null)).toEqual([])
  })
})

const conflict = (code) => ({ statusCode: 409, data: { detail: { code, message: 'not ready' } } })

describe('按意思找 view model: not-ready states', () => {
  it('recognises the not-ready codes and nothing else', () => {
    for (const code of ['model_missing', 'index_missing', 'index_model_mismatch', 'building']) {
      expect(isNotReadyError(conflict(code))).toBe(true)
    }
    expect(isNotReadyError({ statusCode: 500, data: { detail: 'boom' } })).toBe(false)
    expect(isNotReadyError(new Error('network'))).toBe(false)
  })

  it('says what is missing and where to set it up', () => {
    const model = describeNotReady('model_missing', null)
    expect(model.text).toBe('还没有下载语义搜索模型。')
    expect(model.hint).toContain('设置 → 语义搜索')
    expect(describeNotReady('model_missing', { model: { download: { status: 'downloading' } } }).text).toContain('正在下载')
    expect(describeNotReady('index_missing', { build: { status: 'idle' } }).text).toBe('这个账号还没有构建语义索引。')
    expect(describeNotReady('index_missing', { build: { status: 'building' } }).text).toContain('正在构建')
    expect(describeNotReady('building', null).text).toContain('正在构建')
    expect(describeNotReady('index_model_mismatch', { build: { status: 'idle' } }).text).toContain('需要重新构建')
    expect(describeNotReady('index_model_mismatch', { build: { status: 'building' } }).text).toContain('重建')
  })

  it('other failures become a plain error message', () => {
    expect(semanticErrorText({ data: { detail: 'Missing q.' } })).toBe('Missing q.')
    expect(semanticErrorText(new Error('x'))).toBe('按意思找失败，请稍后再试')
  })
})

const makeSearchState = () => ({
  messageSearchQuery: ref('有人推荐过牙医'),
  messageSearchScope: ref('global'),
  messageSearchRangeDays: ref(''),
  messageSearchStartDate: ref(''),
  messageSearchEndDate: ref(''),
  messageSearchSender: ref(''),
  messageSearchSenderOptionsKey: ref('stale'),
  messageSearchInputRef: ref(null),
  runMessageSearch: vi.fn(),
  locateSearchHit: vi.fn(),
})

const makeSemantic = (fetcher) => {
  const searchState = makeSearchState()
  const delegate = {}
  const semantic = useChatSemanticSearch({
    apiBase: '/api',
    selectedAccount: ref('acc'),
    selectedContact: ref({ username: 'friend_a' }),
    searchState,
    delegate,
    fetcher,
  })
  return { semantic, searchState, delegate }
}

describe('按意思找 composable', () => {
  it('only takes over runMessageSearch in 按意思找 mode, and ignores typing', async () => {
    const fetcher = vi.fn(async () => response)
    const { semantic, delegate, searchState } = makeSemantic(fetcher)
    expect(delegate.active()).toBe(false)
    await semantic.setMessageSearchMode('semantic')
    expect(delegate.active()).toBe(true)
    expect(searchState.messageSearchSenderOptionsKey.value).toBe('')
    expect(searchState.runMessageSearch).toHaveBeenCalledWith({ reset: true, source: 'mode-change' })

    await delegate.run({ source: 'query-debounce' })
    expect(fetcher).not.toHaveBeenCalled()

    await delegate.run({ reset: true, source: 'input-enter' })
    expect(fetcher).toHaveBeenCalledWith('/semantic-search/query', {
      baseURL: '/api',
      query: { q: '有人推荐过牙医', mode: 'hybrid', k: SEMANTIC_RESULT_LIMIT, account: 'acc' },
    })
    expect(semantic.semanticResults.value).toHaveLength(2)
    expect(semantic.semanticSearchedQuery.value).toBe('有人推荐过牙医')

    await semantic.onSemanticCardClick(semantic.semanticResults.value[0])
    expect(searchState.locateSearchHit).toHaveBeenCalledWith({ id: 'message_0:Msg_friend_a:7', username: 'friend_a', conversationName: '朋友甲' })
    await semantic.onSemanticCardClick(semantic.semanticResults.value[1])
    expect(searchState.locateSearchHit).toHaveBeenCalledTimes(1)
  })

  it('a not-ready answer reads the status and never starts a build or download', async () => {
    const fetcher = vi.fn(async (path) => {
      if (path === '/semantic-search/query') throw conflict('index_missing')
      if (path === '/semantic-search/status') return { build: { status: 'building' } }
      throw new Error(`unexpected ${path}`)
    })
    const { semantic, delegate } = makeSemantic(fetcher)
    await semantic.setMessageSearchMode('semantic')
    await delegate.run({ source: 'search-button' })
    expect(semantic.semanticNotReady.value.text).toContain('正在构建')
    expect(semantic.semanticResults.value).toEqual([])
    expect(semantic.semanticError.value).toBe('')
    expect(fetcher.mock.calls.map(([path, options]) => [path, options.method || 'GET'])).toEqual([
      ['/semantic-search/query', 'GET'],
      ['/semantic-search/status', 'GET'],
    ])
  })
})
