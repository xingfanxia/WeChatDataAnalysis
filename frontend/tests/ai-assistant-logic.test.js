import { describe, expect, it } from 'vitest'

import { applyChatEvent } from '~/composables/ai/chatEvents'
import { chatLocation, citationOrder, indexCitations, stripOpenTag } from '~/composables/ai/citations'
import { parseInline, parseMarkdown } from '~/composables/ai/markdown'
import { createSseParser } from '~/composables/ai/sse'
import { createAiApi } from '~/composables/ai/useAiApi'

const REF_A = '[[msg:wxid_fake_a|message_0:Msg_x:1]]'
const REF_B = '[[msg:room_fake@chatroom|message_1:Msg_y:22]]'

describe('sse parser', () => {
  it('handles events split across arbitrary chunks', () => {
    const events = []
    const parser = createSseParser((event) => events.push(event))
    const body = 'event: text\ndata: {"type":"text","delta":"你好"}\n\n: keep-alive\n\nevent: done\r\ndata: {"type":"done","status":"ok"}\r\n\r\n'
    for (let i = 0; i < body.length; i += 3) parser.feed(body.slice(i, i + 3))
    parser.end()
    expect(events).toEqual([{ type: 'text', delta: '你好' }, { type: 'done', status: 'ok' }])
  })

  it('ignores malformed data', () => {
    const events = []
    const parser = createSseParser((event) => events.push(event))
    parser.feed('data: not json\n\ndata: {"type":"final","answer":"x"}\n\n')
    expect(events).toEqual([{ type: 'final', answer: 'x' }])
  })
})

describe('markdown', () => {
  it('turns citation tags into cite nodes and keeps text safe', () => {
    const nodes = parseInline(`会面在周六${REF_A}，<b>别忘了</b>`)
    expect(nodes).toEqual([
      { type: 'text', text: '会面在周六' },
      { type: 'cite', session: 'wxid_fake_a', id: 'message_0:Msg_x:1' },
      { type: 'text', text: '，<b>别忘了</b>' }
    ])
  })

  it('keeps citation tags and escaped pipes inside table cells', () => {
    const [table] = parseMarkdown([
      '| 谁 | 说了什么 |',
      '| --- | --- |',
      '| A | 下周六' + REF_A + ' |',
      '| B | 借车' + REF_A.replace('|', '\\|') + ' |',
      '| C | 甲 \\| 乙 |'
    ].join('\n'))
    expect(table.type).toBe('table')
    expect(table.rows.map((row) => row.length)).toEqual([2, 2, 2])
    expect(table.rows[0][1].at(-1).type).toBe('cite')
    expect(table.rows[1][1].at(-1)).toEqual(table.rows[0][1].at(-1))
    expect(table.rows[2][1]).toEqual([{ type: 'text', text: '甲 | 乙' }])
  })

  it('parses headings, lists with nesting, code, tables and quotes', () => {
    const blocks = parseMarkdown([
      '### 结论',
      '',
      '- **搬家**：下周六' + REF_A,
      '  - 需要借车',
      '- 地址见 `xx路`',
      '',
      '1. 第一',
      '2. 第二',
      '',
      '> 引用一句',
      '',
      '| 谁 | 说了什么 |',
      '| --- | --- |',
      '| A | 好的 |',
      '',
      '```',
      'raw <tag>',
      '```'
    ].join('\n'))
    expect(blocks.map((b) => b.type)).toEqual(['heading', 'list', 'list', 'quote', 'table', 'code'])
    expect(blocks[1].items[0].children[0]).toEqual({ type: 'strong', children: [{ type: 'text', text: '搬家' }] })
    expect(blocks[1].items[0].sublist.items).toHaveLength(1)
    expect(blocks[2].ordered).toBe(true)
    expect(blocks[4].rows[0][1]).toEqual([{ type: 'text', text: '好的' }])
    expect(blocks[5].text).toBe('raw <tag>')
  })

  it('keeps soft line breaks inside a paragraph', () => {
    const [paragraph] = parseMarkdown('第一行\n第二行')
    expect(paragraph.children).toEqual([{ type: 'text', text: '第一行' }, { type: 'break' }, { type: 'text', text: '第二行' }])
  })

  it('only links http(s) URLs', () => {
    expect(parseInline('[x](javascript:alert(1))')).toEqual([{ type: 'text', text: '[x](javascript:alert(1))' }])
    expect(parseInline('[官网](https://example.com)')[0].type).toBe('link')
  })
})

describe('citations', () => {
  it('numbers by first use, like the backend', () => {
    const order = citationOrder(`a${REF_B} b${REF_A} c${REF_B}`)
    expect([...order.values()]).toEqual([1, 2])
    expect(order.get('room_fake@chatroom|message_1:Msg_y:22')).toBe(1)
  })

  it('hides a tag that is still being streamed', () => {
    expect(stripOpenTag('答案[[msg:wxid_fake_a|mess')).toBe('答案')
    expect(stripOpenTag(`答案${REF_A}`)).toBe(`答案${REF_A}`)
  })

  it('builds the chat route for a citation', () => {
    expect(chatLocation('room_fake@chatroom', 'message_1:Msg_y:22')).toEqual({
      path: '/chat/room_fake%40chatroom',
      query: { msg: 'message_1:Msg_y:22' }
    })
    expect(indexCitations([{ session: 's', id: 'i', index: 3 }]).get('s|i').index).toBe(3)
  })
})

describe('chat event reducer', () => {
  it('builds the pending answer from a stream', () => {
    const pending = { content: '', activity: [], citations: [], meta: {}, error: '', statusText: '' }
    const events = [
      { type: 'text', delta: '我先查一下' },
      { type: 'note', text: '我先查一下' },
      { type: 'tool_start', id: 't1', name: 'wechat_search_messages', label: '搜索聊天记录', detail: '“搬家”' },
      { type: 'tool_end', id: 't1', name: 'wechat_search_messages', label: '搜索聊天记录', detail: '“搬家”', ok: true, refs: 4 },
      { type: 'text', delta: `下周六${REF_A}` },
      { type: 'citations', items: [{ index: 1, session: 'wxid_fake_a', id: 'message_0:Msg_x:1' }], dropped: 1 },
      { type: 'final', answer: `下周六${REF_A}。` }
    ]
    events.forEach((event) => applyChatEvent(pending, event))
    expect(pending.content).toBe(`下周六${REF_A}。`)
    expect(pending.activity.map((a) => a.kind)).toEqual(['note', 'tool'])
    expect(pending.activity[1]).toMatchObject({ running: false, ok: true, refs: 4 })
    expect(pending.citations).toHaveLength(1)
    expect(pending.meta.dropped_citations).toBe(1)
  })
})

describe('api client', () => {
  it('streams chat events from a fetch body and surfaces errors', async () => {
    const encoder = new TextEncoder()
    const chunks = ['event: meta\ndata: {"type":"meta","run_id":"r1"}\n\nevent: te', 'xt\ndata: {"type":"text","delta":"好"}\n\n']
    const fakeFetch = async (url, init) => {
      if (url.endsWith('/ai/chat')) {
        expect(JSON.parse(init.body).question).toBe('q')
        return new Response(new ReadableStream({
          start(controller) {
            chunks.forEach((chunk) => controller.enqueue(encoder.encode(chunk)))
            controller.close()
          }
        }), { status: 200, headers: { 'content-type': 'text/event-stream' } })
      }
      return new Response(JSON.stringify({ detail: '还没有配置 AI 服务商' }), { status: 400 })
    }
    const api = createAiApi('http://127.0.0.1:1/api/', fakeFetch)
    const events = []
    await api.streamChat({ question: 'q' }, { onEvent: (event) => events.push(event) })
    expect(events.map((e) => e.type)).toEqual(['meta', 'text'])
    await expect(api.status()).rejects.toThrow('还没有配置 AI 服务商')
  })
})

describe('file text opt-in', () => {
  it('sends a boolean to the local settings route', async () => {
    const seen = []
    const fakeFetch = async (url, init) => {
      seen.push([url, init?.method, init?.body])
      return new Response(JSON.stringify({ settings: { share_file_text: JSON.parse(init.body).enabled } }), { status: 200 })
    }
    const api = createAiApi('http://127.0.0.1:1/api/', fakeFetch)
    const on = await api.setShareFileText(true)
    const off = await api.setShareFileText(0)
    expect(seen.map(([url, method]) => [url.replace('http://127.0.0.1:1/api', ''), method])).toEqual([
      ['/ai/settings/share-file-text', 'PUT'],
      ['/ai/settings/share-file-text', 'PUT']
    ])
    expect([on.settings.share_file_text, off.settings.share_file_text]).toEqual([true, false])
  })
})
