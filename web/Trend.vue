<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { init, use, type EChartsType } from 'echarts/core'
import { LineChart, ScatterChart } from 'echarts/charts'
import { GridComponent, TooltipComponent } from 'echarts/components'
import { CanvasRenderer } from 'echarts/renderers'

use([LineChart, ScatterChart, GridComponent, TooltipComponent, CanvasRenderer])
const props = defineProps<{labels: string[]; values: (number | null)[]}>()
const root = ref<HTMLDivElement>()
const singlePeriod = computed(() => props.values.filter(value => value !== null).length === 1)
let chart: EChartsType | undefined
let resize: ResizeObserver | undefined
function draw() {
  chart?.setOption({
    color: ['#1556af'],
    grid: {left: 42, right: 24, top: 26, bottom: 28},
    tooltip: {trigger: 'axis'},
    xAxis: {type: 'category', data: props.labels, axisLabel: {color: '#52697e'}},
    yAxis: {type: 'value', minInterval: 1, axisLabel: {color: '#52697e'}, max: ({max}: {max: number}) => Math.max(1, max + Math.max(1, Math.ceil(max * .12)))},
    series: singlePeriod.value
      ? [{type: 'scatter', name: '事件数', data: props.values.flatMap((value, i) => value === null ? [] : [[props.labels[i], value]]),
          symbolSize: 10, label: {show: true, position: 'top', formatter: '{@[1]}'}}]
      : [{type: 'line', name: '事件数', data: props.values, symbol: 'circle', symbolSize: 8,
          showSymbol: true, showAllSymbol: true, connectNulls: false}],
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
watch(() => [props.labels, props.values], draw)
</script>

<template>
  <div class="trend" ref="root" role="img" aria-label="按周统计的事件数，具体数值见下方" />
  <p v-if="singlePeriod" class="muted chart-note">当前仅一期有可展示数据，暂不比较趋势。</p>
  <dl class="trend-periods" aria-label="各周期数据">
    <div v-for="(label, index) in labels" :key="label">
      <dt>{{ label }}</dt><dd>{{ values[index] === null ? '暂无可展示' : values[index] + ' 个事件' }}</dd>
    </div>
  </dl>
</template>
