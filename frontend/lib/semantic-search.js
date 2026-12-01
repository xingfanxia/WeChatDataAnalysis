// View model for the semantic-search settings panel (pure; see
// components/settings/SemanticSearchSettings.vue and /api/semantic-search/status).

export const formatBytes = (value) => {
  const bytes = Number(value || 0)
  if (!Number.isFinite(bytes) || bytes <= 0) return '0 B'
  const units = ['B', 'KB', 'MB', 'GB', 'TB']
  let size = bytes
  let unit = 0
  while (size >= 1000 && unit < units.length - 1) {
    size /= 1024
    unit += 1
  }
  const digits = unit === 0 || size >= 100 ? 0 : size >= 10 ? 1 : unit >= 3 ? 2 : 1
  return `${size.toFixed(digits)} ${units[unit]}`
}

export const formatCount = (value) => Number(value || 0).toLocaleString('zh-CN')

export const formatEta = (seconds) => {
  const value = Number(seconds)
  if (!Number.isFinite(value) || value < 0) return ''
  if (value < 60) return '不到 1 分钟'
  const minutes = Math.round(value / 60)
  if (minutes < 60) return `约 ${minutes} 分钟`
  const hours = Math.floor(minutes / 60)
  const rest = minutes % 60
  return rest ? `约 ${hours} 小时 ${rest} 分钟` : `约 ${hours} 小时`
}

export const formatTime = (epochSeconds) => {
  const value = Number(epochSeconds || 0)
  if (!value) return ''
  const d = new Date(value * 1000)
  const pad = (n) => String(n).padStart(2, '0')
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}`
}

export const downloadSourceLabel = (source) => (source === 'hf-mirror' ? 'hf-mirror 镜像' : 'Hugging Face 官方')

const percentOf = (done, total) => {
  const a = Number(done || 0)
  const b = Number(total || 0)
  if (!b) return null
  return Math.max(0, Math.min(100, Math.round((a / b) * 100)))
}

const BUILD_PHASES = {
  starting: '正在启动',
  listing: '正在列出会话',
  scanning: '正在比对哪些会话有变化',
  indexing: '正在切分和向量化',
  publishing: '正在保存',
}

const describeModel = (model) => {
  const download = model?.download || {}
  if (download.status === 'downloading') {
    const percent = percentOf(download.downloadedBytes, download.totalBytes)
    const detail = download.totalBytes
      ? `${formatBytes(download.downloadedBytes)} / ${formatBytes(download.totalBytes)}`
      : '正在获取文件信息'
    return { state: 'downloading', label: '下载中', percent, detail }
  }
  if (model?.downloaded) {
    return { state: 'ready', label: model.loaded ? '已下载 · 已载入内存' : '已下载', percent: null, detail: '' }
  }
  if (download.status === 'error') return { state: 'error', label: '下载失败', percent: null, detail: String(download.error || '') }
  return { state: 'missing', label: '未下载', percent: null, detail: '' }
}

const describeIndex = (index, build) => {
  const status = String(build?.status || 'idle')
  if (status === 'building') {
    const total = build.chatsToIndex ?? null
    const percent = build.phase === 'indexing' && total ? percentOf(build.chatsDone, total) : null
    const parts = []
    if (total != null) parts.push(`${formatCount(build.chatsDone)} / ${formatCount(total)} 个会话`)
    if (build.chunksEmbedded) parts.push(`已处理 ${formatCount(build.chunksEmbedded)} 个片段`)
    const eta = formatEta(build.etaSeconds)
    if (eta && build.phase === 'indexing') parts.push(`剩余${eta}`)
    return {
      state: 'building',
      label: build.options?.auto ? '后台更新中' : '构建中',
      phase: BUILD_PHASES[build.phase] || '处理中',
      percent,
      detail: parts.join(' · '),
    }
  }
  const error = status === 'error' ? String(build.error || '构建失败') : status === 'busy' ? '另一个后端正在构建这个索引，稍后再试。' : ''
  if (!index?.exists) return { state: error ? 'error' : 'none', label: '未构建', error }
  if (!index.generation) return { state: 'none', label: '未完成', error, detail: '上次构建没有完成，可以继续。' }
  if (!index.modelMatches) return { state: 'outdated', label: '需要重建', error, detail: '索引是用其他模型建的，需要重新构建。' }
  return {
    state: 'ready',
    label: status === 'cancelled' ? '已就绪（上次构建已取消）' : '已就绪',
    error,
    detail: [
      `${formatCount(index.publishedChats)} 个会话`,
      `${formatCount(index.publishedChunks)} 个片段`,
      formatBytes(index.diskBytes),
      index.publishedAt ? `更新于 ${formatTime(index.publishedAt)}` : '',
    ].filter(Boolean).join(' · '),
  }
}

export const describeSemanticStatus = (status) => {
  const model = describeModel(status?.model)
  const index = describeIndex(status?.index, status?.build)
  const auto = status?.autoUpdate || {}
  const idleMinutes = Math.max(1, Math.round(Number(status?.model?.idleUnloadSeconds || 600) / 60))
  const modelReady = model.state === 'ready'
  return {
    model,
    index,
    idleMinutes,
    autoUpdateText: auto.enabled === false
      ? '自动更新已关闭。'
      : `有新消息时在后台自动更新（低优先级，最多每 ${Math.max(1, Math.round(Number(auto.minIntervalSeconds || 300) / 60))} 分钟一次）${auto.lastRunAt ? `，上次 ${formatTime(auto.lastRunAt)}` : ''}。`,
    canDownload: model.state === 'missing' || model.state === 'error',
    canBuild: modelReady && index.state !== 'building',
    canCancel: index.state === 'building',
    canDelete: Boolean(status?.index?.exists) && index.state !== 'building',
    buildLabel: index.state === 'ready' ? '立即更新' : index.state === 'outdated' ? '重新构建' : index.state === 'none' && status?.index?.exists ? '继续构建' : '开始构建',
    rebuild: index.state === 'outdated',
    polling: model.state === 'downloading' || index.state === 'building',
  }
}
