<template>
  <!-- Fork (LW-1): the original of a revoked message, retained by this app. -->
  <div v-if="view" class="revoked-original" :title="tooltip" data-testid="revoked-original">
    <div class="revoked-original__head">
      <span class="revoked-original__badge">已撤回 · 原文</span>
      <span
        v-if="senderLabel"
        class="revoked-original__sender"
        :class="{ 'privacy-blur': privacyMode }"
      >{{ senderLabel }}</span>
    </div>

    <div class="revoked-original__body" :class="{ 'privacy-blur': privacyMode }">
      <button
        v-if="(view.kind === 'image' || view.kind === 'emoji') && view.mediaUrl"
        type="button"
        class="revoked-original__media"
        :title="view.kind === 'emoji' ? '查看表情' : '查看原图'"
        @click="openImage(view.mediaUrl)"
      >
        <img
          :src="view.mediaUrl"
          :alt="view.kind === 'emoji' ? '已撤回的表情' : '已撤回的图片'"
          class="revoked-original__img"
          :class="{ 'revoked-original__img--emoji': view.kind === 'emoji' }"
          loading="lazy"
          decoding="async"
        >
      </button>
      <button
        v-else-if="view.kind === 'video' && view.mediaUrl"
        type="button"
        class="revoked-original__media revoked-original__media--video"
        title="查看视频封面"
        @click="openImage(view.mediaUrl)"
      >
        <img :src="view.mediaUrl" alt="已撤回的视频" class="revoked-original__img" loading="lazy" decoding="async">
        <span class="revoked-original__play" aria-hidden="true">
          <svg viewBox="0 0 24 24" fill="currentColor"><path d="M8 5v14l11-7z" /></svg>
        </span>
      </button>
      <audio
        v-else-if="view.kind === 'voice' && view.mediaUrl"
        class="revoked-original__audio"
        :src="view.mediaUrl"
        controls
        preload="none"
      ></audio>

      <p v-if="view.text" class="revoked-original__text">{{ view.text }}<span v-if="fileSizeText" class="revoked-original__muted"> · {{ fileSizeText }}</span><span v-if="view.missingNote" class="revoked-original__muted"> {{ view.missingNote }}</span></p>
      <p v-if="view.quote" class="revoked-original__quote">引用 {{ view.quote }}</p>
    </div>
  </div>
</template>

<script>
import { computed, defineComponent } from 'vue'
import { formatFileSize, formatMessageFullTime } from '~/lib/chat/formatters'
import { describeRevokedOriginal } from '~/lib/chat/local-editing'

const readMaybeRef = (value) => (value && typeof value === 'object' && 'value' in value ? value.value : value)

export default defineComponent({
  name: 'RevokedOriginal',
  props: {
    original: { type: Object, required: true },
    state: { type: Object, default: () => ({}) }
  },
  setup(props) {
    const view = computed(() => describeRevokedOriginal(props.original))
    const privacyMode = computed(() => !!readMaybeRef(props.state?.privacyMode))
    const senderLabel = computed(() => {
      if (props.original?.isSent) return '我'
      return String(props.original?.senderDisplayName || '').trim()
    })
    const fileSizeText = computed(() => {
      if (view.value?.kind !== 'file' || !props.original?.fileSize) return ''
      return formatFileSize(props.original.fileSize)
    })
    const tooltip = computed(() => {
      const parts = []
      const sentAt = formatMessageFullTime(props.original?.createTime)
      const retainedAt = formatMessageFullTime(props.original?.retainedAt)
      if (sentAt) parts.push(`原消息发送于 ${sentAt}`)
      if (retainedAt) parts.push(`本应用保留于 ${retainedAt}`)
      parts.push('原文只保存在本应用里')
      return parts.join('\n')
    })
    const openImage = (url) => {
      if (typeof props.state?.openImagePreview === 'function') props.state.openImagePreview(url)
    }
    return { view, privacyMode, senderLabel, fileSizeText, tooltip, openImage }
  }
})
</script>

<style scoped>
.revoked-original {
  margin-top: 6px;
  max-width: min(22rem, 88%);
  padding: 6px 10px 8px;
  border: 1px solid var(--app-border);
  border-radius: 8px;
  background: var(--app-surface-soft);
  color: var(--app-text-secondary);
  font-size: 12px;
  line-height: 1.55;
}

.revoked-original__head {
  display: flex;
  align-items: center;
  gap: 6px;
  min-width: 0;
  margin-bottom: 3px;
}

.revoked-original__badge {
  flex-shrink: 0;
  padding: 0 6px;
  border-radius: 999px;
  background: #f0fdf4;
  color: #047857;
  font-size: 11px;
  font-weight: 500;
  line-height: 18px;
}

.revoked-original__sender {
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  color: var(--app-text-muted);
  font-size: 11px;
}

.revoked-original__text {
  margin: 0;
  color: var(--app-text-primary);
  white-space: pre-wrap;
  overflow-wrap: anywhere;
}

.revoked-original__muted {
  color: var(--app-text-muted);
}

.revoked-original__media {
  position: relative;
  display: block;
  margin: 2px 0 4px;
  padding: 0;
  border: 0;
  border-radius: var(--message-radius, 4px);
  overflow: hidden;
  background: transparent;
  cursor: zoom-in;
}

.revoked-original__img {
  display: block;
  max-width: 160px;
  max-height: 160px;
  object-fit: cover;
}

.revoked-original__img--emoji {
  max-width: 72px;
  max-height: 72px;
  object-fit: contain;
}

.revoked-original__quote {
  display: -webkit-box;
  margin: 3px 0 0;
  overflow: hidden;
  -webkit-box-orient: vertical;
  -webkit-line-clamp: 2;
  color: var(--app-text-muted);
  font-size: 11px;
}

.revoked-original__play {
  position: absolute;
  inset: 0;
  display: flex;
  align-items: center;
  justify-content: center;
  color: #fff;
}

.revoked-original__play svg {
  width: 28px;
  height: 28px;
  padding: 6px;
  border-radius: 999px;
  background: rgba(0, 0, 0, 0.45);
}

.revoked-original__audio {
  display: block;
  width: 220px;
  max-width: 100%;
  height: 32px;
  margin: 2px 0 4px;
}

html[data-theme='dark'] .revoked-original__badge {
  background: rgba(62, 181, 117, 0.16);
  color: #8edcaf;
}
</style>
