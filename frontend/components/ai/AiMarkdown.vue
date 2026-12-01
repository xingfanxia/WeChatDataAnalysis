<script>
import { computed, defineComponent, h } from 'vue'

import { citationKey, citationOrder, indexCitations, stripOpenTag } from '~/composables/ai/citations'
import { parseMarkdown } from '~/composables/ai/markdown'
import AiCitationChip from './AiCitationChip.vue'

// Renders assistant Markdown from an AST (never v-html), turning
// [[msg:session|id]] tags into numbered citation chips.
export default defineComponent({
  name: 'AiMarkdown',
  props: {
    text: { type: String, default: '' },
    citations: { type: Array, default: () => [] },
    streaming: Boolean
  },
  setup(props) {
    const source = computed(() => (props.streaming ? stripOpenTag(props.text) : props.text))
    const blocks = computed(() => parseMarkdown(source.value))
    const order = computed(() => citationOrder(source.value))
    const known = computed(() => indexCitations(props.citations))

    const inline = (nodes) => nodes.map((node, i) => {
      switch (node.type) {
        case 'text':
          return node.text
        case 'break':
          return h('br', { key: `br-${i}` })
        case 'code':
          return h('code', { key: i, class: 'ai-md-code' }, node.text)
        case 'strong':
          return h('strong', { key: i }, inline(node.children))
        case 'em':
          return h('em', { key: i }, inline(node.children))
        case 'link':
          return h('a', { key: i, href: node.href, target: '_blank', rel: 'noopener noreferrer' }, inline(node.children))
        case 'cite': {
          const key = citationKey(node.session, node.id)
          const meta = known.value.get(key)
          return h(AiCitationChip, {
            key: `cite-${i}`,
            session: node.session,
            messageId: node.id,
            index: meta?.index || order.value.get(key) || 0,
            snippet: meta?.snippet || ''
          })
        }
        default:
          return null
      }
    })

    const list = (block, key) => h(
      block.ordered ? 'ol' : 'ul',
      { key, start: block.ordered && block.start !== 1 ? block.start : undefined },
      block.items.map((item, i) => h('li', { key: i }, [
        ...inline(item.children),
        item.sublist ? list(item.sublist, `sub-${i}`) : null
      ]))
    )

    const block = (node, i) => {
      switch (node.type) {
        case 'heading':
          return h(`h${Math.min(6, node.level + 2)}`, { key: i, class: 'ai-md-heading' }, inline(node.children))
        case 'paragraph':
          return h('p', { key: i }, inline(node.children))
        case 'list':
          return list(node, i)
        case 'quote':
          return h('blockquote', { key: i }, node.children.map(block))
        case 'code':
          return h('pre', { key: i, class: 'ai-md-pre' }, h('code', node.text))
        case 'rule':
          return h('hr', { key: i })
        case 'table':
          return h('div', { key: i, class: 'ai-md-table-wrap' }, h('table', [
            h('thead', h('tr', node.header.map((cell, c) => h('th', { key: c }, inline(cell))))),
            h('tbody', node.rows.map((row, r) => h('tr', { key: r }, row.map((cell, c) => h('td', { key: c }, inline(cell))))))
          ]))
        default:
          return null
      }
    }

    return () => h('div', { class: ['ai-md', { 'is-streaming': props.streaming }] }, blocks.value.map(block))
  }
})
</script>

<style scoped>
.ai-md { color: var(--app-text-primary); font-size: 14px; line-height: 1.75; overflow-wrap: anywhere; }
.ai-md :deep(p) { margin: 0 0 10px; }
.ai-md :deep(p:last-child) { margin-bottom: 0; }
.ai-md :deep(.ai-md-heading) { margin: 18px 0 8px; font-size: 15px; font-weight: 600; line-height: 1.5; }
.ai-md :deep(h3.ai-md-heading) { font-size: 16px; }
.ai-md :deep(.ai-md-heading:first-child) { margin-top: 0; }
.ai-md :deep(ul), .ai-md :deep(ol) { margin: 0 0 10px; padding-left: 1.4em; }
.ai-md :deep(ul) { list-style: disc; }
.ai-md :deep(ol) { list-style: decimal; }
.ai-md :deep(li) { margin: 3px 0; }
.ai-md :deep(li > ul), .ai-md :deep(li > ol) { margin: 2px 0 4px; }
.ai-md :deep(blockquote) { margin: 0 0 10px; padding: 2px 0 2px 12px; border-left: 2px solid var(--app-border); color: var(--app-text-secondary); }
.ai-md :deep(.ai-md-code) { padding: 1px 5px; border-radius: 4px; background: var(--app-surface-muted); font-family: ui-monospace, SFMono-Regular, Menlo, monospace; font-size: 12.5px; }
.ai-md :deep(.ai-md-pre) { overflow-x: auto; margin: 0 0 10px; padding: 10px 12px; border-radius: 6px; background: var(--app-surface-soft); font-family: ui-monospace, SFMono-Regular, Menlo, monospace; font-size: 12.5px; line-height: 1.6; }
.ai-md :deep(hr) { margin: 14px 0; border: 0; border-top: 1px solid var(--app-border-soft); }
.ai-md :deep(a) { color: var(--app-accent); text-decoration: underline; text-underline-offset: 2px; }
.ai-md :deep(.ai-md-table-wrap) { overflow-x: auto; margin: 0 0 10px; }
.ai-md :deep(table) { border-collapse: collapse; font-size: 13px; }
.ai-md :deep(th), .ai-md :deep(td) { padding: 6px 10px; border: 1px solid var(--app-border-soft); text-align: left; vertical-align: top; }
.ai-md :deep(th) { background: var(--app-surface-soft); font-weight: 600; }
.ai-md.is-streaming > :deep(:last-child)::after { content: ''; display: inline-block; width: 7px; height: 14px; margin-left: 2px; vertical-align: -2px; border-radius: 1px; background: var(--app-accent); animation: ai-caret 1s steps(2, start) infinite; }
@keyframes ai-caret { to { visibility: hidden; } }
@media (prefers-reduced-motion: reduce) { .ai-md.is-streaming > :deep(:last-child)::after { animation: none; } }
</style>
