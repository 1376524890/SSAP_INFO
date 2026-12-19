<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { color as tint, graphic, init, use, type EChartsType } from 'echarts/core'
import { BarChart, type BarSeriesOption } from 'echarts/charts'
import { GridComponent, TooltipComponent } from 'echarts/components'
import { CanvasRenderer } from 'echarts/renderers'

use([BarChart, GridComponent, TooltipComponent, CanvasRenderer])
interface UpdateDay { day: string; n: number }
interface Group { label: string; n: number }
const props = defineProps<{ updates: UpdateDay[]; categories: Group[] }>()

const UPDATE = '#2f6db7'
const CATEGORY = '#407ac5'
const MUTED = '#6d7e95'
const GRID = '#e6ecf4'
const TOTAL = computed(() => props.categories.reduce((sum, row) => sum + row.n, 0))
const days = computed(() => props.updates.map(d => d.day.slice(5).replace('-', '/')))
const updatesEl = ref<HTMLDivElement>()
const categoryEl = ref<HTMLDivElement>()
let updatesChart: EChartsType | undefined
let categoryChart: EChartsType | undefined
let observer: ResizeObserver | undefined

const fade = (base: string, amount: number, horizontal = false) => new graphic.LinearGradient(horizontal ? 1 : 0, 0, horizontal ? 0 : 1, 0, [
  { offset: 0, color: base }, { offset: 1, color: tint.lift(base, amount) },
])
const fontFamily = () => getComputedStyle(updatesEl.value!).fontFamily
const tooltip = { trigger: 'axis' as const, renderMode: 'richText' as const, confine: true, backgroundColor: '#172a49',
  borderWidth: 0, padding: [10, 14], textStyle: { color: '#fff', fontSize: 13, lineHeight: 21 } }

function draw() {
  if (!updatesChart || !categoryChart) return
  const family = fontFamily()
  updatesChart.setOption({
    animation: false, textStyle: { fontFamily: family },
    tooltip: { ...tooltip, axisPointer: { type: 'shadow', shadowStyle: { color: '#2f6db714' } } },
    grid: { left: 48, right: 12, top: 28, bottom: 26 },
    xAxis: { type: 'category', data: days.value, axisTick: { show: false },
      axisLine: { lineStyle: { color: GRID } }, axisLabel: { color: MUTED, fontSize: 12 } },
    yAxis: { type: 'value', min: 0, minInterval: 1,
      axisLabel: { color: MUTED, fontSize: 12 }, splitLine: { lineStyle: { color: GRID, type: 'dashed' } } },
    series: [
      { type: 'bar', name: '发布版本数', data: props.updates.map(d => d.n), barMaxWidth: 32,
        itemStyle: { borderRadius: [5, 5, 0, 0], color: fade(UPDATE, .22) },
        label: { show: true, position: 'top', color: '#142d49', fontSize: 11 } },
    ] satisfies BarSeriesOption[],
  }, true)
  const rows = [...props.categories].reverse()
  categoryChart.setOption({
    animation: false, textStyle: { fontFamily: family },
    tooltip: { ...tooltip, axisPointer: { type: 'shadow', shadowStyle: { color: '#407ac514' } },
      formatter: (params: { name: string; value: number }[]) => {
        const p = params[0]
        const share = TOTAL.value ? (p.value * 100 / TOTAL.value).toFixed(1) : '0'
        return `${p.name}   ${p.value} 份 · ${share}%`
      } },
    grid: { left: 64, right: 54, top: 6, bottom: 6 },
    xAxis: { type: 'value', min: 0, minInterval: 1, show: false },
    yAxis: { type: 'category', data: rows.map(r => r.label), axisTick: { show: false },
      axisLine: { show: false }, axisLabel: { color: '#142d49', fontSize: 12.5 } },
    series: [{
      type: 'bar', data: rows.map(r => r.n), barWidth: 12,
      itemStyle: { borderRadius: [0, 6, 6, 0], color: fade(CATEGORY, .38, true) },
      label: { show: true, position: 'right', color: '#142d49', fontSize: 11.5 },
    }],
  }, true)
}

onMounted(() => {
  if (!updatesEl.value || !categoryEl.value) return
  updatesChart = init(updatesEl.value)
  categoryChart = init(categoryEl.value)
  observer = new ResizeObserver(() => { updatesChart?.resize(); categoryChart?.resize() })
  observer.observe(updatesEl.value)
  observer.observe(categoryEl.value)
  draw()
})
onBeforeUnmount(() => { observer?.disconnect(); updatesChart?.dispose(); categoryChart?.dispose() })
watch(() => [props.updates, props.categories], draw, { flush: 'post' })
</script>

<template>
  <div class="admin-charts">
    <section class="sheet chart updates-card">
      <div class="chart-heading">
        <div><h2>每日更新数据量</h2><p>近 7 天 · 按北京时间统计，当天发布的同一版本只计一次</p></div>
      </div>
      <div ref="updatesEl" class="plot" role="img"
        :aria-label="'近 7 天每日发布版本数：' + updates.map(d => d.day + ' ' + d.n + ' 份').join('，')" />
      <details class="plot-values">
        <summary>查看每日数值</summary>
        <div class="plot-table" tabindex="0" role="region" aria-label="每日发布版本数">
          <table>
            <thead><tr><th scope="col">日期</th><th scope="col">发布版本数</th></tr></thead>
            <tbody><tr v-for="d in updates" :key="d.day"><th scope="row">{{ d.day }}</th><td>{{ d.n }}</td></tr></tbody>
          </table>
        </div>
      </details>
    </section>
    <section class="sheet chart category-card">
      <div class="chart-heading">
        <div><h2>各类数据分布</h2><p>当前已发布资料 · 按类别统计</p></div>
        <strong>{{ TOTAL }}</strong>
      </div>
      <p v-if="!categories.length" class="chart-empty">暂无已发布资料</p>
      <div v-show="categories.length" ref="categoryEl" class="plot" role="img"
          :aria-label="'各类已发布资料数量：' + categories.map(g => g.label + ' ' + g.n + ' 份').join('，')" />
      <template v-if="categories.length">
        <details class="plot-values">
          <summary>查看各类别数值</summary>
          <div class="plot-table" tabindex="0" role="region" aria-label="各类已发布资料数量">
            <table>
              <thead><tr><th scope="col">类别</th><th scope="col">数量</th><th scope="col">占比</th></tr></thead>
              <tbody><tr v-for="g in categories" :key="g.label"><th scope="row">{{ g.label }}</th>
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
.updates-card .plot { height: 212px; }
.category-card .plot { height: 232px; margin-top: 8px; }
@media (min-width: 851px) {
  .updates-card .plot { height: clamp(150px, 23dvh, 200px); }
  .category-card .plot { height: clamp(200px, 24dvh, 230px); }
}
.plot-values { margin-top: 8px; font-size: .82rem; border-top: 1px solid var(--line); padding-top: 8px; }
.plot-values summary { color: var(--accent); cursor: pointer; }
.plot-table { overflow-x: auto; }
.plot-table table { width: 100%; margin-top: 6px; font-variant-numeric: tabular-nums; }
.plot-table th, .plot-table td { padding: 5px 8px; text-align: left; }
</style>
