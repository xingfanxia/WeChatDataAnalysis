// Small Markdown subset -> AST for assistant answers. No HTML is ever produced
// from model text: AiMarkdown renders the AST with Vue, and citation tags become
// `cite` nodes rendered as chips.
//
// Blocks: paragraphs (soft line breaks kept), #-headings, -/1. lists with one
// nested level, > quotes, ``` code fences, --- rules, | tables |.
// Inlines: `code`, **strong**, *em*, [text](http link), [[msg:session|id]].

import { MESSAGE_REF_PATTERN } from './citations'

const INLINE_PATTERN = new RegExp(
  [
    MESSAGE_REF_PATTERN.source, // 1 session, 2 id
    '`([^`\\n]+)`', // 3 code
    '\\*\\*([^*\\n][\\s\\S]*?)\\*\\*', // 4 strong
    '(?<![\\w*])\\*([^*\\s][^*\\n]*?)\\*(?![\\w*])', // 5 em
    '\\[([^\\]\\n]+)\\]\\((https?:\\/\\/[^\\s)]+)\\)' // 6 label, 7 url
  ].join('|'),
  'g'
)

export const parseInline = (text) => {
  const nodes = []
  const source = String(text || '')
  let last = 0
  for (const match of source.matchAll(INLINE_PATTERN)) {
    if (match.index > last) nodes.push({ type: 'text', text: source.slice(last, match.index) })
    if (match[1]) nodes.push({ type: 'cite', session: match[1], id: match[2] })
    else if (match[3]) nodes.push({ type: 'code', text: match[3] })
    else if (match[4]) nodes.push({ type: 'strong', children: parseInline(match[4]) })
    else if (match[5]) nodes.push({ type: 'em', children: parseInline(match[5]) })
    else if (match[6]) nodes.push({ type: 'link', href: match[7], children: parseInline(match[6]) })
    last = match.index + match[0].length
  }
  if (last < source.length) nodes.push({ type: 'text', text: source.slice(last) })
  return nodes
}

const LIST_ITEM = /^(\s*)([-*+]|\d+[.)])\s+(.*)$/
const HEADING = /^(#{1,4})\s+(.*)$/
const FENCE = /^\s*```/
const RULE = /^\s*(-{3,}|\*{3,}|_{3,})\s*$/
const TABLE_SEPARATOR = /^\s*\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)*\|?\s*$/

// Cells split on `|`, except an escaped `\|` and the separator inside a [[msg:session|id]] tag.
const splitRow = (line) => {
  const body = line.trim().replace(/^\|/, '').replace(/(?<!\\)\|$/, '')
  const cells = []
  let current = ''
  for (let i = 0; i < body.length; i += 1) {
    const tagEnd = body.startsWith('[[', i) ? body.indexOf(']]', i) : -1
    if (tagEnd !== -1) {
      current += body.slice(i, tagEnd + 2).replace(/\\\|/g, '|')
      i = tagEnd + 1
    } else if (body[i] === '\\' && body[i + 1] === '|') {
      current += '|'
      i += 1
    } else if (body[i] === '|') {
      cells.push(current.trim())
      current = ''
    } else {
      current += body[i]
    }
  }
  cells.push(current.trim())
  return cells
}

export const parseMarkdown = (input) => {
  const lines = String(input || '').replace(/\r\n?/g, '\n').split('\n')
  const blocks = []
  let index = 0

  const isBlockStart = (line) =>
    FENCE.test(line) || HEADING.test(line) || LIST_ITEM.test(line) || /^\s*>/.test(line) || RULE.test(line)

  while (index < lines.length) {
    const line = lines[index]
    if (!line.trim()) {
      index += 1
      continue
    }
    if (FENCE.test(line)) {
      const code = []
      index += 1
      while (index < lines.length && !FENCE.test(lines[index])) {
        code.push(lines[index])
        index += 1
      }
      index += 1
      blocks.push({ type: 'code', text: code.join('\n') })
      continue
    }
    const heading = line.match(HEADING)
    if (heading) {
      blocks.push({ type: 'heading', level: heading[1].length, children: parseInline(heading[2]) })
      index += 1
      continue
    }
    if (RULE.test(line)) {
      blocks.push({ type: 'rule' })
      index += 1
      continue
    }
    if (/^\s*\|/.test(line) && index + 1 < lines.length && TABLE_SEPARATOR.test(lines[index + 1])) {
      const header = splitRow(line).map(parseInline)
      const rows = []
      index += 2
      while (index < lines.length && /^\s*\|/.test(lines[index])) {
        rows.push(splitRow(lines[index]).map(parseInline))
        index += 1
      }
      blocks.push({ type: 'table', header, rows })
      continue
    }
    if (/^\s*>/.test(line)) {
      const quoted = []
      while (index < lines.length && /^\s*>/.test(lines[index])) {
        quoted.push(lines[index].replace(/^\s*>\s?/, ''))
        index += 1
      }
      blocks.push({ type: 'quote', children: parseMarkdown(quoted.join('\n')) })
      continue
    }
    const item = line.match(LIST_ITEM)
    if (item) {
      const ordered = /\d/.test(item[2])
      const baseIndent = item[1].length
      const list = { type: 'list', ordered, start: ordered ? Number.parseInt(item[2], 10) || 1 : 1, items: [] }
      while (index < lines.length) {
        const current = lines[index]
        const match = current.match(LIST_ITEM)
        if (match && match[1].length <= baseIndent + 1) {
          list.items.push({ children: parseInline(match[3]), sublist: null })
          index += 1
          continue
        }
        if (match && match[1].length > baseIndent + 1 && list.items.length) {
          const parent = list.items[list.items.length - 1]
          if (!parent.sublist) parent.sublist = { type: 'list', ordered: /\d/.test(match[2]), start: 1, items: [] }
          parent.sublist.items.push({ children: parseInline(match[3]), sublist: null })
          index += 1
          continue
        }
        if (current.trim() && /^\s{2,}\S/.test(current) && list.items.length) {
          // Continuation line of the previous item.
          const parent = list.items[list.items.length - 1]
          parent.children.push({ type: 'break' }, ...parseInline(current.trim()))
          index += 1
          continue
        }
        break
      }
      blocks.push(list)
      continue
    }
    const paragraph = []
    while (index < lines.length && lines[index].trim() && !(paragraph.length && isBlockStart(lines[index]))) {
      paragraph.push(lines[index].trim())
      index += 1
    }
    const children = []
    paragraph.forEach((text, position) => {
      if (position) children.push({ type: 'break' })
      children.push(...parseInline(text))
    })
    blocks.push({ type: 'paragraph', children })
  }
  return blocks
}
