<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { init, use, type EChartsType } from 'echarts/core'
import { BarChart, LineChart, ScatterChart, type BarSeriesOption, type LineSeriesOption, type ScatterSeriesOption } from 'echarts/charts'
import { GridComponent, TooltipComponent } from 'echarts/components'
import { CanvasRenderer } from 'echarts/renderers'

use([BarChart, LineChart, ScatterChart, GridComponent, TooltipComponent, CanvasRenderer])
const props = defineProps<{type?: 'bar' | 'line'; title?: string; unit?: string; hideValues?: boolean; labels: string[]; series: {name: string; style: number; values: (number | null)[]}[]}>()
const colors = ['#1556af','#a34717','#0a736b','#7046a7','#a52d5f','#505f75','#38671d','#945200']
const symbols = ['circle','diamond','triangle','rect','roundRect','circle','diamond','triangle']
const strokes = ['solid','dashed','dotted'] as const
function styleFor(i: number) {
  return {color: colors[i % colors.length], symbol: symbols[i % symbols.length],
    stroke: strokes[(i + Math.floor(i / colors.length)) % strokes.length]}
}
const hidden = ref<string[]>([])
const shown = computed(() => props.series.filter(item => !hidden.value.includes(item.name)))
const multi = computed(() => props.series.length > 1)
const single = computed(() => shown.value.length === 1 ? shown.value[0] : undefined)
const singlePeriod = computed(() => single.value?.values.filter(value => value !== null).length === 1)
const root = ref<HTMLDivElement>()
let chart: EChartsType | undefined
let resize: ResizeObserver | undefined
function toggle(name: string) {
  hidden.value = hidden.value.includes(name)
    ? hidden.value.filter(item => item !== name)
    : [...hidden.value, name]
}
function draw() {
  const series = shown.value.map((item): LineSeriesOption | ScatterSeriesOption | BarSeriesOption => {
    const appearance = styleFor(item.style)
    const common = {id: item.name, name: item.name, itemStyle: {color: appearance.color},
      symbol: appearance.symbol, symbolSize: 8}
    if (props.type === 'bar') return {id: common.id, name: common.name, itemStyle: common.itemStyle,
      type: 'bar', data: item.values}
    if (item.values.filter(value => value !== null).length === 1) {
      return {...common, type: 'scatter', symbolSize: 10,
        data: item.values.flatMap((value, i) => value === null ? [] : [[props.labels[i], value]]),
        label: singlePeriod.value ? {show: true, position: 'top', formatter: '{@[1]}'} : undefined}
    }
    return {...common, type: 'line', data: item.values, showSymbol: true,
      showAllSymbol: true, connectNulls: false, lineStyle: {width: 2.5, type: appearance.stroke}}
  })
  chart?.setOption({
    animation: false,
    textStyle: {fontFamily: root.value && getComputedStyle(root.value).fontFamily},
    grid: {left: 42, right: 24, top: 26, bottom: 28},
    tooltip: {trigger: 'axis', renderMode: 'richText', confine: true},
    xAxis: {type: 'category', data: props.labels, axisLabel: {color: '#505c6c'}},
    yAxis: {type: 'value', min: 0, minInterval: props.unit === '%' ? undefined : 1, axisLabel: {color: '#505c6c', formatter: '{value}' + (props.unit ?? '')}},
    series,
  }, {replaceMerge: ['series']})
}
onMounted(() => {
  if (!root.value) return
  chart = init(root.value)
  resize = new ResizeObserver(() => chart?.resize())
  resize.observe(root.value)
  draw()
})
onBeforeUnmount(() => {
  resize?.disconnect()
  chart?.dispose()
})
watch(() => [props.labels, shown.value, props.type, props.unit], draw)
</script>

<template>
  <div v-if="multi" class="trend-legend" role="group" aria-label="显示或隐藏议题">
    <button v-for="item in series" :key="item.name" type="button" :aria-pressed="!hidden.includes(item.name)"
      @click="toggle(item.name)" :style="{'--series-color': styleFor(item.style).color}">
      <span aria-hidden="true" class="legend-mark" :data-point="styleFor(item.style).symbol" :data-stroke="styleFor(item.style).stroke"></span>
      {{ item.name }}
    </button>
  </div>
  <div v-show="shown.length" class="trend" ref="root" role="img" :aria-label="title || '按周统计的事件数，具体数值见下方'" />
  <div v-if="!shown.length" class="trend-legend-empty" role="status">已隐藏所有议题，请点击上方图例重新显示。</div>
  <p v-if="singlePeriod" class="muted chart-note">当前仅一期有可展示数据，暂不比较趋势。</p>
  <dl v-if="!hideValues && !multi && single" class="trend-periods" aria-label="各周期数据">
    <div v-for="(label, index) in labels" :key="label">
      <dt>{{ label }}</dt><dd>{{ single.values[index] === null ? '暂无可展示' : single.values[index] + ' 个事件' }}</dd>
    </div>
  </dl>
  <details v-if="!hideValues && multi && shown.length" class="trend-values">
    <summary>查看各周数值</summary>
    <div class="trend-table" tabindex="0" role="region" aria-label="各议题每周事件数">
      <table>
        <thead><tr><th scope="col">议题</th><th v-for="label in labels" :key="label" scope="col">{{ label }}</th></tr></thead>
        <tbody><tr v-for="item in shown" :key="item.name">
          <th scope="row">{{ item.name }}</th><td v-for="(value, index) in item.values" :key="index">{{ value === null ? '暂无可展示' : value + ' 个事件' }}</td>
        </tr></tbody>
      </table>
    </div>
  </details>
</template>

<style scoped>
.trend-legend { display: flex; flex-wrap: wrap; gap: 6px; margin: 10px 0 0; }
.trend-legend button { display: inline-flex; align-items: center; gap: 6px; min-height: 32px; padding: 4px 8px; border: 1px solid var(--border); border-radius: 7px; background: var(--paper); color: var(--navy); font-size: .8rem; text-align: left; overflow-wrap: anywhere; }
.trend-legend button[aria-pressed="false"] { background: transparent; color: var(--muted); text-decoration: line-through; }
.trend-legend button[aria-pressed="false"] .legend-mark { opacity: .42; }
.legend-mark { position: relative; width: 16px; flex: none; border-top: 2px solid var(--series-color); }
.legend-mark[data-stroke="dashed"] { border-top-style: dashed; }
.legend-mark[data-stroke="dotted"] { border-top-style: dotted; }
.legend-mark::after { position: absolute; content: ''; width: 7px; height: 7px; inset: -4px auto auto 5px; border-radius: 50%; background: var(--series-color); }
.legend-mark[data-point="diamond"]::after { border-radius: 0; transform: rotate(45deg); }
.legend-mark[data-point="triangle"]::after { border-radius: 0; clip-path: polygon(50% 0, 100% 100%, 0 100%); }
.legend-mark[data-point="rect"]::after { border-radius: 0; }
.legend-mark[data-point="roundRect"]::after { border-radius: 2px; }
.trend-legend-empty { display: grid; place-items: center; min-height: 145px; color: var(--muted); font-size: .85rem; }
.trend-values { font-size: .82rem; padding-top: 9px; border-top: 1px solid var(--border); }
.trend-values summary { color: var(--blue); cursor: pointer; }
.trend-table { overflow-x: auto; }
.trend-table table { min-width: 410px; width: 100%; margin-top: 8px; font-variant-numeric: tabular-nums; }
.trend-table th, .trend-table td { padding: 6px 8px; }
</style>
