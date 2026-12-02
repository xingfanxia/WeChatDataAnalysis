<template>
  <!-- fork: 按意思找 status and excerpt results (docs/fork/semantic-search.md) -->
  <div class="search-sidebar-status">
    <ErrorNotice v-if="semanticError" :message="semanticError" compact class="sidebar-status-error" />
    <div v-else class="sidebar-status-info">
      <template v-if="semanticLoading">正在按意思查找…</template>
      <template v-else-if="queryChanged">按 <kbd class="semantic-kbd">Enter</kbd> 按意思查找</template>
      <template v-else-if="semanticSearchedQuery && !semanticNotReady">
        找到 <strong>{{ semanticResults.length }}</strong> 段相关对话
        <span class="sidebar-status-detail">· 意思与关键词混合排序</span>
      </template>
      <template v-else>本机语义索引 · 聊天内容不出这台电脑</template>
    </div>
  </div>

  <div class="search-sidebar-results" :aria-busy="semanticLoading">
    <div v-if="semanticNotReady" class="sidebar-empty-state" data-testid="semantic-not-ready">
      <svg class="sidebar-empty-icon" fill="none" stroke="currentColor" viewBox="0 0 24 24">
        <path stroke-linecap="round" stroke-linejoin="round" stroke-width="1.5" d="M12 9v4m0 4h.01M10.29 3.86L1.82 18a2 2 0 001.71 3h16.94a2 2 0 001.71-3L13.71 3.86a2 2 0 00-3.42 0z"/>
      </svg>
      <div class="sidebar-empty-text">{{ semanticNotReady.text }}</div>
      <div class="sidebar-empty-hint">{{ semanticNotReady.hint }}</div>
      <button type="button" class="sidebar-index-btn mt-3" @click="openSemanticSettings">打开设置</button>
    </div>

    <div v-else-if="semanticResults.length" class="sidebar-results-list" data-testid="semantic-results">
      <div
        v-for="card in semanticResults"
        :key="card.key"
        class="sidebar-result-card semantic-excerpt"
        :class="{ 'sidebar-result-card-selected': card.key === semanticSelectedKey, 'semantic-excerpt-disabled': !card.canJump }"
        role="button"
        :tabindex="card.canJump ? 0 : -1"
        :title="card.canJump ? '跳到引用的那条消息' : '这段没有可定位的消息'"
        @click="onSemanticCardClick(card)"
        @keydown.enter.prevent="onSemanticCardClick(card)"
      >
        <div :class="{ 'privacy-blur': privacyMode }">
          <div class="sidebar-result-header">
            <span class="sidebar-result-contact truncate">{{ card.chatName }}</span>
            <span class="sidebar-result-time shrink-0">{{ card.timeText }}</span>
            <span v-if="card.truncated" class="sidebar-result-time shrink-0" title="片段较长，只显示引用附近几行">节选自 {{ card.messageCount }} 条</span>
            <span v-if="card.matchLabel" class="sidebar-result-badge ml-auto shrink-0">{{ card.matchLabel }}</span>
          </div>
          <ol class="semantic-excerpt-lines">
            <li
              v-for="(line, i) in card.lines"
              :key="i"
              class="semantic-excerpt-line"
              :class="{ 'semantic-excerpt-line-cited': line.cited }"
              :aria-current="line.cited ? 'true' : undefined"
            >
              <span v-if="line.sender" class="semantic-excerpt-sender">{{ line.sender }}</span>
              <span class="semantic-excerpt-body">{{ line.body }}</span>
            </li>
          </ol>
        </div>
      </div>
    </div>

    <div v-else-if="semanticLoading" class="sidebar-empty-state">
      <svg class="animate-spin w-6 h-6 mb-3 text-[#03C160]" fill="none" viewBox="0 0 24 24">
        <circle class="opacity-25" cx="12" cy="12" r="10" stroke="currentColor" stroke-width="4"></circle>
        <path class="opacity-75" fill="currentColor" d="M4 12a8 8 0 018-8V0C5.373 0 0 5.373 0 12h4zm2 5.291A7.962 7.962 0 014 12H0c0 3.042 1.135 5.824 3 7.938l3-2.647z"></path>
      </svg>
      <div class="sidebar-empty-hint">第一次查询要先载入本地模型，稍等片刻</div>
    </div>

    <div v-else-if="semanticSearchedQuery && !semanticError && !queryChanged" class="sidebar-empty-state">
      <svg class="sidebar-empty-icon" fill="none" stroke="currentColor" viewBox="0 0 24 24">
        <path stroke-linecap="round" stroke-linejoin="round" stroke-width="1.5" d="M9.172 16.172a4 4 0 015.656 0M9 10h.01M15 10h.01M21 12a9 9 0 11-18 0 9 9 0 0118 0z"/>
      </svg>
      <div class="sidebar-empty-text">没有找到相近的对话</div>
      <div class="sidebar-empty-hint">换个说法，或放宽时间、发送者条件</div>
    </div>

    <div v-else-if="!semanticError" class="sidebar-initial-state">
      <svg class="sidebar-initial-icon" fill="none" stroke="currentColor" viewBox="0 0 24 24">
        <path stroke-linecap="round" stroke-linejoin="round" stroke-width="1.5" d="M8 10h8M8 14h5m-9 6l2.5-3H19a2 2 0 002-2V6a2 2 0 00-2-2H5a2 2 0 00-2 2v14z"/>
      </svg>
      <div class="sidebar-initial-text">用一句话描述要找的那段对话</div>
      <div class="sidebar-initial-hint">比如「有人推荐过牙医」「聊过搬家的那次」 · <kbd>Enter</kbd> 查找</div>
    </div>
  </div>
</template>

<script setup>
import { computed } from 'vue'

const props = defineProps({
  state: { type: Object, required: true }
})

const {
  privacyMode,
  messageSearchQuery,
  semanticResults,
  semanticLoading,
  semanticError,
  semanticNotReady,
  semanticSearchedQuery,
  semanticSelectedKey,
  onSemanticCardClick,
  openSemanticSettings
} = props.state

const queryChanged = computed(() => {
  const q = String(messageSearchQuery.value || '').trim()
  return !!q && !semanticLoading.value && q !== semanticSearchedQuery.value
})
</script>

<style scoped>
.semantic-excerpt-disabled {
  cursor: default;
}

.semantic-excerpt-lines {
  margin: 0.25rem 0 0;
  padding: 0;
  list-style: none;
  font-size: 12px;
  line-height: 1.55;
  color: var(--search-panel-text);
}

.semantic-excerpt-line {
  display: -webkit-box;
  -webkit-box-orient: vertical;
  -webkit-line-clamp: 2;
  overflow: hidden;
  overflow-wrap: anywhere;
  padding: 1px 6px;
  border-left: 2px solid transparent;
  border-radius: 0 4px 4px 0;
}

.semantic-excerpt-line-cited {
  border-left-color: #03c160;
  background-color: rgba(3, 193, 96, 0.1);
}

.semantic-excerpt-sender {
  color: var(--search-panel-muted);
  margin-right: 0.35em;
}

.semantic-excerpt-sender::after {
  content: ':';
}

.semantic-kbd {
  padding: 0 0.3em;
  border: 1px solid var(--search-input-border);
  border-radius: 3px;
  font-family: ui-monospace, monospace;
  font-size: 10px;
}
</style>
