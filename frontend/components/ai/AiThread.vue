<template>
  <div ref="scroller" class="ai-thread scrollbar-custom" @scroll="onScroll">
    <div class="ai-thread-column">
      <p v-if="ai.loadingConversation" class="ai-thread-loading">正在打开对话…</p>
      <template v-for="message in ai.messages" :key="message.id">
        <div v-if="message.role === 'user'" class="ai-thread-question">
          <p class="ai-thread-question-text">{{ message.content }}</p>
          <p v-if="message.scope?.sessions?.length" class="ai-thread-question-scope">
            <MessagesSquare :size="12" aria-hidden="true" />{{ message.scope.sessions.map((s) => s.name || s.username).join('、') }}
          </p>
        </div>
        <AiAnswer v-else class="ai-thread-answer" :message="message" />
      </template>
    </div>
  </div>
</template>

<script setup>
import { nextTick, ref, watch } from 'vue'
import { MessagesSquare } from '@lucide/vue'

import { useAiStore } from '~/stores/ai'

const ai = useAiStore()
const scroller = ref(null)
let pinned = true

const onScroll = () => {
  const el = scroller.value
  if (!el) return
  pinned = el.scrollHeight - el.scrollTop - el.clientHeight < 80
}

const toBottom = async (force = false) => {
  await nextTick()
  const el = scroller.value
  if (el && (force || pinned)) el.scrollTop = el.scrollHeight
}

watch(() => ai.activeConversationId, () => { pinned = true; toBottom(true) })
watch(() => ai.messages.length, () => toBottom(true))
watch(() => {
  const last = ai.messages[ai.messages.length - 1]
  return last ? `${last.content?.length || 0}:${last.activity?.length || 0}:${last.status}` : ''
}, () => toBottom())
</script>

<style scoped>
.ai-thread { flex: 1; min-height: 0; overflow-y: auto; padding: 28px 24px 24px; }
.ai-thread-column { display: flex; flex-direction: column; gap: 22px; width: 100%; max-width: 760px; margin: 0 auto; }
.ai-thread-loading { margin: 0; color: var(--app-text-muted); font-size: 13px; text-align: center; }
.ai-thread-question { align-self: flex-end; max-width: min(85%, 620px); padding: 9px 14px; border-radius: 10px 10px 2px 10px; background: var(--app-surface-muted); }
.ai-thread-question-text { margin: 0; font-size: 14px; line-height: 1.65; white-space: pre-wrap; overflow-wrap: anywhere; }
.ai-thread-question-scope { display: flex; align-items: center; gap: 5px; margin: 4px 0 0; color: var(--app-text-muted); font-size: 11.5px; }
.ai-thread-answer { padding: 0 2px; }
@media (max-width: 560px) { .ai-thread { padding: 20px 16px 16px; } }
</style>
