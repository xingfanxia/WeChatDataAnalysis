<template>
  <Teleport to="body">
    <div v-if="group" class="insights-drawer-backdrop" @click.self="$emit('close')">
      <aside ref="panel" class="insights-drawer records-page" role="dialog" aria-modal="true" :aria-label="`${group.name}的发言排行`" tabindex="-1" @keydown.esc="$emit('close')">
        <header class="insights-drawer__head">
          <div class="insights-drawer__title" :class="{ 'privacy-blur': privacy }">
            <h2>{{ group.name }}</h2>
            <p>{{ headline }}</p>
          </div>
          <button type="button" class="records-icon-button" title="关闭" aria-label="关闭" @click="$emit('close')">
            <X :size="16" :stroke-width="1.8" aria-hidden="true" />
          </button>
        </header>

        <div class="insights-drawer__tools">
          <UiSelect v-model="period" label="统计时间" :options="periodOptions" />
          <button type="button" class="insights-drawer__open" @click="$emit('open', group)">打开聊天</button>
        </div>

        <div class="insights-drawer__body">
          <section v-if="announcement" class="insights-drawer__announce">
            <div class="insights-drawer__label">
              <Megaphone :size="13" :stroke-width="1.8" aria-hidden="true" />
              <span>群公告{{ announcementMeta }}</span>
            </div>
            <p :class="{ 'privacy-blur': privacy, 'is-clamped': !announceOpen }">{{ announcement.announcement }}</p>
            <button v-if="announcement.announcement.length > 120" type="button" class="insights-drawer__more" @click="announceOpen = !announceOpen">
              {{ announceOpen ? '收起' : '展开全文' }}
            </button>
          </section>

          <div v-if="loading && !speakers.length" class="records-state records-state--loading"><div class="records-state__inner">
            <span class="records-state__icon"><LoaderCircle class="insights-spin" :size="18" aria-hidden="true" /></span>
            <div class="records-state__title">正在统计发言</div>
          </div></div>
          <ErrorNotice v-else-if="error" :message="error" compact />
          <ol v-else class="insights-speakers" :aria-busy="loading">
            <li v-for="item in speakers" :key="item.username || item.rank" :class="{ 'is-me': item.isMe }">
              <span class="insights-speakers__rank">{{ item.rank }}</span>
              <span class="insights-speakers__who" :class="{ 'privacy-blur': privacy && !item.isMe }">
                <span class="insights-speakers__name">{{ item.name }}</span>
                <span v-if="item.isMember === false" class="insights-speakers__note">已不在群内</span>
              </span>
              <span class="insights-speakers__bar" aria-hidden="true"><span :style="{ width: `${Math.max(2, (item.messages / topCount) * 100)}%` }"></span></span>
              <span class="insights-speakers__count">{{ formatCount(item.messages) }}</span>
              <span class="insights-speakers__share">{{ formatShare(item.share) }}</span>
            </li>
          </ol>
          <button v-if="hasMore" type="button" class="records-more" :disabled="loading" @click="load(true)">继续载入</button>
        </div>
      </aside>
    </div>
  </Teleport>
</template>

<script setup>
import { computed, nextTick, ref, watch } from 'vue'
import { LoaderCircle, Megaphone, X } from '@lucide/vue'
import { formatCount, formatDate, formatShare } from './insights-model'

const props = defineProps({
  group: { type: Object, default: null },
  account: { type: String, default: '' },
  api: { type: Object, required: true },
  privacy: Boolean,
})
defineEmits(['close', 'open'])

const periodOptions = [
  { value: '', label: '全部时间' },
  { value: 'last_30_days', label: '最近 30 天' },
  { value: 'last_90_days', label: '最近 90 天' },
  { value: 'this_year', label: '今年' },
  { value: 'last_year', label: '去年' },
]
const panel = ref(null)
const period = ref('')
const speakers = ref([])
const meta = ref({})
const announcement = ref(null)
const announceOpen = ref(false)
const loading = ref(false)
const error = ref('')
let requestId = 0

const topCount = computed(() => Math.max(1, ...speakers.value.map((s) => s.messages || 0)))
const hasMore = computed(() => speakers.value.length < Number(meta.value.total || 0))
const headline = computed(() => {
  const m = meta.value
  if (!m.members && !m.messages) return '正在统计'
  const scope = period.value ? '这段时间' : '至今'
  return `${formatCount(m.members)} 位成员，${scope}共 ${formatCount(m.speakers)} 人发言 ${formatCount(m.messages)} 条，${formatCount(m.silentMembers)} 人没说过话`
})
const announcementMeta = computed(() => {
  const a = announcement.value
  if (!a) return ''
  const parts = [a.editorName, formatDate(a.publishedAt)].filter(Boolean)
  return parts.length ? `（${parts.join('，')}）` : ''
})

const load = async (append = false) => {
  if (!props.group) return
  const rid = ++requestId
  loading.value = true
  error.value = ''
  try {
    const data = await props.api.speakers(props.account, props.group.username, { period: period.value, offset: append ? speakers.value.length : 0 })
    if (rid !== requestId) return
    meta.value = data
    speakers.value = append ? [...speakers.value, ...(data.items || [])] : data.items || []
  } catch (e) {
    if (rid === requestId) error.value = e?.message || '读取发言排行失败'
  } finally {
    if (rid === requestId) loading.value = false
  }
}

watch(() => props.group?.username, async (username) => {
  speakers.value = []
  meta.value = {}
  announcement.value = null
  announceOpen.value = false
  period.value = ''
  if (!username) return
  void load()
  try {
    const data = await props.api.announcement(props.account, username)
    if (props.group?.username === username && String(data?.announcement || '').trim()) announcement.value = data
  } catch {}
  await nextTick()
  panel.value?.focus()
}, { immediate: true })

watch(period, () => { void load() })
</script>

<style scoped>
.insights-drawer-backdrop {
  position: fixed;
  z-index: 2000;
  inset: 0;
  display: flex;
  justify-content: flex-end;
  background: rgb(15 20 17 / 0.28);
}

.insights-drawer {
  display: flex;
  width: min(460px, 100vw);
  height: 100%;
  padding: 0;
  flex-direction: column;
  border-left: 1px solid var(--wx-line-strong);
  outline: none;
  background: var(--wx-panel);
  box-shadow: -12px 0 32px rgb(0 0 0 / 0.12);
}

.insights-drawer__head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 12px;
  padding: 18px 18px 12px;
  border-bottom: 1px solid var(--wx-line);
}

.insights-drawer__title {
  min-width: 0;
}

.insights-drawer__title h2 {
  margin: 0;
  overflow: hidden;
  color: var(--wx-text);
  font-family: var(--wx-display-font);
  font-size: 18px;
  font-weight: 500;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.insights-drawer__title p {
  margin: 4px 0 0;
  color: var(--wx-text-muted);
  font-size: 12px;
  line-height: 1.6;
}

.insights-drawer__tools {
  display: grid;
  grid-template-columns: minmax(0, 1fr) auto;
  gap: 8px;
  padding: 12px 18px;
  border-bottom: 1px solid var(--wx-line);
}

.insights-drawer__open {
  height: 34px;
  padding: 0 14px;
  border: 0;
  border-radius: 6px;
  color: var(--wx-green-dark);
  background: var(--wx-green-soft);
  cursor: pointer;
  font-size: 12px;
}

.insights-drawer__body {
  flex: 1;
  min-height: 0;
  overflow: auto;
  padding: 10px 18px 18px;
}

.insights-drawer__announce {
  margin-bottom: 12px;
  padding: 10px 12px;
  border-radius: 6px;
  background: var(--wx-soft);
}

.insights-drawer__label {
  display: flex;
  align-items: center;
  gap: 6px;
  color: var(--wx-text-muted);
  font-size: 12px;
}

.insights-drawer__announce p {
  margin: 6px 0 0;
  color: var(--wx-text-secondary);
  font-size: 13px;
  line-height: 1.65;
  white-space: pre-wrap;
}

.insights-drawer__announce p.is-clamped {
  display: -webkit-box;
  overflow: hidden;
  -webkit-box-orient: vertical;
  -webkit-line-clamp: 3;
}

.insights-drawer__more {
  margin-top: 4px;
  padding: 0;
  border: 0;
  color: var(--wx-blue);
  background: transparent;
  cursor: pointer;
  font-size: 12px;
}

.insights-speakers {
  margin: 0;
  padding: 0;
  list-style: none;
}

.insights-speakers li {
  display: grid;
  min-height: 38px;
  grid-template-columns: 26px minmax(0, 1fr) 90px 52px 40px;
  align-items: center;
  gap: 8px;
  border-bottom: 1px solid var(--wx-line);
  font-size: 13px;
  font-variant-numeric: tabular-nums;
}

.insights-speakers li.is-me .insights-speakers__name {
  color: var(--wx-green-dark);
}

.insights-speakers__rank {
  color: var(--wx-text-muted);
  font-size: 12px;
  text-align: right;
}

.insights-speakers__who {
  display: flex;
  min-width: 0;
  align-items: baseline;
  gap: 6px;
}

.insights-speakers__name {
  overflow: hidden;
  color: var(--wx-text);
  text-overflow: ellipsis;
  white-space: nowrap;
}

.insights-speakers__note {
  flex: none;
  color: var(--wx-text-muted);
  font-size: 11px;
}

.insights-speakers__bar {
  height: 6px;
  overflow: hidden;
  border-radius: 3px;
  background: var(--wx-muted-surface);
}

.insights-speakers__bar span {
  display: block;
  height: 100%;
  border-radius: 3px;
  background: var(--wx-green);
}

.insights-speakers__count {
  color: var(--wx-text);
  text-align: right;
}

.insights-speakers__share {
  color: var(--wx-text-muted);
  font-size: 12px;
  text-align: right;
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
</style>
