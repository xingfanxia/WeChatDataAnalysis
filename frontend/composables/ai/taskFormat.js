// Display helpers shared by the task list and task view.

const pad = (n) => String(n).padStart(2, '0')

export const formatDateTime = (seconds) => {
  const value = Number(seconds || 0)
  if (!value) return ''
  const d = new Date(value * 1000)
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}`
}

export const formatShortDateTime = (seconds) => formatDateTime(seconds).slice(5)

export const relativeTime = (seconds, now = Date.now()) => {
  const value = Number(seconds || 0)
  if (!value) return ''
  const diff = Math.round((now - value * 1000) / 1000)
  if (diff < 60) return '刚刚'
  if (diff < 3600) return `${Math.floor(diff / 60)} 分钟前`
  if (diff < 86400) return `${Math.floor(diff / 3600)} 小时前`
  if (diff < 86400 * 7) return `${Math.floor(diff / 86400)} 天前`
  const d = new Date(value * 1000)
  return `${d.getMonth() + 1}月${d.getDate()}日`
}

export const scheduleText = (task) => {
  if (!task) return ''
  if (task.schedule_kind === 'daily') return `每天 ${task.daily_time}`
  if (task.schedule_kind === 'interval') return `每 ${task.interval_hours} 小时`
  return '手动运行'
}

export const RUN_STATUS_TEXT = { running: '运行中', ok: '完成', error: '失败', cancelled: '已中断' }
