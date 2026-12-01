<template>
  <div
    class="mb-4"
    :class="[
      (highlightServerIdStr && message.serverIdStr && highlightServerIdStr === message.serverIdStr) ? 'message-locate-highlight' : '',
      (highlightMessageId === message.id) ? 'bg-emerald-100/50 rounded-md px-2 py-1 -mx-2' : ''
    ]"
    :data-server-id="message.serverIdStr || ''"
    :data-msg-id="message.id"
    :data-create-time="message.createTime"
  >
    <div v-if="message.showTimeDivider" class="flex justify-center mb-3">
      <div class="message-time-divider px-2.5 py-0.5 text-xs">
        {{ message.timeDivider }}
      </div>
    </div>

    <div v-if="message.renderType === 'system'" class="flex flex-col items-center">
      <div class="message-time-divider px-2.5 py-0.5 text-xs">
        {{ message.content }}
      </div>
      <RevokedOriginal v-if="message.revokedOriginal" :original="message.revokedOriginal" :state="state" />
    </div>

    <div v-else-if="message.localHidden" class="flex justify-center" data-testid="local-hidden-placeholder">
      <div class="message-time-divider local-hidden-placeholder px-2.5 py-0.5 text-xs">
        已隐藏的消息（仅本应用）
        <button type="button" class="local-hidden-placeholder__restore" :disabled="localEditBusy" @click="restoreLocalHidden(message)">恢复</button>
      </div>
    </div>

    <template v-else>
    <div class="flex items-center" :class="message.isSent ? 'justify-end' : 'justify-start'">
      <div class="flex items-start max-w-md" :class="message.isSent ? 'flex-row-reverse' : ''">
        <div
          class="relative"
          @mouseenter="onMessageAvatarMouseEnter(message)"
          @mouseleave="onMessageAvatarMouseLeave"
        >
          <div class="message-avatar h-[34px] w-[34px] flex-shrink-0 overflow-hidden rounded-md bg-gray-300" :class="[message.isSent ? 'ml-2.5' : 'mr-2.5', { 'privacy-blur': privacyMode }]">
            <div v-if="message.avatar" class="w-full h-full">
              <img
                v-chat-lazy-src="message.avatar"
                :alt="message.sender + '的头像'"
                class="w-full h-full object-cover"
                loading="lazy"
                decoding="async"
                fetchpriority="low"
                referrerpolicy="no-referrer"
                v-chat-media-perf="{ kind: 'message-avatar', meta: { conversation: selectedContact?.username || '', messageId: message.id, serverId: message.serverIdStr || '', senderUsername: message.senderUsername || '' } }"
                @error="onAvatarError($event, message)"
              >
            </div>
            <div
              v-else
              class="w-full h-full flex items-center justify-center text-white text-xs font-bold"
              :style="{ backgroundColor: message.avatarColor || (message.isSent ? '#4B5563' : '#6B7280') }"
            >
              {{ message.sender.charAt(0) }}
            </div>
          </div>

          <ContactProfileCard
            v-if="contactProfileCardOpen && contactProfileCardMessageId === String(message.id ?? '')"
            :state="state"
            class="absolute z-40 w-[400px] max-w-[92vw]"
            :class="message.isSent ? 'right-0 top-[calc(100%+8px)]' : 'left-0 top-[calc(100%+8px)]'"
          />
        </div>

        <div
          class="flex flex-col relative group"
          :class="[message.isSent ? 'items-end' : 'items-start', { 'privacy-blur': privacyMode, 'local-only-message': message.localOnly }]"
          @contextmenu="openMediaContextMenu($event, message, 'message')"
        >
          <div v-if="message.isGroup && !message.isSent && message.senderDisplayName" class="message-sender-name flex min-w-0 items-center gap-2 text-[11px] mb-1" :class="message.isSent ? 'text-right' : 'text-left'">
            <span class="truncate">{{ message.senderDisplayName }}</span>
            <span v-if="message.senderEnterpriseName" class="shrink-0 text-[#ff8000]">@{{ message.senderEnterpriseName }}</span>
          </div>
          <div
            class="absolute -top-6 z-10 rounded bg-black/70 text-white text-[10px] px-2 py-1 opacity-0 group-hover:opacity-100 transition-opacity pointer-events-none whitespace-nowrap"
            :class="message.isSent ? 'right-0' : 'left-0'"
          >
            {{ message.fullTime }}
          </div>

          <MessageContent :message="message" :state="state" />

          <ContactProfileCard
            v-if="isMentionContactProfileCardForMessage && isMentionContactProfileCardForMessage(message)"
            :state="state"
            class="absolute z-40 w-[400px] max-w-[92vw]"
            :class="message.isSent ? 'right-0 top-[calc(100%+8px)]' : 'left-0 top-[calc(100%+8px)]'"
          />
        </div>
      </div>
    </div>
    <LocalEditMarkers
      v-if="message.localOnly || message.localEdit || message.localNote || message.localConflict"
      :message="message"
      :state="state"
    />
    </template>
  </div>
</template>

<script>
import { defineComponent, toRef } from 'vue'
import ContactProfileCard from '~/components/chat/ContactProfileCard.vue'
import LocalEditMarkers from '~/components/chat/LocalEditMarkers.vue'
import MessageContent from '~/components/chat/MessageContent.vue'
import RevokedOriginal from '~/components/chat/RevokedOriginal.vue'

export default defineComponent({
  name: 'MessageItem',
  components: { ContactProfileCard, LocalEditMarkers, MessageContent, RevokedOriginal },
  props: {
    state: { type: Object, required: true },
    message: { type: Object, required: true }
  },
  setup(props) {
    return {
      ...props.state,
      message: toRef(props, 'message')
    }
  }
})
</script>

<style scoped>
.chat-contact-card {
  background-color: #f8faf8;
  border: 1px solid #d4dad5;
  color: var(--app-text-primary);
  box-shadow: none;
}

html[data-theme='dark'] .chat-contact-card {
  background-color: #292d2a;
  border-color: #414842;
  box-shadow: none;
}

.chat-contact-card .bg-white {
  background-color: var(--app-surface-bg);
}

.chat-contact-card [class*='bg-[#F6F6F6]'] {
  background-color: var(--app-surface-soft);
}

.chat-contact-card .bg-gray-200 {
  background-color: var(--app-border-soft);
}

.chat-contact-card :is(.border-gray-100, .border-gray-200, .border-gray-300) {
  border-color: var(--app-border);
}

.chat-contact-card :is(.text-gray-900, .text-gray-800, .text-gray-700) {
  color: var(--app-text-primary);
}

.chat-contact-card :is(.text-gray-600, .text-gray-500, .text-gray-400) {
  color: var(--app-text-muted);
}

/* Fork: a locally added message ("本地补录") gets a dashed outline so it is
 * never mistaken for a real WeChat message. */
.local-only-message :deep(.msg-bubble) {
  outline: 1.5px dashed rgba(87, 107, 149, 0.7);
  outline-offset: 2px;
}

html[data-theme='dark'] .local-only-message :deep(.msg-bubble) {
  outline-color: rgba(143, 168, 220, 0.75);
}

.local-hidden-placeholder {
  display: inline-flex;
  align-items: center;
  gap: 6px;
}

.local-hidden-placeholder__restore {
  border: 0;
  background: transparent;
  color: var(--app-accent);
  font-size: 12px;
  cursor: pointer;
}

.local-hidden-placeholder__restore:hover:not(:disabled) {
  text-decoration: underline;
  text-underline-offset: 2px;
}

.local-hidden-placeholder__restore:disabled {
  opacity: 0.5;
  cursor: default;
}
</style>
