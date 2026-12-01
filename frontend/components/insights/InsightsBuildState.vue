<template>
  <div class="records-state records-state--loading" role="status" aria-live="polite">
    <div class="records-state__inner">
      <span class="records-state__icon"><LoaderCircle class="insights-spin" :size="18" aria-hidden="true" /></span>
      <div class="records-state__title">正在建立本地索引</div>
      <div class="records-state__text">
        第一次使用时统计每个会话的消息数，通常不到一分钟。只读取本机已解密的数据库，完成后自动显示。
      </div>
      <div v-if="percent != null" class="insights-build-progress" aria-hidden="true">
        <span :style="{ width: `${percent}%` }"></span>
      </div>
      <div class="records-state__text">{{ phaseText }}</div>
    </div>
  </div>
</template>

<script setup>
import { computed } from 'vue'
import { LoaderCircle } from '@lucide/vue'
import { formatCount } from './insights-model'

const props = defineProps({ build: { type: Object, default: () => ({}) } })

const percent = computed(() => {
  const total = Number(props.build?.total || 0)
  if (!total) return null
  return Math.min(100, Math.round((Number(props.build?.done || 0) / total) * 100))
})
const phaseText = computed(() => {
  const b = props.build || {}
  if (b.phase === 'messages' && b.total) return `统计消息：${formatCount(b.done)} / ${formatCount(b.total)} 个消息表`
  if (b.phase === 'chats') return '汇总每个会话'
  if (b.phase === 'contacts') return '记录通讯录快照'
  if (b.status === 'scheduled') return '即将开始'
  return '准备中'
})
</script>

<style scoped>
.insights-build-progress {
  width: 240px;
  height: 4px;
  overflow: hidden;
  border-radius: 2px;
  background: var(--wx-muted-surface);
}

.insights-build-progress span {
  display: block;
  height: 100%;
  background: var(--wx-green);
  transition: width 300ms ease;
}

.insights-spin {
  animation: insights-spin 900ms linear infinite;
}

@keyframes insights-spin {
  to { transform: rotate(360deg); }
}

@media (prefers-reduced-motion: reduce) {
  .insights-spin { animation: none; }
  .insights-build-progress span { transition: none; }
}
</style>
