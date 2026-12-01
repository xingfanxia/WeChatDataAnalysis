// Fork: chat-page wiring for local message edits ("本地修改").
// What the overlay is (and is not) is documented in lib/chat/local-editing.js.
//
// After a mutation the affected message is re-read through
// /api/chat/messages/around (before=0, after=0) and replaced in place, so the
// overlay shows without reloading the chat or losing the scroll position.
import { computed, nextTick, ref, watch } from 'vue'
import { showErrorAlert } from '~/composables/useErrorNotice'
import { createLocalEditsApi } from '~/lib/chat/local-edits-api'
import {
  LOCAL_MESSAGE_EDITING_ENABLED,
  datetimeLocalToEpoch,
  epochToDatetimeLocal,
  getLastActiveListingOp,
  getLastMessageLocalOp,
  getLocalEditMenu,
  getMessageLocalOps,
  insertMessageByTime,
  isWithinLoadedRange
} from '~/lib/chat/local-editing'

const DEFAULT_CHAT_SOURCE = 'auto'
const MAX_NOTE_UNDO_STEPS = 20
const MAX_ADD_SENDER_OPTIONS = 200
const VOICE_TRANSCRIPT_KEYS = [
  'voiceTranscript',
  'voiceTranscriptStatus',
  'voiceTranscriptError',
  'voiceTranscriptLanguage',
  'voiceTranscriptModel'
]

const isLocalMessageId = (id) => String(id || '').startsWith('local:')

const confirmAction = (text) => {
  if (typeof window === 'undefined' || typeof window.confirm !== 'function') return true
  return window.confirm(text)
}

const closedEditDialog = () => ({ open: false, message: null, username: '', draft: '', original: '' })
const closedNoteDialog = () => ({ open: false, message: null, username: '', draft: '' })
const closedAddDialog = () => ({ open: false, username: '', isGroup: false, content: '', time: '', sender: 'me' })
const closedPanel = () => ({ open: false, scope: 'chat', loading: false, error: '', data: null })

export const useLocalEdits = ({
  api,
  apiBase,
  localEditsApi,
  selectedAccount,
  selectedContact,
  contextMenu,
  closeContextMenu,
  allMessages,
  messagesMeta,
  normalizeMessage,
  refreshSelectedMessages,
  searchContext,
  exitSearchContext,
  scrollToMessageId,
  flashMessage,
  locateByAnchorId
}) => {
  const editsApi = localEditsApi || createLocalEditsApi({ apiBase })
  const localEditBusy = ref(false)
  const localEditDialog = ref(closedEditDialog())
  const localNoteDialog = ref(closedNoteDialog())
  const localAddDialog = ref(closedAddDialog())
  const localEditsPanel = ref(closedPanel())

  const account = () => String(selectedAccount?.value || '').trim()
  const selectedUsername = () => String(selectedContact?.value?.username || '').trim()
  const loadedMessages = (username) => {
    const list = allMessages?.value?.[username]
    return Array.isArray(list) ? list : []
  }

  // ---- context menu --------------------------------------------------------

  // Only messages of the open chat get local-edit entries; the same context
  // menu also opens for records inside merged chat-history windows.
  const isLoadedChatMessage = (message) => {
    const id = String(message?.id ?? '').trim()
    const username = selectedUsername()
    if (!id || !username) return false
    return loadedMessages(username).some((item) => String(item?.id ?? '') === id)
  }

  const localEditMenu = computed(() => {
    const message = contextMenu?.value?.message
    return getLocalEditMenu(message && isLoadedChatMessage(message) ? message : null)
  })

  // ---- keeping the loaded chat in sync -------------------------------------

  const mergeClientState = (previous, next) => {
    if (!previous || !next) return next
    const merged = { ...next }
    if (!String(next.voiceTranscript || '').trim() && String(previous.voiceTranscript || '').trim()) {
      for (const key of VOICE_TRANSCRIPT_KEYS) merged[key] = previous[key]
    }
    return merged
  }

  const patchList = (list, messageId, next) => {
    if (!Array.isArray(list)) return null
    const id = String(messageId)
    const index = list.findIndex((item) => String(item?.id ?? '') === id)
    if (index < 0) return null
    const copy = list.slice()
    if (next) copy.splice(index, 1, mergeClientState(list[index], next))
    else copy.splice(index, 1)
    return copy
  }

  // Replace (or remove, when `next` is null) a loaded message; also patches the
  // list saved by the search-context mode so leaving it shows the change.
  const replaceLoadedMessage = (username, messageId, next) => {
    const patched = patchList(allMessages.value?.[username], messageId, next)
    if (patched) allMessages.value = { ...allMessages.value, [username]: patched }
    const context = searchContext?.value
    if (context?.active && context.username === username) {
      const saved = patchList(context.savedMessages, messageId, next)
      if (saved) context.savedMessages = saved
    }
    return !!patched
  }

  const fetchMessage = async (username, messageId) => {
    const response = await api.getChatMessagesAround({
      account: account(),
      username,
      anchor_id: messageId,
      before: 0,
      after: 0,
      source: DEFAULT_CHAT_SOURCE
    })
    const raw = Array.isArray(response?.messages) ? response.messages : []
    const id = String(messageId)
    const hit = raw.find((item) => String(item?.id ?? '') === id)
    if (hit) return hit
    const anchorIndex = Number(response?.anchorIndex ?? -1)
    if (String(response?.anchorId ?? '') === id && raw[anchorIndex]) return raw[anchorIndex]
    return null
  }

  const loadedRangeFlags = (username) => {
    const context = searchContext?.value
    if (context?.active && context.username === username) {
      return { noOlder: !context.hasMoreBefore, noNewer: !context.hasMoreAfter }
    }
    const meta = messagesMeta?.value?.[username] || {}
    return { noOlder: !meta.hasMore, noNewer: true }
  }

  const insertIntoView = async (username, message, { locate = false } = {}) => {
    if (!message?.id) return false
    if (replaceLoadedMessage(username, message.id, message)) return true
    const list = loadedMessages(username)
    if (isWithinLoadedRange(list, message.createTime, loadedRangeFlags(username))) {
      allMessages.value = { ...allMessages.value, [username]: insertMessageByTime(list, message) }
      if (locate) {
        await nextTick()
        const ok = await scrollToMessageId?.(message.id)
        if (ok) flashMessage?.(message.id)
      }
      return true
    }
    if (locate && typeof locateByAnchorId === 'function') {
      return !!(await locateByAnchorId({ targetUsername: username, anchorId: String(message.id), kind: 'message', label: '' }))
    }
    return false
  }

  const syncMessageInView = async (username, messageId) => {
    const target = String(username || '').trim()
    const id = String(messageId || '').trim()
    if (!target || !id || target !== selectedUsername()) return
    const accountAtStart = account()
    const stillCurrent = () => accountAtStart === account() && target === selectedUsername()
    let raw = null
    try {
      raw = await fetchMessage(target, id)
    } catch (error) {
      if (!stillCurrent()) return
      const status = Number(error?.status || error?.statusCode || 0)
      if (isLocalMessageId(id) && (status === 400 || status === 404)) {
        replaceLoadedMessage(target, id, null)
        return
      }
      await refreshSelectedMessages?.()
      return
    }
    if (!stillCurrent()) return
    if (!raw) {
      // Not visible any more (an undone local addition, or hidden).
      replaceLoadedMessage(target, id, null)
      return
    }
    await insertIntoView(target, normalizeMessage(raw))
  }

  // ---- running mutations ---------------------------------------------------

  const reloadPanelIfOpen = () => {
    if (localEditsPanel.value.open) void loadLocalEditsPanel()
  }

  const runMutation = async (fallbackLabel, call, after) => {
    if (localEditBusy.value) return null
    localEditBusy.value = true
    try {
      const result = (await call()) || {}
      try {
        await after?.(result)
      } catch (error) {
        console.warn('[local-edits] refresh after change failed', error)
      }
      reloadPanelIfOpen()
      return result
    } catch (error) {
      showErrorAlert(error?.message || `${fallbackLabel}失败`)
      return null
    } finally {
      localEditBusy.value = false
    }
  }

  const syncFromResult = (result, username, messageId) => syncMessageInView(
    result?.item?.username || username,
    result?.item?.messageId || messageId
  )

  const messageTarget = (message) => ({
    account: account(),
    username: selectedUsername(),
    messageId: String(message?.id ?? '')
  })

  // ---- edit text -----------------------------------------------------------

  const openLocalEditDialog = (message) => {
    if (!message) return
    localEditDialog.value = {
      open: true,
      message,
      username: selectedUsername(),
      draft: String(message.content ?? ''),
      original: String(message.localEdit?.originalContent ?? message.content ?? '')
    }
  }

  const closeLocalEditDialog = () => {
    localEditDialog.value = closedEditDialog()
  }

  const submitLocalEdit = async () => {
    const dialog = localEditDialog.value
    if (!dialog.open || !dialog.message) return
    const content = String(dialog.draft ?? '')
    if (!content.trim()) {
      showErrorAlert('修改后的文字不能为空')
      return
    }
    if (content === String(dialog.message.content ?? '')) {
      closeLocalEditDialog()
      return
    }
    const messageId = String(dialog.message.id)
    const username = dialog.username
    await runMutation('修改', () => editsApi.edit({ account: account(), username, messageId, content }), async (result) => {
      closeLocalEditDialog()
      await syncFromResult(result, username, messageId)
    })
  }

  const undoLocalEditOp = async (message, opId) => {
    const id = String(opId ?? '').trim()
    if (!message || !id) return
    const { username, messageId } = messageTarget(message)
    const removesMessage = message.localOnly && message.localAdd?.opId === id
    if (removesMessage && !confirmAction('删除这条本地补录的消息？只影响本应用的显示。')) return
    await runMutation('撤销', () => editsApi.undo({ account: account(), opId: id }), async (result) => {
      if (localEditDialog.value.message?.id === message.id) closeLocalEditDialog()
      await syncFromResult(result, username, messageId)
    })
  }

  // ---- notes ---------------------------------------------------------------

  const openLocalNoteDialog = (message) => {
    if (!message) return
    localNoteDialog.value = {
      open: true,
      message,
      username: selectedUsername(),
      draft: String(message.localNote?.text ?? '')
    }
  }

  const closeLocalNoteDialog = () => {
    localNoteDialog.value = closedNoteDialog()
  }

  const submitLocalNote = async () => {
    const dialog = localNoteDialog.value
    if (!dialog.open || !dialog.message) return
    const note = String(dialog.draft ?? '').trim()
    if (!note) {
      if (dialog.message.localNote) await deleteLocalNote()
      else showErrorAlert('备注不能为空')
      return
    }
    if (note === String(dialog.message.localNote?.text ?? '')) {
      closeLocalNoteDialog()
      return
    }
    const messageId = String(dialog.message.id)
    const username = dialog.username
    await runMutation('保存备注', () => editsApi.note({ account: account(), username, messageId, note }), async (result) => {
      closeLocalNoteDialog()
      await syncFromResult(result, username, messageId)
    })
  }

  // A note may have been changed several times; deleting it undoes every
  // active note operation of the message.
  const deleteLocalNote = async () => {
    const dialog = localNoteDialog.value
    const opId = String(dialog.message?.localNote?.opId ?? '').trim()
    if (!dialog.open || !opId) return
    const messageId = String(dialog.message.id)
    const username = dialog.username
    await runMutation('删除备注', async () => {
      let result = await editsApi.undo({ account: account(), opId })
      for (let step = 0; step < MAX_NOTE_UNDO_STEPS; step += 1) {
        const remaining = (Array.isArray(result?.item?.ops) ? result.item.ops : [])
          .filter((op) => op && op.kind === 'note')
        const next = getLastActiveListingOp({ ops: remaining })
        if (!next) break
        result = await editsApi.undo({ account: account(), opId: String(next.id) })
      }
      return result
    }, async (result) => {
      closeLocalNoteDialog()
      await syncFromResult(result, username, messageId)
    })
  }

  // ---- hide / restore / reset ----------------------------------------------

  const hideLocalMessage = async (message) => {
    if (!message) return
    const target = messageTarget(message)
    await runMutation('隐藏', () => editsApi.hide(target), (result) => syncFromResult(result, target.username, target.messageId))
  }

  const restoreLocalHidden = async (message) => {
    if (!message) return
    const target = messageTarget(message)
    await runMutation('恢复', () => editsApi.restore(target), (result) => syncFromResult(result, target.username, target.messageId))
  }

  const undoLastLocalOp = async (message) => {
    const op = getLastMessageLocalOp(message)
    if (op) await undoLocalEditOp(message, op.opId)
  }

  const resetLocalMessage = async (message) => {
    if (!message) return
    const question = message.localOnly
      ? '删除这条本地补录的消息？只影响本应用的显示。'
      : '撤销这条消息在本应用里的全部本地修改？微信里的记录本来就没有被改动。'
    if (!confirmAction(question)) return
    const target = messageTarget(message)
    await runMutation('重置', () => editsApi.resetMessage(target), (result) => syncFromResult(result, target.username, target.messageId))
  }

  const resetLocalChat = async () => {
    const username = selectedUsername()
    if (!username) return
    const count = Number(localEditsPanel.value.data?.counts?.messages || 0)
    const scope = count > 0 ? `这个会话中 ${count} 条消息的` : '这个会话中的'
    if (!confirmAction(`撤销${scope}全部本地修改（包括补录的消息）？只影响本应用的显示，微信里的记录本来就没有被改动。`)) return
    await runMutation('重置会话', () => editsApi.resetChat({ account: account(), username }), async () => {
      if (username !== selectedUsername()) return
      if (searchContext?.value?.active) await exitSearchContext?.()
      await refreshSelectedMessages?.()
    })
  }

  // ---- add (补录) ----------------------------------------------------------

  const localAddSenderOptions = computed(() => {
    const dialog = localAddDialog.value
    if (!dialog.open) return []
    if (!dialog.isGroup) {
      return [
        { value: 'me', label: '我' },
        { value: 'other', label: '对方' }
      ]
    }
    const options = [
      { value: 'me', label: '我' },
      { value: 'other', label: '群成员（未指定）' }
    ]
    const seen = new Set(['me', 'other'])
    for (const message of loadedMessages(dialog.username)) {
      const username = String(message?.senderUsername || '').trim()
      if (message?.isSent || !username || seen.has(username)) continue
      seen.add(username)
      options.push({ value: username, label: String(message.senderDisplayName || username) })
      if (options.length >= MAX_ADD_SENDER_OPTIONS) break
    }
    return options
  })

  const openLocalAddDialog = ({ afterMessage = null } = {}) => {
    const username = selectedUsername()
    if (!username) return
    const anchorTime = Number(afterMessage?.createTime || 0)
    const time = anchorTime > 0 ? anchorTime + 1 : Math.floor(Date.now() / 1000)
    localAddDialog.value = {
      open: true,
      username,
      isGroup: !!(selectedContact?.value?.isGroup || username.endsWith('@chatroom')),
      content: '',
      time: epochToDatetimeLocal(time),
      sender: 'me'
    }
  }

  const closeLocalAddDialog = () => {
    localAddDialog.value = closedAddDialog()
  }

  const buildLocalAdditionRaw = ({ username, messageId, opId, addedAt, content, createTime, isSent, senderUsername }) => {
    const list = loadedMessages(username)
    const peer = isSent
      ? list.find((item) => item?.isSent && item?.avatar)
      : (senderUsername ? list.find((item) => item?.senderUsername === senderUsername) : null)
    return {
      id: messageId,
      localId: 0,
      serverId: 0,
      type: 1,
      renderType: 'text',
      content,
      createTime,
      isSent,
      username,
      senderUsername: isSent ? '' : senderUsername,
      senderDisplayName: isSent ? '' : String(peer?.senderDisplayName || ''),
      senderAvatar: peer?.avatar || null,
      localOnly: true,
      localAdd: { opId, addedAt }
    }
  }

  const submitLocalAdd = async () => {
    const dialog = localAddDialog.value
    if (!dialog.open || !dialog.username) return
    const content = String(dialog.content ?? '')
    if (!content.trim()) {
      showErrorAlert('补录的内容不能为空')
      return
    }
    const createTime = datetimeLocalToEpoch(dialog.time)
    if (!createTime) {
      showErrorAlert('请选择补录消息的时间')
      return
    }
    const username = dialog.username
    const isSent = dialog.sender === 'me'
    const senderUsername = dialog.isGroup && !isSent && dialog.sender !== 'other' ? String(dialog.sender) : ''
    const request = { account: account(), username, content, createTime, isSent, senderUsername }
    await runMutation('补录', () => editsApi.add(request), async (result) => {
      closeLocalAddDialog()
      const opId = String(result?.op?.id ?? '').trim()
      const messageId = String(result?.item?.messageId || (opId ? `local:${opId}` : '')).trim()
      if (!messageId || username !== selectedUsername()) return
      let raw = null
      try {
        raw = await fetchMessage(username, messageId)
      } catch {}
      if (username !== selectedUsername()) return
      if (!raw) {
        raw = buildLocalAdditionRaw({
          username,
          messageId,
          opId,
          addedAt: Number(result?.op?.createdAt || Math.floor(Date.now() / 1000)),
          content,
          createTime,
          isSent,
          senderUsername
        })
      }
      await insertIntoView(username, normalizeMessage(raw), { locate: true })
    })
  }

  // ---- listing panel -------------------------------------------------------

  let panelSeq = 0
  const loadLocalEditsPanel = async () => {
    const panel = localEditsPanel.value
    if (!panel.open) return
    const seq = ++panelSeq
    const username = panel.scope === 'chat' ? selectedUsername() : ''
    if (panel.scope === 'chat' && !username) {
      panel.data = null
      panel.loading = false
      return
    }
    panel.loading = true
    panel.error = ''
    try {
      const data = await editsApi.list({ account: account(), username })
      if (seq === panelSeq) localEditsPanel.value.data = data
    } catch (error) {
      if (seq === panelSeq) localEditsPanel.value.error = error?.message || '读取本地修改失败'
    } finally {
      if (seq === panelSeq) localEditsPanel.value.loading = false
    }
  }

  const openLocalEditsPanel = (scope = 'chat') => {
    const nextScope = scope === 'all' || !selectedUsername() ? 'all' : 'chat'
    localEditsPanel.value = { ...closedPanel(), open: true, scope: nextScope, loading: true }
    void loadLocalEditsPanel()
  }

  const closeLocalEditsPanel = () => {
    panelSeq += 1
    localEditsPanel.value = closedPanel()
  }

  const setLocalEditsPanelScope = (scope) => {
    const nextScope = scope === 'all' ? 'all' : 'chat'
    if (localEditsPanel.value.scope === nextScope) return
    localEditsPanel.value = { ...localEditsPanel.value, scope: nextScope, data: null }
    void loadLocalEditsPanel()
  }

  const locateLocalEditItem = async (item) => {
    const username = String(item?.username || '').trim()
    const messageId = String(item?.messageId || '').trim()
    if (!username || !messageId || typeof locateByAnchorId !== 'function') return
    closeLocalEditsPanel()
    await locateByAnchorId({ targetUsername: username, anchorId: messageId, kind: 'message', label: '' })
  }

  const listingTarget = (item) => ({
    account: account(),
    username: String(item?.username || ''),
    messageId: String(item?.messageId || '')
  })

  const undoListingItem = async (item) => {
    const op = getLastActiveListingOp(item)
    if (!op) return
    if (item.localOnly && op.kind === 'add' && !confirmAction('删除这条本地补录的消息？只影响本应用的显示。')) return
    const target = listingTarget(item)
    await runMutation('撤销', () => editsApi.undo({ account: target.account, opId: String(op.id) }), (result) => (
      syncFromResult(result, target.username, target.messageId)
    ))
  }

  const resetListingItem = async (item) => {
    const question = item?.localOnly
      ? '删除这条本地补录的消息？只影响本应用的显示。'
      : '撤销这条消息在本应用里的全部本地修改？微信里的记录本来就没有被改动。'
    if (!item || !confirmAction(question)) return
    const target = listingTarget(item)
    await runMutation('重置', () => editsApi.resetMessage(target), (result) => (
      syncFromResult(result, target.username, target.messageId)
    ))
  }

  const restoreListingItem = async (item) => {
    if (!item) return
    const target = listingTarget(item)
    await runMutation('恢复', () => editsApi.restore(target), (result) => (
      syncFromResult(result, target.username, target.messageId)
    ))
  }

  // ---- context-menu dispatch -------------------------------------------------

  const onLocalEditMenuAction = (action) => {
    const message = contextMenu?.value?.message
    const menu = localEditMenu.value
    closeContextMenu?.()
    if (!message || !menu.visible) return
    if (action === 'edit' && menu.canEdit) openLocalEditDialog(message)
    else if (action === 'note' && menu.canNote) openLocalNoteDialog(message)
    else if (action === 'addAfter' && menu.canAddAfter) openLocalAddDialog({ afterMessage: message })
    else if (action === 'hide' && menu.canHide) void hideLocalMessage(message)
    else if (action === 'undoLast' && menu.canUndoLast) void undoLastLocalOp(message)
    else if (action === 'reset' && menu.canReset) void resetLocalMessage(message)
  }

  const closeAllLocalEditDialogs = () => {
    closeLocalEditDialog()
    closeLocalNoteDialog()
    closeLocalAddDialog()
  }

  watch(() => selectedAccount?.value, () => {
    closeAllLocalEditDialogs()
    closeLocalEditsPanel()
  })

  watch(() => selectedContact?.value?.username, () => {
    closeAllLocalEditDialogs()
    if (localEditsPanel.value.open && localEditsPanel.value.scope === 'chat') void loadLocalEditsPanel()
  })

  return {
    localMessageEditingEnabled: LOCAL_MESSAGE_EDITING_ENABLED,
    localEditBusy,
    localEditMenu,
    localEditDialog,
    localNoteDialog,
    localAddDialog,
    localAddSenderOptions,
    localEditsPanel,
    getMessageLocalOps,
    onLocalEditMenuAction,
    openLocalEditDialog,
    closeLocalEditDialog,
    submitLocalEdit,
    undoLocalEditOp,
    openLocalNoteDialog,
    closeLocalNoteDialog,
    submitLocalNote,
    deleteLocalNote,
    hideLocalMessage,
    restoreLocalHidden,
    undoLastLocalOp,
    resetLocalMessage,
    resetLocalChat,
    openLocalAddDialog,
    closeLocalAddDialog,
    submitLocalAdd,
    openLocalEditsPanel,
    closeLocalEditsPanel,
    setLocalEditsPanelScope,
    loadLocalEditsPanel,
    locateLocalEditItem,
    undoListingItem,
    resetListingItem,
    restoreListingItem
  }
}
