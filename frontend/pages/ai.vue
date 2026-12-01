<template>
  <div class="ai-preview theme-scope">
    <aside class="ai-preview-history" aria-label="AI 对话历史">
      <div class="ai-preview-tabs" role="tablist" aria-label="对话或任务">
        <button type="button" role="tab" :aria-selected="ai.tab === 'chat'" :class="{ 'is-active': ai.tab === 'chat' }" @click="ai.tab = 'chat'">对话</button>
        <button type="button" role="tab" :aria-selected="ai.tab === 'tasks'" :class="{ 'is-active': ai.tab === 'tasks' }" @click="ai.tab = 'tasks'">任务</button>
      </div>
      <AiConversationList v-if="ai.tab === 'chat'" />
      <AiTaskList v-else />
    </aside>

    <main class="ai-preview-main">
      <header class="ai-preview-head">
        <h1>{{ headTitle }}</h1>
        <button type="button" class="ai-preview-icon" title="AI 设置" aria-label="AI 设置" @click="settingsOpen = true">
          <SlidersHorizontal :size="18" aria-hidden="true" />
        </button>
      </header>

      <AiTaskView v-if="ai.tab === 'tasks'" />

      <template v-else-if="hasThread">
        <AiThread />
        <div class="ai-preview-dock">
          <div class="ai-preview-column">
            <AiComposer docked @open-settings="settingsOpen = true" />
            <p v-if="ai.sendError" class="ai-preview-error" role="alert">{{ ai.sendError }}</p>
          </div>
        </div>
      </template>

      <div v-else class="ai-preview-welcome scrollbar-custom">
        <div class="ai-preview-column">
          <h2>想了解聊天记录里的什么？</h2>
          <section v-if="ai.status && !ai.configured" class="ai-preview-setup" aria-labelledby="ai-setup-title">
            <h3 id="ai-setup-title">先配置一个 AI 服务商</h3>
            <p>助手用你配置的大模型理解问题，再调用本机的查询工具翻找聊天记录，最后写出注明出处的回答。可以用 Claude，也可以用任何兼容 OpenAI 接口的服务。</p>
            <p>提问时，你的问题和工具查到的相关消息会发送给这个服务商；聊天数据库本身留在本机，不会整体上传。</p>
            <button type="button" class="ai-preview-setup-btn" @click="settingsOpen = true"><SlidersHorizontal :size="14" aria-hidden="true" />配置服务商</button>
          </section>
          <AiComposer ref="composer" @open-settings="settingsOpen = true" />
          <p v-if="ai.sendError" class="ai-preview-error" role="alert">{{ ai.sendError }}</p>

          <ul class="ai-preview-suggestions" aria-label="试试这样问">
            <li v-for="question in questions" :key="question">
              <button type="button" @click="composer?.setDraft(question)">
                <Search :size="15" aria-hidden="true" />
                <span class="ai-preview-question">{{ question }}</span>
                <span class="ai-preview-question-scope"><Globe :size="13" aria-hidden="true" />{{ scopeLabel }}</span>
              </button>
            </li>
          </ul>
          <p v-if="ai.configured && providerName" class="ai-preview-note">问题和查到的相关消息会发送给「{{ providerName }}」，回答里的数字可以跳到原消息。</p>
          <p v-else-if="ai.statusError" class="ai-preview-error">{{ ai.statusError }}</p>
        </div>
      </div>
    </main>

    <AiSettingsDialog :open="settingsOpen" @close="onSettingsClose" />
  </div>
</template>

<script setup>
import { computed, onMounted, ref } from 'vue'
import { Globe, Search, SlidersHorizontal } from '@lucide/vue'

import { useAiStore } from '~/stores/ai'
import { useChatAccountsStore } from '~/stores/chatAccounts'

useHead({ title: 'AI 助手 - 微信数据分析助手' })

const ai = useAiStore()
const chatAccounts = useChatAccountsStore()
const composer = ref(null)
const settingsOpen = ref(false)

const questions = [
  '上周我和谁聊过搬家的事？',
  '总结最近三天群聊里的重点',
  '最近谁给我发过地址？',
  '找找聊天里提到的待办事项'
]

const hasThread = computed(() => ai.messages.length > 0 || ai.loadingConversation)
const headTitle = computed(() => (ai.tab === 'tasks' ? '任务' : ai.activeConversation?.title || '新对话'))
const scopeLabel = computed(() => (ai.scope.length ? ai.scope.map((s) => s.name).join('、') : '全部聊天'))
const providerName = computed(() => ai.resolvedModel.provider?.name || '')

const onSettingsClose = async () => {
  settingsOpen.value = false
  await ai.loadStatus()
}

onMounted(async () => {
  await Promise.allSettled([chatAccounts.ensureLoaded?.(), ai.loadStatus()])
  await Promise.allSettled([ai.loadSettings(), ai.loadConversations(), ai.loadTasks()])
  ai.loadSessions().catch(() => {})
})
</script>

<style scoped>
.ai-preview { display: flex; width: 100%; height: 100%; min-height: 0; overflow: hidden; background: var(--app-surface-bg); color: var(--app-text-primary); font-size: 14px; }
.ai-preview button { display: inline-flex; align-items: center; justify-content: center; gap: 6px; border: 0; background: transparent; color: inherit; font: inherit; cursor: pointer; }
.ai-preview button:focus-visible { outline: 2px solid var(--app-accent); outline-offset: 2px; }
.ai-preview-history { display: flex; flex: 0 0 252px; flex-direction: column; min-width: 0; min-height: 0; overflow: hidden; border-right: 1px solid var(--app-border); background: var(--app-surface-soft); }
.ai-preview-tabs { display: flex; gap: 4px; padding: 12px; border-bottom: 1px solid var(--app-border); }
.ai-preview-tabs button { flex: 1; height: 32px; border-radius: 6px; color: var(--app-text-muted); font-size: 13px; }
.ai-preview-tabs button.is-active { background: var(--app-surface-bg); color: var(--app-text-primary); box-shadow: 0 1px 3px rgb(0 0 0 / .06); }
.ai-preview .ai-preview-icon { flex: none; width: 30px; height: 30px; border-radius: 6px; color: var(--app-text-secondary); }
.ai-preview-icon:hover { background: var(--app-neutral-btn-hover); }
.ai-preview-main { display: flex; flex: 1; flex-direction: column; min-width: 0; min-height: 0; }
.ai-preview-head { display: flex; flex: none; align-items: center; gap: 10px; height: 56px; padding: 0 22px; border-bottom: 1px solid var(--app-border-soft); }
.ai-preview-head h1 { overflow: hidden; margin: 0; color: var(--app-text-secondary); font-size: 14px; font-weight: 500; text-overflow: ellipsis; white-space: nowrap; }
.ai-preview-head > button { margin-left: auto; }
.ai-preview-welcome { display: flex; flex: 1; justify-content: center; min-height: 0; overflow-y: auto; padding: clamp(48px, 18vh, 160px) 24px 48px; }
.ai-preview-column { width: 100%; max-width: 760px; margin: 0 auto; }
.ai-preview-column h2 { margin: 0 0 20px; font-size: 24px; font-weight: 600; line-height: 1.35; }
.ai-preview-setup { margin: 0 0 16px; padding: 14px 16px; border: 1px solid var(--app-border); border-left: 3px solid var(--app-accent); border-radius: 8px; background: var(--app-surface-soft); }
.ai-preview-setup h3 { margin: 0 0 6px; font-size: 14px; font-weight: 600; }
.ai-preview-setup p { margin: 0 0 6px; color: var(--app-text-secondary); font-size: 13px; line-height: 1.7; }
.ai-preview .ai-preview-setup-btn { height: 30px; margin-top: 6px; padding: 0 12px; border-radius: 6px; background: var(--app-accent); color: #fff; font-size: 12.5px; }
.ai-preview .ai-preview-setup-btn:hover { background: var(--app-accent-hover); }
.ai-preview-dock { flex: none; padding: 10px 24px 16px; border-top: 1px solid var(--app-border-soft); }
.ai-preview-error { margin: 8px 0 0; color: #c2412f; font-size: 12.5px; }
.ai-preview-suggestions { margin: 20px 0 0; padding: 0; list-style: none; }
.ai-preview-suggestions li { border-bottom: 1px solid var(--app-border-soft); }
.ai-preview-suggestions li:first-child { border-top: 1px solid var(--app-border-soft); }
.ai-preview-suggestions button { width: 100%; min-height: 46px; padding: 8px; text-align: left; }
.ai-preview-suggestions button:hover { background: var(--app-surface-soft); }
.ai-preview-suggestions svg { flex: none; color: var(--app-text-muted); }
.ai-preview-question { flex: 1; min-width: 0; }
.ai-preview-question-scope { display: inline-flex; flex: none; align-items: center; gap: 6px; overflow: hidden; max-width: 40%; margin-left: 12px; color: var(--app-text-muted); font-size: 12px; text-overflow: ellipsis; white-space: nowrap; }
.ai-preview-note { margin: 18px 0 0; color: var(--app-text-muted); font-size: 12px; text-align: center; }
:global(html[data-theme='dark']) .ai-preview-error { color: #f08b7d; }
@media (max-width: 760px) { .ai-preview-history { flex-basis: 190px; } .ai-preview-welcome { padding: 48px 18px 32px; } .ai-preview-column h2 { font-size: 21px; } .ai-preview-question-scope { display: none; } }
@media (max-width: 560px) { .ai-preview-history { display: none; } .ai-preview-head { padding: 0 16px; } .ai-preview-dock { padding: 8px 12px 12px; } }
</style>
