<template>
  <div class="insights-table-wrap">
    <table class="insights-table" :aria-label="label">
      <thead>
        <tr>
          <th v-if="selectable" class="insights-table__check" scope="col">
            <input
              type="checkbox"
              :checked="allSelected"
              :indeterminate.prop="someSelected && !allSelected"
              :aria-label="allSelected ? '取消选择已载入的行' : '选择已载入的全部行'"
              @change="$emit('toggle-all', $event.target.checked)"
            />
          </th>
          <th
            v-for="col in columns"
            :key="col.key"
            scope="col"
            :class="[`is-${col.align || 'left'}`, col.class]"
            :style="col.width ? { width: col.width } : undefined"
            :aria-sort="col.sort && col.sort === sortKey ? (sortOrder === 'asc' ? 'ascending' : 'descending') : undefined"
          >
            <button v-if="col.sort" type="button" class="insights-table__sort" :class="{ 'is-active': col.sort === sortKey }" @click="$emit('sort', col.sort)">
              <span>{{ col.label }}</span>
              <ChevronUp v-if="col.sort === sortKey && sortOrder === 'asc'" :size="13" :stroke-width="2" aria-hidden="true" />
              <ChevronDown v-else-if="col.sort === sortKey" :size="13" :stroke-width="2" aria-hidden="true" />
              <ArrowUpDown v-else :size="12" :stroke-width="1.8" class="insights-table__sort-idle" aria-hidden="true" />
            </button>
            <span v-else>{{ col.label }}</span>
          </th>
        </tr>
      </thead>
      <tbody>
        <tr
          v-for="row in rows"
          :key="keyOf(row)"
          :class="{ 'is-selected': isSelected(row), 'is-openable': canOpen(row) }"
          :tabindex="canOpen(row) ? 0 : undefined"
          :title="canOpen(row) ? '打开聊天' : undefined"
          @click="canOpen(row) && $emit('open', row)"
          @keydown.enter.self="canOpen(row) && $emit('open', row)"
        >
          <td v-if="selectable" class="insights-table__check" @click.stop>
            <input type="checkbox" :checked="isSelected(row)" :aria-label="`选择${row.name || row.username}`" @change="$emit('toggle', row)" />
          </td>
          <td v-for="col in columns" :key="col.key" :class="[`is-${col.align || 'left'}`, col.class]">
            <slot :name="`cell-${col.key}`" :row="row" :col="col">
              <template v-if="col.kind === 'person'">
                <div class="insights-person">
                  <span class="insights-person__avatar" :class="{ 'privacy-blur': privacy, 'is-group': isGroup(row) }">
                    <img
                      v-if="row.avatar && !broken[keyOf(row)]"
                      :src="row.avatar"
                      alt=""
                      loading="lazy"
                      decoding="async"
                      referrerpolicy="no-referrer"
                      @error="broken[keyOf(row)] = true"
                    />
                    <span v-else aria-hidden="true">{{ initial(row) }}</span>
                  </span>
                  <span class="insights-person__text" :class="{ 'privacy-blur': privacy }">
                    <span class="insights-person__name">{{ row.name || row.username }}</span>
                    <span v-if="col.sub && col.sub(row)" class="insights-person__sub">{{ col.sub(row) }}</span>
                  </span>
                  <slot name="person-extra" :row="row"></slot>
                </div>
              </template>
              <InsightsTrend v-else-if="col.kind === 'trend'" :trend="row.trend" />
              <span v-else class="insights-table__value">{{ col.value ? col.value(row) : row[col.key] }}</span>
            </slot>
          </td>
        </tr>
      </tbody>
    </table>
  </div>
</template>

<script setup>
import { computed, reactive } from 'vue'
import { ArrowUpDown, ChevronDown, ChevronUp } from '@lucide/vue'
import InsightsTrend from './InsightsTrend.vue'

const props = defineProps({
  label: { type: String, required: true },
  columns: { type: Array, required: true },
  rows: { type: Array, default: () => [] },
  selectable: Boolean,
  selected: { type: Object, default: () => new Map() },
  sortKey: { type: String, default: '' },
  sortOrder: { type: String, default: 'desc' },
  privacy: Boolean,
  rowKey: { type: Function, default: (row) => row.username },
  openable: { type: Function, default: (row) => !!row?.username },
})
defineEmits(['sort', 'toggle', 'toggle-all', 'open'])

const broken = reactive({})
const keyOf = (row) => props.rowKey(row)
const canOpen = (row) => props.openable(row)
const isSelected = (row) => props.selected.has(keyOf(row))
const isGroup = (row) => String(row?.username || '').endsWith('@chatroom')
const initial = (row) => (isGroup(row) ? '群' : String(row?.name || row?.username || '?').trim().charAt(0) || '?')
const allSelected = computed(() => props.rows.length > 0 && props.rows.every((row) => props.selected.has(keyOf(row))))
const someSelected = computed(() => props.rows.some((row) => props.selected.has(keyOf(row))))
</script>

<style scoped>
.insights-table-wrap {
  min-width: 0;
}

.insights-table {
  width: 100%;
  min-width: 860px;
  border-collapse: separate;
  border-spacing: 0;
  font-size: 13px;
  font-variant-numeric: tabular-nums;
}

.insights-table thead th {
  position: sticky;
  z-index: 1;
  top: 0;
  height: 36px;
  padding: 0 10px;
  border-bottom: 1px solid var(--wx-line);
  color: var(--wx-text-muted);
  background: var(--wx-soft);
  font-size: 12px;
  font-weight: 400;
  text-align: left;
  white-space: nowrap;
}

.insights-table th.is-right,
.insights-table td.is-right {
  text-align: right;
}

.insights-table th.is-center,
.insights-table td.is-center {
  text-align: center;
}

.insights-table__sort {
  display: inline-flex;
  align-items: center;
  gap: 3px;
  padding: 0;
  border: 0;
  color: inherit;
  background: transparent;
  cursor: pointer;
  font: inherit;
}

.insights-table__sort.is-active {
  color: var(--wx-text);
  font-weight: 500;
}

.insights-table__sort-idle {
  opacity: 0;
  transition: opacity 120ms ease;
}

.insights-table__sort:hover .insights-table__sort-idle,
.insights-table__sort:focus-visible .insights-table__sort-idle {
  opacity: 0.7;
}

.insights-table tbody td {
  height: 58px;
  padding: 6px 10px;
  border-bottom: 1px solid var(--wx-line);
  color: var(--wx-text-secondary);
  vertical-align: middle;
}

.insights-table tbody tr.is-openable {
  cursor: pointer;
}

.insights-table tbody tr:hover td {
  background: var(--wx-hover);
}

.insights-table tbody tr.is-selected td {
  background: var(--wx-active);
}

.insights-table__check {
  width: 40px;
  padding-right: 0 !important;
  text-align: center;
}

.insights-table__check input {
  width: 15px;
  height: 15px;
  margin: 0;
  accent-color: var(--wx-green);
  cursor: pointer;
}

.insights-person {
  display: flex;
  min-width: 0;
  align-items: center;
  gap: 10px;
}

.insights-person__avatar {
  display: grid;
  width: 36px;
  height: 36px;
  flex: 0 0 36px;
  overflow: hidden;
  place-items: center;
  border-radius: 6px;
  color: #ffffff;
  background: #8a9a8f;
  font-size: 13px;
  font-weight: 500;
}

.insights-person__avatar.is-group {
  background: #6f86a8;
}

.insights-person__avatar img {
  width: 100%;
  height: 100%;
  object-fit: cover;
}

.insights-person__text {
  display: flex;
  min-width: 0;
  flex-direction: column;
  gap: 2px;
}

.insights-person__name {
  overflow: hidden;
  color: var(--wx-text);
  font-size: 14px;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.insights-person__sub {
  overflow: hidden;
  color: var(--wx-text-muted);
  font-size: 12px;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.insights-table__value {
  color: var(--wx-text-secondary);
}
</style>
