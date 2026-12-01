import { describe, expect, it, vi } from 'vitest'

import { createLocalEditsApi, localEditErrorMessage } from '~/lib/chat/local-edits-api'

const okFetcher = () => vi.fn(async () => ({ status: 'success' }))

describe('local edits API helpers', () => {
  it('posts each mutation to its route with a JSON body', async () => {
    const fetcher = okFetcher()
    const api = createLocalEditsApi({ apiBase: 'http://127.0.0.1:18080/api/', fetcher })

    await api.edit({ account: 'acct_a', username: 'chat_a', messageId: 'm:1', content: '新的文字' })
    await api.hide({ account: 'acct_a', username: 'chat_a', messageId: 'm:2' })
    await api.restore({ account: 'acct_a', username: 'chat_a', messageId: 'm:2' })
    await api.note({ account: 'acct_a', username: 'chat_a', messageId: 'm:3', note: '记一下' })
    await api.undo({ account: 'acct_a', opId: 'op-9' })
    await api.resetMessage({ account: 'acct_a', username: 'chat_a', messageId: 'm:3' })
    await api.resetChat({ username: 'chat_a' })

    expect(fetcher.mock.calls).toEqual([
      ['http://127.0.0.1:18080/api/local-edits/edit', { method: 'POST', body: { account: 'acct_a', username: 'chat_a', messageId: 'm:1', content: '新的文字' } }],
      ['http://127.0.0.1:18080/api/local-edits/hide', { method: 'POST', body: { account: 'acct_a', username: 'chat_a', messageId: 'm:2' } }],
      ['http://127.0.0.1:18080/api/local-edits/restore', { method: 'POST', body: { account: 'acct_a', username: 'chat_a', messageId: 'm:2' } }],
      ['http://127.0.0.1:18080/api/local-edits/note', { method: 'POST', body: { account: 'acct_a', username: 'chat_a', messageId: 'm:3', note: '记一下' } }],
      ['http://127.0.0.1:18080/api/local-edits/undo', { method: 'POST', body: { account: 'acct_a', opId: 'op-9' } }],
      ['http://127.0.0.1:18080/api/local-edits/reset-message', { method: 'POST', body: { account: 'acct_a', username: 'chat_a', messageId: 'm:3' } }],
      // `account` is optional: omitted means the backend's default account.
      ['http://127.0.0.1:18080/api/local-edits/reset-chat', { method: 'POST', body: { username: 'chat_a' } }]
    ])
  })

  it('sends senderUsername for an add only when the message is not sent by me', async () => {
    const fetcher = okFetcher()
    const api = createLocalEditsApi({ apiBase: '/api', fetcher })

    await api.add({ account: 'acct_a', username: 'group_a@chatroom', content: '补一句', createTime: '1700000000', isSent: false, senderUsername: 'member_b' })
    await api.add({ account: 'acct_a', username: 'group_a@chatroom', content: '我说的', createTime: 1700000001, isSent: true, senderUsername: 'member_b' })

    expect(fetcher.mock.calls[0]).toEqual(['/api/local-edits/add', {
      method: 'POST',
      body: { account: 'acct_a', username: 'group_a@chatroom', content: '补一句', createTime: 1700000000, isSent: false, senderUsername: 'member_b' }
    }])
    expect(fetcher.mock.calls[1][1].body).toEqual({ account: 'acct_a', username: 'group_a@chatroom', content: '我说的', createTime: 1700000001, isSent: true })
  })

  it('lists one chat or all chats', async () => {
    const fetcher = vi.fn(async () => ({ status: 'success', items: [] }))
    const api = createLocalEditsApi({ apiBase: '/api', fetcher })

    await api.list({ account: 'acct_a', username: 'chat_a' })
    await api.list({ account: 'acct_a' })

    expect(fetcher.mock.calls[0]).toEqual(['/api/local-edits?account=acct_a&username=chat_a&include_undone=0', { method: 'GET' }])
    expect(fetcher.mock.calls[1]).toEqual(['/api/local-edits?account=acct_a&include_undone=0', { method: 'GET' }])
  })

  it('surfaces detail.message and detail.code from a rejected request', async () => {
    const fetcher = vi.fn(async () => {
      const error = new Error('[POST] "/api/local-edits/edit": 400 Bad Request')
      error.statusCode = 400
      error.data = { detail: { code: 'financial_record', message: '转账、红包和收付款记录不能修改' } }
      throw error
    })
    const api = createLocalEditsApi({ apiBase: '/api', fetcher })

    const error = await api.edit({ username: 'chat_a', messageId: 'm:1', content: 'x' }).catch((e) => e)

    expect(error.message).toBe('转账、红包和收付款记录不能修改')
    expect(error.code).toBe('financial_record')
    expect(error.status).toBe(400)
  })

  it('falls back to a readable message when the backend sends no detail', () => {
    expect(localEditErrorMessage({ statusCode: 500, message: '[POST] "/x": 500' }, '撤销失败')).toBe('撤销失败（500）')
    expect(localEditErrorMessage({ message: '[POST] "/x": <no response> Failed to fetch' }, '撤销失败')).toBe('撤销失败')
    expect(localEditErrorMessage({ detail: '会话不存在' })).toBe('会话不存在')
  })
})
