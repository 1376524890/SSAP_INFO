<script setup lang="ts">
import { computed } from 'vue'
import { route, type Material } from './api'
const props = defineProps<{ guide: Material }>()
const fields = ['适用对象', '所需材料', '办理步骤', '办理时限'] as const
// Opt-in editorial headings in the approved source, never AI-generated fields.
const sections = computed(() => {
  const byHeading = new Map<string, string[]>()
  let key = ''
  for (const line of props.guide.body.split(/\r?\n/)) {
    const heading = /^#{1,6}\s+(.+?)\s*$/.exec(line)
    if (heading) { key = heading[1]; continue }
    if (!fields.some(field => field === key) || !line.trim()) continue
    const content = line.trim().replace(/^(?:[-*]|\d+[.、])\s+/, '')
    byHeading.set(key, [...(byHeading.get(key) ?? []), content])
  }
  return fields.map(label => ({label, items: byHeading.get(label) ?? []}))
})
const structured = computed(() => sections.value.some(field => field.items.length))
</script>

<template>
  <article class="card guide-detail" aria-label="办理详情">
    <a href="/services">‹ 返回办事指引</a>
    <h2>{{ guide.title }}</h2>
    <p>负责部门：{{ guide.publisher }} · 版本 {{ guide.version }}<span v-if="guide.effective_on"> · {{ guide.effective_on }} 生效</span></p>
    <div v-if="structured" class="guide-checklist">
      <section v-for="section in sections" :key="section.label">
        <h3>{{ section.label }}</h3>
        <component v-if="section.items.length" :is="section.label === '办理步骤' ? 'ol' : 'ul'">
          <li v-for="(item, index) in section.items" :key="index">{{ item }}</li>
        </component>
        <p v-else class="muted">现行指引未说明，请向负责部门核实。</p>
      </section>
    </div>
    <template v-else>
      <p>适用范围：{{ guide.audience }}</p>
      <p v-if="guide.body" class="preserve">{{ guide.body }}</p>
    </template>
    <div class="actions">
      <a v-if="guide.official_entry_url" class="button" :href="guide.official_entry_url" target="_blank" rel="noopener noreferrer">到官方入口办理 ↗</a>
      <a v-if="guide.category === '办事指引'" class="button secondary" :href="route('/ask', {document: guide.document, q: '关于「' + guide.title + '」，需要准备哪些材料？'})">问一下这件事</a>
    </div>
    <p v-if="!guide.official_entry_url" class="muted">暂无已核实的办理链接，请向负责部门确认。</p>
  </article>
</template>
