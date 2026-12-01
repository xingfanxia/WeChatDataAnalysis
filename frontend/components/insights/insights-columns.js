// Table columns, quick presets and row wording for pages/insights.vue.

import { FIELD_LABELS, TYPE_LABELS, formatCount, formatDateTime, formatDuration } from './insights-model'

const labelsText = (row) => (Array.isArray(row?.labels) ? row.labels.map((l) => l.name).join('、') : '')

const contactSub = (row) => {
  const parts = []
  if (row.type && row.type !== 'friend') parts.push(TYPE_LABELS[row.type] || row.type)
  if (row.remark && row.nickname && row.nickname !== row.name) parts.push(row.nickname)
  else if (row.alias) parts.push(row.alias)
  const labels = labelsText(row)
  if (labels) parts.push(labels)
  return parts.join('，')
}

const groupSub = (row) => (row.memberCount != null ? `${formatCount(row.memberCount)} 人` : '')

const person = (label, sub) => ({ key: 'person', label, kind: 'person', sub, width: '30%' })
const trend = { key: 'trend', label: '近 12 个月', kind: 'trend', width: '96px' }
const num = (key, label, value, sort) => ({ key, label, align: 'right', value, sort })

export const shortSource = (source) => String(source || '').replace(/^通过/, '').replace(/添加$/, '') || ''

export const columnsFor = (tab, filters) => {
  const mode = filters?.[tab]?.mode
  if ((tab === 'contacts' || tab === 'groups') && mode === 'rank') {
    return [
      { key: 'rank', label: '排名', align: 'right', width: '56px' },
      person(tab === 'groups' ? '群聊' : '联系人', tab === 'groups' ? groupSub : contactSub),
      trend,
      num('periodTotal', '本期消息', (r) => formatCount(r.periodTotal)),
      num('periodSplit', '我 / 对方', (r) => `${formatCount(r.periodSent)} / ${formatCount(r.periodReceived)}`),
      num('previousTotal', '上期', (r) => formatCount(r.previousTotal)),
      { key: 'change', label: '变化', align: 'right' },
    ]
  }
  if (tab === 'contacts') {
    return [
      person('联系人', contactSub),
      trend,
      { key: 'last', label: '最近聊天', sort: 'last' },
      num('total', '消息', (r) => formatCount(r.total), 'messages'),
      num('split', '我 / 对方', (r) => `${formatCount(r.sent)} / ${formatCount(r.received)}`, 'sent'),
      num('common', '共同群', (r) => formatCount(r.commonGroups), 'common'),
      { key: 'added', label: '添加', sort: 'added' },
    ]
  }
  if (tab === 'groups') {
    return [
      person('群聊', (r) => (r.lastTs ? '' : '没有消息记录')),
      trend,
      num('members', '成员', (r) => (r.memberCount != null ? formatCount(r.memberCount) : '—'), 'members'),
      num('total', '消息', (r) => formatCount(r.total), 'messages'),
      { key: 'mine', label: '我的发言', align: 'right', sort: 'mine' },
      { key: 'last', label: '最近活跃', sort: 'last' },
      { key: 'lastMine', label: '我最近发言', sort: 'last_mine' },
      { key: 'speakers', label: '', align: 'center', width: '48px' },
    ]
  }
  if (tab === 'changes') {
    return [
      { key: 'time', label: '时间', value: (r) => formatDateTime(r.ts), width: '150px' },
      person('联系人或群', (r) => (r.present === false ? '已不在通讯录' : TYPE_LABELS[r.type] || '')),
      { key: 'changeKind', label: '变化', width: '110px' },
      { key: 'changeDetail', label: '内容' },
    ]
  }
  if (tab === 'calls') {
    return [
      { key: 'time', label: '时间', value: (r) => formatDateTime(r.ts), width: '150px' },
      person('联系人', () => ''),
      { key: 'callKind', label: '方向' },
      { key: 'callStatus', label: '结果' },
      num('duration', '时长', (r) => formatDuration(r.durationSeconds) || '—'),
    ]
  }
  if (tab === 'moments' && filters?.moments?.mode === 'recent') {
    return [
      { key: 'time', label: '时间', value: (r) => formatDateTime(r.ts), width: '150px' },
      person('联系人', (r) => (r.onMyPost === false ? '在别人的动态里' : r.onMyPost == null ? '动态已不在本地' : '')),
      { key: 'momentKind', label: '互动', width: '90px' },
      { key: 'comment', label: '评论内容' },
    ]
  }
  return [
    person('联系人', () => ''),
    num('likes', '点赞', (r) => formatCount(r.likes)),
    num('comments', '评论', (r) => formatCount(r.comments)),
    num('posts', '涉及动态', (r) => formatCount(r.posts)),
    { key: 'last', label: '最近一次' },
  ]
}

// Quick filters shown above the filter bar. `apply` is merged into that tab's filters.
const PRESETS = {
  contacts: [
    { key: 'c-idle365', label: '超过一年没聊', apply: { mode: 'filter', recency: 'idle365' } },
    { key: 'c-never', label: '从没聊过', apply: { mode: 'filter', recency: 'never' } },
    { key: 'c-noremark', label: '没有备注', apply: { mode: 'filter', remark: 'no' } },
    { key: 'c-new', label: '最近一年新加', apply: { mode: 'filter', added: 'within365' } },
  ],
  groups: [
    { key: 'g-never', label: '我从没发过言', apply: { mode: 'filter', state: 'never_spoke' } },
    { key: 'g-dead', label: '沉寂超过半年', apply: { mode: 'filter', state: 'dead180' } },
    { key: 'g-silent', label: '我 3 个月没说话', apply: { mode: 'filter', state: 'silent90' } },
    { key: 'g-big', label: '400 人以上', apply: { mode: 'filter', size: '400-' } },
  ],
}

export const presetsFor = (tab, counts = {}) => (PRESETS[tab] || []).map((p) => ({ ...p, count: counts[p.key] }))

export const presetActive = (preset, current) => Object.entries(preset.apply).every(([k, v]) => current?.[k] === v)

export const changeTone = (change) => ({ appeared: 'green', disappeared: 'amber', type: 'red', membership: 'amber', labels: 'blue' }[change] || 'muted')

export const callTone = (status) => ({ answered: 'green', answered_elsewhere: 'green', missed: 'amber', declined: 'red', busy: 'amber' }[status] || 'muted')

const fieldValue = (row, value) => {
  if (row.field === 'type') return TYPE_LABELS[value] || value || '无'
  if (row.field === 'in_group') return value === '1' ? '在群内' : '不在群内'
  return value || '空'
}

export const changeDetail = (row) => {
  if (row.change === 'appeared') return '出现在本机通讯录'
  if (row.change === 'disappeared') return '不在本机通讯录了（不代表被删除）'
  if (row.change === 'membership') return row.new === '0' ? '我已不在这个群里（退出或被移出）' : '我重新在这个群里了'
  const field = FIELD_LABELS[row.field] || row.field
  return `${field}：${fieldValue(row, row.old)} → ${fieldValue(row, row.new)}`
}
