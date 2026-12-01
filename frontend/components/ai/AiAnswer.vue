<template>
  <div class="ai-answer" :class="`is-${message.status || 'ok'}`">
    <AiActivity :items="message.activity || []" :live="streaming" />
    <p v-if="streaming && !message.content" class="ai-answer-status" role="status">
      <LoaderCircle :size="14" class="ai-answer-spin" aria-hidden="true" />{{ message.statusText || '正在思考…' }}
    </p>
    <AiMarkdown v-if="message.content" :text="message.content" :citations="message.citations || []" :streaming="streaming" />
    <p v-if="message.status === 'cancelled'" class="ai-answer-flag">已停止生成{{ message.content ? '，以上是停止前的内容' : '' }}。</p>
    <p v-if="message.error" class="ai-answer-error" role="alert"><CircleAlert :size="14" aria-hidden="true" />{{ message.error }}</p>
    <div v-if="!streaming && sources.length" class="ai-answer-sources">
      <p class="ai-answer-sources-title">出处</p>
      <ol>
        <li v-for="item in sources" :key="`${item.session}|${item.id}`">
          <button type="button" @click="openSource(item)">
            <span class="ai-answer-source-index">{{ item.index }}</span>
            <span class="ai-answer-source-text">{{ item.snippet || '打开这条消息' }}</span>
          </button>
        </li>
      </ol>
    </div>
    <p v-if="!streaming && droppedCitations" class="ai-answer-flag">已移除 {{ droppedCitations }} 个无法在查询结果中核实的出处标记。</p>
  </div>
</template>

<script setup>
import { computed } from 'vue'
import { CircleAlert, LoaderCircle } from '@lucide/vue'

import { chatLocation } from '~/composables/ai/citations'

const props = defineProps({
  message: { type: Object, required: true }
})

const streaming = computed(() => props.message.status === 'streaming' || props.message.status === 'running')
const sources = computed(() => [...(props.message.citations || [])].sort((a, b) => a.index - b.index))
const droppedCitations = computed(() => Number(props.message.meta?.dropped_citations || 0))
const openSource = (item) => navigateTo(chatLocation(item.session, item.id))
</script>

<style scoped>
.ai-answer { min-width: 0; }
.ai-answer-status { display: flex; align-items: center; gap: 7px; margin: 0; color: var(--app-text-muted); font-size: 13px; }
.ai-answer-spin { animation: ai-answer-spin 0.9s linear infinite; }
@keyframes ai-answer-spin { to { transform: rotate(360deg); } }
@media (prefers-reduced-motion: reduce) { .ai-answer-spin { animation: none; } }
.ai-answer-flag { margin: 10px 0 0; color: var(--app-text-muted); font-size: 12px; }
.ai-answer-error { display: flex; align-items: flex-start; gap: 6px; margin: 10px 0 0; padding: 8px 10px; border-radius: 6px; background: color-mix(in srgb, #d4503f 9%, transparent); color: #c2412f; font-size: 13px; line-height: 1.55; }
.ai-answer-error svg { flex: none; margin-top: 3px; }
.ai-answer-sources { margin-top: 14px; padding-top: 10px; border-top: 1px dashed var(--app-border); }
.ai-answer-sources-title { margin: 0 0 4px; color: var(--app-text-muted); font-size: 12px; }
.ai-answer-sources ol { margin: 0; padding: 0; list-style: none; }
.ai-answer-sources button { display: flex; align-items: baseline; gap: 8px; width: 100%; padding: 3px 6px 3px 0; border: 0; border-radius: 5px; background: transparent; color: var(--app-text-secondary); font: inherit; font-size: 12.5px; line-height: 1.55; text-align: left; cursor: pointer; }
.ai-answer-sources button:hover { color: var(--app-text-primary); }
.ai-answer-sources button:hover .ai-answer-source-index { background: color-mix(in srgb, var(--app-accent) 24%, transparent); }
.ai-answer-sources button:focus-visible { outline: 2px solid var(--app-accent); outline-offset: 1px; }
.ai-answer-source-index { display: inline-flex; flex: none; align-items: center; justify-content: center; min-width: 17px; height: 17px; padding: 0 4px; border-radius: 5px; background: color-mix(in srgb, var(--app-accent) 13%, transparent); color: var(--app-accent); font-size: 10.5px; font-weight: 600; font-variant-numeric: tabular-nums; }
.ai-answer-source-text { overflow: hidden; min-width: 0; text-overflow: ellipsis; white-space: nowrap; }
:global(html[data-theme='dark']) .ai-answer-error { color: #f08b7d; }
</style>
