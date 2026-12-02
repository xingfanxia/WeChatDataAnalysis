<template>
  <!-- fork: switch the chat search between keywords and 按意思找 (docs/fork/semantic-search.md) -->
  <div class="search-session-type-row search-mode-row" role="group" aria-label="搜索方式">
    <button
      type="button"
      class="search-session-type-btn"
      :class="{ 'search-session-type-btn-active': !semanticSearchActive }"
      :aria-pressed="!semanticSearchActive"
      @click="setMessageSearchMode('keyword')"
    >
      关键词
    </button>
    <button
      type="button"
      class="search-session-type-btn"
      :class="{ 'search-session-type-btn-active': semanticSearchActive }"
      :aria-pressed="semanticSearchActive"
      title="用一句话描述要找的对话，在本机的语义索引里找意思相近的片段"
      @click="setMessageSearchMode('semantic')"
    >
      按意思找
    </button>
  </div>
</template>

<script setup>
const props = defineProps({
  state: { type: Object, required: true }
})

const { semanticSearchActive, setMessageSearchMode } = props.state
</script>

<style scoped>
.search-mode-row {
  margin-top: 0;
  margin-bottom: 0.5rem;
}

/* The panel's theme block repaints .search-session-type-btn after the active rule; keep the choice visible. */
.search-mode-row .search-session-type-btn-active {
  border-color: #03c160;
  background-color: rgba(3, 193, 96, 0.1);
  color: #03c160;
  font-weight: 600;
}
</style>
