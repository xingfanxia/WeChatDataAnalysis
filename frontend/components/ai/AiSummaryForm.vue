<template>
  <form class="ai-summary" @submit.prevent="submit">
    <p class="ai-summary-title">总结一段聊天</p>
    <div v-if="chat" class="ai-summary-chat">
      <span class="ai-summary-chat-name">{{ chat.name }}</span>
      <button type="button" class="ai-summary-link" @click="chat = null">更换</button>
    </div>
    <AiSessionList v-else class="ai-summary-picker" placeholder="选择要总结的联系人或群聊" @pick="chat = $event" />

    <fieldset class="ai-summary-range">
      <legend>时间范围</legend>
      <div class="ai-summary-presets" role="radiogroup" aria-label="时间范围">
        <button
          v-for="preset in presets"
          :key="preset.days"
          type="button"
          role="radio"
          :aria-checked="range === preset.days"
          :class="{ 'is-on': range === preset.days }"
          @click="choose(preset.days)"
        >{{ preset.label }}</button>
      </div>
      <div class="ai-summary-dates">
        <input v-model="start" type="date" aria-label="开始日期" :max="end" @input="range = 0" />
        <span aria-hidden="true">至</span>
        <input v-model="end" type="date" aria-label="结束日期" :min="start" @input="range = 0" />
      </div>
    </fieldset>
    <button type="submit" class="ai-summary-submit" :disabled="!chat || !start || !end || disabled">
      <WandSparkles :size="14" aria-hidden="true" />开始总结
    </button>
  </form>
</template>

<script setup>
import { ref } from 'vue'
import { WandSparkles } from '@lucide/vue'

const props = defineProps({
  initialChat: { type: Object, default: null },
  disabled: Boolean
})
const emit = defineEmits(['submit'])

const presets = [
  { days: 1, label: '今天' },
  { days: 3, label: '最近 3 天' },
  { days: 7, label: '最近 7 天' },
  { days: 30, label: '最近 30 天' }
]
const pad = (n) => String(n).padStart(2, '0')
const dateText = (d) => `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`
const daysAgo = (n) => {
  const d = new Date()
  d.setDate(d.getDate() - n)
  return d
}

const chat = ref(props.initialChat ? { ...props.initialChat } : null)
const range = ref(3)
const end = ref(dateText(new Date()))
const start = ref(dateText(daysAgo(2)))

const choose = (days) => {
  range.value = days
  end.value = dateText(new Date())
  start.value = dateText(daysAgo(days - 1))
}

const submit = () => {
  if (!chat.value || !start.value || !end.value) return
  emit('submit', { username: chat.value.username, name: chat.value.name, start: start.value, end: end.value })
}
</script>

<style scoped>
.ai-summary { display: flex; flex-direction: column; gap: 10px; min-height: 0; padding: 12px; }
.ai-summary-title { margin: 0; font-size: 13px; font-weight: 600; }
.ai-summary-chat { display: flex; align-items: center; justify-content: space-between; gap: 8px; height: 34px; padding: 0 10px; border-radius: 6px; background: var(--app-surface-soft); }
.ai-summary-chat-name { overflow: hidden; min-width: 0; text-overflow: ellipsis; white-space: nowrap; }
.ai-summary-link { flex: none; border: 0; background: transparent; color: var(--app-accent); font: inherit; font-size: 12px; cursor: pointer; }
.ai-summary-picker { margin: -8px -12px 0; border-bottom: 1px solid var(--app-border-soft); }
.ai-summary-picker :deep(.ai-sessions-list) { max-height: 190px; }
.ai-summary-range { margin: 0; padding: 0; border: 0; }
.ai-summary-range legend { margin-bottom: 6px; padding: 0; color: var(--app-text-muted); font-size: 12px; }
.ai-summary-presets { display: flex; flex-wrap: wrap; gap: 4px; }
.ai-summary-presets button { height: 26px; padding: 0 9px; border: 1px solid var(--app-border); border-radius: 6px; background: transparent; color: var(--app-text-secondary); font: inherit; font-size: 12px; cursor: pointer; }
.ai-summary-presets button.is-on { border-color: var(--app-accent); background: color-mix(in srgb, var(--app-accent) 10%, transparent); color: var(--app-accent); }
.ai-summary-dates { display: flex; align-items: center; gap: 6px; margin-top: 8px; color: var(--app-text-muted); font-size: 12px; }
.ai-summary-dates input { flex: 1; min-width: 0; height: 30px; padding: 0 6px; border: 1px solid var(--app-input-border); border-radius: 6px; background: var(--app-input-bg); color: var(--app-text-primary); font: inherit; font-size: 12px; color-scheme: light dark; }
.ai-summary-submit { display: inline-flex; align-items: center; justify-content: center; gap: 6px; height: 32px; border: 0; border-radius: 6px; background: var(--app-accent); color: #fff; font: inherit; font-size: 13px; cursor: pointer; }
.ai-summary-submit:hover:not(:disabled) { background: var(--app-accent-hover); }
.ai-summary-submit:disabled { opacity: .5; cursor: not-allowed; }
.ai-summary button:focus-visible, .ai-summary input:focus-visible { outline: 2px solid var(--app-accent); outline-offset: 1px; }
</style>
