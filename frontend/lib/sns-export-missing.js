// fork: the Moments export reports its missing media by kind (`mediaMissingByKind`,
// docs/fork/exports.md "朋友圈缺失媒体"); the export panel shows that breakdown next to the total.

export const SNS_MISSING_MEDIA_KINDS = Object.freeze([
  { key: 'image', label: '图片' },
  { key: 'video', label: '视频' },
  { key: 'videoPoster', label: '视频封面' },
  { key: 'livePhotoVideo', label: '实况' },
  { key: 'commentImage', label: '评论图片' },
  { key: 'linkThumb', label: '卡片缩略图' },
  { key: 'cover', label: '朋友圈封面' }
])

const count = (value) => Math.max(0, Math.trunc(Number(value) || 0))

// '图片 1、视频 2'; kinds with 0 are left out, '' when there is nothing to break down.
export const snsMissingMediaDetail = (byKind) => {
  const counts = byKind && typeof byKind === 'object' ? byKind : {}
  const known = new Set(SNS_MISSING_MEDIA_KINDS.map((kind) => kind.key))
  const parts = SNS_MISSING_MEDIA_KINDS
    .filter((kind) => count(counts[kind.key]) > 0)
    .map((kind) => `${kind.label} ${count(counts[kind.key])}`)
  // A kind this page does not know yet still adds up to the total.
  const other = Object.keys(counts).filter((key) => !known.has(key)).reduce((sum, key) => sum + count(counts[key]), 0)
  if (other > 0) parts.push(`其他 ${other}`)
  return parts.join('、')
}
