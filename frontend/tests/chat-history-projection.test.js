// The chat window's forwarded-history list and the backend's projection of it
// (src/wechat_decrypt_tool/agent_api/render.py `window_record` / `window_presentation`) run over the same
// fixtures: tests/fixtures/chat_history_projection.json (backend halves: tests/test_agent_seventh_review.py,
// tests/test_agent_eighth_review.py). Two levels are compared:
// - `items`: what parseChatHistoryRecord returns;
// - `public`: what ChatHistoryFloatingWindows.vue shows for each row, built here from the window's own
//   payload code (buildChatHistoryWindowPayload with the real record normaliser) and the template's choices
//   (./chat-history-shown-row.js).
// happy-dom's XML parsing differs from Chromium's in some cases (marked `happy_dom_differs`); those are
// skipped here and were checked in headless Chromium (see the fixture file's note).
import { afterAll, beforeAll, describe, expect, it } from 'vitest'
import {
  buildChatHistoryWindowPayload,
  createChatHistoryRecordNormalizer,
  parseChatHistoryRecord
} from '../lib/chat/chat-history'
import fixtures from '../../tests/fixtures/chat_history_projection.json'
import { shownRow } from './chat-history-shown-row'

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
