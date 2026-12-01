<template>
  <div v-if="tools.length || notes.length" class="ai-activity" :class="{ 'is-live': live }">
    <button v-if="!live" type="button" class="ai-activity-summary" :aria-expanded="expanded" @click="expanded = !expanded">
      <ListChecks :size="14" aria-hidden="true" />
      <span>{{ summary }}</span>
      <ChevronDown :size="13" class="ai-activity-chevron" :class="{ 'is-open': expanded }" aria-hidden="true" />
    </button>
    <ol v-if="live || expanded" class="ai-activity-list">
      <li v-for="(item, i) in items" :key="i" class="ai-activity-item" :class="`is-${state(item)}`">
        <span class="ai-activity-icon" aria-hidden="true">
          <LoaderCircle v-if="state(item) === 'running'" :size="13" class="ai-spin" />
          <CircleAlert v-else-if="state(item) === 'error'" :size="13" />
          <MessageCircleMore v-else-if="item.kind === 'note'" :size="13" />
          <Check v-else :size="13" />
        </span>
        <span v-if="item.kind === 'note'" class="ai-activity-note">{{ item.text }}</span>
        <span v-else class="ai-activity-text">
          <span class="ai-activity-label">{{ item.label }}{{ state(item) === 'running' ? '…' : '' }}</span>
          <span v-if="item.detail" class="ai-activity-detail">{{ item.detail }}</span>
          <span v-if="state(item) === 'done' && item.refs" class="ai-activity-meta">找到 {{ item.refs }} 条消息</span>
          <span v-else-if="state(item) === 'error'" class="ai-activity-meta" :title="item.error || ''">{{ errorText(item) }}</span>
        </span>
      </li>
    </ol>
  </div>
</template>

<script setup>
import { computed, ref } from 'vue'
import { Check, ChevronDown, CircleAlert, ListChecks, LoaderCircle, MessageCircleMore } from '@lucide/vue'

const props = defineProps({
  items: { type: Array, default: () => [] },
  live: Boolean
})

const expanded = ref(false)
const tools = computed(() => props.items.filter((item) => item.kind === 'tool'))
const notes = computed(() => props.items.filter((item) => item.kind === 'note'))
// Registry tool errors are written for the model (English, may name endpoints);
// show a short Chinese reason when there is one, the full text on hover.
const errorText = (item) => (/[\u4e00-\u9fff]/.test(item.error || '') ? item.error : '未成功')
const state = (item) => (item.kind === 'note' ? 'note' : item.running ? 'running' : item.ok ? 'done' : 'error')
const summary = computed(() => {
  const found = tools.value.reduce((sum, item) => sum + (item.refs || 0), 0)
  const failed = tools.value.filter((item) => !item.ok && !item.running).length
  let text = `查询了 ${tools.value.length} 次`
  if (found) text += `，找到 ${found} 条相关消息`
  if (failed) text += `，${failed} 次未成功`
  return text
})
</script>

<style scoped>
.ai-activity { margin: 0 0 12px; color: var(--app-text-muted); font-size: 12.5px; }
.ai-activity-summary { display: inline-flex; align-items: center; gap: 6px; height: 26px; padding: 0 8px 0 6px; border: 0; border-radius: 6px; background: transparent; color: inherit; font: inherit; cursor: pointer; }
.ai-activity-summary:hover { background: var(--app-surface-soft); color: var(--app-text-secondary); }
.ai-activity-chevron { transition: transform .15s ease; }
.ai-activity-chevron.is-open { transform: rotate(180deg); }
.ai-activity-list { position: relative; margin: 4px 0 0; padding: 0 0 0 2px; list-style: none; }
.ai-activity-item { position: relative; display: flex; align-items: flex-start; gap: 8px; padding: 3px 0; line-height: 1.55; }
.ai-activity-item:not(:last-child)::before { content: ''; position: absolute; top: 20px; bottom: -3px; left: 7px; width: 1px; background: var(--app-border-soft); }
.ai-activity-icon { display: inline-flex; flex: none; align-items: center; justify-content: center; width: 15px; height: 15px; margin-top: 2px; border-radius: 50%; background: var(--app-surface-bg); }
.ai-activity-item.is-done .ai-activity-icon { color: var(--app-accent); }
.ai-activity-item.is-error .ai-activity-icon { color: #d4503f; }
.ai-activity-item.is-running .ai-activity-icon { color: var(--app-text-secondary); }
.ai-activity-text { display: flex; flex-wrap: wrap; align-items: baseline; gap: 0 8px; min-width: 0; }
.ai-activity-label { color: var(--app-text-secondary); }
.ai-activity-detail { overflow: hidden; max-width: 100%; color: var(--app-text-primary); text-overflow: ellipsis; white-space: nowrap; }
.ai-activity-meta { color: var(--app-text-muted); font-size: 12px; }
.ai-activity-note { color: var(--app-text-secondary); white-space: pre-wrap; }
.ai-spin { animation: ai-spin 0.9s linear infinite; }
@keyframes ai-spin { to { transform: rotate(360deg); } }
@media (prefers-reduced-motion: reduce) { .ai-spin { animation: none; } }
</style>
