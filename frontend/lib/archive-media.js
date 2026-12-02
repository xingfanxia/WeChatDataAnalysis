// fork: the "WeChat media" option of the account archive (docs/fork/exports.md).
// The backend reports files and bytes per kind; the dialog shows the total of the selected kinds.

export const ARCHIVE_MEDIA_KINDS = Object.freeze([
  { key: 'images', label: '图片', hint: '聊天图片（含合并转发里的图片），导出时解密' },
  { key: 'videos', label: '视频', hint: '聊天视频和封面' },
  { key: 'files', label: '文件', hint: '聊天里收发的文件' },
  { key: 'moments', label: '朋友圈', hint: '本机缓存过的朋友圈图片、视频和封面' }
])

export const defaultArchiveMediaKinds = () => ARCHIVE_MEDIA_KINDS.map((kind) => kind.key)

export const archiveMediaKindTotals = (estimate, key) => {
  const bucket = estimate?.kinds?.[key] || {}
  return { files: Math.max(0, Number(bucket.files) || 0), bytes: Math.max(0, Number(bucket.bytes) || 0) }
}

export const selectedArchiveMediaTotals = (estimate, selectedKinds) => {
  const selected = new Set(Array.isArray(selectedKinds) ? selectedKinds : [])
  return ARCHIVE_MEDIA_KINDS.reduce((total, kind) => {
    if (!selected.has(kind.key)) return total
    const bucket = archiveMediaKindTotals(estimate, kind.key)
    return { files: total.files + bucket.files, bytes: total.bytes + bucket.bytes }
  }, { files: 0, bytes: 0 })
}

// Kinds to send with the export request, in canonical order; null when none is selected.
export const archiveMediaKindsForRequest = (selectedKinds) => {
  const selected = new Set(Array.isArray(selectedKinds) ? selectedKinds : [])
  const kinds = ARCHIVE_MEDIA_KINDS.map((kind) => kind.key).filter((key) => selected.has(key))
  return kinds.length ? kinds : null
}

// Media part of the "打包完成" line for a finished job ('' when the job carried no media).
export const archiveMediaResultText = (job) => {
  const written = Math.max(0, Number(job?.mediaFileCount) || 0)
  const failed = Math.max(0, Number(job?.mediaFailedCount) || 0)
  if (!written && !failed) return ''
  return failed ? `微信媒体 ${written} 个（${failed} 个读不到或无法解密，已跳过）` : `微信媒体 ${written} 个`
}
