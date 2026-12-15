const sentences = new Intl.Segmenter('zh-CN', { granularity: 'sentence' })

// Only explicit labels carry meaning. Keep unlabeled archive entries in source order.
export function assessmentSections(text: string) {
  const sections: { title: string; lead: string; lines: string[] }[] = []
  for (const { segment } of sentences.segment(text)) {
    const title = segment.match(/^(?:主要判断|讨论焦点|待核实事项|工作建议)：/)?.[0] ?? ''
    if (title || !sections.length) sections.push({ title, lead: '', lines: [] })
    const body = segment.slice(title.length)
    if (!body) continue
    const current = sections.at(-1)!
    if (sections.length === 1 && !current.lead) current.lead = body
    else current.lines.push(body)
  }
  return sections
}
