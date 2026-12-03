// The chat-export HTML viewer (src/wechat_decrypt_tool/standalone_export/chat_runtime.py) lists a forwarded
// history as the chat window does: run the real viewer script over the window's shared fixture
// (tests/fixtures/chat_history_projection.json, `public` = what ChatHistoryFloatingWindows.vue shows per row),
// open each record from an export card and compare the rows of the dialog. Cases where happy-dom's XML parsing
// differs from Chromium's are skipped here, as in chat-history-projection.test.js.
import { beforeAll, describe, expect, it } from 'vitest'
import fixtures from '../../tests/fixtures/chat_history_projection.json'
import runtimeSource from '../../src/wechat_decrypt_tool/standalone_export/chat_runtime.py?raw'

const viewerScript = () => {
  const match = runtimeSource.match(/CHAT_RUNTIME_JS = r"""([\s\S]*?)"""/)
  if (!match) throw new Error('viewer script not found')
  return match[1]
}

const b64 = (text) => Buffer.from(String(text), 'utf8').toString('base64')
const text = (root, selector) => String(root.querySelector(selector)?.textContent || '')

// One dialog row as the comparison sees it, in the shape of the fixture's `public`.
const shownRow = (row) => {
  const renderType = row.getAttribute('data-wcef-render-type')
  const out = { renderType: renderType === 'quote' ? 'text' : renderType, time: '' }
  const meta = row.querySelectorAll('.wcef-rec-meta > span')
  out.time = String(meta[1]?.textContent || '')
  const sender = String(meta[0]?.textContent || '')
  if (sender) out.sender = sender
  const body = row.querySelector('.wcef-rec-body')
  if (renderType === 'file') {
    out.title = text(body, '.wcef-rec-title')
    if (body.querySelector('.wcef-rec-size')) out.size = text(body, '.wcef-rec-size')
  } else if (renderType === 'chatHistory' || renderType === 'link') {
    out.title = text(body, '.wcef-rec-title')
    out.text = text(body, '.wcef-rec-text')
  } else if (['image', 'emoji', 'video'].includes(renderType)) {
    out.text = text(body, '.wcef-media-missing').replace(/ 未导出$/, '')  // no media in this test page
    if (body.querySelector('.wcef-rec-length')) out.length = text(body, '.wcef-rec-length')
  } else if (renderType === 'voice') {
    const m = body.textContent.match(/^(\[语音\])(?: (\d+)")?$/)
    out.text = m ? m[1] : body.textContent
    if (m && m[2]) out.seconds = Number(m[2])
  } else {
    out.text = body.textContent
  }
  return out
}

beforeAll(() => {
  document.body.innerHTML = '<div id="wceMessageList"></div>'
  new Function(viewerScript())()  // eslint-disable-line no-new-func
})

const openRecord = (record) => {
  document.querySelector('.wcef-modal-backdrop')?.remove()
  const card = document.createElement('div')
  card.setAttribute('data-wce-chat-history', '1')
  card.setAttribute('data-title', 'card')
  card.setAttribute('data-record-item-b64', b64(record))
  document.getElementById('wceMessageList').appendChild(card)
  card.click()
  card.remove()
  return Array.from(document.querySelectorAll('.wcef-modal .wcef-rec'))
}

describe('export viewer lists forwarded histories as the chat window does', () => {
  for (const fixture of fixtures.cases) {
    const run = fixture.happy_dom_differs ? it.skip : it
    run(fixture.name, () => {
      const rows = openRecord(fixture.record)
      expect(rows.length).toBe(fixture.count)
      expect(rows.map(shownRow)).toEqual(fixture.public)
    })
  }

  it('opens a nested history from its own record', () => {
    const record = '<recordinfo><datalist count="1"><dataitem datatype="17"><sourcename>Bob</sourcename>'
      + '<datatitle>inner</datatitle><datadesc>Carol: hi</datadesc><recordxml><recordinfo><datalist count="2">'
      + '<dataitem datatype="1"><sourcename>Carol</sourcename><datadesc>hi</datadesc></dataitem>'
      + '<dataitem datatype="8"><sourcename>Dan</sourcename><datatitle>a.pdf</datatitle><datasize>2048</datasize></dataitem>'
      + '</datalist></recordinfo></recordxml></dataitem></datalist></recordinfo>'
    const [row] = openRecord(record)
    expect(shownRow(row)).toEqual({ renderType: 'chatHistory', time: '', sender: 'Bob', title: 'inner', text: 'Carol: hi' })
    row.querySelector('.wcef-rec-nested').click()
    const nested = Array.from(document.querySelectorAll('.wcef-modal .wcef-rec')).map(shownRow)
    expect(nested).toEqual([
      { renderType: 'text', time: '', sender: 'Carol', text: 'hi' },
      { renderType: 'file', time: '', sender: 'Dan', title: 'a.pdf', size: '2.00 KB' },
    ])
  })
})
