<script setup lang="ts">
import { computed } from 'vue'
type Series = {label: string; color: string; values: (number | null)[]}
const props = defineProps<{labels: string[]; series: Series[]; label: string; rank?: boolean}>()
const rankStep = computed(() => Math.max(2, Math.ceil(extent.value / 5)))
const marks = computed(() => props.rank ? [1, ...Array.from({length: 5}, (_, i) => (i + 1) * rankStep.value)]
  : Array.from({length: 5}, (_, i) => i * step.value))
const extent = computed(() => Math.max(1, ...props.series.flatMap(s => s.values).map(v => v ?? 0)))
const step = computed(() => Math.max(1, Math.ceil(extent.value / 4)))
const top = computed(() => props.rank ? 1 : step.value * 4)
const bottom = computed(() => props.rank ? rankStep.value * 5 : 0)
const x = (index: number) => props.labels.length === 1 ? 305.5 : 43 + index * 525 / (props.labels.length - 1)
const y = (value: number) => 15 + (value - top.value) * 149 / (bottom.value - top.value)
const present = computed(() => props.series.some(s => s.values.some(v => v !== null)))
function path(values: Series['values']) {
  return values.map((v, i) => v === null ? '' : (i === 0 || values[i - 1] === null ? 'M' : 'L') + x(i) + ' ' + y(v)).join(' ')
}
</script>

<template>
  <div v-if="present" class="wall-chart">
    <div class="wall-chart-legend"><span v-for="s in series" :key="s.label"><i :style="{background: s.color}" />{{ s.label }}</span></div>
    <svg viewBox="0 0 600 194" role="img" :aria-label="label" class="wall-chart-svg">
      <g v-for="m in marks" :key="m">
        <line x1="43" x2="568" :y1="y(m)" :y2="y(m)" stroke="var(--border)" />
        <text x="34" :y="y(m) + 4" text-anchor="end">{{ m }}</text>
      </g>
      <template v-for="(name, i) in labels" :key="i">
        <text v-if="labels.length < 5 || i % 2 === 0 || i === labels.length - 1" :x="x(i)" y="186"
          :text-anchor="i === 0 && labels.length > 1 ? 'start' : i === labels.length - 1 && labels.length > 1 ? 'end' : 'middle'">{{ name }}</text>
      </template>
      <g v-for="s in series" :key="s.label">
        <path :d="path(s.values)" fill="none" :stroke="s.color" stroke-width="2.7" />
        <template v-for="(v, i) in s.values" :key="i">
          <circle v-if="v !== null" :cx="x(i)" :cy="y(v)" r="3.4" :fill="s.color"><title>{{ s.label }} · {{ labels[i] }} · {{ v }}</title></circle>
        </template>
      </g>
    </svg>
    <details class="wall-chart-data"><summary>查看图表数值</summary>
      <div v-for="s in series" :key="s.label"><strong>{{ s.label }}</strong> ·
        {{ labels.map((label, i) => label + '：' + (s.values[i] ?? '暂无观测')).join('；') }}</div>
    </details>
  </div>
  <p v-else class="wall-chart-empty" role="status">当前范围暂无可绘制的观测。</p>
</template>

<style scoped>
.wall-chart-legend{display:flex;gap:10px;flex-wrap:wrap;justify-content:flex-end;color:var(--navy);font-size:.82rem}
.wall-chart-legend span{display:inline-flex;align-items:center;gap:5px}
.wall-chart-legend i{width:9px;height:9px;border-radius:50%}
.wall-chart-svg{display:block;width:100%;height:auto;min-height:125px;max-height:240px}
.wall-chart-svg text{fill:var(--muted);font:12px system-ui,sans-serif}
.wall-chart-data,.wall-chart-empty{color:var(--muted);font-size:.84rem}
.wall-chart-data summary{cursor:pointer}
.wall-chart-data div{margin-top:5px}
</style>
