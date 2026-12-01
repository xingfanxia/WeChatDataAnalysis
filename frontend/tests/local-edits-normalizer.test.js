import { describe, expect, it } from 'vitest'

import { createMessageNormalizer } from '~/lib/chat/message-normalizer'

const makeNormalizer = (apiBase = 'http://127.0.0.1:18080/api') => createMessageNormalizer({
  apiBase,
  getSelectedAccount: () => 'acct_a',
  getSelectedContact: () => ({ username: 'chat_a' })
})

describe('message normalizer: revoked originals and local edits', () => {
  it('passes revokedOriginal through and points retained media at the API base', () => {
    const normalize = makeNormalizer()
    const message = normalize({
      id: 'm:1',
      renderType: 'system',
      content: '"好友" 撤回了一条消息',
      createTime: 1700000100,
      revokedOriginal: {
        renderType: 'image',
        type: 3,
        content: '[图片]',
        imageUrl: '/api/chat/media/image?account=acct_a&md5=abc',
        videoThumbUrl: 'javascript:alert(1)',
        mediaAvailable: true,
        createTime: 1700000000,
        senderUsername: 'friend_a',
        senderDisplayName: '好友',
        isSent: false,
        retainedAt: 1700000001
      }
    })

    expect(message.content).toBe('"好友" 撤回了一条消息')
    expect(message.revokedOriginal).toMatchObject({
      renderType: 'image',
      content: '[图片]',
      imageUrl: 'http://127.0.0.1:18080/api/chat/media/image?account=acct_a&md5=abc',
      videoThumbUrl: '',
      mediaAvailable: true,
      createTime: 1700000000,
      senderDisplayName: '好友',
      retainedAt: 1700000001
    })
  })

  it('passes local-edit fields through and stays stable when normalized twice', () => {
    const normalize = makeNormalizer()
    const raw = {
      id: 'local:op-7',
      renderType: 'text',
      content: '补录的话',
      createTime: 1700000200,
      isSent: true,
      localOnly: true,
      localAdd: { opId: 'op-7', addedAt: 1700000300 },
      localEdit: { kind: 'edit', opId: 'op-8', originalContent: '原来的话', editedAt: 1700000400 },
      localNote: { opId: 'op-9', text: '备注内容', notedAt: 1700000500 },
      localConflict: { reason: 'changed', message: '原消息已变化', opIds: ['op-1'], kinds: ['edit'] },
      localHidden: { opId: 'op-10', hiddenAt: 1700000600 }
    }

    const once = normalize(raw)
    const twice = normalize(once)

    for (const message of [once, twice]) {
      // A hidden anchor is a placeholder: it must not be grouped or previewed as media.
      expect(message.renderType).toBe('localHidden')
      expect(message.localOnly).toBe(true)
      expect(message.localAdd).toEqual({ opId: 'op-7', addedAt: 1700000300 })
      expect(message.localEdit).toEqual({ kind: 'edit', opId: 'op-8', originalContent: '原来的话', editedAt: 1700000400 })
      expect(message.localNote).toEqual({ opId: 'op-9', text: '备注内容', notedAt: 1700000500 })
      expect(message.localConflict).toEqual({ reason: 'changed', message: '原消息已变化', opIds: ['op-1'], kinds: ['edit'] })
      expect(message.localHidden).toEqual({ opId: 'op-10', hiddenAt: 1700000600 })
    }
  })

  it('leaves ordinary messages without overlay fields', () => {
    const message = makeNormalizer('/api')({ id: 'm:2', renderType: 'text', content: '你好', createTime: 1700000000 })

    expect(message.renderType).toBe('text')
    expect(message.revokedOriginal).toBeNull()
    expect(message.localEdit).toBeNull()
    expect(message.localNote).toBeNull()
    expect(message.localOnly).toBe(false)
    expect(message.localAdd).toBeNull()
    expect(message.localConflict).toBeNull()
    expect(message.localHidden).toBeNull()
  })
})
