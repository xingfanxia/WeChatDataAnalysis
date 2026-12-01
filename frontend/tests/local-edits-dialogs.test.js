import { mount } from '@vue/test-utils'
import { nextTick, ref } from 'vue'
import { afterEach, describe, expect, it, vi } from 'vitest'

import LocalEditDialogs from '~/components/chat/LocalEditDialogs.vue'

const closed = () => ({ open: false, message: null, username: '', draft: '' })

const makeState = (overrides = {}) => ({
  privacyMode: ref(false),
  localEditBusy: ref(false),
  selectedContact: ref({ username: 'chat_a' }),
  localEditDialog: ref({ ...closed(), original: '' }),
  localNoteDialog: ref(closed()),
  localAddDialog: ref({ open: false, username: '', isGroup: false, content: '', time: '', sender: 'me' }),
  localAddSenderOptions: ref([]),
  localEditsPanel: ref({ open: false, scope: 'chat', loading: false, error: '', data: null }),
  submitLocalEdit: vi.fn(),
  closeLocalEditDialog: vi.fn(),
  undoLocalEditOp: vi.fn(),
  submitLocalNote: vi.fn(),
  closeLocalNoteDialog: vi.fn(),
  deleteLocalNote: vi.fn(),
  submitLocalAdd: vi.fn(),
  closeLocalAddDialog: vi.fn(),
  closeLocalEditsPanel: vi.fn(),
  setLocalEditsPanelScope: vi.fn(),
  loadLocalEditsPanel: vi.fn(),
  resetLocalChat: vi.fn(),
  locateLocalEditItem: vi.fn(),
  undoListingItem: vi.fn(),
  resetListingItem: vi.fn(),
  restoreListingItem: vi.fn(),
  ...overrides
})

const mountDialogs = (state) => mount(LocalEditDialogs, {
  props: { state },
  attachTo: document.body,
  global: { stubs: { EditedMessagePreview: true, ErrorNotice: true } }
})

const buttonByText = (text) => Array.from(document.body.querySelectorAll('button')).find((b) => b.textContent.trim() === text)

afterEach(() => {
  document.body.innerHTML = ''
})

describe('local edit dialogs', () => {
  it('edits through the shared dialog state and says the change stays in this app', async () => {
    const message = { id: 'm:1', renderType: 'text', content: '原来的文字', isSent: false }
    const state = makeState({
      localEditDialog: ref({ open: true, message, username: 'chat_a', draft: '原来的文字', original: '原来的文字' })
    })
    const wrapper = mountDialogs(state)
    await nextTick()

    expect(document.body.textContent).toContain('仅在本应用中生效，不会修改微信')
    expect(document.body.textContent).not.toMatch(/会员|试用|每项一次/)
    const textarea = document.body.querySelector('textarea')
    textarea.value = '新的文字'
    textarea.dispatchEvent(new Event('input'))
    expect(state.localEditDialog.value.draft).toBe('新的文字')

    buttonByText('保存修改').click()
    expect(state.submitLocalEdit).toHaveBeenCalledTimes(1)
    wrapper.unmount()
  })

  it('lists local edits with their scope and per-item actions', async () => {
    const item = {
      messageId: 'm:5', username: 'chat_a', conversationName: '会话甲', localOnly: false,
      createTime: 1700000000, senderUsername: 'friend_a', senderDisplayName: '好友', isSent: false,
      renderType: 'text', originalContent: '原文', currentContent: '改后', hidden: true, edited: true,
      note: '备注一下', conflict: null,
      ops: [
        { id: 1, kind: 'edit', createdAt: 10, undoneAt: null },
        { id: 2, kind: 'hide', createdAt: 20, undoneAt: null },
        { id: 3, kind: 'note', createdAt: 30, undoneAt: 31 }
      ],
      lastChangedAt: 31
    }
    const state = makeState({
      localEditsPanel: ref({
        open: true, scope: 'all', loading: false, error: '',
        data: { counts: { messages: 1, edit: 1, hide: 1, note: 1, add: 0, conflicts: 0 }, items: [item] }
      })
    })
    const wrapper = mountDialogs(state)
    await nextTick()

    const text = document.body.textContent
    expect(text).toContain('会话甲')
    expect(text).toContain('1 条消息 · 修改 1 · 隐藏 1 · 备注 1')
    expect(text).toContain('原文')
    expect(text).toContain('改后')

    buttonByText('撤销上次隐藏').click()
    expect(state.undoListingItem).toHaveBeenCalledWith(item)
    buttonByText('恢复显示').click()
    expect(state.restoreListingItem).toHaveBeenCalledWith(item)
    buttonByText('定位').click()
    expect(state.locateLocalEditItem).toHaveBeenCalledWith(item)
    // The per-chat reset only appears on the 当前会话 tab.
    expect(buttonByText('重置这个会话')).toBeUndefined()
    wrapper.unmount()
  })
})
