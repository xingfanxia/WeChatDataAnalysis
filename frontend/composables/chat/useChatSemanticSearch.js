// 按意思找: the chat search panel's semantic mode (fork feature, docs/fork/semantic-search.md).
// useChatSearch routes runMessageSearch here through `delegate` while this mode is on,
// so Enter, the search button and filter changes all run the active mode.
import { computed, nextTick, ref, watch } from 'vue'
import {
  buildSemanticQuery,
  describeNotReady,
  isNotReadyError,
  semanticErrorCode,
  semanticErrorText,
  toExcerptCards,
  toJumpHit,
} from '~/lib/chat/semantic-results'

export const useChatSemanticSearch = ({
  apiBase,
  selectedAccount,
  selectedContact,
  searchState,
  delegate,
  openSettings,
  fetcher = (...args) => $fetch(...args),
}) => {
  const messageSearchMode = ref('keyword') // keyword | semantic
  const semanticSearchActive = computed(() => messageSearchMode.value === 'semantic')
  const semanticResults = ref([])
  const semanticLoading = ref(false)
  const semanticError = ref('')
  const semanticNotReady = ref(null)
  const semanticSearchedQuery = ref('') // query of the results on screen
  const semanticSelectedKey = ref('')
  let reqId = 0

  const request = (path, query) => fetcher(`/semantic-search${path}`, { baseURL: apiBase, query })

  const clearSemanticResults = () => {
    ++reqId
    semanticResults.value = []
    semanticLoading.value = false
    semanticError.value = ''
    semanticNotReady.value = null
    semanticSearchedQuery.value = ''
    semanticSelectedKey.value = ''
  }

  const runSemanticSearch = async ({ source = '' } = {}) => {
    // Typing only searches in keyword mode; here a query is submitted with Enter or the button.
    if (source === 'query-debounce') return
    const account = String(selectedAccount.value || '').trim()
    if (!account) return
    const { params, error } = buildSemanticQuery({
      query: searchState.messageSearchQuery.value,
      account,
      scope: searchState.messageSearchScope.value,
      contactUsername: selectedContact.value?.username,
      rangeDays: searchState.messageSearchRangeDays.value,
      startDate: searchState.messageSearchStartDate.value,
      endDate: searchState.messageSearchEndDate.value,
      sender: searchState.messageSearchSender.value,
    })
    if (!params) {
      clearSemanticResults()
      semanticError.value = error
      return
    }

    const id = ++reqId
    semanticLoading.value = true
    semanticError.value = ''
    semanticNotReady.value = null
    try {
      const response = await request('/query', params)
      if (id !== reqId) return
      semanticResults.value = toExcerptCards(response)
      semanticSelectedKey.value = ''
      semanticSearchedQuery.value = params.q
    } catch (err) {
      if (id !== reqId) return
      semanticResults.value = []
      semanticSearchedQuery.value = params.q
      if (isNotReadyError(err)) {
        let status = null
        try {
          status = await request('/status', { account })
        } catch {}
        if (id !== reqId) return
        semanticNotReady.value = describeNotReady(semanticErrorCode(err), status)
      } else {
        semanticError.value = semanticErrorText(err)
      }
    } finally {
      if (id === reqId) semanticLoading.value = false
    }
  }

  const setMessageSearchMode = async (mode) => {
    const next = mode === 'semantic' ? 'semantic' : 'keyword'
    if (next === messageSearchMode.value) return
    messageSearchMode.value = next
    // The sender list is filtered by the keyword query only in keyword mode.
    searchState.messageSearchSenderOptionsKey.value = ''
    if (String(searchState.messageSearchQuery.value || '').trim()) {
      await searchState.runMessageSearch({ reset: true, source: 'mode-change' })
    }
    await nextTick()
    try {
      searchState.messageSearchInputRef.value?.focus?.()
    } catch {}
  }

  const onSemanticCardClick = async (card) => {
    if (!card?.canJump) return
    semanticSelectedKey.value = card.key
    await searchState.locateSearchHit(toJumpHit(card))
  }

  const openSemanticSettings = () => openSettings?.('semantic')

  watch(selectedAccount, clearSemanticResults)

  if (delegate) {
    delegate.active = () => semanticSearchActive.value
    delegate.run = runSemanticSearch
  }

  return {
    messageSearchMode,
    semanticSearchActive,
    setMessageSearchMode,
    semanticResults,
    semanticLoading,
    semanticError,
    semanticNotReady,
    semanticSearchedQuery,
    semanticSelectedKey,
    runSemanticSearch,
    onSemanticCardClick,
    openSemanticSettings,
  }
}
