<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { color as tint, graphic, init, use, type EChartsType } from 'echarts/core'
import { BarChart, type BarSeriesOption } from 'echarts/charts'
import { GridComponent, TooltipComponent } from 'echarts/components'
import { CanvasRenderer } from 'echarts/renderers'

use([BarChart, GridComponent, TooltipComponent, CanvasRenderer])
// The series array is typed loosely so ECharts infers each callback's parameter shape.
type Series = BarSeriesOption[] | Record<string, unknown>[]
// Token totals per Beijing day. Input and completion are stacked; incomplete rows are counted separately.
interface Day { day: string; calls: number; tokens: number; incomplete: number; prompt?: number | null; completion?: number | null }
const props = defineProps<{ daily: Day[] }>()
const root = ref<HTMLDivElement>()
let chart: EChartsType | undefined
let observer: ResizeObserver | undefined
// Stack input and completion only when every day reported both; otherwise show the reported total.
const splits = computed(() => props.daily.length > 0 && props.daily.every(d => d.prompt != null && d.completion != null))
const digits = new Intl.NumberFormat('zh-CN')
const fill = (base: string, amount: number) => new graphic.LinearGradient(0, 0, 0, 1, [
  { offset: 0, color: tint.lift(base, amount) }, { offset: 1, color: base },
])
const INPUT = '#2f6db7'
const OUTPUT = '#1c887a'
const TOTAL = '#407ac5'

function draw() {
  if (!chart) return
  const stacked = splits.value
  const series: Series = stacked
    ? [
        { type: 'bar', name: '输入 Token', stack: 'tokens', data: props.daily.map(d => Number(d.prompt)),
          barWidth: 22, itemStyle: { color: fill(INPUT, .3) } },
        { type: 'bar', name: '输出 Token', stack: 'tokens', data: props.daily.map(d => Number(d.completion)),
          barWidth: 22, itemStyle: { color: fill(OUTPUT, .3), borderRadius: [5, 5, 0, 0] } },
      ]
    : [{ type: 'bar', name: 'Token', data: props.daily.map(d => Number(d.tokens)), barWidth: 22,
        itemStyle: { color: fill(TOTAL, .3), borderRadius: [5, 5, 0, 0] },
        label: { show: props.daily.length <= 8, position: 'top', color: '#142d49', fontSize: 11,
                 formatter: (p: { value: unknown }) => digits.format(Number(p.value)) } }]
  chart.setOption({
    animation: false,
    textStyle: { fontFamily: root.value && getComputedStyle(root.value).fontFamily },
    grid: { left: 64, right: 16, top: 28, bottom: 30 },
    tooltip: { trigger: 'axis', renderMode: 'richText', confine: true, axisPointer: { type: 'shadow', shadowStyle: { color: '#2f6db714' } },
      backgroundColor: '#172a49', borderWidth: 0, padding: [10, 14],
      textStyle: { color: '#fff', fontSize: 13, lineHeight: 21 },
      formatter: (params: { axisValue?: string; seriesName?: string; value: unknown; marker?: unknown }[]) => {
        const first = params[0]
        const d = first && props.daily.find(x => x.day === first.axisValue)
        if (!d) return ''
        const head = `${d.day.slice(5).replace('-', '/')} · ${digits.format(d.calls)} 次请求\n`
        const rows = params.map(p => `${p.marker ?? ''}${p.seriesName ?? ''}   ${digits.format(Number(p.value))}`).join('\n')
        const total = stacked ? `\n合计   ${digits.format(d.tokens)}` : ''
        const gap = d.incomplete ? `\n${d.incomplete} 次未完整上报，未计入` : ''
        return head + rows + total + gap
      } },
    xAxis: { type: 'category', data: props.daily.map(d => d.day),
      axisTick: { show: false }, axisLine: { lineStyle: { color: '#e6ecf4' } },
      axisLabel: { color: '#6d7e95', fontSize: 12, formatter: (v: string) => v.slice(5).replace('-', '/') } },
    yAxis: { type: 'value', min: 0, minInterval: 1,
      axisLabel: { color: '#6d7e95', fontSize: 12, formatter: (v: number) => v >= 10000 ? (v / 1000) + 'k' : String(v) },
      splitLine: { lineStyle: { color: '#e6ecf4', type: 'dashed' } } },
    series,
  }, true)
}
onMounted(() => {
  if (!root.value) return
  chart = init(root.value)
  observer = new ResizeObserver(() => chart?.resize())
  observer.observe(root.value)
  draw()
})
onBeforeUnmount(() => { observer?.disconnect(); chart?.dispose() })
watch(() => [props.daily, splits.value], draw, { flush: 'post' })
</script>

<template>
  <div>
    <div ref="root" class="usage-plot" role="img"
      :aria-label="'每日 Token 用量：' + daily.map(d => d.day.slice(5) + ' ' + d.tokens + ' Token，' + d.calls + ' 次').join('，')" />
    <div v-if="splits" class="usage-legend"><span>输入 Token</span><span>输出 Token</span></div>
  </div>
</template>

<style scoped>
.usage-plot { width: 100%; height: 260px; }
.usage-legend { display: flex; flex-wrap: wrap; gap: 12px; font-size: 13px; color: #506680; margin-top: 6px; }
.usage-legend span::before { content: ''; display: inline-block; width: 8px; height: 8px; border-radius: 50%; margin-right: 5px; background: #2f6db7; }
.usage-legend span + span::before { background: #1c887a; }
</style>
