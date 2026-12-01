<template>
  <span class="ai-cite-wrap">
    <button
      ref="chip"
      type="button"
      class="ai-cite"
      :aria-label="`出处 ${index || ''}：打开聊天并定位到这条消息`"
      @mouseenter="show"
      @mouseleave="hideSoon"
      @focus="show"
      @blur="hideSoon"
      @click="open"
    >{{ index || '·' }}</button>
    <Teleport to="body">
      <div
        v-if="visible"
        class="ai-cite-card theme-scope"
        role="tooltip"
        :style="position"
        @mouseenter="cancelHide"
        @mouseleave="hideSoon"
      >
        <div class="ai-cite-card-head">
          <span class="ai-cite-card-chat">{{ conversationName }}</span>
          <span v-if="detail?.time" class="ai-cite-card-time">{{ detail.time }}</span>
        </div>
        <p v-if="detail?.sender" class="ai-cite-card-sender">{{ detail.sender }}</p>
        <p class="ai-cite-card-body">{{ detail?.text || snippet || (loading ? '正在读取消息…' : '无法读取这条消息') }}</p>
        <p class="ai-cite-card-foot"><MessageSquareText :size="12" aria-hidden="true" />点击打开聊天，定位到这条消息</p>
      </div>
    </Teleport>
  </span>
</template>

<script setup>
import { computed, onBeforeUnmount, ref } from 'vue'
import { MessageSquareText } from '@lucide/vue'

import { chatLocation } from '~/composables/ai/citations'
import { useAiStore } from '~/stores/ai'

const props = defineProps({
  session: { type: String, required: true },
  messageId: { type: String, required: true },
  index: { type: Number, default: 0 },
  snippet: { type: String, default: '' }
})

const ai = useAiStore()
const chip = ref(null)
const visible = ref(false)
const position = ref({})
const loading = ref(false)
const detail = ref(null)
let hideTimer = null

const conversationName = computed(() => {
  const match = ai.sessions.find((s) => s.username === props.session) || ai.scope.find((s) => s.username === props.session)
  return match?.name || (props.session.endsWith('@chatroom') ? '群聊' : '聊天')
})

const RENDER_LABELS = { image: '[图片]', video: '[视频]', voice: '[语音]', emoji: '[表情]', file: '[文件]', location: '[位置]', transfer: '[转账]', redPacket: '[红包]' }

const formatTime = (seconds) => {
  const value = Number(seconds || 0)
  if (!value) return ''
  const d = new Date(value * 1000)
  const pad = (n) => String(n).padStart(2, '0')
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}`
}

const cache = (globalThis.__aiCitationCache ||= new Map())

const loadDetail = async () => {
  const key = `${ai.account}|${props.session}|${props.messageId}`
  if (cache.has(key)) {
    detail.value = cache.get(key)
    return
  }
  loading.value = true
  try {
    const data = await ai.api.messageAround(ai.account || undefined, props.session, props.messageId)
    const list = data?.messages || []
    const message = list.find((m) => String(m.id) === String(data?.anchorId || props.messageId)) || list[data?.anchorIndex ?? 0] || list[0]
    if (message) {
      const text = String(message.content || message.voiceTranscript || message.title || RENDER_LABELS[message.renderType] || '').trim()
      detail.value = {
        sender: message.isSent ? '我' : String(message.senderDisplayName || message.senderName || '').trim(),
        time: formatTime(message.createTime),
        text: text.length > 280 ? `${text.slice(0, 279)}…` : text
      }
      cache.set(key, detail.value)
    }
  } catch {
    detail.value = null
  } finally {
    loading.value = false
  }
}

const place = () => {
  const rect = chip.value?.getBoundingClientRect?.()
  if (!rect) return
  const width = Math.min(320, window.innerWidth - 24)
  const left = Math.max(12, Math.min(rect.left - 12, window.innerWidth - width - 12))
  const below = rect.bottom + 8
  const placeAbove = below + 170 > window.innerHeight
  position.value = placeAbove
    ? { left: `${left}px`, bottom: `${window.innerHeight - rect.top + 8}px`, width: `${width}px` }
    : { left: `${left}px`, top: `${below}px`, width: `${width}px` }
}

const show = () => {
  cancelHide()
  place()
  visible.value = true
  if (!detail.value && !loading.value) loadDetail()
}

const cancelHide = () => {
  if (hideTimer) clearTimeout(hideTimer)
  hideTimer = null
}

const hideSoon = () => {
  cancelHide()
  hideTimer = setTimeout(() => { visible.value = false }, 120)
}

const open = () => {
  visible.value = false
  navigateTo(chatLocation(props.session, props.messageId))
}

onBeforeUnmount(cancelHide)
</script>

<style scoped>
.ai-cite-wrap { display: inline; }
.ai-cite {
  display: inline-flex; align-items: center; justify-content: center;
  min-width: 17px; height: 17px; margin: 0 1px 0 2px; padding: 0 4px;
  border: 0; border-radius: 5px; vertical-align: 2px;
  background: color-mix(in srgb, var(--app-accent) 13%, transparent);
  color: var(--app-accent); font: 600 10.5px/1 ui-sans-serif, system-ui, sans-serif; font-variant-numeric: tabular-nums;
  cursor: pointer; transition: background-color .12s ease;
}
.ai-cite:hover, .ai-cite:focus-visible { background: color-mix(in srgb, var(--app-accent) 24%, transparent); }
.ai-cite:focus-visible { outline: 2px solid var(--app-accent); outline-offset: 1px; }
.ai-cite-card {
  position: fixed; z-index: 30000; padding: 10px 12px 9px;
  border: 1px solid var(--app-border); border-radius: 8px; background: var(--app-surface-bg);
  box-shadow: 0 10px 30px rgb(0 0 0 / .12), 0 1px 3px rgb(0 0 0 / .06);
  color: var(--app-text-primary); font-size: 13px; line-height: 1.6;
}
.ai-cite-card-head { display: flex; align-items: baseline; justify-content: space-between; gap: 10px; color: var(--app-text-muted); font-size: 11.5px; }
.ai-cite-card-chat { overflow: hidden; min-width: 0; text-overflow: ellipsis; white-space: nowrap; }
.ai-cite-card-time { flex: none; font-variant-numeric: tabular-nums; }
.ai-cite-card-sender { margin: 6px 0 0; font-weight: 600; font-size: 12.5px; }
.ai-cite-card-body { display: -webkit-box; overflow: hidden; margin: 2px 0 0; white-space: pre-wrap; -webkit-box-orient: vertical; -webkit-line-clamp: 6; }
.ai-cite-card-foot { display: flex; align-items: center; gap: 5px; margin: 8px 0 0; padding-top: 7px; border-top: 1px solid var(--app-border-soft); color: var(--app-accent); font-size: 11.5px; }
</style>
