<template>
  <div class="ai-sessions">
    <label class="ai-sessions-search">
      <Search :size="14" aria-hidden="true" />
      <input
        ref="input"
        v-model="query"
        type="search"
        :placeholder="placeholder"
        :aria-label="placeholder"
        autocomplete="off"
        @keydown.down.prevent="move(1)"
        @keydown.up.prevent="move(-1)"
        @keydown.enter.prevent="pickActive"
      />
    </label>
    <div class="ai-sessions-list scrollbar-custom" role="listbox" :aria-multiselectable="multiple || undefined">
      <button
        v-if="allOption"
        type="button"
        role="option"
        class="ai-sessions-item is-all"
        :aria-selected="!selected.length"
        @click="emit('all')"
      >
        <span class="ai-sessions-avatar is-icon"><Globe :size="15" aria-hidden="true" /></span>
        <span class="ai-sessions-name">全部聊天</span>
        <Check v-if="!selected.length" :size="15" class="ai-sessions-check" aria-hidden="true" />
      </button>
      <p v-if="ai.sessionsLoading && !ai.sessions.length" class="ai-sessions-empty">正在加载会话…</p>
      <p v-else-if="ai.sessionsError" class="ai-sessions-empty">{{ ai.sessionsError }}</p>
      <p v-else-if="!filtered.length" class="ai-sessions-empty">没有匹配的联系人或群聊</p>
      <button
        v-for="(session, i) in filtered"
        :key="session.username"
        type="button"
        role="option"
        class="ai-sessions-item"
        :class="{ 'is-active': i === active }"
        :aria-selected="isSelected(session)"
        @mousemove="active = i"
        @click="emit('pick', session)"
      >
        <span class="ai-sessions-avatar">
          <img v-if="session.avatar && !broken[session.username]" :src="session.avatar" alt="" loading="lazy" @error="broken[session.username] = true" />
          <Users v-else-if="session.isGroup" :size="14" aria-hidden="true" />
          <User v-else :size="14" aria-hidden="true" />
        </span>
        <span class="ai-sessions-name">{{ session.name }}</span>
        <span v-if="session.isGroup" class="ai-sessions-kind">群聊</span>
        <Check v-if="isSelected(session)" :size="15" class="ai-sessions-check" aria-hidden="true" />
      </button>
    </div>
  </div>
</template>

<script setup>
import { computed, onMounted, reactive, ref, watch } from 'vue'
import { Check, Globe, Search, User, Users } from '@lucide/vue'

import { useAiStore } from '~/stores/ai'

const props = defineProps({
  selected: { type: Array, default: () => [] }, // [{ username }]
  multiple: Boolean,
  allOption: Boolean,
  initialQuery: { type: String, default: '' },
  placeholder: { type: String, default: '搜索联系人或群聊' }
})
const emit = defineEmits(['pick', 'all'])

const ai = useAiStore()
const query = ref(props.initialQuery)
const active = ref(0)
const input = ref(null)
const broken = reactive({})

watch(() => props.initialQuery, (value) => { query.value = value })

const filtered = computed(() => {
  const term = query.value.trim().toLowerCase()
  const list = term
    ? ai.sessions.filter((s) => `${s.name} ${s.username}`.toLowerCase().includes(term))
    : ai.sessions
  return list.slice(0, 80)
})

watch(filtered, () => { active.value = 0 })

const isSelected = (session) => props.selected.some((s) => s.username === session.username)
const move = (step) => {
  if (!filtered.value.length) return
  active.value = (active.value + step + filtered.value.length) % filtered.value.length
}
const pickActive = () => {
  const session = filtered.value[active.value]
  if (session) emit('pick', session)
}

onMounted(() => {
  ai.loadSessions()
  input.value?.focus()
})

defineExpose({ focus: () => input.value?.focus() })
</script>

<style scoped>
.ai-sessions { display: flex; flex-direction: column; min-height: 0; }
.ai-sessions-search { display: flex; flex: none; align-items: center; gap: 7px; margin: 8px 8px 4px; padding: 0 9px; height: 32px; border-radius: 6px; background: var(--app-surface-muted); color: var(--app-text-muted); }
.ai-sessions-search input { flex: 1; min-width: 0; border: 0; outline: 0; background: transparent; color: var(--app-text-primary); font: inherit; font-size: 13px; }
.ai-sessions-search:focus-within { box-shadow: 0 0 0 2px color-mix(in srgb, var(--app-accent) 35%, transparent); }
.ai-sessions-list { overflow-y: auto; min-height: 0; max-height: 300px; padding: 2px 6px 6px; }
.ai-sessions-item { display: flex; align-items: center; gap: 9px; width: 100%; height: 38px; padding: 0 8px; border: 0; border-radius: 6px; background: transparent; color: var(--app-text-primary); font: inherit; font-size: 13px; text-align: left; cursor: pointer; }
.ai-sessions-item:hover, .ai-sessions-item.is-active { background: var(--app-list-hover); }
.ai-sessions-item:focus-visible { outline: 2px solid var(--app-accent); outline-offset: -2px; }
.ai-sessions-avatar { display: inline-flex; flex: none; align-items: center; justify-content: center; overflow: hidden; width: 26px; height: 26px; border-radius: 5px; background: var(--app-surface-muted); color: var(--app-text-muted); }
.ai-sessions-avatar img { width: 100%; height: 100%; object-fit: cover; }
.ai-sessions-avatar.is-icon { background: color-mix(in srgb, var(--app-accent) 12%, transparent); color: var(--app-accent); }
.ai-sessions-name { overflow: hidden; flex: 1; min-width: 0; text-overflow: ellipsis; white-space: nowrap; }
.ai-sessions-kind { flex: none; color: var(--app-text-muted); font-size: 11px; }
.ai-sessions-check { flex: none; color: var(--app-accent); }
.ai-sessions-empty { margin: 0; padding: 14px 8px; color: var(--app-text-muted); font-size: 12px; text-align: center; }
</style>
