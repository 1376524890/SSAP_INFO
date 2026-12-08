<script setup lang="ts">
import { computed } from 'vue'
const props = defineProps<{ text: string }>()
type Block = { tag: 'p' | 'h3' | 'blockquote' | 'ol' | 'ul' | 'pre'; text: string[] }
const blocks = computed(() => {
  const out: Block[] = []
  let fenced = false
  for (const line of props.text.replace(/\r\n?/g, '\n').split('\n')) {
    if (/^\s*```[\w+-]*\s*$/.test(line)) {
      fenced = !fenced
      if (fenced) out.push({tag:'pre', text:[]})
      continue
    }
    if (fenced) { out.at(-1)?.text.push(line); continue }
    if (!line.trim()) { if (out.at(-1)?.text.length) out.push({tag:'p',text:[]}); continue }
    const heading = line.match(/^\s*#{1,6}\s+(.*)$/)
    const ordered = line.match(/^\s*\d{1,3}[.)、]\s*(.+)$/)
    const unordered = line.match(/^\s*[-*+]\s+(.+)$/)
    const quote = line.match(/^\s*>\s?(.*)$/)
    const tag = heading ? 'h3' : ordered ? 'ol' : unordered ? 'ul' : quote ? 'blockquote' : 'p'
    const value = (heading || ordered || unordered || quote)?.[1] ?? line
    const prev = out.at(-1)
    if (prev?.tag === tag && tag !== 'h3') prev.text.push(value)
    else out.push({tag, text:[value]})
  }
  return out.filter(block => block.text.length)
})
function inline(line: string) {
  return line.split(/(\*\*[^*\n]+\*\*|`[^`\n]+`|(?<!\*)\*[^*\n]+\*(?!\*))/g).filter(Boolean).map(text => {
    if (text.startsWith('**') && text.endsWith('**')) return {tag:'strong', value:text.slice(2,-2)}
    if (text.startsWith('`') && text.endsWith('`') && text.length > 1) return {tag:'code', value:text.slice(1,-1)}
    if (text.startsWith('*') && text.endsWith('*') && text.length > 2) return {tag:'em', value:text.slice(1,-1)}
    return {tag:'span', value:text}
  })
}
</script>

<template>
  <div class="rich-answer">
    <template v-for="(block, i) in blocks" :key="i">
      <pre v-if="block.tag === 'pre'"><code>{{ block.text.join('\n') }}</code></pre>
      <component v-else :is="block.tag">
        <template v-if="block.tag === 'ol' || block.tag === 'ul'">
          <li v-for="(line, j) in block.text" :key="j"><component v-for="(part, k) in inline(line)" :key="k" :is="part.tag">{{ part.value }}</component></li>
        </template>
        <template v-else v-for="(line, j) in block.text" :key="j">
          <br v-if="j"><component v-for="(part, k) in inline(line)" :key="k" :is="part.tag">{{ part.value }}</component>
        </template>
      </component>
    </template>
  </div>
</template>

<style scoped>
.rich-answer { color: #263e58; line-height: 1.7; overflow-wrap: anywhere; }
.rich-answer > * { margin: 0; }
.rich-answer > * + * { margin-top: .65em; }
.rich-answer h3 { color: #133553; font-size: 1rem; }
.rich-answer ul, .rich-answer ol { padding-inline-start: 1.55em; }
.rich-answer blockquote { padding-left: .8em; border-left: 3px solid #a4bed7; color: #47637e; }
.rich-answer pre { padding: 9px; border-radius: 7px; background: #eef4fb; white-space: pre-wrap; }
.rich-answer :not(pre) > code { padding-inline: 3px; border-radius: 3px; background: #eef4fb; }
</style>
