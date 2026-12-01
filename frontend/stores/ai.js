import { defineStore } from 'pinia'

import { applyChatEvent } from '~/composables/ai/chatEvents'
import { createAiApi } from '~/composables/ai/useAiApi'
import { useChatAccountsStore } from '~/stores/chatAccounts'

const MODEL_CHOICE_KEY = 'ai.model_choice'

const readModelChoice = () => {
  if (!process.client) return { providerId: '', model: '' }
  try {
    const value = JSON.parse(localStorage.getItem(MODEL_CHOICE_KEY) || '{}')
    return { providerId: String(value.providerId || ''), model: String(value.model || '') }
  } catch {
    return { providerId: '', model: '' }
  }
}

const writeModelChoice = (choice) => {
  if (!process.client) return
  try {
    localStorage.setItem(MODEL_CHOICE_KEY, JSON.stringify(choice))
  } catch {}
}

export const useAiStore = defineStore('ai', () => {
  const api = createAiApi(useApiBase())
  const chatAccounts = useChatAccountsStore()

  const tab = ref('chat')
  const status = ref(null)
  const statusError = ref('')
  const settings = ref(null)

  const conversations = ref([])
  const conversationQuery = ref('')
  const conversationsLoading = ref(false)
  const activeConversationId = ref('')
  const activeConversation = ref(null)
  const messages = ref([])
  const loadingConversation = ref(false)

  const scope = ref([]) // [{ username, name }]
  const modelChoice = ref(readModelChoice())

  const streaming = ref(null) // { runId, controller, cancelling }
  const sendError = ref('')

  const sessions = ref([])
  const sessionsLoading = ref(false)
  const sessionsError = ref('')
  let sessionsAccount = null

  const tasks = ref([])
  const activeTaskId = ref('')
  const taskRuns = ref([])
  const activeRunId = ref('')
  const activeRun = ref(null)
  const editingTask = ref(null) // null | {} (new) | task

  const account = computed(() => chatAccounts.selectedAccount || '')
  const configured = computed(() => !!status.value?.configured)
  const providers = computed(() => settings.value?.providers || [])
  const busy = computed(() => !!streaming.value)

  const resolvedModel = computed(() => {
    const list = providers.value
    if (!list.length) return { provider: null, model: '' }
    const provider = list.find((p) => p.id === modelChoice.value.providerId)
      || list.find((p) => p.id === settings.value?.default_provider_id)
      || list[0]
    const model = provider.models.includes(modelChoice.value.model) && provider.id === modelChoice.value.providerId
      ? modelChoice.value.model
      : provider.default_model || provider.models[0] || ''
    return { provider, model }
  })

  const setModelChoice = (providerId, model) => {
    modelChoice.value = { providerId, model }
    writeModelChoice(modelChoice.value)
  }

  // -- status & settings ----------------------------------------------------

  const loadStatus = async () => {
    try {
      status.value = await api.status()
      statusError.value = ''
    } catch (error) {
      statusError.value = error.message
    }
  }

  const loadSettings = async () => {
    // The store may be created during SSR and hydrated from the server payload,
    // so restore the per-viewer model choice on the client here.
    if (process.client && !modelChoice.value.providerId) modelChoice.value = readModelChoice()
    settings.value = await api.settings()
    status.value = { ...(status.value || {}), configured: settings.value.configured }
    return settings.value
  }

  const applySettings = (result) => {
    if (result?.settings) {
      settings.value = result.settings
      status.value = { ...(status.value || {}), configured: result.settings.configured }
    }
    return result
  }

  // -- conversations --------------------------------------------------------

  const loadConversations = async () => {
    conversationsLoading.value = true
    try {
      conversations.value = (await api.conversations(conversationQuery.value.trim())).conversations || []
    } finally {
      conversationsLoading.value = false
    }
  }

  const newConversation = () => {
    if (streaming.value) return
    activeConversationId.value = ''
    activeConversation.value = null
    messages.value = []
    sendError.value = ''
    tab.value = 'chat'
  }

  const openConversation = async (id) => {
    if (!id || streaming.value) return
    tab.value = 'chat'
    loadingConversation.value = true
    sendError.value = ''
    try {
      const data = await api.conversation(id)
      activeConversationId.value = id
      activeConversation.value = data.conversation
      messages.value = data.messages || []
      const sessionsInScope = data.conversation?.scope?.sessions
      scope.value = Array.isArray(sessionsInScope) ? sessionsInScope : []
      if (data.conversation?.provider_id && data.conversation?.model) {
        modelChoice.value = { providerId: data.conversation.provider_id, model: data.conversation.model }
      }
    } finally {
      loadingConversation.value = false
    }
  }

  const renameConversation = async (id, title) => {
    const data = await api.renameConversation(id, title)
    conversations.value = conversations.value.map((c) => (c.id === id ? data.conversation : c))
    if (activeConversationId.value === id) activeConversation.value = data.conversation
  }

  const deleteConversation = async (id) => {
    await api.deleteConversation(id)
    conversations.value = conversations.value.filter((c) => c.id !== id)
    if (activeConversationId.value === id) newConversation()
  }

  // -- asking -----------------------------------------------------------------

  const ask = async ({ question = '', summary = null } = {}) => {
    if (streaming.value) return
    const text = String(question || '').trim()
    if (!text && !summary) return
    sendError.value = ''
    const { provider, model } = resolvedModel.value
    const scopeSessions = summary ? [{ username: summary.username, name: summary.name }] : scope.value
    const userMessage = {
      id: `local-${Date.now()}`,
      role: 'user',
      content: summary ? `总结「${summary.name}」${summary.start} 至 ${summary.end}` : text,
      scope: { sessions: scopeSessions }
    }
    const pending = reactive({
      id: `pending-${Date.now()}`,
      role: 'assistant',
      content: '',
      citations: [],
      activity: [],
      status: 'streaming',
      statusText: '正在连接…',
      error: '',
      meta: {}
    })
    messages.value = [...messages.value, userMessage, pending]
    const controller = new AbortController()
    streaming.value = { runId: '', controller, cancelling: false }

    const body = {
      conversation_id: activeConversationId.value || undefined,
      question: text || undefined,
      summary: summary || undefined,
      scope: { sessions: scopeSessions },
      provider_id: provider?.id,
      model: model || undefined,
      account: account.value || undefined
    }

    let finished = false
    try {
      await api.streamChat(body, {
        signal: controller.signal,
        onEvent: (event) => {
          if (event.type === 'meta') {
            streaming.value = { ...streaming.value, runId: event.run_id }
            const isNew = !activeConversationId.value
            activeConversationId.value = event.conversation_id
            if (isNew) {
              activeConversation.value = { id: event.conversation_id, title: event.title }
              loadConversations().catch(() => {})
            }
            const index = messages.value.indexOf(userMessage)
            if (index >= 0 && event.user_message) {
              const next = [...messages.value]
              next[index] = event.user_message
              messages.value = next
            }
            return
          }
          if (event.type === 'done') {
            finished = true
            const final = { ...(event.message || {}), role: 'assistant' }
            messages.value = messages.value.map((m) => (m === pending ? final : m))
            return
          }
          applyChatEvent(pending, event)
        }
      })
      if (!finished) {
        pending.status = pending.error ? 'error' : 'cancelled'
        pending.statusText = ''
      }
    } catch (error) {
      if (error?.name === 'AbortError') {
        pending.status = 'cancelled'
      } else if (!pending.activity.length && !pending.content) {
        // Nothing was sent yet (e.g. provider not configured): put the question back.
        messages.value = messages.value.filter((m) => m !== pending && m !== userMessage)
        sendError.value = error.message
        throw error
      } else {
        pending.status = 'error'
        pending.error = error.message
      }
      pending.statusText = ''
    } finally {
      streaming.value = null
      loadConversations().catch(() => {})
    }
  }

  const stop = async () => {
    const current = streaming.value
    if (!current) return
    streaming.value = { ...current, cancelling: true }
    if (current.runId) {
      try {
        await api.cancelRun(current.runId)
        return
      } catch {}
    }
    current.controller.abort()
  }

  // -- sessions (scope picker, @-mention, summary) --------------------------

  const loadSessions = async (force = false) => {
    if (!force && sessions.value.length && sessionsAccount === account.value) return sessions.value
    sessionsLoading.value = true
    sessionsError.value = ''
    try {
      const data = await api.sessions(account.value || undefined)
      sessionsAccount = account.value
      sessions.value = (data.sessions || []).map((s) => ({
        username: s.username,
        name: s.name || s.username,
        avatar: s.avatar || '',
        isGroup: !!s.isGroup,
        lastMessageTime: s.lastMessageTime || 0
      }))
    } catch (error) {
      sessionsError.value = error.message
    } finally {
      sessionsLoading.value = false
    }
    return sessions.value
  }

  const setScope = (list) => {
    scope.value = (list || []).map((s) => ({ username: s.username, name: s.name || s.username }))
  }

  const addToScope = (session) => {
    if (!session?.username || scope.value.some((s) => s.username === session.username)) return
    scope.value = [...scope.value, { username: session.username, name: session.name || session.username }]
  }

  const removeFromScope = (username) => {
    scope.value = scope.value.filter((s) => s.username !== username)
  }

  // -- tasks ------------------------------------------------------------------

  const loadTasks = async () => {
    tasks.value = (await api.tasks()).tasks || []
  }

  const openTask = async (id) => {
    tab.value = 'tasks'
    activeTaskId.value = id
    editingTask.value = null
    activeRunId.value = ''
    activeRun.value = null
    taskRuns.value = id ? (await api.taskRuns(id)).runs || [] : []
    if (taskRuns.value.length) await openRun(taskRuns.value[0].id)
  }

  const openRun = async (runId) => {
    activeRunId.value = runId
    activeRun.value = runId ? (await api.taskRun(runId)).run : null
  }

  const saveTask = async (fields) => {
    const payload = { ...fields, account: fields.account ?? account.value }
    const data = editingTask.value?.id
      ? await api.updateTask(editingTask.value.id, payload)
      : await api.createTask(payload)
    await loadTasks()
    editingTask.value = null
    await openTask(data.task.id)
    return data.task
  }

  const toggleTask = async (task, enabled) => {
    await api.updateTask(task.id, { enabled })
    await loadTasks()
  }

  const deleteTask = async (id) => {
    await api.deleteTask(id)
    if (activeTaskId.value === id) {
      activeTaskId.value = ''
      taskRuns.value = []
      activeRun.value = null
    }
    await loadTasks()
  }

  let pollTimer = null
  const runTaskNow = async (id) => {
    const data = await api.runTask(id)
    await loadTasks()
    taskRuns.value = (await api.taskRuns(id)).runs || []
    await openRun(data.run.id)
    clearInterval(pollTimer)
    pollTimer = setInterval(async () => {
      try {
        const run = (await api.taskRun(data.run.id)).run
        if (activeRunId.value === run.id) activeRun.value = run
        if (run.status !== 'running') {
          clearInterval(pollTimer)
          pollTimer = null
          await loadTasks()
          if (activeTaskId.value === id) taskRuns.value = (await api.taskRuns(id)).runs || []
        }
      } catch {
        clearInterval(pollTimer)
        pollTimer = null
      }
    }, 1500)
  }

  return {
    api,
    tab,
    status,
    statusError,
    settings,
    conversations,
    conversationQuery,
    conversationsLoading,
    activeConversationId,
    activeConversation,
    messages,
    loadingConversation,
    scope,
    modelChoice,
    streaming,
    sendError,
    sessions,
    sessionsLoading,
    sessionsError,
    tasks,
    activeTaskId,
    taskRuns,
    activeRunId,
    activeRun,
    editingTask,
    account,
    configured,
    providers,
    busy,
    resolvedModel,
    setModelChoice,
    loadStatus,
    loadSettings,
    applySettings,
    loadConversations,
    newConversation,
    openConversation,
    renameConversation,
    deleteConversation,
    ask,
    stop,
    loadSessions,
    setScope,
    addToScope,
    removeFromScope,
    loadTasks,
    openTask,
    openRun,
    saveTask,
    toggleTask,
    deleteTask,
    runTaskNow
  }
})
