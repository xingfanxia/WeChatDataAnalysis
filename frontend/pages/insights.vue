<template>
  <div class="records-page insights-page">
    <div class="records-page__scroll">
      <main class="records-page__frame">
        <header class="records-masthead">
          <div class="records-masthead__identity">
            <div class="records-masthead__title-group">
              <h1>联系人洞察</h1>
              <span class="records-masthead__count">{{ mastheadLine }}</span>
            </div>
          </div>
          <div class="records-masthead__actions">
            <label class="records-search">
              <Search :size="15" :stroke-width="1.8" class="insights-search-icon" aria-hidden="true" />
              <input v-model="keyword" type="search" :placeholder="searchPlaceholder" :aria-label="searchPlaceholder" autocomplete="off" />
              <button v-if="keyword" type="button" class="records-search__clear" title="清空搜索" aria-label="清空搜索" @click="keyword = ''">
                <X :size="13" :stroke-width="2" aria-hidden="true" />
              </button>
            </label>
            <button type="button" class="records-icon-button" :title="refreshing ? '正在更新索引' : '更新索引'" :aria-label="refreshing ? '正在更新索引' : '更新索引'" :disabled="refreshing" @click="refreshIndex">
              <RefreshCw :size="15" :stroke-width="1.8" :class="{ 'insights-spin': refreshing }" aria-hidden="true" />
            </button>
          </div>
        </header>

        <nav class="insights-tabs" aria-label="视图">
          <button v-for="t in TABS" :key="t.value" type="button" :class="{ 'is-active': tab === t.value }" :aria-current="tab === t.value ? 'page' : undefined" @click="tab = t.value">
            {{ t.label }}
          </button>
        </nav>

        <InsightsFilters :filters="filters" :tab="tab" :facets="facets" :presets="presets" />

        <div class="insights-toolbar">
          <InsightsSummary :tab="tab" :mode="currentMode" :data="meta" :total="total" :loaded="rows.length" />
          <div class="insights-actions">
            <span class="insights-notice" role="status" aria-live="polite">{{ notice }}</span>
            <template v-if="canSelect">
              <span v-if="selected.size" class="insights-selected">已选 {{ formatCount(selected.size) }}</span>
              <button v-if="selected.size" type="button" class="insights-button is-quiet" @click="clearSelection">清除</button>
              <button type="button" class="insights-button" :disabled="!selected.size" @click="copyNames">
                <Copy :size="14" :stroke-width="1.8" aria-hidden="true" />
                <span>复制名单</span>
              </button>
            </template>
            <span class="insights-export">
              <UiSelect v-model="exportFormat" label="导出格式" :options="EXPORT_FORMAT_OPTIONS" />
              <button type="button" class="insights-button is-primary" :disabled="!exportView || exporting || !total" @click="exportRows">
                <Download :size="14" :stroke-width="1.8" aria-hidden="true" />
                <span>{{ exportLabel }}</span>
              </button>
            </span>
          </div>
        </div>

        <section class="records-body" aria-label="结果">
          <InsightsBuildState v-if="building" :build="building" />
          <div v-else-if="loading && !rows.length" class="records-state records-state--loading" role="status">
            <div class="records-state__inner">
              <span class="records-state__icon"><LoaderCircle class="insights-spin" :size="18" aria-hidden="true" /></span>
              <div class="records-state__title">正在载入</div>
            </div>
          </div>
          <div v-else-if="error" class="records-state records-state--error">
            <div class="records-state__inner">
              <div class="records-state__title">载入失败</div>
              <ErrorNotice :message="error" compact />
            </div>
          </div>
          <div v-else-if="!rows.length" class="records-state">
            <div class="records-state__inner">
              <div class="records-state__title">{{ emptyTitle }}</div>
              <div class="records-state__text">{{ emptyText }}</div>
            </div>
          </div>
          <template v-else>
            <InsightsTable
              :label="tabLabel"
              :columns="columns"
              :rows="rows"
              :selectable="canSelect"
              :selected="selected"
              :sort-key="sortKey"
              :sort-order="sortOrder"
              :privacy="privacyMode"
              :row-key="rowKey"
              @sort="onSort"
              @toggle="toggleRow"
              @toggle-all="toggleAll"
              @open="openChat"
            >
              <template #cell-rank="{ row }"><span class="insights-rank">{{ row.rank }}</span></template>
              <template #cell-last="{ row }">
                <span class="insights-when" :class="`is-${recencyTone(row.lastTs)}`" :title="formatDateTime(row.lastTs)">{{ relativeDays(row.lastTs) }}</span>
              </template>
              <template #cell-lastMine="{ row }">
                <span class="insights-when" :class="`is-${recencyTone(row.lastSentTs)}`" :title="formatDateTime(row.lastSentTs)">{{ row.lastSentTs ? relativeDays(row.lastSentTs) : '没发过言' }}</span>
              </template>
              <template #cell-added="{ row }">
                <span class="insights-stack"><span>{{ formatDate(row.addTime) || '未记录' }}</span><small>{{ shortSource(row.source) }}</small></span>
              </template>
              <template #cell-change="{ row }">
                <span class="insights-delta">
                  <span :class="row.delta > 0 ? 'is-up' : row.delta < 0 ? 'is-down' : 'is-same'">{{ row.delta > 0 ? '+' : '' }}{{ formatCount(row.delta) }}</span>
                  <small :class="`is-${rankMove(row).tone}`">{{ rankMove(row).text }}</small>
                </span>
              </template>
              <template #cell-mine="{ row }">
                <span class="insights-mine"><span>{{ formatCount(row.sent) }}</span><small>{{ row.sent ? formatShare(row.myShare) : '' }}</small></span>
              </template>
              <template #person-extra="{ row }">
                <span v-if="tab === 'groups' && currentMode !== 'rank'" class="insights-flags">
                  <span v-if="row.dead" class="insights-flag is-muted">沉寂</span>
                  <span v-if="row.neverSpoke" class="insights-flag is-amber">我未发言</span>
                  <span v-if="row.isOwner" class="insights-flag is-blue">群主</span>
                  <span v-if="row.inGroup === false" class="insights-flag is-muted">已退出</span>
                </span>
              </template>
              <template #cell-speakers="{ row }">
                <button type="button" class="insights-icon-link" title="发言排行和群公告" aria-label="发言排行和群公告" @click.stop="panelGroup = row">
                  <ChartNoAxesColumn :size="16" :stroke-width="1.8" aria-hidden="true" />
                </button>
              </template>
              <template #cell-changeKind="{ row }"><span class="insights-flag" :class="`is-${changeTone(row.change)}`">{{ CHANGE_LABELS[row.change] || row.change }}</span></template>
              <template #cell-changeDetail="{ row }"><span class="insights-detail" :class="{ 'privacy-blur': privacyMode && row.change === 'renamed' }">{{ changeDetail(row) }}</span></template>
              <template #cell-callKind="{ row }">
                <span class="insights-call">
                  <PhoneOutgoing v-if="row.direction === 'out'" :size="14" :stroke-width="1.8" aria-hidden="true" />
                  <PhoneIncoming v-else :size="14" :stroke-width="1.8" aria-hidden="true" />
                  <span>{{ row.direction === 'out' ? '我打出' : '打给我' }}</span>
                  <Video v-if="row.media === 'video'" :size="14" :stroke-width="1.8" title="视频" aria-label="视频" />
                </span>
              </template>
              <template #cell-callStatus="{ row }"><span class="insights-flag" :class="`is-${callTone(row.status)}`">{{ CALL_STATUS_LABELS[row.status] || row.status }}</span></template>
              <template #cell-momentKind="{ row }">
                <span class="insights-call">
                  <Heart v-if="row.kind === 'like'" :size="14" :stroke-width="1.8" aria-hidden="true" />
                  <MessageCircle v-else :size="14" :stroke-width="1.8" aria-hidden="true" />
                  <span>{{ row.kind === 'like' ? '点赞' : '评论' }}</span>
                </span>
              </template>
              <template #cell-comment="{ row }"><span class="insights-detail" :class="{ 'privacy-blur': privacyMode }">{{ row.comment }}</span></template>
            </InsightsTable>
            <div v-if="droppedRows.length" class="insights-dropped">
              <span>掉出前列：</span>
              <button v-for="d in droppedRows" :key="d.username" type="button" :class="{ 'privacy-blur': privacyMode }" @click="openChat(d)">
                {{ d.name }}<small>上期第 {{ d.previousRank }}，本期 {{ formatCount(d.periodTotal) }} 条</small>
              </button>
            </div>
            <button v-if="hasMore" type="button" class="records-more" :disabled="loading" @click="load({ append: true })">
              {{ loading ? '正在载入' : `继续载入 ${formatCount(rows.length)} / ${formatCount(total)}` }}
            </button>
            <p class="insights-footnote">这里只整理和导出本机数据。删除好友、改备注、退群需要在微信里操作。</p>
          </template>
        </section>
      </main>
    </div>
    <InsightsGroupPanel :group="panelGroup" :account="selectedAccount || ''" :api="api" :privacy="privacyMode" @close="panelGroup = null" @open="openChat" />
  </div>
</template>

<script setup>
import { storeToRefs } from 'pinia'
import { ChartNoAxesColumn, Copy, Download, Heart, LoaderCircle, MessageCircle, PhoneIncoming, PhoneOutgoing, RefreshCw, Search, Video, X } from '@lucide/vue'
import { useChatAccountsStore } from '~/stores/chatAccounts'
import { usePrivacyStore } from '~/stores/privacy'
import {
  CALL_STATUS_LABELS, CHANGE_LABELS, EXPORT_FORMAT_OPTIONS, TABS, buildParams, createInsightsApi, defaultFilters, endpointFor,
  formatCount, formatDate, formatDateTime, formatShare, isNotReady, namesText, rankMove, recencyTone, relativeDays, selectable,
} from '~/components/insights/insights-model'
import { columnsFor, changeDetail, changeTone, callTone, presetsFor, shortSource } from '~/components/insights/insights-columns'

useHead({ title: '联系人洞察 - 微信数据分析助手' })

const PAGE_SIZE = 100
const api = createInsightsApi(useApiBase())
const chatAccounts = useChatAccountsStore()
const { selectedAccount } = storeToRefs(chatAccounts)
const privacyStore = usePrivacyStore()
const { privacyMode } = storeToRefs(privacyStore)

const tab = ref('contacts')
const filters = ref(defaultFilters())
const keyword = ref('')
const rows = ref([])
const total = ref(0)
const hasMore = ref(false)
const meta = ref({})
const loading = ref(false)
const error = ref('')
const building = ref(null)
const indexInfo = ref(null)
const refreshing = ref(false)
const facets = ref({ labels: [], sources: [] })
const presetCounts = ref({})
const selected = ref(new Map())
const exportFormat = ref('xlsx')
const exporting = ref(false)
const notice = ref('')
const panelGroup = ref(null)
let requestId = 0
let pollTimer = null
let noticeTimer = null
let keywordTimer = null

const tabLabel = computed(() => TABS.find((t) => t.value === tab.value)?.label || '')
const currentMode = computed(() => filters.value[tab.value]?.mode || '')
const canSelect = computed(() => selectable(tab.value, filters.value))
const exportView = computed(() => endpointFor(tab.value, filters.value)?.view)
const columns = computed(() => columnsFor(tab.value, filters.value))
const presets = computed(() => presetsFor(tab.value, presetCounts.value))
const sortKey = computed(() => (currentMode.value === 'filter' ? filters.value[tab.value].sort : ''))
const sortOrder = computed(() => (currentMode.value === 'filter' ? filters.value[tab.value].order : 'desc'))
const droppedRows = computed(() => (Array.isArray(meta.value?.dropped) && !hasMore.value ? meta.value.dropped.slice(0, 8) : []))
const rowKey = (row) => row.username || `${row.id || ''}:${row.ts || ''}:${row.messageId || ''}`
const searchPlaceholder = computed(() => (tab.value === 'groups' ? '搜索群名' : '搜索名字、备注或微信号'))
const exportLabel = computed(() => {
  if (exporting.value) return '正在导出'
  if (canSelect.value && selected.value.size) return `导出所选 ${formatCount(selected.value.size)}`
  return '导出列表'
})
const mastheadLine = computed(() => {
  const info = indexInfo.value
  if (!info?.ready) return '正在准备本地索引'
  const when = formatDateTime(info.lastRefreshAt)
  return `${formatCount(info.chats)} 个会话，${formatCount(info.messages)} 条消息，索引更新于 ${when.slice(5)}`
})
const emptyTitle = computed(() => (tab.value === 'changes' ? '还没有记录到变化' : '没有符合条件的结果'))
const emptyText = computed(() => {
  if (tab.value === 'changes') return '第一次建立索引时记下当前通讯录，之后每次同步都会和上一次比较。'
  return '换一组筛选条件试试。'
})

const showNotice = (text) => {
  notice.value = text
  if (noticeTimer) clearTimeout(noticeTimer)
  noticeTimer = setTimeout(() => { notice.value = '' }, 3200)
}

const listParams = (offset = 0, limit = PAGE_SIZE) => ({
  account: selectedAccount.value || undefined,
  ...buildParams(tab.value, filters.value, keyword.value),
  limit,
  offset,
})

const stopPolling = () => {
  if (pollTimer) clearTimeout(pollTimer)
  pollTimer = null
}

const pollStatus = async ({ reload = true } = {}) => {
  stopPolling()
  try {
    const status = await api.status(selectedAccount.value || undefined)
    indexInfo.value = status.index
    const running = ['running', 'scheduled'].includes(status.build?.status)
    if (status.index?.ready && !(refreshing.value && running)) {
      const wasWaiting = !!building.value || refreshing.value
      building.value = null
      refreshing.value = false
      if (reload && wasWaiting) {
        void loadFacets()
        void load()
      }
      return
    }
    if (status.build?.status === 'error') {
      building.value = null
      refreshing.value = false
      error.value = `索引建立失败：${status.build.error || '未知错误'}`
      return
    }
    if (!status.index?.ready) building.value = status.build || { status: 'running' }
  } catch (e) {
    error.value = e?.message || '读取索引状态失败'
    return
  }
  pollTimer = setTimeout(() => { void pollStatus({ reload }) }, 1200)
}

const load = async ({ append = false } = {}) => {
  await chatAccounts.ensureLoaded()
  const rid = ++requestId
  const endpoint = endpointFor(tab.value, filters.value)
  loading.value = true
  error.value = ''
  if (!append) hasMore.value = false
  try {
    const data = await api.list(endpoint.path, listParams(append ? rows.value.length : 0))
    if (rid !== requestId) return
    const items = Array.isArray(data.items) ? data.items : []
    rows.value = append ? [...rows.value, ...items] : items
    total.value = Number(data.total || 0)
    hasMore.value = data.hasMore != null ? !!data.hasMore : rows.value.length < total.value
    meta.value = data
    building.value = null
  } catch (e) {
    if (rid !== requestId) return
    if (isNotReady(e)) {
      building.value = e.build || { status: 'running' }
      rows.value = []
      void pollStatus()
    } else {
      error.value = e?.message || '载入失败'
    }
  } finally {
    if (rid === requestId) loading.value = false
  }
}

const loadFacets = async () => {
  try {
    const data = await api.facets(selectedAccount.value || undefined)
    facets.value = { labels: data.labels || [], sources: data.sources || [] }
  } catch {}
}

const loadPresetCounts = async () => {
  const list = presetsFor(tab.value, {})
  if (!list.length) return
  const counts = { ...presetCounts.value }
  await Promise.all(list.map(async (preset) => {
    try {
      const params = buildParams(tab.value, { ...defaultFilters(), [tab.value]: { ...defaultFilters()[tab.value], ...preset.apply } })
      const data = await api.list(endpointFor(tab.value, defaultFilters()).path, { account: selectedAccount.value || undefined, ...params, limit: 1 })
      counts[preset.key] = Number(data.total || 0)
    } catch {}
  }))
  presetCounts.value = counts
}

const refreshIndex = async () => {
  refreshing.value = true
  try {
    await api.refresh(selectedAccount.value || undefined)
    showNotice('正在更新索引')
    void pollStatus()
  } catch (e) {
    refreshing.value = false
    showNotice(e?.message || '更新索引失败')
  }
}

const onSort = (key) => {
  const f = filters.value[tab.value]
  if (f.sort === key) f.order = f.order === 'asc' ? 'desc' : 'asc'
  else {
    f.sort = key
    f.order = key === 'name' ? 'asc' : 'desc'
  }
}

const clearSelection = () => { selected.value = new Map() }
const toggleRow = (row) => {
  const next = new Map(selected.value)
  const key = rowKey(row)
  if (next.has(key)) next.delete(key)
  else next.set(key, row)
  selected.value = next
}
const toggleAll = (checked) => {
  const next = new Map(selected.value)
  for (const row of rows.value) {
    if (checked) next.set(rowKey(row), row)
    else next.delete(rowKey(row))
  }
  selected.value = next
}

const copyNames = async () => {
  const text = namesText([...selected.value.values()])
  try {
    await navigator.clipboard.writeText(text)
  } catch {
    const area = document.createElement('textarea')
    area.value = text
    area.setAttribute('readonly', '')
    area.style.position = 'fixed'
    area.style.opacity = '0'
    document.body.appendChild(area)
    area.select()
    document.execCommand('copy')
    area.remove()
  }
  showNotice(`已复制 ${formatCount(selected.value.size)} 个名字`)
}

const exportRows = async () => {
  if (!exportView.value) return
  exporting.value = true
  try {
    const usernames = canSelect.value && selected.value.size ? [...selected.value.keys()] : undefined
    const result = await api.exportRows({
      account: selectedAccount.value || undefined,
      view: exportView.value,
      format: exportFormat.value,
      usernames,
      filters: buildParams(tab.value, filters.value, keyword.value),
    })
    const blob = await api.download(result.downloadUrl)
    const url = URL.createObjectURL(blob)
    const a = document.createElement('a')
    a.href = url
    a.download = result.fileName
    document.body.appendChild(a)
    a.click()
    a.remove()
    setTimeout(() => URL.revokeObjectURL(url), 2000)
    showNotice(`已导出 ${formatCount(result.rows)} 行`)
  } catch (e) {
    showNotice(e?.message || '导出失败')
  } finally {
    exporting.value = false
  }
}

const openChat = (row) => {
  const username = String(row?.username || '').trim()
  if (username) void navigateTo(`/chat/${encodeURIComponent(username)}`)
}

watch(tab, () => {
  clearSelection()
  rows.value = []
  meta.value = {}
  void load()
  void loadPresetCounts()
})
// Filter edits within a tab reload; switching tabs is handled by the `tab` watcher.
watch(() => [tab.value, JSON.stringify(filters.value[tab.value])], ([nextTab, next], [prevTab, previous]) => {
  if (nextTab !== prevTab || next === previous) return
  clearSelection()
  void load()
})
watch(keyword, () => {
  if (keywordTimer) clearTimeout(keywordTimer)
  keywordTimer = setTimeout(() => {
    clearSelection()
    void load()
  }, 260)
})
watch(() => selectedAccount.value, (next, previous) => {
  if (!previous || next === previous) return
  clearSelection()
  void loadFacets()
  void load()
  void loadPresetCounts()
  void pollStatus({ reload: false })
})

onMounted(async () => {
  privacyStore.init()
  await chatAccounts.ensureLoaded()
  await pollStatus({ reload: false })
  void loadFacets()
  await load()
  void loadPresetCounts()
})

onBeforeUnmount(() => {
  stopPolling()
  if (noticeTimer) clearTimeout(noticeTimer)
  if (keywordTimer) clearTimeout(keywordTimer)
})
</script>

<style scoped>
.insights-page :deep(.records-page__frame) {
  width: min(100%, 1480px);
}

.insights-search-icon {
  flex: 0 0 auto;
  margin-left: 12px;
  color: var(--wx-text-muted);
}

.insights-tabs {
  display: flex;
  flex: 0 0 auto;
  gap: 4px;
  overflow-x: auto;
  padding: 0 14px;
  border-bottom: 1px solid var(--wx-line);
  scrollbar-width: none;
}

.insights-tabs button {
  position: relative;
  height: 42px;
  flex: 0 0 auto;
  padding: 0 12px;
  border: 0;
  color: var(--wx-text-muted);
  background: transparent;
  cursor: pointer;
  font-size: 14px;
}

.insights-tabs button:hover {
  color: var(--wx-text);
}

.insights-tabs button.is-active {
  color: var(--wx-text);
  font-weight: 500;
}

.insights-tabs button.is-active::after {
  position: absolute;
  right: 12px;
  bottom: -1px;
  left: 12px;
  height: 2px;
  border-radius: 2px;
  background: var(--wx-green);
  content: '';
}

.insights-toolbar {
  display: flex;
  flex: 0 0 auto;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 10px 16px;
  padding: 10px 18px;
  border-bottom: 1px solid var(--wx-line);
}

.insights-actions {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: flex-end;
  gap: 8px;
  margin-left: auto;
}

.insights-notice {
  color: var(--wx-green-dark);
  font-size: 12px;
}

.insights-selected {
  color: var(--wx-text);
  font-size: 13px;
  font-variant-numeric: tabular-nums;
}

.insights-export {
  display: flex;
  align-items: center;
  gap: 6px;
}

.insights-export :deep(.ui-select) {
  width: 92px;
}

.insights-button {
  display: inline-flex;
  height: 34px;
  align-items: center;
  gap: 6px;
  padding: 0 12px;
  border: 1px solid var(--wx-line-strong);
  border-radius: 6px;
  color: var(--wx-text-secondary);
  background: var(--wx-panel);
  cursor: pointer;
  font-size: 13px;
  white-space: nowrap;
}

.insights-button:hover:not(:disabled) {
  border-color: color-mix(in srgb, var(--wx-green) 45%, var(--wx-line));
  color: var(--wx-green-dark);
}

.insights-button:disabled {
  cursor: not-allowed;
  opacity: 0.5;
}

.insights-button.is-quiet {
  border-color: transparent;
  background: transparent;
}

.insights-button.is-primary {
  border-color: var(--wx-green);
  color: #ffffff;
  background: var(--wx-green);
}

.insights-button.is-primary:hover:not(:disabled) {
  color: #ffffff;
  background: var(--wx-green-dark);
}

.insights-rank {
  display: inline-block;
  min-width: 24px;
  color: var(--wx-text);
  font-family: var(--wx-display-font);
  font-size: 17px;
  font-weight: 500;
  text-align: right;
}

.insights-when {
  white-space: nowrap;
}

.insights-when.is-fresh { color: var(--wx-green-dark); }
.insights-when.is-cooling { color: var(--wx-text-secondary); }
.insights-when.is-cold { color: var(--wx-amber); }
.insights-when.is-never { color: var(--wx-text-muted); }

.insights-stack {
  display: inline-flex;
  flex-direction: column;
  gap: 2px;
  white-space: nowrap;
}

.insights-stack small {
  color: var(--wx-text-muted);
  font-size: 11px;
}

.insights-delta {
  display: inline-flex;
  flex-direction: column;
  align-items: flex-end;
  gap: 2px;
}

.insights-delta small {
  color: var(--wx-text-muted);
  font-size: 11px;
}

.insights-delta .is-up { color: var(--wx-green-dark); }
.insights-delta .is-down { color: var(--wx-red); }
.insights-delta .is-same { color: var(--wx-text-muted); }
.insights-delta small.is-new { color: var(--wx-blue); }

.insights-mine {
  display: inline-flex;
  align-items: baseline;
  justify-content: flex-end;
  gap: 6px;
}

.insights-mine small {
  min-width: 2.6em;
  color: var(--wx-text-muted);
  font-size: 11px;
  text-align: right;
}

.insights-flags {
  display: inline-flex;
  flex: 0 0 auto;
  flex-wrap: wrap;
  gap: 4px;
}

.insights-flag {
  display: inline-block;
  padding: 2px 7px;
  border-radius: 4px;
  color: var(--wx-text-secondary);
  background: var(--wx-muted-surface);
  font-size: 11px;
  line-height: 1.4;
  white-space: nowrap;
}

.insights-flag.is-green { color: var(--wx-green-dark); background: var(--wx-green-soft); }
.insights-flag.is-amber { color: var(--wx-amber); background: var(--wx-amber-soft); }
.insights-flag.is-red { color: var(--wx-red); background: var(--wx-red-soft); }
.insights-flag.is-blue { color: var(--wx-blue); background: var(--wx-blue-soft); }
.insights-flag.is-muted { color: var(--wx-text-muted); background: var(--wx-muted-surface); }

.insights-icon-link {
  display: inline-grid;
  width: 30px;
  height: 30px;
  place-items: center;
  border: 0;
  border-radius: 6px;
  color: var(--wx-text-muted);
  background: transparent;
  cursor: pointer;
}

.insights-icon-link:hover {
  color: var(--wx-green-dark);
  background: var(--wx-green-soft);
}

.insights-detail {
  display: -webkit-box;
  max-width: 520px;
  overflow: hidden;
  color: var(--wx-text-secondary);
  -webkit-box-orient: vertical;
  -webkit-line-clamp: 2;
}

.insights-call {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  white-space: nowrap;
}

.insights-dropped {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px;
  padding: 14px 18px 0;
  color: var(--wx-text-muted);
  font-size: 12px;
}

.insights-dropped button {
  display: inline-flex;
  align-items: baseline;
  gap: 6px;
  padding: 4px 9px;
  border: 1px solid var(--wx-line);
  border-radius: 6px;
  color: var(--wx-text-secondary);
  background: var(--wx-panel);
  cursor: pointer;
  font-size: 12px;
}

.insights-dropped small {
  color: var(--wx-text-muted);
  font-size: 11px;
}

.insights-footnote {
  margin: 4px 18px 20px;
  color: var(--wx-text-muted);
  font-size: 12px;
  text-align: center;
}

.insights-spin {
  animation: insights-spin 900ms linear infinite;
}

@keyframes insights-spin {
  to { transform: rotate(360deg); }
}

@media (prefers-reduced-motion: reduce) {
  .insights-spin { animation: none; }
}

@media (max-width: 900px) {
  .insights-toolbar { padding: 10px 12px; }
  .insights-actions { margin-left: 0; justify-content: flex-start; }
}
</style>
