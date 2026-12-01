<template>
  <p class="insights-summary" aria-live="polite">
    <template v-for="(part, index) in parts" :key="index">
      <strong v-if="part.strong">{{ part.text }}</strong><span v-else>{{ part.text }}</span>
    </template>
  </p>
</template>

<script setup>
import { computed } from 'vue'
import { formatCount, formatDate, formatHours } from './insights-model'

const props = defineProps({
  tab: { type: String, required: true },
  mode: { type: String, default: '' },
  data: { type: Object, default: () => ({}) },
  total: { type: Number, default: 0 },
  loaded: { type: Number, default: 0 },
})

const n = (value) => ({ text: formatCount(value), strong: true })
const t = (text) => ({ text })

const parts = computed(() => {
  const d = props.data || {}
  if ((props.tab === 'contacts' || props.tab === 'groups') && props.mode === 'rank') {
    const p = d.period || {}
    const before = d.previous || {}
    if (!p.start) return []
    return [
      t(`${p.start} 到 ${String(p.end || '').slice(5)}，`), n(d.total), t(props.tab === 'groups' ? ' 个群有消息，共 ' : ' 人有消息，共 '),
      n(d.periodMessages), t(' 条；之前同样长的一段共 '), n(d.previousMessages), t(` 条（${before.start || ''} 起）`),
    ]
  }
  if (props.tab === 'contacts') return [t('符合条件 '), n(props.total), t(' 人')]
  if (props.tab === 'groups') return [t('符合条件 '), n(props.total), t(' 个群')]
  if (props.tab === 'changes') {
    const runs = Array.isArray(d.snapshots) ? d.snapshots : []
    const first = runs.length ? runs[runs.length - 1] : null
    return [n(props.total), t(' 条变化'), ...(first ? [t(`，最早一次快照 ${formatDate(first.ts)}，近期共 `), n(runs.length), t(' 次')] : [])]
  }
  if (props.tab === 'calls') {
    const s = d.summary || {}
    const missed = Number(s.byStatus?.missed || 0)
    return [t('通话 '), n(s.calls), t(' 次，通话时长 '), { text: formatHours(s.durationSeconds), strong: true }, t('，我打出 '), n(s.outgoing),
      t('，打给我 '), n(s.incoming), t('，未接通 '), n(missed)]
  }
  if (props.tab === 'moments') {
    const s = d.summary || {}
    if (d.available === false) return [t('没有朋友圈数据')]
    return [t('点赞 '), n(s.likes), t('，评论 '), n(s.comments), t('，来自 '), n(s.people), t(' 人；本地有我的动态 '), n(s.myPosts), t(' 条')]
  }
  return []
})
</script>

<style scoped>
.insights-summary {
  min-width: 0;
  margin: 0;
  color: var(--wx-text-muted);
  font-size: 13px;
  line-height: 1.6;
  font-variant-numeric: tabular-nums;
}

.insights-summary strong {
  margin: 0 1px;
  color: var(--wx-text);
  font-weight: 500;
}
</style>
