import {nextTick} from 'vue'

export function isAtLatest(timeline?: HTMLElement) {
  return !timeline || timeline.scrollHeight - timeline.clientHeight - timeline.scrollTop <= 56
}

// Scroll only the timeline, not the page or history sidebar. For a long reply,
// show its opening rather than skipping straight to the citations at the end.
export async function showLatest(timeline: () => HTMLElement | undefined, selector: string) {
  await nextTick()
  const region = timeline()
  if (!region) return
  const turn = region.querySelector<HTMLElement>(selector)
  if (!turn) return
  const inset = parseFloat(getComputedStyle(region).paddingTop) || 0
  region.scrollTop += turn.getBoundingClientRect().top - region.getBoundingClientRect().top - inset
}
