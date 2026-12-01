<template>
  <form class="ai-composer" :class="{ 'is-docked': docked }" @submit.prevent="send">
    <div v-if="ai.scope.length" class="ai-composer-scope" aria-label="提问范围">
      <span class="ai-composer-scope-label">仅限</span>
      <span v-for="item in ai.scope" :key="item.username" class="ai-composer-chip">
        {{ item.name }}
        <button type="button" :aria-label="`移除 ${item.name}`" @click="ai.removeFromScope(item.username)"><X :size="11" aria-hidden="true" /></button>
      </span>
    </div>
    <textarea
      ref="textarea"
      v-model="draft"
      :rows="docked ? 2 : 3"
      :placeholder="placeholder"
      aria-label="向 AI 提问"
      @input="detectMention"
      @keydown.enter.exact="onEnter"
    />
    <div class="ai-composer-toolbar">
      <div class="ai-composer-tools">
        <button ref="scopeButton" type="button" class="ai-composer-scope-btn" :aria-expanded="panel === 'scope'" @click="toggle('scope')">
          <Globe v-if="!ai.scope.length" :size="14" aria-hidden="true" /><MessagesSquare v-else :size="14" aria-hidden="true" />
          {{ scopeLabel }}<ChevronDown :size="12" aria-hidden="true" />
        </button>
        <button ref="mentionButton" type="button" class="ai-composer-icon" title="提到某个聊天" aria-label="插入联系人或群聊" :aria-expanded="panel === 'mention'" @click="toggle('mention')">
          <AtSign :size="16" aria-hidden="true" />
        </button>
        <button ref="summaryButton" type="button" class="ai-composer-summary" :aria-expanded="panel === 'summary'" :disabled="ai.busy" @click="toggle('summary')">
          <WandSparkles :size="15" aria-hidden="true" />总结
        </button>
      </div>
      <div class="ai-composer-tools">
        <UiSelect
          v-if="modelOptions.length"
          class="ai-composer-model"
          :model-value="modelValue"
          :options="modelOptions"
          label="选择模型"
          plain
          @update:model-value="chooseModel"
        />
        <button v-else type="button" class="ai-composer-model-empty" @click="emit('open-settings')">选择模型<ChevronDown :size="12" aria-hidden="true" /></button>
        <button v-if="ai.busy" type="button" class="ai-composer-send is-stop" title="停止生成" aria-label="停止生成" :disabled="ai.streaming?.cancelling" @click="ai.stop()">
          <Square :size="12" fill="currentColor" aria-hidden="true" />
        </button>
        <button v-else type="submit" class="ai-composer-send" title="发送（Enter）" aria-label="发送问题" :disabled="!draft.trim()">
          <ArrowUp :size="17" :stroke-width="2.2" aria-hidden="true" />
        </button>
      </div>
    </div>

    <AiPopover :open="panel === 'scope'" :anchor="scopeButton" label="选择提问范围" :width="300" @close="panel = ''">
      <AiSessionList multiple all-option :selected="ai.scope" placeholder="只问某几个聊天" @pick="toggleScope" @all="ai.setScope([]); panel = ''" />
    </AiPopover>
    <AiPopover :open="panel === 'mention'" :anchor="mentionAnchor" label="提到某个聊天" :width="300" @close="closeMention">
      <AiSessionList :selected="ai.scope" :initial-query="mentionQuery" @pick="pickMention" />
    </AiPopover>
    <AiPopover :open="panel === 'summary'" :anchor="summaryButton" label="总结一段聊天" :width="320" @close="panel = ''">
      <AiSummaryForm :initial-chat="ai.scope.length === 1 ? ai.scope[0] : null" :disabled="ai.busy" @submit="startSummary" />
    </AiPopover>
  </form>
</template>

<script setup>
import { computed, ref } from 'vue'
import { ArrowUp, AtSign, ChevronDown, Globe, MessagesSquare, Square, WandSparkles, X } from '@lucide/vue'

import { useAiStore } from '~/stores/ai'

const props = defineProps({ docked: Boolean })
const emit = defineEmits(['open-settings', 'error'])

const ai = useAiStore()
const draft = ref('')
const panel = ref('')
const textarea = ref(null)
const scopeButton = ref(null)
const mentionButton = ref(null)
const summaryButton = ref(null)
const mentionQuery = ref('')
const mentionFromText = ref(false)

const placeholder = computed(() => (ai.scope.length
  ? `在「${ai.scope.map((s) => s.name).join('、')}」里提问，回答会注明出自哪条消息`
  : '问问你的聊天记录，回答会注明出自哪条消息'))
const scopeLabel = computed(() => {
  if (!ai.scope.length) return '全部聊天'
  if (ai.scope.length === 1) return ai.scope[0].name
  return `${ai.scope.length} 个聊天`
})
const mentionAnchor = computed(() => (mentionFromText.value ? textarea.value : mentionButton.value))

const modelLabels = computed(() => {
  const labels = {}
  for (const item of ai.settings?.presets?.anthropic?.models || []) labels[item.id] = item.label
  return labels
})
const modelOptions = computed(() => ai.providers.flatMap((provider) =>
  provider.models.map((model) => ({
    value: `${provider.id}::${model}`,
    label: modelLabels.value[model] || model,
    description: provider.name
  }))))
const modelValue = computed(() => {
  const { provider, model } = ai.resolvedModel
  return provider ? `${provider.id}::${model}` : ''
})
const chooseModel = (value) => {
  const [providerId, ...rest] = String(value).split('::')
  ai.setModelChoice(providerId, rest.join('::'))
}

const toggle = (name) => {
  mentionFromText.value = false
  mentionQuery.value = ''
  panel.value = panel.value === name ? '' : name
}

const toggleScope = (session) => {
  if (ai.scope.some((s) => s.username === session.username)) ai.removeFromScope(session.username)
  else ai.addToScope(session)
}

const detectMention = () => {
  const el = textarea.value
  if (!el) return
  const before = draft.value.slice(0, el.selectionStart)
  const match = before.match(/(?:^|\s)@([^\s@]{0,20})$/)
  if (match) {
    mentionFromText.value = true
    mentionQuery.value = match[1]
    panel.value = 'mention'
  } else if (mentionFromText.value) {
    closeMention()
  }
}

const closeMention = () => {
  panel.value = ''
  mentionFromText.value = false
  mentionQuery.value = ''
}

const pickMention = (session) => {
  if (mentionFromText.value && textarea.value) {
    const caret = textarea.value.selectionStart
    const before = draft.value.slice(0, caret).replace(/@([^\s@]{0,20})$/, '')
    draft.value = before + draft.value.slice(caret)
  }
  ai.addToScope(session)
  closeMention()
  textarea.value?.focus()
}

const onEnter = (event) => {
  if (event.isComposing || event.keyCode === 229) return
  event.preventDefault()
  if (panel.value === 'mention') return
  send()
}

const send = async () => {
  const text = draft.value.trim()
  if (!text || ai.busy) return
  if (!ai.configured) {
    emit('open-settings')
    return
  }
  draft.value = ''
  try {
    await ai.ask({ question: text })
  } catch (error) {
    draft.value = text
    emit('error', error.message)
  }
}

const startSummary = async (summary) => {
  panel.value = ''
  if (!ai.configured) {
    emit('open-settings')
    return
  }
  try {
    await ai.ask({ summary })
  } catch (error) {
    emit('error', error.message)
  }
}

defineExpose({
  setDraft: (text) => {
    draft.value = text
    textarea.value?.focus()
  },
  focus: () => textarea.value?.focus()
})
</script>

<style scoped>
.ai-composer { overflow: visible; border: 1px solid var(--app-input-border); border-radius: 8px; background: var(--app-input-bg); }
.ai-composer:focus-within { border-color: var(--app-accent); }
.ai-composer button { display: inline-flex; align-items: center; justify-content: center; gap: 6px; border: 0; background: transparent; color: inherit; font: inherit; cursor: pointer; }
.ai-composer button:focus-visible { outline: 2px solid var(--app-accent); outline-offset: 2px; }
.ai-composer button:disabled { cursor: not-allowed; opacity: .45; }
.ai-composer textarea { display: block; width: 100%; min-height: 86px; max-height: 240px; resize: vertical; padding: 14px 16px 4px; border: 0; outline: 0; background: transparent; color: inherit; font: inherit; line-height: 22px; }
.ai-composer.is-docked textarea { min-height: 60px; padding-top: 12px; }
.ai-composer textarea::placeholder { color: var(--app-text-muted); }
.ai-composer-scope { display: flex; flex-wrap: wrap; align-items: center; gap: 5px; padding: 10px 14px 0; }
.ai-composer-scope-label { color: var(--app-text-muted); font-size: 12px; }
.ai-composer-chip { display: inline-flex; align-items: center; gap: 3px; height: 22px; padding: 0 3px 0 8px; border-radius: 5px; background: color-mix(in srgb, var(--app-accent) 11%, transparent); color: var(--app-text-primary); font-size: 12px; }
.ai-composer .ai-composer-chip button { width: 16px; height: 16px; border-radius: 4px; color: var(--app-text-muted); }
.ai-composer .ai-composer-chip button:hover { background: color-mix(in srgb, var(--app-accent) 20%, transparent); color: var(--app-text-primary); }
.ai-composer-toolbar { display: flex; align-items: center; justify-content: space-between; gap: 8px; padding: 6px 10px 10px; }
.ai-composer-tools { display: flex; align-items: center; gap: 4px; min-width: 0; }
.ai-composer .ai-composer-scope-btn { overflow: hidden; max-width: 180px; height: 26px; padding: 0 7px; border: 1px solid var(--app-border); border-radius: 6px; color: var(--app-text-secondary); font-size: 12px; white-space: nowrap; text-overflow: ellipsis; }
.ai-composer .ai-composer-icon { flex: none; width: 30px; height: 30px; border-radius: 6px; color: var(--app-text-secondary); }
.ai-composer .ai-composer-summary, .ai-composer .ai-composer-model-empty { height: 28px; padding: 0 7px; border-radius: 6px; color: var(--app-text-secondary); font-size: 12px; white-space: nowrap; }
.ai-composer .ai-composer-icon:hover, .ai-composer .ai-composer-summary:hover:not(:disabled), .ai-composer .ai-composer-model-empty:hover, .ai-composer .ai-composer-scope-btn:hover { background: var(--app-neutral-btn-hover); }
.ai-composer-model { max-width: 190px; font-size: 12px; }
.ai-composer .ai-composer-send { flex: none; width: 30px; height: 30px; margin-left: 2px; border-radius: 6px; background: var(--app-accent); color: #fff; }
.ai-composer .ai-composer-send:hover:not(:disabled) { background: var(--app-accent-hover); }
.ai-composer .ai-composer-send.is-stop { background: var(--app-text-primary); color: var(--app-surface-bg); }
@media (max-width: 560px) { .ai-composer .ai-composer-summary { display: none; } .ai-composer-model { max-width: 120px; } }
</style>
