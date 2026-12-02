<template>
  <div v-if="open" class="ai-settings theme-scope" @click.self="emit('close')" @keydown.esc="emit('close')">
    <div class="ai-settings-panel" role="dialog" aria-modal="true" aria-labelledby="ai-settings-title">
      <header class="ai-settings-head">
        <h2 id="ai-settings-title">AI 设置</h2>
        <button type="button" class="ai-settings-close" aria-label="关闭 AI 设置" @click="emit('close')"><X :size="16" aria-hidden="true" /></button>
      </header>
      <p class="ai-settings-privacy">
        <ShieldCheck :size="15" aria-hidden="true" />
        <span>你的问题，以及助手为回答而查到的聊天消息，会发送给下面配置的服务商。API Key 只保存在本机的 <code>output/ai/</code> 目录，界面上只显示掩码。</span>
      </p>
      <label class="ai-settings-check ai-settings-share" data-testid="ai-share-file-text">
        <input type="checkbox" :checked="!!ai.settings?.share_file_text" :disabled="sharing" @change="toggleShareFileText($event.target.checked)" />
        <span>允许助手读取文件正文。开启后，助手可以打开聊天里发的文件和收藏里的文件（文本、PDF、Word、Excel、PowerPoint），读到的文字会和其他查询结果一起发送给服务商。关闭时（默认）助手只能看到文件名和大小。<span v-if="shareMessage" class="ai-settings-share-note">{{ shareMessage }}</span></span>
      </label>

      <div class="ai-settings-body">
        <aside class="ai-settings-list" aria-label="服务商">
          <button
            v-for="provider in ai.providers"
            :key="provider.id"
            type="button"
            class="ai-settings-provider"
            :class="{ 'is-active': form?.id === provider.id }"
            @click="edit(provider)"
          >
            <span class="ai-settings-provider-name">{{ provider.name }}</span>
            <span class="ai-settings-provider-meta">
              {{ provider.kind === 'anthropic' ? 'Claude' : 'OpenAI 兼容' }}
              <span v-if="provider.id === ai.settings?.default_provider_id" class="ai-settings-default">默认</span>
              <span v-if="provider.key_required && !provider.has_key" class="ai-settings-nokey">未填 Key</span>
            </span>
          </button>
          <p v-if="!ai.providers.length" class="ai-settings-list-empty">还没有服务商</p>
          <div class="ai-settings-add">
            <button type="button" @click="startNew('anthropic')"><Plus :size="14" aria-hidden="true" />Claude（Anthropic）</button>
            <button type="button" @click="startNew('openai')"><Plus :size="14" aria-hidden="true" />OpenAI 兼容接口</button>
          </div>
        </aside>

        <section class="ai-settings-form scrollbar-custom">
          <div v-if="!form" class="ai-settings-empty">
            <p class="ai-settings-empty-title">添加一个模型服务商</p>
            <p>助手需要一个大模型来理解问题、调用查询工具并写出回答。可以用 Anthropic 的 Claude，也可以用任何兼容 OpenAI 接口的服务（DeepSeek、通义千问、Moonshot、OpenRouter，或本机的 Ollama）。</p>
            <p>选左侧的类型开始，填好 API Key 后保存。</p>
          </div>
          <form v-else @submit.prevent="save">
            <div v-if="!form.id && form.kind === 'openai'" class="ai-field">
              <span class="ai-field-label">从常用服务开始</span>
              <div class="ai-settings-templates">
                <button v-for="template in templates" :key="template.base_url" type="button" @click="applyTemplate(template)">{{ template.name }}</button>
              </div>
            </div>
            <label class="ai-field">
              <span class="ai-field-label">名称</span>
              <input v-model="form.name" type="text" maxlength="40" required />
            </label>
            <label class="ai-field">
              <span class="ai-field-label">接口地址</span>
              <input v-model="form.base_url" type="url" :placeholder="form.kind === 'anthropic' ? 'https://api.anthropic.com' : 'https://…/v1'" required />
              <span v-if="form.id && baseUrlChanged && hasSavedKey" class="ai-field-hint is-warn">修改接口地址后，已保存的 Key 会被清除，需要重新填写。</span>
            </label>
            <label class="ai-field">
              <span class="ai-field-label">API Key</span>
              <input v-model="form.api_key" type="password" autocomplete="off" :placeholder="keyPlaceholder" />
              <span class="ai-field-hint">{{ hasSavedKey ? '留空表示不修改。' : form.kind === 'openai' ? '本机服务（如 Ollama）可以不填。' : '在 Anthropic Console 创建。' }}</span>
            </label>

            <div class="ai-field">
              <span class="ai-field-label">模型</span>
              <div class="ai-settings-models">
                <span v-for="model in form.models" :key="model" class="ai-settings-model">
                  {{ modelLabel(model) }}
                  <button type="button" :aria-label="`移除 ${model}`" @click="removeModel(model)"><X :size="11" aria-hidden="true" /></button>
                </span>
                <span v-if="!form.models.length" class="ai-field-hint">还没有模型，手动添加或从服务商获取。</span>
              </div>
              <div class="ai-settings-model-add">
                <input v-model="newModel" type="text" placeholder="输入模型 ID" aria-label="新模型 ID" @keydown.enter.prevent="addModel(newModel)" />
                <button type="button" class="ai-btn" :disabled="!newModel.trim()" @click="addModel(newModel)">添加</button>
                <button type="button" class="ai-btn" :disabled="!form.id || fetching" :title="form.id ? '' : '先保存再获取'" @click="fetchModels">
                  {{ fetching ? '获取中…' : '从服务商获取' }}
                </button>
              </div>
              <div v-if="fetched.length" class="ai-settings-fetched">
                <span class="ai-field-hint">点击加入：</span>
                <button v-for="model in fetched" :key="model" type="button" :disabled="form.models.includes(model)" @click="addModel(model)">{{ model }}</button>
              </div>
              <span v-if="fetchError" class="ai-field-hint is-error">{{ fetchError }}</span>
            </div>

            <div class="ai-field">
              <span class="ai-field-label">默认模型</span>
              <UiSelect v-model="form.default_model" :options="form.models.map((m) => ({ value: m, label: modelLabel(m) }))" label="默认模型" placeholder="先添加模型" />
            </div>

            <div v-if="form.kind === 'openai'" class="ai-field">
              <span class="ai-field-label">接口类型</span>
              <UiSelect v-model="form.openai_api" :options="apiOptions" label="接口类型" />
              <span class="ai-field-hint">{{ apiHint }}</span>
            </div>

            <template v-if="form.kind === 'anthropic'">
              <div class="ai-field">
                <span class="ai-field-label">思考深度（effort）</span>
                <UiSelect v-model="form.effort" :options="effortOptions" label="思考深度" />
              </div>
              <label class="ai-settings-check">
                <input v-model="form.refusal_fallback" type="checkbox" />
                <span>模型拒答时，由官方接口自动换用备用模型重试（只对官方地址和新款 Claude 模型生效）</span>
              </label>
            </template>

            <p v-if="message" class="ai-settings-message" :class="`is-${message.tone}`" role="status">{{ message.text }}</p>

            <div class="ai-settings-actions">
              <button type="submit" class="ai-btn is-primary" :disabled="saving">{{ saving ? '保存中…' : '保存' }}</button>
              <button v-if="form.id" type="button" class="ai-btn" :disabled="testing" @click="test">{{ testing ? '测试中…' : '测试连接' }}</button>
              <button v-if="form.id && form.id !== ai.settings?.default_provider_id" type="button" class="ai-btn" @click="makeDefault">设为默认</button>
              <button v-if="form.id" type="button" class="ai-btn is-danger" @click="remove">删除</button>
            </div>
          </form>
        </section>
      </div>
    </div>
  </div>
</template>

<script setup>
import { computed, ref, watch } from 'vue'
import { Plus, ShieldCheck, X } from '@lucide/vue'

import { useAiStore } from '~/stores/ai'

const props = defineProps({ open: Boolean })
const emit = defineEmits(['close'])

const ai = useAiStore()
const form = ref(null)
const original = ref(null)
const newModel = ref('')
const fetched = ref([])
const fetchError = ref('')
const fetching = ref(false)
const saving = ref(false)
const testing = ref(false)
const message = ref(null)

const templates = computed(() => ai.settings?.presets?.openai || [])
const effortOptions = [
  { value: '', label: '默认', description: '由服务商决定' },
  { value: 'low', label: 'low', description: '最快，适合简单查询' },
  { value: 'medium', label: 'medium', description: '速度和质量平衡' },
  { value: 'high', label: 'high', description: '更仔细，耗时更长' },
  { value: 'xhigh', label: 'xhigh', description: '复杂的多步查询' },
  { value: 'max', label: 'max', description: '最仔细，最慢' }
]
const API_LABELS = { chat: 'Chat Completions', responses: 'Responses' }
const apiOptions = [
  { value: '', label: '自动', description: '官方 OpenAI 地址用 Responses，其他地址用 Chat Completions' },
  { value: 'chat', label: API_LABELS.chat, description: '/chat/completions，兼容服务大多只支持这个' },
  { value: 'responses', label: API_LABELS.responses, description: '/responses，OpenAI 的新模型调用工具需要它' }
]
const apiHint = computed(() => {
  const saved = original.value
  const current = saved && !baseUrlChanged.value && form.value.openai_api === (saved.openai_api || '') ? API_LABELS[saved.openai_api_effective] : ''
  return `${current ? `当前使用 ${current}。` : ''}OpenAI 的新模型（如 gpt-6 系列）只能在 Responses 接口上调用工具。`
})
const presetLabels = computed(() => Object.fromEntries((ai.settings?.presets?.anthropic?.models || []).map((m) => [m.id, m.label])))
const modelLabel = (model) => presetLabels.value[model] || model
const hasSavedKey = computed(() => !!original.value?.has_key)
const baseUrlChanged = computed(() => !!original.value && form.value && original.value.base_url !== form.value.base_url.trim().replace(/\/+$/, ''))
const keyPlaceholder = computed(() => (hasSavedKey.value ? `已保存 ${original.value.key_masked}` : '粘贴 API Key'))

const blank = (kind) => (kind === 'anthropic'
  ? { kind, name: 'Claude', base_url: ai.settings?.presets?.anthropic?.base_url || 'https://api.anthropic.com', models: (ai.settings?.presets?.anthropic?.models || []).map((m) => m.id), default_model: ai.settings?.presets?.anthropic?.models?.[0]?.id || '', effort: '', refusal_fallback: true, openai_api: '', api_key: '' }
  : { kind, name: '', base_url: '', models: [], default_model: '', effort: '', refusal_fallback: false, openai_api: '', api_key: '' })

const edit = (provider) => {
  original.value = provider
  form.value = { ...provider, models: [...provider.models], openai_api: provider.openai_api || '', api_key: '' }
  fetched.value = []
  fetchError.value = ''
  message.value = null
}

const startNew = (kind) => {
  original.value = null
  form.value = blank(kind)
  fetched.value = []
  fetchError.value = ''
  message.value = null
}

const applyTemplate = (template) => {
  form.value.name = template.name
  form.value.base_url = template.base_url
}

const addModel = (value) => {
  const model = String(value || '').trim()
  if (!model || form.value.models.includes(model)) return
  form.value.models.push(model)
  if (!form.value.default_model) form.value.default_model = model
  newModel.value = ''
}

const removeModel = (model) => {
  form.value.models = form.value.models.filter((m) => m !== model)
  if (form.value.default_model === model) form.value.default_model = form.value.models[0] || ''
}

const save = async () => {
  saving.value = true
  message.value = null
  const { id, kind, name, base_url, models, default_model, effort, refusal_fallback, openai_api, api_key } = form.value
  const body = { kind, name, base_url, models, default_model, effort, refusal_fallback, openai_api }
  if (api_key.trim()) body.api_key = api_key.trim()
  try {
    const result = ai.applySettings(id ? await ai.api.updateProvider(id, body) : await ai.api.createProvider(body))
    edit(result.provider)
    message.value = { tone: 'ok', text: '已保存。' }
  } catch (error) {
    message.value = { tone: 'error', text: error.message }
  } finally {
    saving.value = false
  }
}

const test = async () => {
  testing.value = true
  message.value = null
  try {
    const result = await ai.api.testProvider(form.value.id, form.value.default_model || undefined)
    message.value = result.ok
      ? { tone: 'ok', text: `连接正常：${result.model}${API_LABELS[result.api] ? `（${API_LABELS[result.api]} 接口）` : ''}，用时 ${(result.elapsed_ms / 1000).toFixed(1)} 秒。` }
      : { tone: 'error', text: result.error || '连接失败。' }
  } catch (error) {
    message.value = { tone: 'error', text: error.message }
  } finally {
    testing.value = false
  }
}

const fetchModels = async () => {
  fetching.value = true
  fetchError.value = ''
  try {
    const result = await ai.api.fetchModels(form.value.id)
    if (!result.ok) fetchError.value = result.error || '获取失败。'
    fetched.value = result.models || []
    if (result.ok && !fetched.value.length) fetchError.value = '服务商没有返回模型列表，请手动输入模型 ID。'
  } catch (error) {
    fetchError.value = error.message
  } finally {
    fetching.value = false
  }
}

const sharing = ref(false)
const shareMessage = ref('')
const toggleShareFileText = async (enabled) => {
  sharing.value = true
  shareMessage.value = ''
  try {
    ai.applySettings(await ai.api.setShareFileText(enabled))
    shareMessage.value = enabled ? '已开启。' : '已关闭。'
  } catch (error) {
    shareMessage.value = error.message
  } finally {
    sharing.value = false
  }
}

const makeDefault = async () => {
  ai.applySettings(await ai.api.setDefaultProvider(form.value.id))
  message.value = { tone: 'ok', text: '已设为默认服务商。' }
}

const remove = async () => {
  if (!window.confirm(`删除服务商「${form.value.name}」？保存的 API Key 也会一起删除。`)) return
  ai.applySettings(await ai.api.deleteProvider(form.value.id))
  form.value = null
  original.value = null
}

watch(() => props.open, async (open) => {
  if (!open) return
  message.value = null
  await ai.loadSettings()
  if (form.value?.id) {
    const current = ai.providers.find((p) => p.id === form.value.id)
    if (current) edit(current)
  } else if (!form.value) {
    const first = ai.providers.find((p) => p.id === ai.settings?.default_provider_id) || ai.providers[0]
    if (first) edit(first)
  }
}, { immediate: true })
</script>

<style scoped>
.ai-settings { position: fixed; inset: 0; z-index: 20000; display: flex; align-items: center; justify-content: center; padding: 16px; background: rgb(0 0 0 / .4); backdrop-filter: blur(8px); }
.ai-settings-panel { display: flex; flex-direction: column; overflow: hidden; width: 100%; max-width: 860px; height: min(640px, 88vh); border: 1px solid var(--app-border); border-radius: 10px; background: var(--app-surface-bg); box-shadow: 0 24px 60px rgb(0 0 0 / .2); color: var(--app-text-primary); font-size: 13px; }
.ai-settings button { display: inline-flex; align-items: center; justify-content: center; gap: 6px; border: 0; background: transparent; color: inherit; font: inherit; cursor: pointer; }
.ai-settings button:disabled { cursor: not-allowed; opacity: .5; }
.ai-settings button:focus-visible, .ai-settings input:focus-visible { outline: 2px solid var(--app-accent); outline-offset: 1px; }
.ai-settings-head { display: flex; flex: none; align-items: center; justify-content: space-between; height: 48px; padding: 0 12px 0 20px; }
.ai-settings-head h2 { margin: 0; font-size: 14px; font-weight: 600; }
.ai-settings .ai-settings-close { width: 28px; height: 28px; border-radius: 6px; color: var(--app-text-muted); }
.ai-settings .ai-settings-close:hover { background: var(--app-neutral-btn-hover); color: var(--app-text-primary); }
.ai-settings-privacy { display: flex; flex: none; gap: 8px; margin: 0 20px 12px; padding: 9px 12px; border-radius: 6px; background: var(--app-surface-soft); color: var(--app-text-secondary); font-size: 12.5px; line-height: 1.6; }
.ai-settings-privacy svg { flex: none; margin-top: 2px; color: var(--app-accent); }
.ai-settings-privacy code { font-size: 12px; }
.ai-settings-share { flex: none; margin: 0 20px 12px; }
.ai-settings-share-note { margin-left: 6px; color: var(--app-accent); }
.ai-settings-body { display: flex; flex: 1; min-height: 0; border-top: 1px solid var(--app-border-soft); }
.ai-settings-list { display: flex; flex: 0 0 220px; flex-direction: column; gap: 2px; overflow-y: auto; padding: 10px; border-right: 1px solid var(--app-border-soft); background: var(--app-surface-soft); }
.ai-settings .ai-settings-provider { flex-direction: column; align-items: flex-start; gap: 2px; width: 100%; padding: 8px 10px; border-radius: 6px; text-align: left; }
.ai-settings .ai-settings-provider:hover { background: var(--app-list-hover); }
.ai-settings .ai-settings-provider.is-active { background: var(--app-list-active); }
.ai-settings-provider-name { overflow: hidden; max-width: 100%; font-weight: 500; text-overflow: ellipsis; white-space: nowrap; }
.ai-settings-provider-meta { display: flex; flex-wrap: wrap; gap: 6px; color: var(--app-text-muted); font-size: 11.5px; }
.ai-settings-default { color: var(--app-accent); }
.ai-settings-nokey { color: #c27a1a; }
.ai-settings-list-empty { margin: 8px 10px; color: var(--app-text-muted); font-size: 12px; }
.ai-settings-add { display: flex; flex-direction: column; gap: 2px; margin-top: auto; padding-top: 10px; border-top: 1px solid var(--app-border-soft); }
.ai-settings .ai-settings-add button { justify-content: flex-start; height: 32px; padding: 0 10px; border-radius: 6px; color: var(--app-text-secondary); font-size: 12.5px; }
.ai-settings .ai-settings-add button:hover { background: var(--app-list-hover); color: var(--app-text-primary); }
.ai-settings-form { flex: 1; min-width: 0; overflow-y: auto; padding: 16px 22px 22px; }
.ai-settings-form form { display: flex; flex-direction: column; gap: 14px; max-width: 520px; }
.ai-settings-empty { max-width: 460px; color: var(--app-text-secondary); line-height: 1.7; }
.ai-settings-empty p { margin: 0 0 10px; }
.ai-settings-empty-title { color: var(--app-text-primary); font-size: 15px; font-weight: 600; }
.ai-field { display: flex; flex-direction: column; gap: 5px; }
.ai-field-label { color: var(--app-text-secondary); font-size: 12px; }
.ai-field input[type='text'], .ai-field input[type='url'], .ai-field input[type='password'], .ai-settings-model-add input { height: 34px; padding: 0 10px; border: 1px solid var(--app-input-border); border-radius: 6px; background: var(--app-input-bg); color: var(--app-text-primary); font: inherit; }
.ai-field input:focus { border-color: var(--app-accent); outline: 0; }
.ai-field-hint { color: var(--app-text-muted); font-size: 12px; }
.ai-field-hint.is-warn { color: #c27a1a; }
.ai-field-hint.is-error { color: #c2412f; }
.ai-settings-templates, .ai-settings-fetched { display: flex; flex-wrap: wrap; align-items: center; gap: 5px; }
.ai-settings .ai-settings-templates button, .ai-settings .ai-settings-fetched button { height: 26px; padding: 0 9px; border: 1px solid var(--app-border); border-radius: 6px; color: var(--app-text-secondary); font-size: 12px; }
.ai-settings .ai-settings-templates button:hover, .ai-settings .ai-settings-fetched button:hover:not(:disabled) { border-color: var(--app-accent); color: var(--app-accent); }
.ai-settings-fetched { overflow-y: auto; max-height: 120px; margin-top: 4px; }
.ai-settings-models { display: flex; flex-wrap: wrap; gap: 5px; }
.ai-settings-model { display: inline-flex; align-items: center; gap: 3px; height: 26px; padding: 0 4px 0 9px; border-radius: 6px; background: var(--app-surface-muted); font-size: 12px; }
.ai-settings .ai-settings-model button { width: 18px; height: 18px; border-radius: 4px; color: var(--app-text-muted); }
.ai-settings .ai-settings-model button:hover { background: var(--app-neutral-btn-hover); color: var(--app-text-primary); }
.ai-settings-model-add { display: flex; gap: 6px; margin-top: 6px; }
.ai-settings-model-add input { flex: 1; min-width: 0; }
.ai-settings-check { display: flex; align-items: flex-start; gap: 8px; color: var(--app-text-secondary); font-size: 12.5px; line-height: 1.6; cursor: pointer; }
.ai-settings-check input { margin-top: 3px; accent-color: var(--app-accent); }
.ai-settings-message { margin: 0; padding: 8px 10px; border-radius: 6px; font-size: 12.5px; }
.ai-settings-message.is-ok { background: color-mix(in srgb, var(--app-accent) 10%, transparent); color: var(--app-accent); }
.ai-settings-message.is-error { background: color-mix(in srgb, #d4503f 10%, transparent); color: #c2412f; }
.ai-settings-actions { display: flex; flex-wrap: wrap; gap: 8px; padding-top: 4px; }
.ai-settings .ai-btn { height: 32px; padding: 0 12px; border: 1px solid var(--app-border); border-radius: 6px; background: var(--app-neutral-btn-bg); color: var(--app-text-primary); font-size: 12.5px; white-space: nowrap; }
.ai-settings .ai-btn:hover:not(:disabled) { background: var(--app-neutral-btn-hover); }
.ai-settings .ai-btn.is-primary { border-color: var(--app-accent); background: var(--app-accent); color: #fff; }
.ai-settings .ai-btn.is-primary:hover:not(:disabled) { background: var(--app-accent-hover); }
.ai-settings .ai-btn.is-danger { margin-left: auto; color: #c2412f; }
@media (max-width: 640px) {
  .ai-settings-body { flex-direction: column; }
  .ai-settings-list { flex: none; max-height: 180px; border-right: 0; border-bottom: 1px solid var(--app-border-soft); }
}
</style>
