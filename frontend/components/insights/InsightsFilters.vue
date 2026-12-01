<template>
  <div class="insights-filters">
    <div v-if="hasModes" class="insights-filters__row">
      <div class="insights-segment" role="group" :aria-label="tab === 'groups' ? '群聊视图' : '联系人视图'">
        <button type="button" :class="{ 'is-active': f.mode !== 'rank' }" :aria-pressed="f.mode !== 'rank'" @click="set('mode', 'filter')">筛选</button>
        <button type="button" :class="{ 'is-active': f.mode === 'rank' }" :aria-pressed="f.mode === 'rank'" @click="set('mode', 'rank')">活跃排行</button>
      </div>
      <template v-if="f.mode !== 'rank'">
        <button
          v-for="preset in presets"
          :key="preset.key"
          type="button"
          class="insights-preset"
          :class="{ 'is-active': presetActive(preset, f) }"
          :aria-pressed="presetActive(preset, f)"
          @click="applyPreset(preset)"
        >
          <span>{{ preset.label }}</span>
          <strong v-if="preset.count != null">{{ formatCount(preset.count) }}</strong>
        </button>
      </template>
      <span v-else class="insights-filters__hint">按消息条数排名，并和上一段同样长的时间比较。</span>
    </div>

    <div class="insights-filters__grid">
      <template v-if="tab === 'contacts' && f.mode !== 'rank'">
        <UiSelect :model-value="f.kind" label="联系人类型" :options="CONTACT_KIND_OPTIONS" @update:model-value="set('kind', $event)" />
        <UiSelect :model-value="f.recency" label="最近联系" :options="RECENCY_OPTIONS" @update:model-value="set('recency', $event)" />
        <UiSelect :model-value="f.messages" label="消息数" :options="MESSAGE_RANGE_OPTIONS" @update:model-value="set('messages', $event)" />
        <UiSelect :model-value="f.remark" label="备注" :options="REMARK_OPTIONS" @update:model-value="set('remark', $event)" />
        <UiSelect :model-value="String(f.label)" label="标签" :options="labelOptions" @update:model-value="set('label', $event)" />
        <UiSelect :model-value="String(f.source)" label="添加来源" :options="sourceOptions" searchable search-placeholder="搜索来源" @update:model-value="set('source', $event)" />
        <UiSelect :model-value="f.common" label="共同群聊" :options="COMMON_OPTIONS" @update:model-value="set('common', $event)" />
        <UiSelect :model-value="f.added" label="添加时间" :options="ADDED_OPTIONS" @update:model-value="set('added', $event)" />
      </template>
      <template v-else-if="tab === 'groups' && f.mode !== 'rank'">
        <UiSelect :model-value="f.state" label="群状态" :options="GROUP_STATE_OPTIONS" @update:model-value="set('state', $event)" />
        <UiSelect :model-value="f.size" label="群人数" :options="GROUP_SIZE_OPTIONS" @update:model-value="set('size', $event)" />
        <UiSelect :model-value="f.scope" label="范围" :options="GROUP_SCOPE_OPTIONS" @update:model-value="set('scope', $event)" />
      </template>
      <template v-else-if="hasModes">
        <UiSelect :model-value="f.period" label="排行时间" :options="PERIOD_OPTIONS" @update:model-value="set('period', $event)" />
      </template>
      <template v-else-if="tab === 'changes'">
        <UiSelect :model-value="f.change" label="变化类型" :options="CHANGE_OPTIONS" @update:model-value="set('change', $event)" />
        <UiSelect :model-value="f.time" label="时间" :options="TIME_OPTIONS" @update:model-value="set('time', $event)" />
      </template>
      <template v-else-if="tab === 'calls'">
        <UiSelect :model-value="f.status" label="通话结果" :options="CALL_STATUS_OPTIONS" @update:model-value="set('status', $event)" />
        <UiSelect :model-value="f.media" label="通话类型" :options="CALL_MEDIA_OPTIONS" @update:model-value="set('media', $event)" />
        <UiSelect :model-value="f.direction" label="方向" :options="CALL_DIRECTION_OPTIONS" @update:model-value="set('direction', $event)" />
        <UiSelect :model-value="f.time" label="时间" :options="TIME_OPTIONS" @update:model-value="set('time', $event)" />
      </template>
      <template v-else-if="tab === 'moments'">
        <UiSelect :model-value="f.mode" label="显示方式" :options="MOMENTS_MODE_OPTIONS" @update:model-value="set('mode', $event)" />
        <UiSelect :model-value="f.kind" label="互动类型" :options="MOMENTS_KIND_OPTIONS" @update:model-value="set('kind', $event)" />
        <UiSelect :model-value="f.scope" label="哪些动态" :options="MOMENTS_SCOPE_OPTIONS" @update:model-value="set('scope', $event)" />
        <UiSelect :model-value="f.time" label="时间" :options="TIME_OPTIONS" @update:model-value="set('time', $event)" />
      </template>
      <button v-if="changed && f.mode !== 'rank'" type="button" class="insights-filters__reset" @click="reset">清除筛选</button>
    </div>
    <p v-if="tab === 'changes'" class="insights-filters__note">
      「从列表消失」只说明这个人或群不在本机通讯录里了，可能是删了好友、对方注销，也可能是微信清理了本地缓存，不能据此判断谁删了你。
    </p>
  </div>
</template>

<script setup>
import { computed } from 'vue'
import {
  ADDED_OPTIONS, CALL_DIRECTION_OPTIONS, CALL_MEDIA_OPTIONS, CALL_STATUS_OPTIONS, CHANGE_OPTIONS, COMMON_OPTIONS, CONTACT_KIND_OPTIONS,
  GROUP_SCOPE_OPTIONS, GROUP_SIZE_OPTIONS, GROUP_STATE_OPTIONS, MESSAGE_RANGE_OPTIONS, MOMENTS_KIND_OPTIONS, MOMENTS_MODE_OPTIONS,
  MOMENTS_SCOPE_OPTIONS, PERIOD_OPTIONS, RECENCY_OPTIONS, REMARK_OPTIONS, TIME_OPTIONS, defaultFilters, formatCount,
} from './insights-model'
import { presetActive } from './insights-columns'

const props = defineProps({
  tab: { type: String, required: true },
  filters: { type: Object, required: true },
  facets: { type: Object, default: () => ({ labels: [], sources: [] }) },
  presets: { type: Array, default: () => [] },
})

const f = computed(() => props.filters[props.tab] || {})
const hasModes = computed(() => props.tab === 'contacts' || props.tab === 'groups')
const set = (key, value) => { props.filters[props.tab][key] = value }

const labelOptions = computed(() => [
  { value: '', label: '标签：不限' },
  { value: 'none', label: '没有标签' },
  ...(props.facets.labels || []).map((l) => ({ value: String(l.id), label: `${l.name}（${formatCount(l.count)}）` })),
])
const sourceOptions = computed(() => [
  { value: '', label: '来源：不限' },
  ...(props.facets.sources || []).filter((s) => s.scene != null).map((s) => ({ value: String(s.scene), label: `${s.label}（${formatCount(s.count)}）` })),
])

const defaults = () => defaultFilters()[props.tab]
const changed = computed(() => {
  const base = defaults()
  return Object.keys(base).some((key) => !['mode', 'sort', 'order', 'period'].includes(key) && String(f.value[key] ?? '') !== String(base[key] ?? ''))
})
const reset = () => {
  const base = defaults()
  for (const key of Object.keys(base)) if (!['mode', 'sort', 'order', 'period'].includes(key)) props.filters[props.tab][key] = base[key]
}
const applyPreset = (preset) => {
  const active = presetActive(preset, f.value)
  reset()
  if (!active) Object.assign(props.filters[props.tab], preset.apply)
}
</script>

<style scoped>
.insights-filters {
  display: flex;
  flex: 0 0 auto;
  flex-direction: column;
  gap: 10px;
  padding: 12px 18px;
  border-bottom: 1px solid var(--wx-line);
  background: var(--wx-panel);
}

.insights-filters__row {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
}

.insights-segment {
  display: inline-flex;
  padding: 2px;
  border-radius: 7px;
  background: var(--wx-muted-surface);
}

.insights-segment button {
  height: 28px;
  padding: 0 12px;
  border: 0;
  border-radius: 5px;
  color: var(--wx-text-muted);
  background: transparent;
  cursor: pointer;
  font-size: 13px;
}

.insights-segment button.is-active {
  color: var(--wx-text);
  background: var(--wx-panel);
  box-shadow: 0 1px 2px rgb(0 0 0 / 0.08);
}

.insights-preset {
  display: inline-flex;
  height: 30px;
  align-items: center;
  gap: 7px;
  padding: 0 11px;
  border: 1px solid var(--wx-line);
  border-radius: 15px;
  color: var(--wx-text-secondary);
  background: var(--wx-panel);
  cursor: pointer;
  font-size: 13px;
}

.insights-preset strong {
  color: var(--wx-text-muted);
  font-size: 12px;
  font-variant-numeric: tabular-nums;
  font-weight: 400;
}

.insights-preset:hover {
  border-color: color-mix(in srgb, var(--wx-green) 40%, var(--wx-line));
}

.insights-preset.is-active {
  border-color: var(--wx-green);
  color: var(--wx-green-dark);
  background: var(--wx-green-soft);
}

.insights-preset.is-active strong {
  color: var(--wx-green-dark);
}

.insights-filters__hint {
  color: var(--wx-text-muted);
  font-size: 12px;
}

.insights-filters__grid {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(150px, 1fr));
  gap: 8px;
}

.insights-filters__reset {
  height: 34px;
  padding: 0 10px;
  border: 0;
  border-radius: 6px;
  color: var(--wx-blue);
  background: transparent;
  cursor: pointer;
  font-size: 12px;
  justify-self: start;
}

.insights-filters__note {
  margin: 0;
  color: var(--wx-text-muted);
  font-size: 12px;
  line-height: 1.6;
}

@media (max-width: 640px) {
  .insights-filters { padding: 10px 12px; }
  .insights-filters__grid { grid-template-columns: repeat(2, minmax(0, 1fr)); }
}
</style>
