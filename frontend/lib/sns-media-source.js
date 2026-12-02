const firstString = (...values) => {
  for (const value of values) {
    const text = String(value ?? '').trim()
    if (text) return text
  }
  return ''
}

const canonicalUrl = (value) => {
  const raw = String(value ?? '').trim()
  if (!raw) return ''
  try {
    const parsed = new URL(raw)
    parsed.protocol = parsed.protocol.toLowerCase()
    parsed.hostname = parsed.hostname.toLowerCase()
    return parsed.toString()
  } catch {
    return raw
  }
}

export const getSnsOriginalImageSource = (media) => {
  const value = media && typeof media === 'object' ? media : {}
  const attrs = value.urlAttrs && typeof value.urlAttrs === 'object' ? value.urlAttrs : {}
  return {
    kind: 'origin',
    url: firstString(
      value.url,
      value.originUrl,
      value.originalUrl,
      value.origin_url,
      value.original_url,
    ),
    token: firstString(value.token, value.urlToken, value.url_token, attrs.token),
    key: firstString(value.key, attrs.key),
  }
}

export const getSnsThumbnailImageSource = (media) => {
  const value = media && typeof media === 'object' ? media : {}
  const attrs = value.thumbAttrs && typeof value.thumbAttrs === 'object' ? value.thumbAttrs : {}
  const isVideo = Number(value.type || 0) === 6
  return {
    kind: 'thumbnail',
    url: firstString(value.thumb, value.thumbUrl, value.thumb_url),
    token: firstString(
      value.thumbToken,
      value.thumbUrlToken,
      value.thumb_url_token,
      attrs.token,
    ),
    // WeChat video covers share the explicit videoKey with the video body.
    // thumbAttrs.key is commonly "0" and is not a usable decryption key.
    key: isVideo
      ? firstString(value.videoKey, value.thumbKey, value.thumb_key, attrs.key)
      : firstString(value.thumbKey, value.thumb_key, attrs.key),
  }
}

export const selectSnsImageSource = (media, rawUrl = '', { preferFull = false } = {}) => {
  const value = media && typeof media === 'object' ? media : {}
  const isVideo = Number(value.type || 0) === 6
  const origin = getSnsOriginalImageSource(value)
  const thumbnail = getSnsThumbnailImageSource(value)

  // A video download URL is never a valid image cover. Missing covers render a
  // placeholder and the video endpoint remains responsible for the body bytes.
  if (isVideo && !thumbnail.url) {
    return { kind: 'placeholder', url: '', token: '', key: '', variant: '' }
  }
  if (isVideo) {
    return { ...thumbnail, variant: '' }
  }

  if (preferFull && origin.url) {
    return { ...origin, variant: 'full' }
  }

  const requested = canonicalUrl(rawUrl)
  if (thumbnail.url && requested && requested === canonicalUrl(thumbnail.url)) {
    return { ...thumbnail, variant: '' }
  }
  if (origin.url && requested && requested === canonicalUrl(origin.url)) {
    return { ...origin, variant: preferFull ? 'full' : '' }
  }
  if (thumbnail.url && !requested) {
    return { ...thumbnail, variant: '' }
  }
  if (origin.url) {
    return { ...origin, variant: preferFull ? 'full' : '' }
  }
  if (thumbnail.url) {
    return { ...thumbnail, variant: '' }
  }
  return { kind: 'placeholder', url: '', token: '', key: '', variant: '' }
}

// A live photo's clip URL carries its own `token=`. The still image's token
// belongs to a different file and would replace it, so it is only a fallback
// for a clip URL without one.
export const getSnsLivePhotoSource = (media) => {
  const value = media && typeof media === 'object' ? media : {}
  const live = value.livePhoto && typeof value.livePhoto === 'object' ? value.livePhoto : {}
  const url = String(live.url ?? '').trim()
  const attrs = value.urlAttrs && typeof value.urlAttrs === 'object' ? value.urlAttrs : {}
  const ownToken = /[?&]token=/i.test(url)
  return {
    url,
    token: firstString(live.token, ownToken ? '' : firstString(value.token, attrs.token)),
    key: firstString(live.key, value.videoKey),
  }
}

// Sticker emojis in Moments comments go through the chat emoji endpoint: local
// caches by md5 first, then the CDN URL (AES-decrypted when a key is given).
export const buildSnsCommentEmojiSrc = (apiBase, account, emoji) => {
  const value = emoji && typeof emoji === 'object' ? emoji : {}
  const md5 = firstString(value.md5, value.externMd5)
  const acc = String(account ?? '').trim()
  if (!md5 || !acc) return ''
  const params = new URLSearchParams()
  params.set('account', acc)
  params.set('md5', md5)
  const remote = firstString(value.url, value.externUrl, value.encryptUrl)
  if (remote) params.set('emoji_url', remote)
  const aesKey = String(value.aesKey ?? '').trim()
  if (aesKey) params.set('aes_key', aesKey)
  return `${String(apiBase ?? '')}/chat/media/emoji?${params.toString()}`
}

// Moments CDN hosts the backend fetches and decrypts (mirrors
// `sns_media.is_allowed_sns_media_host`). `.c2c.wechat.com` and
// `.hk.wechat.com` serve accounts registered outside mainland China.
const SNS_CDN_HOST_SUFFIXES = ['.qpic.cn', '.qlogo.cn', '.tc.qq.com', '.video.qq.com', '.c2c.wechat.com', '.hk.wechat.com']

export const isSnsCdnHost = (host) => {
  const h = String(host ?? '').trim().toLowerCase()
  return !!h && SNS_CDN_HOST_SUFFIXES.some((suffix) => h.endsWith(suffix))
}

// These hosts carry video bodies as well as encrypted covers; only cover
// (thumbnail) requests belong to the image endpoint.
export const isSnsVideoCdnHost = (host) => {
  const h = String(host ?? '').trim().toLowerCase()
  return h.endsWith('.video.qq.com') || h === 'snsvideo.c2c.wechat.com'
}
