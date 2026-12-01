<template>
  <!-- Fork (LW-2): editors and listing for local message edits. -->
  <GuideDialog
    :open="localEditDialog.open"
    eyebrow="本地修改 · 仅本应用"
    title="修改文字"
    :description="`${scopeNote}原文会保留，随时可以撤销。`"
    primary-label="保存修改"
    secondary-label="取消"
    :busy="localEditBusy"
    show-close-icon
    @primary="submitLocalEdit"
    @secondary="closeLocalEditDialog"
    @close="closeLocalEditDialog"
  >
    <div v-if="localEditDialog.message" class="local-edit-form" @keydown.esc.stop.prevent="closeLocalEditDialog">
      <div class="local-edit-field">
        <div class="local-edit-label">原文</div>
        <div class="local-edit-readonly" :class="{ 'privacy-blur': privacyMode }">{{ localEditDialog.original || '（空）' }}</div>
      </div>
      <label class="local-edit-field">
        <span class="local-edit-label">在本应用中显示为</span>
        <textarea
          ref="editTextarea"
          v-model="localEditDialog.draft"
          class="local-edit-input"
          rows="4"
          :class="{ 'privacy-blur': privacyMode }"
          @keydown.enter.meta.prevent="submitLocalEdit"
          @keydown.enter.ctrl.prevent="submitLocalEdit"
        ></textarea>
      </label>
      <div class="local-edit-field">
        <div class="local-edit-label">预览</div>
        <div class="local-edit-preview" :class="{ 'privacy-blur': privacyMode }">
          <EditedMessagePreview :message="editPreviewMessage" />
        </div>
      </div>
      <button
        v-if="localEditDialog.message.localEdit"
        type="button"
        class="local-edit-text-button"
        :disabled="localEditBusy"
        @click="undoLocalEditOp(localEditDialog.message, localEditDialog.message.localEdit.opId)"
      >撤销这次修改</button>
    </div>
  </GuideDialog>

  <GuideDialog
    :open="localNoteDialog.open"
    eyebrow="本地修改 · 仅本应用"
    :title="localNoteDialog.message?.localNote ? '修改备注' : '添加备注'"
    description="备注只保存在本应用里，显示在这条消息下方；不会发给任何人，也不会写进微信。"
    primary-label="保存备注"
    secondary-label="取消"
    :busy="localEditBusy"
    show-close-icon
    @primary="submitLocalNote"
    @secondary="closeLocalNoteDialog"
    @close="closeLocalNoteDialog"
  >
    <div v-if="localNoteDialog.message" class="local-edit-form" @keydown.esc.stop.prevent="closeLocalNoteDialog">
      <div class="local-edit-field">
        <div class="local-edit-label">消息</div>
        <div class="local-edit-readonly local-edit-readonly--clamp" :class="{ 'privacy-blur': privacyMode }">{{ messageSummary(localNoteDialog.message) }}</div>
      </div>
      <label class="local-edit-field">
        <span class="local-edit-label">备注</span>
        <textarea
          ref="noteTextarea"
          v-model="localNoteDialog.draft"
          class="local-edit-input"
          rows="3"
          placeholder="写给自己看的备注"
          :class="{ 'privacy-blur': privacyMode }"
          @keydown.enter.meta.prevent="submitLocalNote"
          @keydown.enter.ctrl.prevent="submitLocalNote"
        ></textarea>
      </label>
      <button
        v-if="localNoteDialog.message.localNote"
        type="button"
        class="local-edit-text-button local-edit-text-button--danger"
        :disabled="localEditBusy"
        @click="deleteLocalNote"
      >删除备注</button>
    </div>
  </GuideDialog>

  <GuideDialog
    :open="localAddDialog.open"
    eyebrow="本地修改 · 仅本应用"
    title="补录消息"
    description="补录的消息只显示在本应用里，带「本地补录」标记和虚线边框；不会发送，也不会写入微信、手机或对方的聊天记录。"
    primary-label="补录"
    secondary-label="取消"
    :busy="localEditBusy"
    show-close-icon
    @primary="submitLocalAdd"
    @secondary="closeLocalAddDialog"
    @close="closeLocalAddDialog"
  >
    <div v-if="localAddDialog.open" class="local-edit-form" @keydown.esc.stop.prevent="closeLocalAddDialog">
      <div class="local-edit-field">
        <div class="local-edit-label">发送方</div>
        <div v-if="!localAddDialog.isGroup" class="local-edit-segmented" role="radiogroup" aria-label="发送方">
          <button
            v-for="option in localAddSenderOptions"
            :key="option.value"
            type="button"
            role="radio"
            class="local-edit-segmented__item"
            :class="{ 'local-edit-segmented__item--active': localAddDialog.sender === option.value }"
            :aria-checked="localAddDialog.sender === option.value"
            @click="localAddDialog.sender = option.value"
          >{{ option.label }}</button>
        </div>
        <select
          v-else
          v-model="localAddDialog.sender"
          class="local-edit-input local-edit-select"
          :class="{ 'privacy-blur': privacyMode }"
          aria-label="发送方"
        >
          <option v-for="option in localAddSenderOptions" :key="option.value" :value="option.value">{{ option.label }}</option>
        </select>
      </div>
      <label class="local-edit-field">
        <span class="local-edit-label">时间</span>
        <input v-model="localAddDialog.time" type="datetime-local" step="1" class="local-edit-input">
      </label>
      <label class="local-edit-field">
        <span class="local-edit-label">内容</span>
        <textarea
          ref="addTextarea"
          v-model="localAddDialog.content"
          class="local-edit-input"
          rows="4"
          :class="{ 'privacy-blur': privacyMode }"
          @keydown.enter.meta.prevent="submitLocalAdd"
          @keydown.enter.ctrl.prevent="submitLocalAdd"
        ></textarea>
      </label>
    </div>
  </GuideDialog>

  <GuideDialog
    :open="localEditsPanel.open"
    eyebrow="仅本应用"
    title="本地修改"
    :description="`${scopeNote}下面是在本应用里改过、隐藏、加了备注或补录的消息，每一项都可以撤销。`"
    primary-label="关闭"
    wide
    show-close-icon
    @primary="closeLocalEditsPanel"
    @close="closeLocalEditsPanel"
  >
    <div class="local-edits-panel">
      <div class="local-edits-panel__toolbar">
        <div class="local-edit-segmented" role="tablist" aria-label="范围">
          <button
            type="button"
            role="tab"
            class="local-edit-segmented__item"
            :class="{ 'local-edit-segmented__item--active': localEditsPanel.scope === 'chat' }"
            :aria-selected="localEditsPanel.scope === 'chat'"
            :disabled="!selectedContact"
            @click="setLocalEditsPanelScope('chat')"
          >当前会话</button>
          <button
            type="button"
            role="tab"
            class="local-edit-segmented__item"
            :class="{ 'local-edit-segmented__item--active': localEditsPanel.scope === 'all' }"
            :aria-selected="localEditsPanel.scope === 'all'"
            @click="setLocalEditsPanelScope('all')"
          >全部会话</button>
        </div>
        <span v-if="countsText" class="local-edits-panel__counts">{{ countsText }}</span>
        <div class="local-edits-panel__toolbar-actions">
          <button type="button" class="local-edit-text-button" :disabled="localEditsPanel.loading" @click="loadLocalEditsPanel">刷新</button>
          <button
            v-if="localEditsPanel.scope === 'chat' && panelItems.length"
            type="button"
            class="local-edit-text-button local-edit-text-button--danger"
            :disabled="localEditBusy"
            @click="resetLocalChat"
          >重置这个会话</button>
        </div>
      </div>

      <div v-if="localEditsPanel.loading && !panelItems.length" class="local-edits-panel__status">正在读取本地修改…</div>
      <ErrorNotice v-else-if="localEditsPanel.error" :message="localEditsPanel.error" compact />
      <div v-else-if="!panelItems.length" class="local-edits-panel__status">
        {{ localEditsPanel.scope === 'chat' ? '这个会话还没有本地修改。' : '还没有任何本地修改。' }}
      </div>

      <ul v-else class="local-edits-list">
        <li v-for="item in panelItems" :key="`${item.username}|${item.messageId}`" class="local-edits-item">
          <div class="local-edits-item__meta">
            <span
              v-if="localEditsPanel.scope === 'all'"
              class="local-edits-item__chat"
              :class="{ 'privacy-blur': privacyMode }"
            >{{ item.conversationName || item.username }}</span>
            <span class="local-edits-item__time">{{ formatMessageFullTime(item.createTime) }}</span>
            <span class="local-edits-item__sender" :class="{ 'privacy-blur': privacyMode }">{{ senderOf(item) }}</span>
            <span class="local-edits-item__chips">
              <span v-if="item.localOnly" class="local-edits-chip local-edits-chip--local">本地补录</span>
              <span v-if="item.edited" class="local-edits-chip">已修改</span>
              <span v-if="item.hidden" class="local-edits-chip">已隐藏</span>
              <span v-if="item.note" class="local-edits-chip">有备注</span>
              <span v-if="item.conflict" class="local-edits-chip local-edits-chip--conflict">未生效</span>
            </span>
          </div>

          <div class="local-edits-item__body" :class="{ 'privacy-blur': privacyMode }">
            <template v-if="item.edited && !item.localOnly">
              <div><span class="local-edits-item__label">原文</span>{{ item.originalContent || '（空）' }}</div>
              <div><span class="local-edits-item__label">显示为</span>{{ item.currentContent || '（空）' }}</div>
            </template>
            <div v-else>{{ item.currentContent || item.originalContent || typeLabel(item) }}</div>
            <div v-if="item.note"><span class="local-edits-item__label">备注</span>{{ item.note }}</div>
          </div>
          <div v-if="item.conflict" class="local-edits-item__conflict">
            {{ item.conflict.message || '微信里的原消息已经变化，这些本地修改没有生效。' }}
          </div>

          <div class="local-edits-item__actions">
            <button type="button" class="local-edit-text-button" @click="locateLocalEditItem(item)">定位</button>
            <button
              v-if="item.hidden"
              type="button"
              class="local-edit-text-button"
              :disabled="localEditBusy"
              @click="restoreListingItem(item)"
            >恢复显示</button>
            <button
              v-if="lastOpLabel(item) && !(item.localOnly && activeOpCount(item) === 1)"
              type="button"
              class="local-edit-text-button"
              :disabled="localEditBusy"
              @click="undoListingItem(item)"
            >撤销上次{{ lastOpLabel(item) }}</button>
            <button
              type="button"
              class="local-edit-text-button local-edit-text-button--danger"
              :disabled="localEditBusy"
              @click="resetListingItem(item)"
            >{{ item.localOnly ? '删除这条补录' : '重置这条消息' }}</button>
          </div>
        </li>
      </ul>
    </div>
  </GuideDialog>
</template>

<script>
import { computed, defineComponent, nextTick, ref, watch } from 'vue'
import EditedMessagePreview from '~/components/EditedMessagePreview.vue'
import GuideDialog from '~/components/GuideDialog.vue'
import { formatMessageFullTime } from '~/lib/chat/formatters'
import { LOCAL_EDIT_SCOPE_NOTE, getLastActiveListingOp } from '~/lib/chat/local-editing'

const readMaybeRef = (value) => (value && typeof value === 'object' && 'value' in value ? value.value : value)

const OP_LABELS = { edit: '修改', hide: '隐藏', note: '备注', add: '补录', restore: '恢复' }
const TYPE_LABELS = {
  image: '[图片]', video: '[视频]', voice: '[语音]', file: '[文件]', emoji: '[表情]',
  link: '[链接]', location: '[位置]', chatHistory: '[聊天记录]', voip: '[通话]'
}

export default defineComponent({
  name: 'LocalEditDialogs',
  components: { EditedMessagePreview, GuideDialog },
  props: {
    state: { type: Object, required: true }
  },
  setup(props) {
    const editTextarea = ref(null)
    const noteTextarea = ref(null)
    const addTextarea = ref(null)

    const focusLater = (elementRef) => {
      // GuideDialog focuses its primary button after opening; focus the
      // text field once that has run.
      void nextTick(() => setTimeout(() => elementRef.value?.focus?.(), 0))
    }
    watch(() => readMaybeRef(props.state.localEditDialog)?.open, (open) => { if (open) focusLater(editTextarea) })
    watch(() => readMaybeRef(props.state.localNoteDialog)?.open, (open) => { if (open) focusLater(noteTextarea) })
    watch(() => readMaybeRef(props.state.localAddDialog)?.open, (open) => { if (open) focusLater(addTextarea) })

    const editPreviewMessage = computed(() => {
      const dialog = readMaybeRef(props.state.localEditDialog)
      const message = dialog?.message
      if (!message) return null
      return {
        ...message,
        content: String(dialog.draft ?? ''),
        senderDisplayName: message.isGroup ? message.senderDisplayName : '',
        senderUsername: ''
      }
    })

    const panelItems = computed(() => {
      const data = readMaybeRef(props.state.localEditsPanel)?.data
      return Array.isArray(data?.items) ? data.items : []
    })

    const countsText = computed(() => {
      const counts = readMaybeRef(props.state.localEditsPanel)?.data?.counts
      if (!counts || !Number(counts.messages)) return ''
      const parts = [`${counts.messages} 条消息`]
      if (Number(counts.edit)) parts.push(`修改 ${counts.edit}`)
      if (Number(counts.hide)) parts.push(`隐藏 ${counts.hide}`)
      if (Number(counts.note)) parts.push(`备注 ${counts.note}`)
      if (Number(counts.add)) parts.push(`补录 ${counts.add}`)
      if (Number(counts.conflicts)) parts.push(`未生效 ${counts.conflicts}`)
      return parts.join(' · ')
    })

    const activeOpCount = (item) => (Array.isArray(item?.ops) ? item.ops.filter((op) => op && !op.undoneAt).length : 0)
    const lastOpLabel = (item) => {
      const op = getLastActiveListingOp(item)
      if (!op) return ''
      return OP_LABELS[String(op.kind || '')] || '操作'
    }
    const senderOf = (item) => (item?.isSent ? '我' : String(item?.senderDisplayName || item?.senderUsername || ''))
    const typeLabel = (item) => TYPE_LABELS[String(item?.renderType || '')] || '（无文字内容）'
    const messageSummary = (message) => {
      const text = String(message?.content || '').trim()
      return text || TYPE_LABELS[String(message?.renderType || '')] || '（无文字内容）'
    }

    return {
      ...props.state,
      scopeNote: LOCAL_EDIT_SCOPE_NOTE,
      editTextarea,
      noteTextarea,
      addTextarea,
      editPreviewMessage,
      panelItems,
      countsText,
      activeOpCount,
      lastOpLabel,
      senderOf,
      typeLabel,
      messageSummary,
      formatMessageFullTime
    }
  }
})
</script>

<style scoped>
.local-edit-form {
  display: flex;
  flex-direction: column;
  gap: 14px;
  margin-top: 18px;
}

.local-edit-field {
  display: flex;
  flex-direction: column;
  gap: 6px;
  min-width: 0;
}

.local-edit-label {
  color: var(--app-text-muted);
  font-size: 12px;
}

.local-edit-readonly {
  max-height: 120px;
  overflow-y: auto;
  padding: 8px 10px;
  border-radius: 8px;
  background: var(--app-surface-soft);
  color: var(--app-text-secondary);
  font-size: 13px;
  line-height: 1.6;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
}

.local-edit-readonly--clamp {
  max-height: 72px;
}

.local-edit-input {
  width: 100%;
  padding: 8px 10px;
  border: 1px solid var(--app-input-border);
  border-radius: 8px;
  background: var(--app-input-bg);
  color: var(--app-text-primary);
  font-size: 13px;
  line-height: 1.6;
  outline: none;
  resize: vertical;
  transition: border-color 150ms ease, box-shadow 150ms ease;
}

.local-edit-input:focus {
  border-color: var(--app-accent);
  box-shadow: 0 0 0 3px rgba(7, 193, 96, 0.14);
}

.local-edit-select {
  resize: none;
}

.local-edit-preview {
  padding: 14px 12px;
  border-radius: 8px;
  background: var(--chat-page-bg);
}

.local-edit-text-button {
  align-self: flex-start;
  padding: 2px 0;
  border: 0;
  background: transparent;
  color: var(--app-accent);
  font-size: 12.5px;
  cursor: pointer;
}

.local-edit-text-button:hover:not(:disabled) {
  text-decoration: underline;
  text-underline-offset: 3px;
}

.local-edit-text-button:disabled {
  opacity: 0.5;
  cursor: default;
}

.local-edit-text-button--danger {
  color: #c2410c;
}

.local-edit-segmented {
  display: inline-flex;
  align-self: flex-start;
  padding: 2px;
  border-radius: 8px;
  background: var(--app-surface-muted);
}

.local-edit-segmented__item {
  min-width: 64px;
  padding: 4px 12px;
  border: 0;
  border-radius: 6px;
  background: transparent;
  color: var(--app-text-secondary);
  font-size: 12.5px;
  cursor: pointer;
}

.local-edit-segmented__item:disabled {
  opacity: 0.45;
  cursor: default;
}

.local-edit-segmented__item--active {
  background: var(--app-surface-bg);
  color: var(--app-text-primary);
  box-shadow: 0 1px 2px rgba(0, 0, 0, 0.08);
}

.local-edits-panel {
  display: flex;
  flex-direction: column;
  gap: 12px;
  margin-top: 16px;
}

.local-edits-panel__toolbar {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 12px;
}

.local-edits-panel__counts {
  color: var(--app-text-muted);
  font-size: 12px;
}

.local-edits-panel__toolbar-actions {
  display: flex;
  gap: 14px;
  margin-left: auto;
}

.local-edits-panel__status {
  padding: 24px 0;
  color: var(--app-text-muted);
  font-size: 13px;
  text-align: center;
}

.local-edits-list {
  margin: 0;
  padding: 0;
  list-style: none;
  border-top: 1px solid var(--app-border);
}

.local-edits-item {
  display: flex;
  flex-direction: column;
  gap: 6px;
  padding: 12px 0;
  border-bottom: 1px solid var(--app-border);
}

.local-edits-item__meta {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
  color: var(--app-text-muted);
  font-size: 12px;
}

.local-edits-item__chat {
  max-width: 16rem;
  overflow: hidden;
  color: var(--app-text-primary);
  font-weight: 500;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.local-edits-item__time {
  font-variant-numeric: tabular-nums;
}

.local-edits-item__sender {
  max-width: 12rem;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.local-edits-item__chips {
  display: inline-flex;
  flex-wrap: wrap;
  gap: 4px;
}

.local-edits-chip {
  padding: 0 6px;
  border-radius: 999px;
  background: #f0fdf4;
  color: #047857;
  font-size: 11px;
  line-height: 18px;
}

.local-edits-chip--local {
  border: 1px dashed rgba(87, 107, 149, 0.7);
  background: rgba(87, 107, 149, 0.08);
  color: #576b95;
}

.local-edits-chip--conflict {
  background: #fffbeb;
  color: #b45309;
}

.local-edits-item__body {
  display: flex;
  flex-direction: column;
  gap: 2px;
  color: var(--app-text-primary);
  font-size: 13px;
  line-height: 1.6;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
}

.local-edits-item__label {
  display: inline-block;
  min-width: 3.5em;
  margin-right: 8px;
  color: var(--app-text-muted);
  font-size: 12px;
}

.local-edits-item__conflict {
  color: #b45309;
  font-size: 12px;
}

.local-edits-item__actions {
  display: flex;
  flex-wrap: wrap;
  gap: 16px;
}

html[data-theme='dark'] .local-edit-input {
  color-scheme: dark;
}

html[data-theme='dark'] .local-edit-input:focus {
  box-shadow: 0 0 0 3px rgba(62, 181, 117, 0.2);
}

html[data-theme='dark'] .local-edit-text-button--danger {
  color: #e98b8b;
}

html[data-theme='dark'] .local-edit-segmented__item--active {
  box-shadow: none;
}

html[data-theme='dark'] .local-edits-chip {
  background: rgba(62, 181, 117, 0.16);
  color: #8edcaf;
}

html[data-theme='dark'] .local-edits-chip--local {
  border-color: rgba(143, 168, 220, 0.7);
  background: rgba(143, 168, 220, 0.1);
  color: #8fa8dc;
}

html[data-theme='dark'] .local-edits-chip--conflict {
  background: #33291d;
  color: #d8b675;
}

html[data-theme='dark'] .local-edits-item__conflict {
  color: #d8b675;
}
</style>
