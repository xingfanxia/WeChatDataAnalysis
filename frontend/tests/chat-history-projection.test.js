// The chat window's forwarded-history list and the backend's projection of it
// (src/wechat_decrypt_tool/agent_api/render.py `window_items`) run over the same fixtures:
// tests/fixtures/chat_history_projection.json (the backend half is tests/test_agent_seventh_review.py).
// happy-dom's XML parsing differs from Chromium's in two cases (marked `happy_dom_differs`); those are
// skipped here and were checked in headless Chromium (see the fixture file's note).
import { afterAll, beforeAll, describe, expect, it } from 'vitest'
import { parseChatHistoryRecord } from '../lib/chat/chat-history'
import fixtures from '../../tests/fixtures/chat_history_projection.json'

let originalClient
beforeAll(() => {
  originalClient = process.client
  process.client = true
})
afterAll(() => {
  process.client = originalClient
})

describe('chat history projection fixtures', () => {
  for (const fixture of fixtures.cases) {
    const run = fixture.happy_dom_differs ? it.skip : it
    run(fixture.name, () => {
      const { items } = parseChatHistoryRecord(fixture.record)
      expect(items.length).toBe(fixture.count)
      const projected = items.map((item) => Object.fromEntries(fixtures.fields.map((field) => [field, item[field]])))
      expect(projected).toEqual(fixture.items)
    })
  }
})
