import MarkdownIt from 'markdown-it'

// Only the parser can emit markup. Never load remote images from model text.
const md = new MarkdownIt({ html: false, linkify: true, breaks: true })
md.linkify.set({ fuzzyLink: false })
const validLink = md.validateLink
md.validateLink = url => /^(?:https?:\/\/[^\s/]|mailto:[^?\s]+@)/i.test(url) && validLink(url)
const escape = md.utils.escapeHtml
// Older replies use Chinese enumeration marks. Reparse only those paragraphs,
// never fenced code, table cells or indented code blocks.
md.core.ruler.after('block', 'legacy_lists', state => {
  const blocks = state.tokens
  const output = []
  for (let i = 0; i < blocks.length; i++) {
    const body = blocks[i + 1]
    if (blocks[i].type === 'paragraph_open' && blocks[i].level === 0 &&
        body?.type === 'inline' && /^\d{1,3}、/m.test(body.content)) {
      const normalized = body.content.replace(/^(\d{1,3})、\s*/gm, '$1. ')
      md.block.parse(normalized, md, state.env, output)
      i += 2
    } else {
      output.push(blocks[i])
    }
  }
  state.tokens = output
})

// A full-width colon adjacent to an email prevents automatic address recognition.
md.core.ruler.before('linkify', 'email_spacing', state => {
  for (const block of state.tokens) {
    if (block.type !== 'inline' || !block.content.includes('@')) continue
    const colon = /：(?=[\w.+-]+@)/g
    block.content = block.content.replace(colon, '： ')
    for (const part of block.children ?? []) {
      if (part.type === 'text') {
        part.content = part.content.replace(colon, '： ')
      }
    }
  }
})

const rules = md.renderer.rules
rules.image = (tokens, i) => escape(tokens[i].content)
rules.link_open = (tokens, i, options, _env, renderer) => {
  tokens[i].attrSet('target', '_blank')
  tokens[i].attrSet('rel', 'noopener noreferrer')
  return renderer.renderToken(tokens, i, options)
}
rules.table_open = () => '<div class="answer-table" role="region" aria-label="数据表格" tabindex="0"><table>'
rules.table_close = () => '</table></div>'
for (const type of ['heading_open', 'heading_close']) {
  rules[type] = (tokens, i) => {
    const level = Math.min(6, Math.max(3, Number(tokens[i].tag.slice(1)) + 1))
    return type === 'heading_open' ? '<h' + level + '>' : '</h' + level + '>'
  }
}

// Historical answers and wall reports may contain several hundred characters on one line.
// Add visual breaks only between complete sentences, preserving the original text.
function prose(value: string) {
  let start = 0
  let result = ''
  if (value.length > 160) {
    for (const match of value.matchAll(/[。！？][”’」』）]*/gu)) {
      const end = match.index + match[0].length
      if (end - start >= 76 && value.length - end >= 24) {
        result += escape(value.slice(start, end)) + '<span class="answer-break"></span>'
        start = end
      }
    }
  }
  return result + escape(value.slice(start))
}

rules.text = (tokens, i) => {
  const value = tokens[i].content
  if (i === 0 || ['softbreak', 'hardbreak'].includes(tokens[i - 1].type)) {
    // Chinese punctuation followed immediately by text can prevent emphasis parsing.
    const label = value.match(/^(?:\*\*([\p{Script=Han}]{2,10}：)\*\*|([\p{Script=Han}]{2,10}：))/u)
    if (label) return '<strong>' + escape(label[1] ?? label[2]) + '</strong>' + prose(value.slice(label[0].length))
  }
  return prose(value)
}

export function renderAnswer(text: string) {
  return md.render(text)
}
