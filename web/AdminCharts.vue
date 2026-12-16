<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { color as tint, graphic, init, use, type EChartsType } from 'echarts/core'
import { BarChart, type BarSeriesOption } from 'echarts/charts'
import { GridComponent, TooltipComponent } from 'echarts/components'
import { CanvasRenderer } from 'echarts/renderers'

use([BarChart, GridComponent, TooltipComponent, CanvasRenderer])
interface ActivityDay { day: string; student: number; teacher: number }
interface Group { label: string; n: number }
const props = defineProps<{ activity: ActivityDay[]; recalls: Group[] }>()

// Same palette as the legend in admin.css and the teacher dashboard's chart family.
const STUDENT = '#2f6db7'
const TEACHER = '#1c887a'
const RECALL = '#407ac5'
const MUTED = '#6d7e95'
const GRID = '#e6ecf4'
const TOTAL = computed(() => props.recalls.reduce((sum, row) => sum + row.n, 0))
const days = computed(() => props.activity.map(d => d.day.slice(5).replace('-', '/')))
const maxActivity = computed(() => Math.max(1, ...props.activity.flatMap(d => [d.student, d.teacher])))
const activityEl = ref<HTMLDivElement>()
const recallEl = ref<HTMLDivElement>()
let activityChart: EChartsType | undefined
let recallChart: EChartsType | undefined
let observer: ResizeObserver | undefined

const fade = (base: string, amount: number, horizontal = false) => new graphic.LinearGradient(horizontal ? 1 : 0, 0, horizontal ? 0 : 1, 0, [
  { offset: 0, color: base }, { offset: 1, color: tint.lift(base, amount) },
])
const fontFamily = () => getComputedStyle(activityEl.value!).fontFamily
const tooltip = { trigger: 'axis' as const, renderMode: 'richText' as const, confine: true, backgroundColor: '#172a49',
  borderWidth: 0, padding: [10, 14], textStyle: { color: '#fff', fontSize: 13, lineHeight: 21 } }

function draw() {
  if (!activityChart || !recallChart) return
  const family = fontFamily()
  const top = Math.max(4, Math.ceil(maxActivity.value / 2) * 2)
  activityChart.setOption({
    animation: false, textStyle: { fontFamily: family },
    tooltip: { ...tooltip, axisPointer: { type: 'shadow', shadowStyle: { color: '#2f6db714' } } },
    grid: { left: 36, right: 12, top: 28, bottom: 26 },
    xAxis: { type: 'category', data: days.value, axisTick: { show: false },
      axisLine: { lineStyle: { color: GRID } }, axisLabel: { color: MUTED, fontSize: 12 } },
    yAxis: { type: 'value', min: 0, minInterval: 1, max: top,
      axisLabel: { color: MUTED, fontSize: 12 }, splitLine: { lineStyle: { color: GRID, type: 'dashed' } } },
    series: [
      { type: 'bar', name: '学生', data: props.activity.map(d => d.student), barWidth: 14, barGap: '30%',
        itemStyle: { borderRadius: [5, 5, 0, 0], color: fade(STUDENT, .22) },
        label: { show: true, position: 'top', color: '#142d49', fontSize: 11 } },
      { type: 'bar', name: '教师', data: props.activity.map(d => d.teacher), barWidth: 14,
        itemStyle: { borderRadius: [5, 5, 0, 0], color: fade(TEACHER, .22) },
        label: { show: true, position: 'top', color: '#142d49', fontSize: 11 } },
    ] satisfies BarSeriesOption[],
  }, true)
  const rows = [...props.recalls].reverse()
  recallChart.setOption({
    animation: false, textStyle: { fontFamily: family },
    tooltip: { ...tooltip, axisPointer: { type: 'shadow', shadowStyle: { color: '#407ac514' } },
      formatter: (params: { name: string; value: number }[]) => {
        const p = params[0]
        const share = TOTAL.value ? (p.value * 100 / TOTAL.value).toFixed(1) : '0'
        return `${p.name}   ${p.value} 次 · ${share}%`
      } },
    grid: { left: 64, right: 40, top: 6, bottom: 6 },
    xAxis: { type: 'value', min: 0, minInterval: 1, show: false },
    yAxis: { type: 'category', data: rows.map(r => r.label), axisTick: { show: false },
      axisLine: { show: false }, axisLabel: { color: '#142d49', fontSize: 12.5 } },
    series: [{
      type: 'bar', data: rows.map(r => r.n), barWidth: 12,
      itemStyle: { borderRadius: [0, 6, 6, 0], color: fade(RECALL, .38, true) },
      label: { show: true, position: 'right', color: '#142d49', fontSize: 11.5 },
    }],
  }, true)
}

onMounted(() => {
  if (!activityEl.value || !recallEl.value) return
  activityChart = init(activityEl.value)
  recallChart = init(recallEl.value)
  observer = new ResizeObserver(() => { activityChart?.resize(); recallChart?.resize() })
  observer.observe(activityEl.value)
  observer.observe(recallEl.value)
  draw()
})
onBeforeUnmount(() => { observer?.disconnect(); activityChart?.dispose(); recallChart?.dispose() })
watch(() => [props.activity, props.recalls], draw, { flush: 'post' })
</script>

<template>
  <div class="admin-charts">
    <section class="sheet chart activity-card">
      <div class="chart-heading">
        <div><h2>问答活跃度</h2><p>近 7 天 · 每日有问答记录的去重账号</p></div>
        <div class="chart-legend"><span>学生</span><span>教师</span></div>
      </div>
      <div ref="activityEl" class="plot" role="img"
        :aria-label="'近 7 天每日问答去重账号数：' + activity.map(d => d.day.slice(5) + ' 学生 ' + d.student + ' 教师 ' + d.teacher).join('，')" />
      <details class="plot-values">
        <summary>查看每日数值</summary>
        <div class="plot-table" tabindex="0" role="region" aria-label="每日问答去重账号数">
          <table>
            <thead><tr><th scope="col">日期</th><th scope="col">学生</th><th scope="col">教师</th></tr></thead>
            <tbody><tr v-for="d in activity" :key="d.day"><th scope="row">{{ d.day }}</th><td>{{ d.student }}</td><td>{{ d.teacher }}</td></tr></tbody>
          </table>
        </div>
      </details>
    </section>
    <section class="sheet chart recall-card">
      <div class="chart-heading">
        <div><h2>资料召回次数</h2><p>近 7 天 · 同一轮同一版本去重</p></div>
        <strong>{{ TOTAL }}</strong>
      </div>
      <p v-if="!recalls.length" class="chart-empty">近 7 天暂无成功召回记录</p>
      <template v-else>
        <div ref="recallEl" class="plot" role="img"
          :aria-label="'近 7 天各资料类别召回次数：' + recalls.map(g => g.label + ' ' + g.n + ' 次').join('，')" />
        <details class="plot-values">
          <summary>查看各类别数值</summary>
          <div class="plot-table" tabindex="0" role="region" aria-label="各资料类别召回次数">
            <table>
              <thead><tr><th scope="col">类别</th><th scope="col">召回</th><th scope="col">占比</th></tr></thead>
              <tbody><tr v-for="g in recalls" :key="g.label"><th scope="row">{{ g.label }}</th>
                <td>{{ g.n }}</td><td>{{ TOTAL ? (g.n * 100 / TOTAL).toFixed(1) + '%' : '—' }}</td></tr></tbody>
            </table>
          </div>
        </details>
      </template>
    </section>
  </div>
</template>

<style scoped>
.admin-charts { display: grid; grid-template-columns: 1.6fr minmax(0, 1fr); gap: 16px; }
.chart { min-width: 0; }
/* Narrow screens: admin.css already switches `.charts` to a single column at 850px. */
.plot { width: 100%; }
.activity-card .plot { height: 212px; }
.recall-card .plot { height: 232px; margin-top: 8px; }
@media (min-width: 851px) {
  .activity-card .plot { height: clamp(150px, 23dvh, 200px); }
  .recall-card .plot { height: clamp(155px, 24dvh, 210px); }
}
.plot-values { margin-top: 8px; font-size: .82rem; border-top: 1px solid var(--line); padding-top: 8px; }
.plot-values summary { color: var(--accent); cursor: pointer; }
.plot-table { overflow-x: auto; }
.plot-table table { width: 100%; margin-top: 6px; font-variant-numeric: tabular-nums; }
.plot-table th, .plot-table td { padding: 5px 8px; text-align: left; }
</style>
