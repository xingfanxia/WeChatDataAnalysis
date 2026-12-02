import { describe, expect, it } from 'vitest'
import { SNS_MISSING_MEDIA_KINDS, snsMissingMediaDetail } from '~/lib/sns-export-missing'

describe('Moments export missing-media breakdown', () => {
  it('names every kind the backend counts', () => {
    expect(SNS_MISSING_MEDIA_KINDS.map((kind) => kind.key)).toEqual([
      'image', 'video', 'videoPoster', 'livePhotoVideo', 'commentImage', 'linkThumb', 'cover'
    ])
  })

  it('lists the non-zero kinds in a fixed order', () => {
    expect(snsMissingMediaDetail({ video: 2, image: 1, cover: 0 })).toBe('图片 1、视频 2')
    expect(snsMissingMediaDetail({ linkThumb: 3, videoPoster: 1, livePhotoVideo: 1, commentImage: 2 }))
      .toBe('视频封面 1、实况 1、评论图片 2、卡片缩略图 3')
  })

  it('is empty without a breakdown', () => {
    expect(snsMissingMediaDetail(undefined)).toBe('')
    expect(snsMissingMediaDetail({})).toBe('')
    expect(snsMissingMediaDetail({ image: 0, video: '0' })).toBe('')
  })

  it('keeps unknown kinds in the sum', () => {
    expect(snsMissingMediaDetail({ image: 1, sticker: 2, other: 'x' })).toBe('图片 1、其他 2')
  })
})
