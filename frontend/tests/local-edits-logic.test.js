import { mount } from '@vue/test-utils'
import { defineComponent, h, nextTick, ref } from 'vue'
import { afterEach, describe, expect, it, vi } from 'vitest'

import { useLocalEdits } from '~/composables/chat/useLocalEdits'
import {
  datetimeLocalToEpoch,
  describeRevokedOriginal,
  epochToDatetimeLocal,
  getLocalEditMenu,
  insertMessageByTime,
  isWithinLoadedRange
} from '~/lib/chat/local-editing'
import { createMessageNormalizer } from '~/lib/chat/message-normalizer'

afterEach(() => {
  vi.restoreAllMocks()
})

describe('local edit context menu', () => {
  it('offers edit, note, hide and add-after for an ordinary text message', () => {
    const menu = getLocalEditMenu({ id: 'm:1', renderType: 'text', content: 'hi', createTime: 1700000000 })
    expect(menu).toMatchObject({
      visible: true, canEdit: true, canNote: true, canHide: true, canAddAfter: true,
      canUndoLast: false, canReset: false, noteLabel: '添加备注'
    })
  })

  it('never offers edit, note or hide on transfers and red packets', () => {
    for (const renderType of ['transfer', 'redPacket']) {
      const menu = getLocalEditMenu({ id: 'm:2', renderType, createTime: 1700000000 })
      expect(menu.canEdit).toBe(false)
      expect(menu.canNote).toBe(false)
      expect(menu.canHide).toBe(false)
    }
  })

  it('edits quotes but not images; system notices get no entries', () => {
    expect(getLocalEditMenu({ renderType: 'quote', createTime: 1 }).canEdit).toBe(true)
    expect(getLocalEditMenu({ renderType: 'image', createTime: 1 }).canEdit).toBe(false)
    expect(getLocalEditMenu({ renderType: 'image', createTime: 1 }).canHide).toBe(true)
    expect(getLocalEditMenu({ renderType: 'system', createTime: 1 }).visible).toBe(false)
  })

  it('treats a local addition as deletable rather than hideable', () => {
    const menu = getLocalEditMenu({
      id: 'local:op-1', renderType: 'text', localOnly: true, createTime: 1700000000,
      localAdd: { opId: 'op-1', addedAt: 1700000010 }
    })
    expect(menu).toMatchObject({ canEdit: true, canHide: false, canUndoLast: false, canReset: true, resetLabel: '删除这条补录' })
  })

  it('offers undo and reset when a message carries operations', () => {
    const menu = getLocalEditMenu({
      renderType: 'text', createTime: 1,
      localEdit: { opId: 'op-1', editedAt: 10 },
      localNote: { opId: 'op-2', text: 'x', notedAt: 20 }
    })
    expect(menu).toMatchObject({ canUndoLast: true, canReset: true, noteLabel: '修改备注', resetLabel: '重置这条消息' })
  })
})

describe('revoked original view model', () => {
  it('plays a voice that is still on disk and labels a missing one', () => {
    expect(describeRevokedOriginal({ renderType: 'voice', content: '[语音 3秒]', mediaAvailable: true, voiceUrl: '/api/v.mp3' }))
      .toEqual({ kind: 'voice', text: '[语音 3秒]', mediaUrl: '/api/v.mp3', missingNote: '' })
    expect(describeRevokedOriginal({ renderType: 'voice', content: '[语音 3秒]', mediaAvailable: false }))
      .toEqual({ kind: 'voice', text: '[语音 3秒]', mediaUrl: '', missingNote: '原语音已不在本机' })
  })

  it('shows a retained emoji and keeps a quoted reply in view', () => {
    expect(describeRevokedOriginal({ renderType: 'emoji', content: '[表情]', mediaAvailable: true, imageUrl: '/api/e.gif' }))
      .toEqual({ kind: 'emoji', text: '', mediaUrl: '/api/e.gif', missingNote: '' })
    expect(describeRevokedOriginal({ renderType: 'quote', content: '回复的话', quoteTitle: '好友', quoteContent: '被引用的话' }))
      .toEqual({ kind: 'text', text: '回复的话', mediaUrl: '', missingNote: '', quote: '好友：被引用的话' })
  })

  it('describes files by name and says when the file is gone', () => {
    expect(describeRevokedOriginal({ renderType: 'file', content: '[文件] 报告.pdf', mediaAvailable: false }))
      .toEqual({ kind: 'file', text: '[文件] 报告.pdf', mediaUrl: '', missingNote: '原文件已不在本机' })
  })
})

describe('time and ordering helpers', () => {
  it('round-trips datetime-local values in local time', () => {
    const value = epochToDatetimeLocal(1700000123)
    expect(value).toMatch(/^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}$/)
    expect(datetimeLocalToEpoch(value)).toBe(1700000123)
    expect(datetimeLocalToEpoch('not a time')).toBe(0)
  })

  it('inserts after messages with the same or earlier time', () => {
    const list = [{ id: 'a', createTime: 10 }, { id: 'b', createTime: 20 }, { id: 'c', createTime: 30 }]
    expect(insertMessageByTime(list, { id: 'x', createTime: 20 }).map((m) => m.id)).toEqual(['a', 'b', 'x', 'c'])
    expect(insertMessageByTime(list, { id: 'y', createTime: 99 }).map((m) => m.id)).toEqual(['a', 'b', 'c', 'y'])
  })

  it('knows whether a time falls inside the loaded window', () => {
    const list = [{ createTime: 10 }, { createTime: 30 }]
    expect(isWithinLoadedRange(list, 20)).toBe(true)
    expect(isWithinLoadedRange(list, 5)).toBe(false)
    expect(isWithinLoadedRange(list, 5, { noOlder: true })).toBe(true)
    expect(isWithinLoadedRange(list, 40, { noNewer: false })).toBe(false)
  })
})

describe('useLocalEdits', () => {
  const setup = ({ messages, aroundMessages }) => {
    const selectedAccount = ref('acct_a')
    const selectedContact = ref({ username: 'chat_a', isGroup: false })
    const allMessages = ref({ chat_a: messages })
    const normalizeMessage = createMessageNormalizer({
      apiBase: '/api',
      getSelectedAccount: () => selectedAccount.value,
      getSelectedContact: () => selectedContact.value
    })
    const api = { getChatMessagesAround: vi.fn(async () => ({ messages: aroundMessages, anchorIndex: 0 })) }
    const localEditsApi = {
      edit: vi.fn(async () => ({ status: 'success', op: { id: 'op-1' }, item: { username: 'chat_a', messageId: 'm:1' } }))
    }
    const contextMenu = ref({ visible: false, message: null })
    let edits
    const wrapper = mount(defineComponent({
      setup() {
        edits = useLocalEdits({
          api,
          localEditsApi,
          selectedAccount,
          selectedContact,
          contextMenu,
          closeContextMenu: () => { contextMenu.value = { visible: false, message: null } },
          allMessages,
          messagesMeta: ref({}),
          normalizeMessage,
          refreshSelectedMessages: vi.fn(),
          searchContext: ref({ active: false })
        })
        return () => h('div')
      }
    }))
    return { wrapper, edits, api, localEditsApi, allMessages, contextMenu }
  }

  it('saves an edit and replaces the message in place from the backend', async () => {
    const original = { id: 'm:0', renderType: 'text', content: '前一条', createTime: 1700000000 }
    const target = { id: 'm:1', renderType: 'text', content: '原来的文字', createTime: 1700000010 }
    const { edits, api, localEditsApi, allMessages } = setup({
      messages: [original, target],
      aroundMessages: [{
        id: 'm:1', renderType: 'text', content: '新的文字', createTime: 1700000010,
        localEdit: { kind: 'edit', opId: 'op-1', originalContent: '原来的文字', editedAt: 1700000100 }
      }]
    })

    edits.openLocalEditDialog(target)
    edits.localEditDialog.value.draft = '新的文字'
    await edits.submitLocalEdit()

    expect(localEditsApi.edit).toHaveBeenCalledWith({ account: 'acct_a', username: 'chat_a', messageId: 'm:1', content: '新的文字' })
    expect(api.getChatMessagesAround).toHaveBeenCalledWith(expect.objectContaining({ username: 'chat_a', anchor_id: 'm:1', before: 0, after: 0 }))
    const list = allMessages.value.chat_a
    expect(list.map((m) => m.id)).toEqual(['m:0', 'm:1'])
    expect(list[1].content).toBe('新的文字')
    expect(list[1].localEdit.originalContent).toBe('原来的文字')
    expect(edits.localEditDialog.value.open).toBe(false)
  })

  it('shows no local-edit entries for records that are not messages of the open chat', async () => {
    const { edits, contextMenu } = setup({
      messages: [{ id: 'm:1', renderType: 'text', content: 'x', createTime: 1 }],
      aroundMessages: []
    })

    contextMenu.value = { visible: true, message: { id: 'record-3', renderType: 'text', content: 'y', createTime: 1 } }
    await nextTick()
    expect(edits.localEditMenu.value.visible).toBe(false)

    contextMenu.value = { visible: true, message: { id: 'm:1', renderType: 'text', content: 'x', createTime: 1 } }
    await nextTick()
    expect(edits.localEditMenu.value.visible).toBe(true)
  })
})
