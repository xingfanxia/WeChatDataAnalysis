<template>
  <div class="ai-tasklist">
    <div class="ai-tasklist-head">
      <button type="button" class="ai-tasklist-new" @click="startNew"><Plus :size="15" aria-hidden="true" />新建任务</button>
    </div>
    <div class="ai-tasklist-items scrollbar-custom">
      <p v-if="!ai.tasks.length" class="ai-tasklist-empty">还没有任务</p>
      <button
        v-for="task in ai.tasks"
        :key="task.id"
        type="button"
        class="ai-tasklist-item"
        :class="{ 'is-active': ai.activeTaskId === task.id && !ai.editingTask }"
        @click="ai.openTask(task.id)"
      >
        <span class="ai-tasklist-name">{{ task.name }}</span>
        <span class="ai-tasklist-meta">
          <LoaderCircle v-if="task.running" :size="11" class="ai-tasklist-spin" aria-hidden="true" />
          <span v-else-if="task.last_status" class="ai-tasklist-dot" :class="`is-${task.last_status}`" :title="RUN_STATUS_TEXT[task.last_status]" />
          <span>{{ task.enabled ? scheduleText(task) : '已暂停' }}</span>
        </span>
      </button>
    </div>
  </div>
</template>

<script setup>
import { LoaderCircle, Plus } from '@lucide/vue'

import { useAiStore } from '~/stores/ai'
import { RUN_STATUS_TEXT, scheduleText } from '~/composables/ai/taskFormat'

const ai = useAiStore()
const startNew = () => {
  ai.tab = 'tasks'
  ai.editingTask = {}
}
</script>

<style scoped>
.ai-tasklist { display: flex; flex: 1; flex-direction: column; min-height: 0; }
.ai-tasklist button { display: flex; border: 0; background: transparent; color: inherit; font: inherit; cursor: pointer; }
.ai-tasklist button:focus-visible { outline: 2px solid var(--app-accent); outline-offset: -2px; }
.ai-tasklist-head { padding: 12px; }
.ai-tasklist .ai-tasklist-new { align-items: center; justify-content: center; gap: 6px; width: 100%; height: 32px; border-radius: 6px; background: var(--app-surface-muted); color: var(--app-text-secondary); font-size: 12px; }
.ai-tasklist .ai-tasklist-new:hover { background: var(--app-neutral-btn-hover); color: var(--app-text-primary); }
.ai-tasklist-items { flex: 1; min-height: 0; overflow-y: auto; padding: 0 8px 12px; }
.ai-tasklist-empty { margin: 6px 0; color: var(--app-text-muted); font-size: 12px; text-align: center; }
.ai-tasklist .ai-tasklist-item { flex-direction: column; align-items: flex-start; gap: 2px; width: 100%; padding: 8px 10px; border-radius: 6px; text-align: left; }
.ai-tasklist .ai-tasklist-item:hover { background: var(--app-list-hover); }
.ai-tasklist .ai-tasklist-item.is-active { background: var(--app-list-active); }
.ai-tasklist-name { overflow: hidden; max-width: 100%; color: var(--app-text-primary); font-size: 13px; text-overflow: ellipsis; white-space: nowrap; }
.ai-tasklist-meta { display: flex; align-items: center; gap: 5px; color: var(--app-text-muted); font-size: 11.5px; }
.ai-tasklist-dot { width: 6px; height: 6px; border-radius: 50%; background: var(--app-text-faint); }
.ai-tasklist-dot.is-ok { background: var(--app-accent); }
.ai-tasklist-dot.is-error { background: #d4503f; }
.ai-tasklist-spin { animation: ai-tl-spin .9s linear infinite; }
@keyframes ai-tl-spin { to { transform: rotate(360deg); } }
@media (prefers-reduced-motion: reduce) { .ai-tasklist-spin { animation: none; } }
</style>
