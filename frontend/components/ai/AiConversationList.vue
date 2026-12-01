<template>
  <div class="ai-convlist">
    <div class="ai-convlist-head">
      <label class="ai-convlist-search">
        <Search :size="14" aria-hidden="true" />
        <input v-model="ai.conversationQuery" type="search" placeholder="搜索对话" aria-label="搜索对话标题" @input="searchSoon" />
      </label>
      <button type="button" class="ai-convlist-icon" title="新对话" aria-label="新对话" :disabled="ai.busy" @click="ai.newConversation()">
        <SquarePen :size="17" aria-hidden="true" />
      </button>
    </div>
    <div class="ai-convlist-items scrollbar-custom">
      <p v-if="!ai.conversations.length" class="ai-convlist-empty">{{ ai.conversationQuery ? '没有匹配的对话' : '还没有对话' }}</p>
      <div
        v-for="item in ai.conversations"
        :key="item.id"
        class="ai-convlist-item"
        :class="{ 'is-active': item.id === ai.activeConversationId }"
      >
        <input
          v-if="renaming === item.id"
          ref="renameInput"
          v-model="renameText"
          class="ai-convlist-rename"
          aria-label="对话标题"
          maxlength="80"
          @keydown.enter.prevent="commitRename(item)"
          @keydown.esc.prevent="renaming = ''"
          @blur="commitRename(item)"
        />
        <button v-else type="button" class="ai-convlist-open" :disabled="ai.busy && item.id !== ai.activeConversationId" @click="ai.openConversation(item.id)">
          <span class="ai-convlist-title">{{ item.title }}</span>
          <span class="ai-convlist-time">{{ relativeTime(item.updated_at) }}</span>
        </button>
        <span v-if="renaming !== item.id" class="ai-convlist-actions">
          <button type="button" title="重命名" :aria-label="`重命名「${item.title}」`" @click="startRename(item)"><Pencil :size="13" aria-hidden="true" /></button>
          <button type="button" title="删除" :aria-label="`删除「${item.title}」`" :disabled="ai.busy && item.id === ai.activeConversationId" @click="remove(item)"><Trash2 :size="13" aria-hidden="true" /></button>
        </span>
      </div>
    </div>
  </div>
</template>

<script setup>
import { nextTick, ref } from 'vue'
import { Pencil, Search, SquarePen, Trash2 } from '@lucide/vue'

import { useAiStore } from '~/stores/ai'
import { relativeTime } from '~/composables/ai/taskFormat'

const ai = useAiStore()
const renaming = ref('')
const renameText = ref('')
const renameInput = ref(null)
let searchTimer = null

const searchSoon = () => {
  clearTimeout(searchTimer)
  searchTimer = setTimeout(() => ai.loadConversations().catch(() => {}), 200)
}

const startRename = async (item) => {
  renaming.value = item.id
  renameText.value = item.title
  await nextTick()
  const input = Array.isArray(renameInput.value) ? renameInput.value[0] : renameInput.value
  input?.focus()
  input?.select()
}

const commitRename = async (item) => {
  if (renaming.value !== item.id) return
  const title = renameText.value.trim()
  renaming.value = ''
  if (title && title !== item.title) await ai.renameConversation(item.id, title)
}

const remove = async (item) => {
  if (!window.confirm(`删除对话「${item.title}」？`)) return
  await ai.deleteConversation(item.id)
}
</script>

<style scoped>
.ai-convlist { display: flex; flex: 1; flex-direction: column; min-height: 0; }
.ai-convlist button { display: inline-flex; align-items: center; justify-content: center; border: 0; background: transparent; color: inherit; font: inherit; cursor: pointer; }
.ai-convlist button:disabled { cursor: not-allowed; opacity: .5; }
.ai-convlist button:focus-visible, .ai-convlist input:focus-visible { outline: 2px solid var(--app-accent); outline-offset: -1px; }
.ai-convlist-head { display: flex; align-items: center; gap: 6px; padding: 12px; }
.ai-convlist-search { display: flex; flex: 1; align-items: center; gap: 6px; height: 32px; padding: 0 10px; border-radius: 6px; background: var(--app-surface-muted); color: var(--app-text-muted); }
.ai-convlist-search input { flex: 1; min-width: 0; border: 0; outline: 0; background: transparent; color: var(--app-text-primary); font: inherit; font-size: 12px; }
.ai-convlist .ai-convlist-icon { flex: none; width: 30px; height: 30px; border-radius: 6px; color: var(--app-text-secondary); }
.ai-convlist .ai-convlist-icon:hover:not(:disabled) { background: var(--app-neutral-btn-hover); }
.ai-convlist-items { flex: 1; min-height: 0; overflow-y: auto; padding: 0 8px 12px; }
.ai-convlist-empty { margin: 6px 0; color: var(--app-text-muted); font-size: 12px; text-align: center; }
.ai-convlist-item { position: relative; display: flex; align-items: center; border-radius: 6px; }
.ai-convlist-item:hover { background: var(--app-list-hover); }
.ai-convlist-item.is-active { background: var(--app-list-active); }
.ai-convlist .ai-convlist-open { flex: 1; flex-direction: column; align-items: flex-start; gap: 1px; min-width: 0; padding: 7px 10px; text-align: left; }
.ai-convlist-title { overflow: hidden; max-width: 100%; color: var(--app-text-primary); font-size: 13px; text-overflow: ellipsis; white-space: nowrap; }
.ai-convlist-time { color: var(--app-text-muted); font-size: 11px; }
.ai-convlist-actions { position: absolute; top: 50%; right: 6px; display: none; gap: 2px; transform: translateY(-50%); }
.ai-convlist-item:hover .ai-convlist-actions, .ai-convlist-item:focus-within .ai-convlist-actions { display: inline-flex; }
.ai-convlist-item:hover .ai-convlist-title, .ai-convlist-item:focus-within .ai-convlist-title { padding-right: 48px; }
.ai-convlist .ai-convlist-actions button { width: 22px; height: 22px; border-radius: 5px; background: var(--app-surface-bg); color: var(--app-text-muted); }
.ai-convlist .ai-convlist-actions button:hover:not(:disabled) { color: var(--app-text-primary); }
.ai-convlist-rename { flex: 1; min-width: 0; height: 30px; margin: 4px; padding: 0 8px; border: 1px solid var(--app-accent); border-radius: 5px; background: var(--app-input-bg); color: var(--app-text-primary); font: inherit; font-size: 13px; }
@media (hover: none) { .ai-convlist-actions { display: inline-flex; } .ai-convlist-title { padding-right: 48px; } }
</style>
