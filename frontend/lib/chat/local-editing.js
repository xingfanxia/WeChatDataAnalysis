// Fork: local message edits ("本地修改", LW-2) and retained revoked originals
// ("防撤回显示", LW-1).
//
// Local edits are an overlay kept by this app's backend (`/api/local-edits/...`):
// edited text, hidden messages, notes and locally added messages change only
// what this app shows. Nothing is written to WeChat, the phone, or anyone
// else's copy of the chat, and every operation can be undone. Financial
// records (transfers, red packets, payment notices) are never editable.
// The overlay is UI-only: agents and the AI assistant cannot create edits.
//
// The chat UI wiring lives in composables/chat/useLocalEdits.js; the HTTP
// helpers are in lib/chat/local-edits-api.js.
export const LOCAL_MESSAGE_EDITING_ENABLED = true

export const LOCAL_EDIT_SCOPE_NOTE = '仅在本应用中生效，不会修改微信，也不会改变手机或对方的聊天记录。'

const FINANCIAL_RENDER_TYPES = new Set(['transfer', 'redPacket'])

const renderTypeOf = (message) => String(message?.renderType || '').trim()

export const isFinancialMessage = (message) => FINANCIAL_RENDER_TYPES.has(renderTypeOf(message))

export const isLocalOnlyMessage = (message) => !!message?.localOnly

// Active local operations a message carries, newest last. Conflicted ops are
// not listed: they did not apply and are cleared with "重置这条消息".
export const getMessageLocalOps = (message) => {
  if (!message || typeof message !== 'object') return []
  const ops = []
  const push = (kind, source, atKey) => {
    const opId = String(source?.opId ?? '').trim()
    if (!opId) return
    ops.push({ kind, opId, at: Number(source?.[atKey] || 0) })
  }
  if (message.localAdd) push('add', message.localAdd, 'addedAt')
  if (message.localEdit) push('edit', message.localEdit, 'editedAt')
  if (message.localNote) push('note', message.localNote, 'notedAt')
  if (message.localHidden) push('hide', message.localHidden, 'hiddenAt')
  return ops.sort((a, b) => a.at - b.at)
}

export const getLastMessageLocalOp = (message) => {
  const ops = getMessageLocalOps(message)
  return ops.length ? ops[ops.length - 1] : null
}

// Which local-edit context menu entries apply to a chat message.
export const getLocalEditMenu = (message) => {
  const none = {
    visible: false, canEdit: false, canNote: false, canAddAfter: false,
    canHide: false, canUndoLast: false, canReset: false,
    noteLabel: '添加备注', resetLabel: '重置这条消息'
  }
  if (!LOCAL_MESSAGE_EDITING_ENABLED || !message || typeof message !== 'object') return none
  const renderType = renderTypeOf(message)
  if (renderType === 'system' || message.localHidden) return none

  const localOnly = isLocalOnlyMessage(message)
  const financial = isFinancialMessage(message)
  const editable = !financial && (localOnly || renderType === 'text' || renderType === 'quote')
  const hasOps = getMessageLocalOps(message).length > 0
  const conflict = !!message.localConflict
  const menu = {
    visible: true,
    canEdit: editable,
    canNote: !financial,
    canAddAfter: Number(message.createTime || 0) > 0,
    canHide: !financial && !localOnly,
    canUndoLast: hasOps && !(localOnly && getMessageLocalOps(message).length === 1),
    canReset: hasOps || conflict,
    noteLabel: message.localNote ? '修改备注' : '添加备注',
    resetLabel: localOnly ? '删除这条补录' : '重置这条消息'
  }
  return menu
}

const MEDIA_MISSING_NOTE = {
  image: '原图已不在本机',
  emoji: '原表情已不在本机',
  video: '原视频已不在本机',
  voice: '原语音已不在本机',
  file: '原文件已不在本机'
}

const MEDIA_FALLBACK_LABEL = {
  image: '[图片]',
  emoji: '[表情]',
  video: '[视频]',
  voice: '[语音]',
  file: '[文件]'
}

// View model for the original of a revoked message. Media is shown only when
// the backend says it is still on disk and gave a URL; otherwise a typed
// placeholder ("[图片] 原图已不在本机").
export const describeRevokedOriginal = (original) => {
  if (!original || typeof original !== 'object') return null
  const renderType = String(original.renderType || '').trim() || 'text'
  const content = String(original.content || '').trim()
  const title = String(original.title || '').trim()
  const available = original.mediaAvailable === true
  const kind = Object.prototype.hasOwnProperty.call(MEDIA_FALLBACK_LABEL, renderType) ? renderType : 'text'

  if (kind === 'text') {
    const quote = [original.quoteTitle, original.quoteContent].map((v) => String(v || '').trim()).filter(Boolean).join('：')
    return { kind, text: content || title || '（原文为空）', mediaUrl: '', missingNote: '', ...(quote ? { quote } : {}) }
  }

  const label = content || (kind === 'file' && title ? `${MEDIA_FALLBACK_LABEL.file} ${title}` : MEDIA_FALLBACK_LABEL[kind])
  const mediaUrl = String(
    kind === 'image' || kind === 'emoji' ? original.imageUrl
      : kind === 'video' ? original.videoThumbUrl
        : kind === 'voice' ? original.voiceUrl
          : ''
  ).trim()

  if (kind === 'file') {
    return { kind, text: label, mediaUrl: '', missingNote: available ? '' : MEDIA_MISSING_NOTE.file }
  }
  if (available && mediaUrl) {
    return { kind, text: kind === 'image' || kind === 'emoji' ? '' : label, mediaUrl, missingNote: '' }
  }
  return { kind, text: label, mediaUrl: '', missingNote: MEDIA_MISSING_NOTE[kind] }
}

// Retained media may be served from any backend route, so accept absolute
// URLs and `/api/...` paths, and point the latter at the configured API base.
export const normalizeRetainedMediaUrl = (value, apiBase = '/api') => {
  const raw = typeof value === 'string' ? value.trim() : ''
  if (!raw) return ''
  if (/^https?:\/\//i.test(raw) || /^blob:/i.test(raw) || /^data:/i.test(raw)) return raw
  if (/^\/api\//i.test(raw)) return `${String(apiBase || '/api').replace(/\/+$/, '')}${raw.slice(4)}`
  return ''
}

const objectOrNull = (value) => (value && typeof value === 'object' && !Array.isArray(value) ? value : null)

export const normalizeRevokedOriginal = (value, apiBase) => {
  const src = objectOrNull(value)
  if (!src) return null
  return {
    renderType: String(src.renderType || '').trim() || 'text',
    type: Number(src.type || 0),
    content: String(src.content ?? ''),
    title: String(src.title ?? ''),
    quoteTitle: String(src.quoteTitle ?? ''),
    quoteContent: String(src.quoteContent ?? ''),
    fileSize: src.fileSize ?? '',
    imageUrl: normalizeRetainedMediaUrl(src.imageUrl, apiBase),
    videoThumbUrl: normalizeRetainedMediaUrl(src.videoThumbUrl, apiBase),
    voiceUrl: normalizeRetainedMediaUrl(src.voiceUrl, apiBase),
    voiceLength: src.voiceLength ?? '',
    mediaAvailable: src.mediaAvailable === true,
    createTime: Number(src.createTime || 0),
    senderUsername: String(src.senderUsername || '').trim(),
    senderDisplayName: String(src.senderDisplayName || '').trim(),
    isSent: !!src.isSent,
    retainedAt: Number(src.retainedAt || 0)
  }
}

// Render type of a hidden message that is shown only as a placeholder (the
// anchor of /api/chat/messages/around). Image grouping, image preview lists
// and resource lists key on renderType, so a hidden image must not stay 'image'.
export const LOCAL_HIDDEN_RENDER_TYPE = 'localHidden'

// Local-edit fields the message normalizer passes through (contract with
// the backend overlay; times are epoch seconds).
export const normalizeLocalEditFields = (msg, apiBase) => {
  const edit = objectOrNull(msg?.localEdit)
  const note = objectOrNull(msg?.localNote)
  const add = objectOrNull(msg?.localAdd)
  const conflict = objectOrNull(msg?.localConflict)
  const hidden = objectOrNull(msg?.localHidden)
  return {
    ...(hidden ? { renderType: LOCAL_HIDDEN_RENDER_TYPE } : {}),
    revokedOriginal: normalizeRevokedOriginal(msg?.revokedOriginal, apiBase),
    localEdit: edit
      ? {
          kind: String(edit.kind || 'edit'),
          opId: String(edit.opId ?? ''),
          originalContent: String(edit.originalContent ?? ''),
          editedAt: Number(edit.editedAt || 0)
        }
      : null,
    localNote: note
      ? { opId: String(note.opId ?? ''), text: String(note.text ?? ''), notedAt: Number(note.notedAt || 0) }
      : null,
    localOnly: !!msg?.localOnly,
    localAdd: add ? { opId: String(add.opId ?? ''), addedAt: Number(add.addedAt || 0) } : null,
    localConflict: conflict
      ? {
          reason: String(conflict.reason || ''),
          message: String(conflict.message || ''),
          opIds: Array.isArray(conflict.opIds) ? conflict.opIds.map((id) => String(id)) : [],
          kinds: Array.isArray(conflict.kinds) ? conflict.kinds.map((k) => String(k)) : []
        }
      : null,
    localHidden: hidden ? { opId: String(hidden.opId ?? ''), hiddenAt: Number(hidden.hiddenAt || 0) } : null
  }
}

// Listing items (GET /api/local-edits): newest active op, used for "撤销上次修改".
export const getLastActiveListingOp = (item) => {
  const ops = Array.isArray(item?.ops) ? item.ops.filter((op) => op && !op.undoneAt) : []
  if (!ops.length) return null
  return ops.reduce((latest, op) => (Number(op.createdAt || 0) >= Number(latest.createdAt || 0) ? op : latest))
}

// <input type="datetime-local" step="1"> <-> epoch seconds, in local time.
const pad2 = (n) => String(n).padStart(2, '0')

export const epochToDatetimeLocal = (seconds) => {
  const n = Number(seconds)
  if (!Number.isFinite(n) || n <= 0) return ''
  const d = new Date(n * 1000)
  return `${d.getFullYear()}-${pad2(d.getMonth() + 1)}-${pad2(d.getDate())}T${pad2(d.getHours())}:${pad2(d.getMinutes())}:${pad2(d.getSeconds())}`
}

export const datetimeLocalToEpoch = (value) => {
  const m = /^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2})(?::(\d{2}))?$/.exec(String(value || '').trim())
  if (!m) return 0
  const d = new Date(Number(m[1]), Number(m[2]) - 1, Number(m[3]), Number(m[4]), Number(m[5]), Number(m[6] || 0))
  const t = d.getTime()
  return Number.isFinite(t) ? Math.floor(t / 1000) : 0
}

// Insert a message into a createTime-ascending list (after equal timestamps).
export const insertMessageByTime = (list, message) => {
  const input = Array.isArray(list) ? list : []
  const t = Number(message?.createTime || 0)
  let index = input.length
  while (index > 0 && Number(input[index - 1]?.createTime || 0) > t) index -= 1
  return [...input.slice(0, index), message, ...input.slice(index)]
}

// Whether a message at `createTime` belongs inside the currently loaded window.
export const isWithinLoadedRange = (list, createTime, { noOlder = false, noNewer = true } = {}) => {
  const input = Array.isArray(list) ? list : []
  if (!input.length) return true
  const t = Number(createTime || 0)
  const first = Number(input[0]?.createTime || 0)
  const last = Number(input[input.length - 1]?.createTime || 0)
  return (t >= first || noOlder) && (t <= last || noNewer)
}
