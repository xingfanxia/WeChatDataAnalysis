<template>
  <span class="insights-trend" :class="{ 'is-empty': !total }" :title="title" role="img" :aria-label="title">
    <span
      v-for="(height, index) in bars"
      :key="index"
      class="insights-trend__bar"
      :class="{ 'is-zero': !values[index], 'is-current': index === bars.length - 1 }"
      :style="{ '--h': height }"
    ></span>
  </span>
</template>

<script setup>
import { computed } from 'vue'
import { formatCount, trendBars } from './insights-model'

const props = defineProps({ trend: { type: Array, default: () => [] } })

const values = computed(() => (Array.isArray(props.trend) ? props.trend.map((v) => Number(v) || 0) : []))
const bars = computed(() => trendBars(values.value))
const total = computed(() => values.value.reduce((sum, v) => sum + v, 0))
const title = computed(() => {
  if (!total.value) return '近 12 个月没有消息'
  const recent = values.value.slice(-3).reduce((sum, v) => sum + v, 0)
  return `近 12 个月 ${formatCount(total.value)} 条，其中最近 3 个月 ${formatCount(recent)} 条`
})
</script>

<style scoped>
.insights-trend {
  display: inline-flex;
  width: 74px;
  height: 22px;
  align-items: flex-end;
  gap: 2px;
  vertical-align: middle;
}

.insights-trend__bar {
  flex: 1 1 0;
  min-width: 0;
  height: max(2px, calc(var(--h) * 100%));
  border-radius: 1.5px 1.5px 0 0;
  background: color-mix(in srgb, var(--wx-green) 58%, var(--wx-panel));
}

.insights-trend__bar.is-current {
  background: var(--wx-green);
}

.insights-trend__bar.is-zero {
  height: 2px;
  border-radius: 1px;
  background: var(--wx-line-strong);
}

.insights-trend.is-empty .insights-trend__bar {
  background: var(--wx-line);
}
</style>
