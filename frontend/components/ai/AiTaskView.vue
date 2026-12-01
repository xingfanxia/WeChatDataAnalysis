<template>
  <div class="ai-task scrollbar-custom">
    <!-- Create / edit -->
    <form v-if="ai.editingTask" class="ai-task-form" @submit.prevent="save">
      <h2>{{ ai.editingTask.id ? '编辑任务' : '新建任务' }}</h2>
      <p class="ai-task-lead">任务是一个保存下来的问题。到了设定的时间，助手会在后台用同样的方式查询聊天记录并写下回答，结果保存在运行记录里。</p>
      <label class="ai-task-field">
        <span>名称</span>
        <input v-model="draft.name" type="text" maxlength="60" placeholder="例如：每日待办整理" required />
      </label>
      <label class="ai-task-field">
        <span>要问的问题</span>
        <textarea v-model="draft.prompt" rows="4" placeholder="例如：总结过去一天里别人请我做的事情，列出待办和截止时间" required />
      </label>
      <div class="ai-task-field">
        <span>范围</span>
        <div class="ai-task-scope">
          <button ref="scopeButton" type="button" class="ai-task-scope-btn" @click="scopeOpen = !scopeOpen">
            {{ draft.scope.length ? draft.scope.map((s) => s.name).join('、') : '全部聊天' }}<ChevronDown :size="12" aria-hidden="true" />
          </button>
        </div>
        <AiPopover :open="scopeOpen" :anchor="scopeButton" label="任务范围" :width="300" @close="scopeOpen = false">
          <AiSessionList multiple all-option :selected="draft.scope" placeholder="只查某几个聊天" @pick="toggleScope" @all="draft.scope = []; scopeOpen = false" />
        </AiPopover>
      </div>
      <fieldset class="ai-task-field">
        <legend>运行方式</legend>
        <div class="ai-task-kinds" role="radiogroup" aria-label="运行方式">
          <button v-for="kind in kinds" :key="kind.value" type="button" role="radio" :aria-checked="draft.schedule_kind === kind.value"
            :class="{ 'is-on': draft.schedule_kind === kind.value }" @click="draft.schedule_kind = kind.value">{{ kind.label }}</button>
        </div>
        <label v-if="draft.schedule_kind === 'daily'" class="ai-task-inline">每天 <input v-model="draft.daily_time" type="time" required /> 运行</label>
        <label v-else-if="draft.schedule_kind === 'interval'" class="ai-task-inline">每隔 <input v-model.number="draft.interval_hours" type="number" min="1" max="720" required /> 小时运行一次</label>
        <span v-else class="ai-task-hint">只在你点「立即运行」时执行。</span>
      </fieldset>
      <div class="ai-task-field">
        <span>模型</span>
        <UiSelect v-model="draft.model_choice" :options="modelOptions" label="任务使用的模型" />
      </div>
      <p v-if="error" class="ai-task-error" role="alert">{{ error }}</p>
      <div class="ai-task-actions">
        <button type="submit" class="ai-btn is-primary" :disabled="saving">{{ saving ? '保存中…' : '保存任务' }}</button>
        <button type="button" class="ai-btn" @click="cancel">取消</button>
      </div>
    </form>

    <!-- Task detail -->
    <div v-else-if="task" class="ai-task-detail">
      <header class="ai-task-head">
        <div class="ai-task-head-copy">
          <h2>{{ task.name }}</h2>
          <p>
            <span>{{ task.enabled ? scheduleText(task) : '已暂停' }}</span>
            <span v-if="task.enabled && task.next_run_at">，下次 {{ formatDateTime(task.next_run_at) }}</span>
            <span v-if="task.scope?.sessions?.length">；范围：{{ task.scope.sessions.map((s) => s.name || s.username).join('、') }}</span>
          </p>
        </div>
        <div class="ai-task-head-actions">
          <button type="button" class="ai-btn is-primary" :disabled="task.running || running" @click="runNow">
            <Play :size="13" aria-hidden="true" />{{ task.running || running ? '运行中…' : '立即运行' }}
          </button>
          <button type="button" class="ai-btn" @click="editTask">编辑</button>
          <button v-if="task.schedule_kind !== 'manual'" type="button" class="ai-btn" @click="ai.toggleTask(task, !task.enabled)">{{ task.enabled ? '暂停' : '恢复' }}</button>
          <button type="button" class="ai-btn is-danger" @click="remove">删除</button>
        </div>
      </header>
      <blockquote class="ai-task-prompt">{{ task.prompt }}</blockquote>
      <p v-if="error" class="ai-task-error" role="alert">{{ error }}</p>

      <div class="ai-task-runs">
        <nav class="ai-task-history" aria-label="运行记录">
          <p class="ai-task-history-title">运行记录</p>
          <p v-if="!ai.taskRuns.length" class="ai-task-hint">还没有运行过。</p>
          <button v-for="run in ai.taskRuns" :key="run.id" type="button" class="ai-task-run" :class="{ 'is-active': run.id === ai.activeRunId }" @click="ai.openRun(run.id)">
            <span class="ai-task-run-dot" :class="`is-${run.status}`" aria-hidden="true" />
            <span class="ai-task-run-time">{{ formatShortDateTime(run.started_at) }}</span>
            <span class="ai-task-run-status">{{ RUN_STATUS_TEXT[run.status] }}{{ run.trigger === 'manual' ? '（手动）' : '' }}</span>
          </button>
        </nav>
        <article class="ai-task-result">
          <template v-if="runMessage">
            <p class="ai-task-result-meta">
              {{ formatDateTime(ai.activeRun.started_at) }} 开始<template v-if="ai.activeRun.finished_at">，用时 {{ duration(ai.activeRun) }}</template><template v-if="ai.activeRun.model">，模型 {{ ai.activeRun.model }}</template>
            </p>
            <AiAnswer :message="runMessage" />
          </template>
          <p v-else class="ai-task-hint">选择一条运行记录查看结果。</p>
        </article>
      </div>
    </div>

    <!-- Nothing selected -->
    <div v-else class="ai-task-empty">
      <h2>定时任务</h2>
      <p>把常问的问题存成任务，按时自动运行，比如「每天早上整理昨天群里提到我的事」或「每 6 小时看看有没有人给我发地址」。失败的运行会记下原因，下一次照常运行。</p>
      <button type="button" class="ai-btn is-primary" @click="ai.editingTask = {}"><Plus :size="14" aria-hidden="true" />新建任务</button>
    </div>
  </div>
</template>

<script setup>
import { computed, reactive, ref, watch } from 'vue'
import { ChevronDown, Play, Plus } from '@lucide/vue'

import { useAiStore } from '~/stores/ai'
import { RUN_STATUS_TEXT, formatDateTime, formatShortDateTime, scheduleText } from '~/composables/ai/taskFormat'

const ai = useAiStore()
const scopeButton = ref(null)
const scopeOpen = ref(false)
const saving = ref(false)
const running = ref(false)
const error = ref('')
const kinds = [
  { value: 'daily', label: '每天定时' },
  { value: 'interval', label: '每隔几小时' },
  { value: 'manual', label: '只手动运行' }
]

const task = computed(() => ai.tasks.find((t) => t.id === ai.activeTaskId) || null)
const draft = reactive({ name: '', prompt: '', scope: [], schedule_kind: 'daily', daily_time: '09:00', interval_hours: 6, model_choice: '' })

const modelOptions = computed(() => [
  { value: '', label: '跟随默认模型' },
  ...ai.providers.flatMap((p) => p.models.map((m) => ({ value: `${p.id}::${m}`, label: m, description: p.name })))
])

watch(() => ai.editingTask, (editing) => {
  if (!editing) return
  error.value = ''
  Object.assign(draft, {
    name: editing.name || '',
    prompt: editing.prompt || '',
    scope: [...(editing.scope?.sessions || [])],
    schedule_kind: editing.schedule_kind || 'daily',
    daily_time: editing.daily_time || '09:00',
    interval_hours: editing.interval_hours || 6,
    model_choice: editing.provider_id && editing.model ? `${editing.provider_id}::${editing.model}` : ''
  })
}, { immediate: true })

const toggleScope = (session) => {
  const exists = draft.scope.some((s) => s.username === session.username)
  draft.scope = exists ? draft.scope.filter((s) => s.username !== session.username) : [...draft.scope, { username: session.username, name: session.name }]
}

const save = async () => {
  saving.value = true
  error.value = ''
  const [providerId, ...rest] = String(draft.model_choice || '').split('::')
  try {
    await ai.saveTask({
      name: draft.name,
      prompt: draft.prompt,
      scope: { sessions: draft.scope },
      schedule_kind: draft.schedule_kind,
      daily_time: draft.daily_time,
      interval_hours: Number(draft.interval_hours) || 1,
      provider_id: draft.model_choice ? providerId : '',
      model: draft.model_choice ? rest.join('::') : ''
    })
  } catch (e) {
    error.value = e.message
  } finally {
    saving.value = false
  }
}

const cancel = () => { ai.editingTask = null }
const editTask = () => { ai.editingTask = { ...task.value } }

const runNow = async () => {
  error.value = ''
  running.value = true
  try {
    await ai.runTaskNow(task.value.id)
  } catch (e) {
    error.value = e.message
  } finally {
    running.value = false
  }
}

const remove = async () => {
  if (!window.confirm(`删除任务「${task.value.name}」和它的运行记录？`)) return
  await ai.deleteTask(task.value.id)
}

const runMessage = computed(() => {
  const run = ai.activeRun
  if (!run) return null
  return {
    status: run.status === 'running' ? 'running' : run.status,
    statusText: '正在后台运行…',
    content: run.answer || '',
    citations: run.citations || [],
    activity: run.activity || [],
    error: run.error || '',
    meta: run.meta || {}
  }
})

const duration = (run) => {
  const seconds = Math.max(0, Number(run.finished_at || 0) - Number(run.started_at || 0))
  return seconds < 60 ? `${seconds} 秒` : `${Math.floor(seconds / 60)} 分 ${seconds % 60} 秒`
}
</script>

<style scoped>
.ai-task { flex: 1; min-height: 0; overflow-y: auto; padding: 28px 24px 40px; }
.ai-task button { display: inline-flex; align-items: center; justify-content: center; gap: 6px; border: 0; background: transparent; color: inherit; font: inherit; cursor: pointer; }
.ai-task button:disabled { cursor: not-allowed; opacity: .5; }
.ai-task button:focus-visible, .ai-task input:focus-visible, .ai-task textarea:focus-visible { outline: 2px solid var(--app-accent); outline-offset: 1px; }
.ai-task h2 { margin: 0; font-size: 18px; font-weight: 600; line-height: 1.4; }
.ai-task-form, .ai-task-empty { display: flex; flex-direction: column; gap: 14px; max-width: 620px; margin: 0 auto; }
.ai-task-lead, .ai-task-empty p { margin: 0; color: var(--app-text-secondary); font-size: 13px; line-height: 1.7; }
.ai-task-empty { align-items: flex-start; padding-top: clamp(24px, 10vh, 100px); }
.ai-task-field { display: flex; flex-direction: column; gap: 6px; margin: 0; padding: 0; border: 0; }
.ai-task-field > span, .ai-task-field > legend { padding: 0; color: var(--app-text-secondary); font-size: 12px; }
.ai-task-field input[type='text'], .ai-task-field textarea { padding: 8px 10px; border: 1px solid var(--app-input-border); border-radius: 6px; background: var(--app-input-bg); color: var(--app-text-primary); font: inherit; font-size: 13px; line-height: 1.6; }
.ai-task-field input[type='text'] { height: 34px; padding-block: 0; }
.ai-task-field textarea { resize: vertical; }
.ai-task-field input:focus, .ai-task-field textarea:focus { border-color: var(--app-accent); outline: 0; }
.ai-task .ai-task-scope-btn { justify-content: flex-start; max-width: 100%; height: 32px; padding: 0 10px; border: 1px solid var(--app-border); border-radius: 6px; color: var(--app-text-primary); font-size: 13px; }
.ai-task-kinds { display: inline-flex; gap: 2px; width: max-content; max-width: 100%; padding: 2px; border-radius: 7px; background: var(--app-surface-muted); }
.ai-task .ai-task-kinds button { height: 28px; padding: 0 12px; border-radius: 5px; color: var(--app-text-secondary); font-size: 12.5px; }
.ai-task .ai-task-kinds button.is-on { background: var(--app-surface-bg); color: var(--app-text-primary); box-shadow: 0 1px 3px rgb(0 0 0 / .08); }
.ai-task-inline { display: flex; align-items: center; gap: 8px; margin-top: 8px; color: var(--app-text-secondary); font-size: 13px; }
.ai-task-inline input { height: 30px; padding: 0 8px; border: 1px solid var(--app-input-border); border-radius: 6px; background: var(--app-input-bg); color: var(--app-text-primary); font: inherit; color-scheme: light dark; }
.ai-task-inline input[type='number'] { width: 72px; }
.ai-task-hint { margin: 8px 0 0; color: var(--app-text-muted); font-size: 12px; }
.ai-task-error { margin: 0; padding: 8px 10px; border-radius: 6px; background: color-mix(in srgb, #d4503f 10%, transparent); color: #c2412f; font-size: 12.5px; }
.ai-task-actions, .ai-task-head-actions { display: flex; flex-wrap: wrap; gap: 8px; }
.ai-task .ai-btn { height: 32px; padding: 0 12px; border: 1px solid var(--app-border); border-radius: 6px; background: var(--app-neutral-btn-bg); color: var(--app-text-primary); font-size: 12.5px; white-space: nowrap; }
.ai-task .ai-btn:hover:not(:disabled) { background: var(--app-neutral-btn-hover); }
.ai-task .ai-btn.is-primary { border-color: var(--app-accent); background: var(--app-accent); color: #fff; }
.ai-task .ai-btn.is-primary:hover:not(:disabled) { background: var(--app-accent-hover); }
.ai-task .ai-btn.is-danger { color: #c2412f; }
.ai-task-detail { max-width: 960px; margin: 0 auto; }
.ai-task-head { display: flex; flex-wrap: wrap; align-items: flex-start; justify-content: space-between; gap: 12px; }
.ai-task-head-copy p { margin: 4px 0 0; color: var(--app-text-muted); font-size: 12.5px; }
.ai-task-prompt { margin: 16px 0 0; padding: 10px 14px; border-left: 2px solid var(--app-accent); border-radius: 0 6px 6px 0; background: var(--app-surface-soft); color: var(--app-text-secondary); font-size: 13px; line-height: 1.7; white-space: pre-wrap; }
.ai-task-runs { display: grid; grid-template-columns: 210px minmax(0, 1fr); gap: 20px; margin-top: 20px; }
.ai-task-history { display: flex; flex-direction: column; gap: 1px; }
.ai-task-history-title { margin: 0 0 6px; color: var(--app-text-muted); font-size: 12px; }
.ai-task .ai-task-run { justify-content: flex-start; gap: 8px; width: 100%; height: 34px; padding: 0 8px; border-radius: 6px; font-size: 12.5px; text-align: left; }
.ai-task .ai-task-run:hover { background: var(--app-list-hover); }
.ai-task .ai-task-run.is-active { background: var(--app-list-active); }
.ai-task-run-dot { flex: none; width: 6px; height: 6px; border-radius: 50%; background: var(--app-text-faint); }
.ai-task-run-dot.is-ok { background: var(--app-accent); }
.ai-task-run-dot.is-error { background: #d4503f; }
.ai-task-run-dot.is-running { background: #d9a33a; }
.ai-task-run-time { font-variant-numeric: tabular-nums; }
.ai-task-run-status { margin-left: auto; color: var(--app-text-muted); font-size: 11.5px; white-space: nowrap; }
.ai-task-result { min-width: 0; padding: 14px 16px; border: 1px solid var(--app-border-soft); border-radius: 8px; }
.ai-task-result-meta { margin: 0 0 10px; color: var(--app-text-muted); font-size: 12px; }
@media (max-width: 760px) { .ai-task-runs { grid-template-columns: 1fr; } .ai-task { padding: 20px 16px 32px; } }
</style>
