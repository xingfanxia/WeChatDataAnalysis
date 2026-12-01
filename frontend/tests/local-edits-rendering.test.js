import { mount } from '@vue/test-utils'
import { describe, expect, it, vi } from 'vitest'

import MessageItem from '~/components/chat/MessageItem.vue'

const makeState = (overrides = {}) => ({
  privacyMode: false,
  localEditBusy: false,
  selectedContact: { username: 'chat_a' },
  openMediaContextMenu: vi.fn(),
  openImagePreview: vi.fn(),
  onMessageAvatarMouseEnter: vi.fn(),
  onMessageAvatarMouseLeave: vi.fn(),
  onAvatarError: vi.fn(),
  isMentionContactProfileCardForMessage: () => false,
  contactProfileCardOpen: false,
  contactProfileCardMessageId: '',
  highlightServerIdStr: '',
  highlightMessageId: '',
  undoLocalEditOp: vi.fn(),
  openLocalNoteDialog: vi.fn(),
  resetLocalMessage: vi.fn(),
  restoreLocalHidden: vi.fn(),
  ...overrides
})

const textMessage = (overrides = {}) => ({
  id: 'm:1',
  serverIdStr: '',
  renderType: 'text',
  type: 1,
  sender: '好友',
  senderDisplayName: '好友',
  content: '显示的文字',
  createTime: 1700000000,
  isSent: false,
  isGroup: false,
  ...overrides
})

const revokeNotice = (revokedOriginal) => ({
  id: 'm:9',
  renderType: 'system',
  type: 10000,
  content: '"好友" 撤回了一条消息',
  createTime: 1700000060,
  isSent: false,
  revokedOriginal
})

const mountItem = (message, state = makeState()) => mount(MessageItem, {
  props: { message, state },
  global: {
    stubs: { ContactProfileCard: true, ChatLocationCard: true, FileTypeIcon: true, LinkCard: true, ErrorNotice: true },
    directives: { chatLazySrc: () => {}, chatMediaPerf: () => {} }
  }
})

describe('revoked original under a revoke notice', () => {
  it('shows the retained text marked as 已撤回 · 原文', () => {
    const wrapper = mountItem(revokeNotice({
      renderType: 'text', content: '撤回前的原话', mediaAvailable: false,
      senderDisplayName: '好友', isSent: false, createTime: 1700000000, retainedAt: 1700000001
    }))

    const box = wrapper.get('[data-testid="revoked-original"]')
    expect(wrapper.text()).toContain('撤回了一条消息')
    expect(box.text()).toContain('已撤回 · 原文')
    expect(box.text()).toContain('撤回前的原话')
    expect(box.find('img').exists()).toBe(false)
  })

  it('shows an image that is still on disk and opens the preview', async () => {
    const state = makeState()
    const wrapper = mountItem(revokeNotice({
      renderType: 'image', content: '[图片]', mediaAvailable: true,
      imageUrl: 'http://127.0.0.1:18080/api/chat/media/image?md5=abc', isSent: true
    }), state)

    const img = wrapper.get('[data-testid="revoked-original"] img')
    expect(img.attributes('src')).toBe('http://127.0.0.1:18080/api/chat/media/image?md5=abc')
    expect(wrapper.text()).not.toContain('原图已不在本机')
    await img.trigger('click')
    expect(state.openImagePreview).toHaveBeenCalledWith('http://127.0.0.1:18080/api/chat/media/image?md5=abc')
  })

  it('shows a typed placeholder when the image is no longer on disk', () => {
    const wrapper = mountItem(revokeNotice({
      renderType: 'image', content: '[图片]', mediaAvailable: false, imageUrl: ''
    }))

    const box = wrapper.get('[data-testid="revoked-original"]')
    expect(box.find('img').exists()).toBe(false)
    expect(box.text()).toContain('[图片]')
    expect(box.text()).toContain('原图已不在本机')
  })

  it('does not show media when the backend says it is unavailable even if a URL is present', () => {
    const wrapper = mountItem(revokeNotice({
      renderType: 'image', content: '[图片]', mediaAvailable: false, imageUrl: '/api/chat/media/image?md5=abc'
    }))
    expect(wrapper.find('[data-testid="revoked-original"] img').exists()).toBe(false)
  })
})

describe('local edit markers', () => {
  it('marks an edited message and undoes the edit from the original-text view', async () => {
    const state = makeState()
    const message = textMessage({
      localEdit: { kind: 'edit', opId: 'op-5', originalContent: '原来的文字', editedAt: 1700000100 }
    })
    const wrapper = mountItem(message, state)

    const marker = wrapper.get('[data-testid="local-edit-marker"]')
    expect(marker.text()).toBe('已编辑（仅本应用）')
    expect(wrapper.find('[data-testid="local-edit-original"]').exists()).toBe(false)

    await marker.trigger('click')
    expect(wrapper.get('[data-testid="local-edit-original"]').text()).toContain('原来的文字')

    await wrapper.get('[data-testid="local-edit-undo"]').trigger('click')
    expect(state.undoLocalEditOp).toHaveBeenCalledTimes(1)
    expect(state.undoLocalEditOp.mock.calls[0][0].id).toBe('m:1')
    expect(state.undoLocalEditOp.mock.calls[0][1]).toBe('op-5')
  })

  it('labels a local addition and draws its bubble differently', () => {
    const wrapper = mountItem(textMessage({
      id: 'local:op-7',
      isSent: true,
      content: '补录的话',
      localOnly: true,
      localAdd: { opId: 'op-7', addedAt: 1700000300 }
    }))

    expect(wrapper.get('[data-testid="local-only-badge"]').text()).toBe('本地补录')
    expect(wrapper.find('.local-only-message').exists()).toBe(true)
    expect(wrapper.find('.local-only-message .msg-bubble').text()).toContain('补录的话')
  })

  it('shows a note line that opens the note editor', async () => {
    const state = makeState()
    const wrapper = mountItem(textMessage({ localNote: { opId: 'op-3', text: '记得回复', notedAt: 1700000100 } }), state)

    const note = wrapper.get('[data-testid="local-note"]')
    expect(note.text()).toBe('备注：记得回复')
    await note.trigger('click')
    expect(state.openLocalNoteDialog).toHaveBeenCalledTimes(1)
  })

  it('shows a conflict marker with a way to clear the stale edits', async () => {
    const state = makeState()
    const wrapper = mountItem(textMessage({
      localConflict: { reason: 'changed', message: '原消息已在微信里变化', opIds: ['op-1'], kinds: ['edit'] }
    }), state)

    const marker = wrapper.get('[data-testid="local-conflict-marker"]')
    expect(marker.text()).toBe('本地修改未生效：原消息已变化')
    expect(marker.attributes('title')).toBe('原消息已在微信里变化')
    await wrapper.findAll('button').find((b) => b.text() === '清除').trigger('click')
    expect(state.resetLocalMessage).toHaveBeenCalledTimes(1)
  })

  it('renders a hidden around-anchor as a placeholder with 恢复', async () => {
    const state = makeState()
    const wrapper = mountItem(textMessage({ localHidden: { opId: 'op-4', hiddenAt: 1700000100 } }), state)

    const placeholder = wrapper.get('[data-testid="local-hidden-placeholder"]')
    expect(placeholder.text()).toContain('已隐藏的消息（仅本应用）')
    expect(wrapper.text()).not.toContain('显示的文字')
    await placeholder.get('button').trigger('click')
    expect(state.restoreLocalHidden).toHaveBeenCalledTimes(1)
  })

  it('blurs edited text in privacy mode but keeps the scope label readable', async () => {
    const wrapper = mountItem(textMessage({
      localEdit: { kind: 'edit', opId: 'op-5', originalContent: '原来的文字', editedAt: 1700000100 },
      localNote: { opId: 'op-3', text: '记得回复', notedAt: 1700000100 }
    }), makeState({ privacyMode: true }))

    const marker = wrapper.get('[data-testid="local-edit-marker"]')
    expect(marker.classes()).not.toContain('privacy-blur')
    expect(marker.attributes('title')).not.toContain('原来的文字')
    await marker.trigger('click')
    expect(wrapper.get('[data-testid="local-edit-original"] .privacy-blur').text()).toBe('原来的文字')
    expect(wrapper.get('[data-testid="local-note"] .privacy-blur').text()).toBe('记得回复')
  })
})
