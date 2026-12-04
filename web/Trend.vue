<script setup lang="ts">
import { onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { init, use, type EChartsType } from 'echarts/core'
import { LineChart } from 'echarts/charts'
import { GridComponent, TooltipComponent } from 'echarts/components'
import { CanvasRenderer } from 'echarts/renderers'

use([LineChart, GridComponent, TooltipComponent, CanvasRenderer])
const props = defineProps<{labels: string[]; values: (number | null)[]}>()
const root = ref<HTMLDivElement>()
let chart: EChartsType | undefined
let resize: ResizeObserver | undefined
function draw() {
  chart?.setOption({
    color: ['#1556af'],
    grid: {left: 42, right: 24, top: 18, bottom: 28},
    tooltip: {trigger: 'axis'},
    xAxis: {type: 'category', data: props.labels, axisLabel: {color: '#52697e'}},
    yAxis: {type: 'value', minInterval: 1, axisLabel: {color: '#52697e'}},
    series: [{type: 'line', name: '事件数', data: props.values, symbolSize: 7}],
  })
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
  <div class="trend" ref="root" role="img" :aria-label="labels.map((label, index) => label + '：' + (values[index] ?? '未达到展示门槛')).join('，')" />
</template>
