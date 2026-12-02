import { describe, expect, it } from 'vitest'
import {
  ARCHIVE_MEDIA_KINDS,
  archiveMediaKindTotals,
  archiveMediaKindsForRequest,
  archiveMediaResultText,
  defaultArchiveMediaKinds,
  selectedArchiveMediaTotals
} from '~/lib/archive-media'

const estimate = {
  available: true,
  kinds: {
    images: { files: 10, bytes: 1000 },
    videos: { files: 2, bytes: 50000 },
    files: { files: 3, bytes: 700 },
    moments: { files: 4, bytes: 90 }
  }
}

describe('archive media option', () => {
  it('matches the kinds the backend accepts', () => {
    expect(ARCHIVE_MEDIA_KINDS.map((kind) => kind.key)).toEqual(['images', 'videos', 'files', 'moments'])
    expect(defaultArchiveMediaKinds()).toEqual(['images', 'videos', 'files', 'moments'])
  })

  it('adds up only the selected kinds', () => {
    expect(selectedArchiveMediaTotals(estimate, ['images', 'files'])).toEqual({ files: 13, bytes: 1700 })
    expect(selectedArchiveMediaTotals(estimate, [])).toEqual({ files: 0, bytes: 0 })
    expect(selectedArchiveMediaTotals(null, ['videos'])).toEqual({ files: 0, bytes: 0 })
    expect(archiveMediaKindTotals({ kinds: { videos: { files: 'x', bytes: -5 } } }, 'videos')).toEqual({ files: 0, bytes: 0 })
  })

  it('sends kinds in canonical order and nothing when none is ticked', () => {
    expect(archiveMediaKindsForRequest(['moments', 'images', 'bogus'])).toEqual(['images', 'moments'])
    expect(archiveMediaKindsForRequest([])).toBeNull()
  })

  it('reports written and skipped media of a finished job', () => {
    expect(archiveMediaResultText({ mediaFileCount: 12, mediaFailedCount: 0 })).toBe('微信媒体 12 个')
    expect(archiveMediaResultText({ mediaFileCount: 12, mediaFailedCount: 2 })).toContain('2 个读不到或无法解密')
    expect(archiveMediaResultText({})).toBe('')
  })
})
