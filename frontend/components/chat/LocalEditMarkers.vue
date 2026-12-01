<template>
  <!-- Fork (LW-2): local-edit markers under a message bubble. They sit outside
       the privacy-blurred bubble column so the scope labels stay readable; the
       message text they show is blurred on its own. -->
  <div
    v-if="hasMarkers"
    class="local-edit-markers"
    :class="message.isSent ? 'local-edit-markers--sent' : 'local-edit-markers--received'"
  >
    <div class="local-edit-markers__row">
      <span
        v-if="message.localOnly"
        class="local-edit-chip local-edit-chip--local"
        title="这条消息是在本应用中补录的，不来自微信，也不会出现在手机或对方那里"
        data-testid="local-only-badge"
      >本地补录</span>

      <button
        v-if="message.localEdit"
        type="button"
        class="local-edit-chip local-edit-chip--edited"
        :aria-expanded="originalOpen"
        :title="privacyMode ? '已编辑（仅本应用）' : `原文：${message.localEdit.originalContent}`"
        data-testid="local-edit-marker"
        @click.stop="originalOpen = !originalOpen"
      >已编辑（仅本应用）</button>

      <span
        v-if="message.localConflict"
        class="local-edit-chip local-edit-chip--conflict"
        :title="message.localConflict.message || '微信里的原消息已经变化，这些本地修改没有套用'"
        data-testid="local-conflict-marker"
      >本地修改未生效：原消息已变化</span>
      <button
        v-if="message.localConflict"
        type="button"
        class="local-edit-link"
        :disabled="busy"
        title="清除这条消息上没有生效的本地修改"
        @click.stop="resetMessage"
      >清除</button>
    </div>

    <div v-if="message.localEdit && originalOpen" class="local-edit-original" data-testid="local-edit-original">
      <span class="local-edit-original__label">原文</span>
      <span class="local-edit-original__text" :class="{ 'privacy-blur': privacyMode }">{{ message.localEdit.originalContent || '（空）' }}</span>
      <button
        type="button"
        class="local-edit-link"
        :disabled="busy"
        data-testid="local-edit-undo"
        @click.stop="undoEdit"
      >撤销</button>
    </div>

    <button
      v-if="message.localNote"
      type="button"
      class="local-edit-note"
      title="备注只保存在本应用里，点击修改"
      data-testid="local-note"
      @click.stop="editNote"
    >
      <span class="local-edit-note__label">备注：</span><span :class="{ 'privacy-blur': privacyMode }">{{ message.localNote.text }}</span>
    </button>
  </div>
</template>

<script>
import { computed, defineComponent, ref, toRef } from 'vue'

const readMaybeRef = (value) => (value && typeof value === 'object' && 'value' in value ? value.value : value)

export default defineComponent({
  name: 'LocalEditMarkers',
  props: {
    message: { type: Object, required: true },
    state: { type: Object, default: () => ({}) }
  },
  setup(props) {
    const originalOpen = ref(false)
    const privacyMode = computed(() => !!readMaybeRef(props.state?.privacyMode))
    const busy = computed(() => !!readMaybeRef(props.state?.localEditBusy))
    const hasMarkers = computed(() => {
      const m = props.message
      return !!(m?.localOnly || m?.localEdit || m?.localNote || m?.localConflict)
    })
    const undoEdit = () => {
      const opId = props.message?.localEdit?.opId
      if (opId && typeof props.state?.undoLocalEditOp === 'function') props.state.undoLocalEditOp(props.message, opId)
    }
    const editNote = () => {
      if (typeof props.state?.openLocalNoteDialog === 'function') props.state.openLocalNoteDialog(props.message)
    }
    const resetMessage = () => {
      if (typeof props.state?.resetLocalMessage === 'function') props.state.resetLocalMessage(props.message)
    }
    return {
      message: toRef(props, 'message'),
      originalOpen,
      privacyMode,
      busy,
      hasMarkers,
      undoEdit,
      editNote,
      resetMessage
    }
  }
})
</script>

<style scoped>
.local-edit-markers {
  display: flex;
  flex-direction: column;
  gap: 3px;
  max-width: 24rem;
  margin-top: 4px;
  font-size: 11px;
  line-height: 1.5;
}

/* Align with the bubble edge: avatar 34px + 10px gap. */
.local-edit-markers--sent {
  align-items: flex-end;
  margin-left: auto;
  margin-right: 44px;
  text-align: right;
}

.local-edit-markers--received {
  align-items: flex-start;
  margin-left: 44px;
}

.local-edit-markers__row {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px;
}

.local-edit-chip {
  display: inline-flex;
  align-items: center;
  padding: 0 6px;
  border: 1px solid transparent;
  border-radius: 4px;
  font-size: 11px;
  line-height: 17px;
  white-space: nowrap;
  background: transparent;
}

button.local-edit-chip {
  cursor: pointer;
}

.local-edit-chip--local {
  border: 1px dashed rgba(87, 107, 149, 0.7);
  color: #576b95;
  background: rgba(87, 107, 149, 0.08);
}

.local-edit-chip--edited {
  padding: 0 2px;
  color: var(--app-text-muted);
}

.local-edit-chip--edited:hover,
.local-edit-chip--edited[aria-expanded='true'] {
  color: var(--app-text-secondary);
  text-decoration: underline dotted;
  text-underline-offset: 2px;
}

.local-edit-chip--conflict {
  border-color: rgba(217, 119, 6, 0.35);
  color: #b45309;
  background: #fffbeb;
  white-space: normal;
}

.local-edit-link {
  padding: 0 2px;
  border: 0;
  background: transparent;
  color: var(--app-accent);
  font-size: 11px;
  cursor: pointer;
}

.local-edit-link:hover:not(:disabled) {
  text-decoration: underline;
  text-underline-offset: 2px;
}

.local-edit-link:disabled {
  opacity: 0.5;
  cursor: default;
}

.local-edit-original {
  display: inline-flex;
  flex-wrap: wrap;
  align-items: baseline;
  gap: 6px;
  max-width: 100%;
  padding: 3px 8px;
  border: 1px solid var(--app-border);
  border-radius: 6px;
  background: var(--app-surface-soft);
  color: var(--app-text-secondary);
  text-align: left;
}

.local-edit-original__label {
  flex-shrink: 0;
  color: var(--app-text-muted);
}

.local-edit-original__text {
  min-width: 0;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
}

.local-edit-note {
  max-width: 100%;
  padding: 2px 8px;
  border: 0;
  border-left: 2px solid var(--app-accent);
  border-radius: 2px;
  background: var(--app-surface-soft);
  color: var(--app-text-secondary);
  font-size: 11px;
  text-align: left;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
  cursor: pointer;
}

.local-edit-note:hover {
  color: var(--app-text-primary);
}

.local-edit-note__label {
  color: var(--app-text-muted);
}

html[data-theme='dark'] .local-edit-chip--local {
  border-color: rgba(143, 168, 220, 0.7);
  color: #8fa8dc;
  background: rgba(143, 168, 220, 0.1);
}

html[data-theme='dark'] .local-edit-chip--conflict {
  border-color: #4a3c28;
  color: #d8b675;
  background: #33291d;
}
</style>
