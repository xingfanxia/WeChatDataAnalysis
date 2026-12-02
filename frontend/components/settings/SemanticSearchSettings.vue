<template>
  <div data-testid="semantic-search-settings">
    <div v-if="loading" class="rounded-[10px] border border-[var(--app-border)] bg-[var(--app-surface-bg)] px-3.5 py-3 text-[11px] text-[var(--app-text-muted)]">
      正在读取语义搜索状态...
    </div>

    <div v-else-if="loadError" class="rounded-[10px] border border-[var(--app-border)] bg-[var(--app-surface-bg)] px-3.5 py-3">
      <div class="flex items-start justify-between gap-3">
        <ErrorNotice :message="loadError" compact manual class="min-w-0 flex-1 text-[11px] text-[var(--danger-color)]" />
        <button type="button" :class="secondaryButtonClass" @click="refresh">重试</button>
      </div>
    </div>

    <div v-else class="divide-y divide-[var(--app-border-soft)] overflow-hidden rounded-[10px] border border-[var(--app-border)] bg-[var(--app-surface-bg)]">
      <!-- What it is and what it costs -->
      <div class="px-3.5 py-3">
        <div class="text-[13px] font-medium text-[var(--app-text-primary)]">按意思找聊天记录</div>
        <div class="mt-0.5 text-[11px] leading-relaxed text-[var(--app-text-muted)]">
          想不起关键词时，用一句话描述那段对话也能找到，AI 助手和 MCP 也会用它。模型、索引和查询都在这台电脑上完成，聊天内容不会发出去。
        </div>
        <div class="mt-2 flex flex-wrap gap-1.5 text-[10px] text-[var(--app-text-secondary)]">
          <span :class="chipClass">{{ view.runtime.chips[0] }}</span>
          <span :class="chipClass">{{ view.runtime.chips[1] }}</span>
          <span :class="chipClass">{{ view.runtime.chips[2] }}，空闲 {{ view.idleMinutes }} 分钟后释放</span>
        </div>
      </div>

      <!-- Model -->
      <div class="px-3.5 py-3">
        <div class="flex flex-col gap-2 sm:flex-row sm:items-start sm:justify-between">
          <div class="min-w-0 flex-1">
            <div class="flex items-center gap-1.5">
              <span class="text-[13px] font-medium text-[var(--app-text-primary)]">嵌入模型</span>
              <span :class="badgeClass(view.model.state)" data-testid="semantic-model-state">{{ view.model.label }}</span>
            </div>
            <div class="mt-0.5 text-[11px] leading-relaxed text-[var(--app-text-muted)]">
              {{ modelName }}（{{ modelLicence }} 许可{{ view.runtime.size ? `，${view.runtime.size}` : '' }}，在 {{ view.runtime.label }} 上运行）。下载源：{{ downloadSource }}，与语音模型共用，在「语音转文字」里切换。
            </div>
            <div v-if="view.runtime.hint" class="mt-0.5 text-[11px] leading-relaxed text-[var(--app-text-secondary)]" data-testid="semantic-runtime-hint">
              {{ view.runtime.hint }}
            </div>
          </div>
          <button
            v-if="view.canDownload"
            type="button"
            :class="secondaryButtonClass"
            :disabled="actionBusy"
            @click="downloadModel"
          >
            {{ view.model.state === 'error' ? '重新下载' : '下载' }}
          </button>
        </div>
        <div v-if="view.model.state === 'downloading'" class="mt-2" data-testid="semantic-model-progress">
          <div class="flex items-center justify-between gap-2 text-[10px] leading-relaxed">
            <span class="text-[var(--app-text-secondary)]">正在下载</span>
            <span class="tabular-nums text-[var(--app-accent)]">{{ view.model.detail }}</span>
          </div>
          <div :class="progressTrackClass" role="progressbar" aria-label="语义搜索模型下载进度" aria-valuemin="0" aria-valuemax="100" :aria-valuenow="view.model.percent ?? undefined">
            <div :class="progressBarClass(view.model.percent)" :style="progressStyle(view.model.percent)" />
          </div>
        </div>
        <ErrorNotice v-if="view.model.state === 'error' && view.model.detail" :message="view.model.detail" compact manual class="mt-1.5 text-[11px] text-[var(--danger-color)]" />
      </div>

      <!-- Index -->
      <div class="px-3.5 py-3">
        <div class="flex flex-col gap-2 sm:flex-row sm:items-start sm:justify-between">
          <div class="min-w-0 flex-1">
            <div class="flex items-center gap-1.5">
              <span class="text-[13px] font-medium text-[var(--app-text-primary)]">索引</span>
              <span :class="badgeClass(view.index.state)" data-testid="semantic-index-state">{{ view.index.label }}</span>
            </div>
            <div v-if="view.index.detail && view.index.state !== 'building'" class="mt-0.5 text-[11px] leading-relaxed text-[var(--app-text-secondary)] tabular-nums">
              {{ view.index.detail }}
            </div>
            <div class="mt-0.5 text-[11px] leading-relaxed text-[var(--app-text-muted)]">
              <template v-if="view.index.state === 'none' && !view.canBuild">先下载模型，再构建索引。</template>
              <template v-else-if="view.index.state === 'none'">构建要手动开始，可随时取消，下次接着做。</template>
              <template v-else>{{ view.autoUpdateText }}</template>
            </div>
          </div>
          <div class="flex shrink-0 items-center gap-1.5">
            <button v-if="view.canCancel" type="button" :class="secondaryButtonClass" :disabled="actionBusy" @click="cancelBuild">取消</button>
            <button v-if="view.canBuild" type="button" :class="secondaryButtonClass" :disabled="actionBusy" @click="startBuild">{{ view.buildLabel }}</button>
            <button v-if="view.canDelete" type="button" :class="dangerButtonClass" :disabled="actionBusy || confirmingDelete" @click="confirmingDelete = true">删除</button>
          </div>
        </div>

        <div v-if="view.index.state === 'building'" class="mt-2" data-testid="semantic-build-progress">
          <div class="flex flex-wrap items-center justify-between gap-x-2 gap-y-0.5 text-[10px] leading-relaxed">
            <span class="text-[var(--app-text-secondary)]">{{ view.index.phase }}</span>
            <span class="tabular-nums text-[var(--app-accent)]">{{ view.index.detail }}</span>
          </div>
          <div :class="progressTrackClass" role="progressbar" aria-label="语义索引构建进度" aria-valuemin="0" aria-valuemax="100" :aria-valuenow="view.index.percent ?? undefined">
            <div :class="progressBarClass(view.index.percent)" :style="progressStyle(view.index.percent)" />
          </div>
        </div>

        <div
          v-if="confirmingDelete"
          class="mt-2 flex flex-col gap-2 rounded-[6px] border border-[var(--app-border)] bg-[var(--app-surface-soft)] px-2.5 py-2 sm:flex-row sm:items-center sm:justify-between"
          role="alertdialog"
          aria-label="确认删除语义索引"
        >
          <div class="min-w-0 flex-1 text-[11px] leading-relaxed" :style="warningTextStyle">
            删除后语义搜索不可用，重新构建约需 1 小时。聊天记录本身不受影响。
          </div>
          <div class="flex shrink-0 items-center gap-1.5">
            <button type="button" :class="secondaryButtonClass" :disabled="actionBusy" @click="confirmingDelete = false">取消</button>
            <button
              type="button"
              class="rounded-[6px] bg-[var(--danger-color)] px-2 py-1 text-[12px] font-medium text-white transition hover:brightness-95 disabled:cursor-not-allowed disabled:opacity-50"
              :disabled="actionBusy"
              @click="deleteIndex"
            >
              确认删除
            </button>
          </div>
        </div>

        <ErrorNotice v-if="view.index.error" :message="view.index.error" compact manual class="mt-1.5 text-[11px] text-[var(--danger-color)]" />
        <ErrorNotice v-if="actionError" :message="actionError" compact manual class="mt-1.5 text-[11px] text-[var(--danger-color)]" />
      </div>
    </div>
  </div>
</template>

<script setup>
import { storeToRefs } from 'pinia'
import { describeSemanticStatus, downloadSourceLabel } from '~/lib/semantic-search'
import { useChatAccountsStore } from '~/stores/chatAccounts'

const apiBase = useApiBase()
const { selectedAccount } = storeToRefs(useChatAccountsStore())

const secondaryButtonClass = 'semantic-search-focus shrink-0 rounded-[6px] border border-[var(--app-border)] bg-[var(--app-neutral-btn-bg)] px-2 py-1 text-[12px] text-[var(--app-text-primary)] transition hover:bg-[var(--app-neutral-btn-hover)] disabled:cursor-not-allowed disabled:opacity-50'
const dangerButtonClass = secondaryButtonClass.replace('text-[var(--app-text-primary)]', 'text-[var(--danger-color)]')
const chipClass = 'rounded-full bg-[var(--app-surface-muted)] px-2 py-0.5'
const progressTrackClass = 'mt-1 h-1.5 overflow-hidden rounded-full bg-[var(--app-surface-muted)]'
const warningTextStyle = 'color: color-mix(in srgb, var(--warning-color) 70%, var(--app-text-primary));'

const loading = ref(true)
const loadError = ref('')
const status = ref(null)
const actionBusy = ref(false)
const actionError = ref('')
const confirmingDelete = ref(false)
let pollTimer = null

const view = computed(() => describeSemanticStatus(status.value))
const modelName = computed(() => String(status.value?.model?.key || 'bekko-embedding-v1-a8m'))
const modelLicence = computed(() => String(status.value?.model?.licence || 'MIT'))
const downloadSource = computed(() => downloadSourceLabel(status.value?.model?.downloadSource))

const badgeClass = (state) => [
  'rounded-full px-1.5 py-0.5 text-[10px] font-medium',
  state === 'ready' ? 'bg-[var(--app-surface-muted)] text-[var(--app-accent)]'
    : state === 'error' || state === 'outdated' ? 'bg-[var(--app-surface-muted)] text-[var(--danger-color)]'
      : 'bg-[var(--app-surface-muted)] text-[var(--app-text-secondary)]',
]
const progressBarClass = (percent) => [
  'h-full rounded-full bg-[var(--app-accent)] transition-[width] duration-200 ease-out',
  percent == null ? 'semantic-search-indeterminate' : '',
]
const progressStyle = (percent) => ({ width: percent == null ? '35%' : `${percent}%` })

const errorDetail = (error, fallback) => {
  const detail = error?.data?.detail
  if (typeof detail === 'string' && detail.trim()) return detail.trim()
  if (detail && typeof detail === 'object') {
    const text = String(detail.message || detail.detail || '').trim()
    if (text) return text
  }
  return fallback
}

const accountQuery = () => (selectedAccount.value ? { account: selectedAccount.value } : {})
const request = (path, options = {}) => $fetch(`/semantic-search${path}`, { baseURL: apiBase, query: accountQuery(), ...options })

const refresh = async () => {
  try {
    status.value = await request('/status')
    loadError.value = ''
  } catch (error) {
    loadError.value = errorDetail(error, '读取语义搜索状态失败')
  } finally {
    loading.value = false
  }
}

const act = async (path, options, fallback) => {
  actionBusy.value = true
  actionError.value = ''
  try {
    await request(path, options)
    await refresh()
  } catch (error) {
    actionError.value = errorDetail(error, fallback)
  } finally {
    actionBusy.value = false
  }
}

const downloadModel = () => act('/model/download', { method: 'POST' }, '开始下载失败')
const startBuild = () => act('/build', { method: 'POST', query: { ...accountQuery(), rebuild: view.value.rebuild || undefined } }, '开始构建失败')
const cancelBuild = () => act('/build/cancel', { method: 'POST' }, '取消失败')
const deleteIndex = async () => {
  await act('/index', { method: 'DELETE' }, '删除失败')
  confirmingDelete.value = false
}

const stopPolling = () => {
  if (pollTimer) clearInterval(pollTimer)
  pollTimer = null
}

watch(() => view.value.polling, (polling) => {
  stopPolling()
  if (polling) pollTimer = setInterval(refresh, 1500)
})

watch(selectedAccount, () => { void refresh() })

onMounted(() => {
  void refresh()
})

onBeforeUnmount(stopPolling)
</script>

<style scoped>
.semantic-search-focus:focus-visible {
  outline: 2px solid var(--app-accent);
  outline-offset: 2px;
}

.semantic-search-indeterminate {
  animation: semantic-search-slide 1.4s ease-in-out infinite;
}

@keyframes semantic-search-slide {
  0% { transform: translateX(-100%); }
  100% { transform: translateX(290%); }
}

@media (prefers-reduced-motion: reduce) {
  .semantic-search-indeterminate {
    animation: none;
  }
}
</style>
