// The chat window's forwarded-history list and the backend's projection of it
// (src/wechat_decrypt_tool/agent_api/render.py `window_record` / `window_presentation`) run over the same
// fixtures: tests/fixtures/chat_history_projection.json (backend halves: tests/test_agent_seventh_review.py,
// tests/test_agent_eighth_review.py). Two levels are compared:
// - `items`: what parseChatHistoryRecord returns;
// - `public`: what ChatHistoryFloatingWindows.vue shows for each row, built here from the window's own
//   payload code (buildChatHistoryWindowPayload with the real record normaliser) and the template's choices.
// happy-dom's XML parsing differs from Chromium's in two cases (marked `happy_dom_differs`); those are
// skipped here and were checked in headless Chromium (see the fixture file's note).
import { afterAll, beforeAll, describe, expect, it } from 'vitest'
import {
  buildChatHistoryWindowPayload,
  createChatHistoryRecordNormalizer,
  formatChatHistoryVideoDuration,
  getChatHistoryPreviewLines,
  parseChatHistoryRecord
} from '../lib/chat/chat-history'
import { getVoiceDurationInSeconds } from '../lib/chat/formatters'
import fixtures from '../../tests/fixtures/chat_history_projection.json'

let originalClient
beforeAll(() => {
  originalClient = process.client
  process.client = true
})
afterAll(() => {
  process.client = originalClient
})

const normalize = createChatHistoryRecordNormalizer({
  apiBase: '/api',
  getSelectedAccount: () => 'wxid_fixture',
  getSelectedContact: () => ({ username: 'fixture@chatroom' })
})

// ChatHistoryFloatingWindows.vue, one row: the sender line (group histories only), the time, then the branch
// for the row's renderType. Media rows show the media itself, so only their placeholder is kept here.
const MEDIA = { image: '[图片]', emoji: '[表情]', video: '[视频]', voice: '[语音]' }
const shownRow = (info, rec) => {
  const out = { renderType: rec.renderType === 'quote' ? 'text' : rec.renderType, time: String(rec.fullTime || rec.sourcetime || '') }
  const sender = rec.senderDisplayName || rec.sourcename
  if (info?.isChatRoom && sender) out.sender = sender
  if (rec.renderType === 'chatHistory') {
    out.title = rec.title || '聊天记录'
    out.text = getChatHistoryPreviewLines(rec).join('\n')
  } else if (rec.renderType === 'link') {
    out.title = rec.title || rec.content || rec.url || '链接'
    out.text = rec.content
  } else if (MEDIA[rec.renderType]) {
    out.text = MEDIA[rec.renderType]
    // The lengths exactly as the window prints them (MessageContent.vue: getVoiceDurationInSeconds(voiceDuration)";
    // ChatHistoryFloatingWindows.vue: v-if videoDuration, formatChatHistoryVideoDuration(videoDuration)).
    // The backend leaves out 0" and 0:00, which say nothing.
    if (rec.renderType === 'voice') {
      const seconds = getVoiceDurationInSeconds(rec.voiceDuration)
      if (seconds > 0) out.seconds = seconds
    } else if (rec.renderType === 'video' && rec.videoDuration) {
      const length = formatChatHistoryVideoDuration(rec.videoDuration)
      if (length !== '0:00') out.length = length
    }
  } else {
    out.text = rec.content
  }
  return out
}

describe('chat history projection fixtures', () => {
  for (const fixture of fixtures.cases) {
    const run = fixture.happy_dom_differs ? it.skip : it
    run(fixture.name, () => {
      const { items } = parseChatHistoryRecord(fixture.record)
      expect(items.length).toBe(fixture.count)
      const projected = items.map((item) => Object.fromEntries(fixtures.fields.map((field) => [field, item[field]])))
      expect(projected).toEqual(fixture.items)

      const { info0, records0 } = buildChatHistoryWindowPayload({ recordItem: fixture.record }, normalize)
      expect(records0.map((rec) => shownRow(info0, rec))).toEqual(fixture.public)
    })
  }
})
