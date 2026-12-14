<script setup lang="ts">
import {computed, onBeforeUnmount, onMounted, ref, watch} from 'vue'
import {init, use, type EChartsType} from 'echarts/core'
import {BarChart, PieChart} from 'echarts/charts'
import {GridComponent, TooltipComponent} from 'echarts/components'
import {CanvasRenderer} from 'echarts/renderers'
import type {PeriodEntry} from './campus-wall-types'

use([BarChart, PieChart, GridComponent, TooltipComponent, CanvasRenderer])
const props = defineProps<{periods:PeriodEntry[]; selected:number; topic:string; weekly:boolean}>()
const emit = defineEmits<{pick:[index:number, topic:string]}>()
const bars = ref<HTMLDivElement>()
const pie = ref<HTMLDivElement>()
const names = computed(() => [...new Set(props.periods.flatMap(p => p.data?.composition.map(c => c.label) ?? []))])
const rows = computed(() => props.periods[props.selected]?.data?.composition ?? [])
const total = computed(() => rows.value.reduce((sum, row) => sum + row.count, 0))
const palette = ['#3268ad','#26988e','#8671bf','#cb8557','#669aca','#c56482','#638875','#5262a0','#b29442','#43869b','#916a9a','#749ac0']
function color(name:string) {
  const i = names.value.indexOf(name)
  return palette[i] ?? 'hsl(' + (175 + i * 47 % 165) + ',43%,' + (40 + i % 4 * 8) + '%)'
}
let chart:EChartsType, distribution:EChartsType, observer:ResizeObserver
function draw() {
  const tooltip = {trigger:'item', renderMode:'richText', confine:true}
  chart.setOption({
    tooltip:{...tooltip, formatter:'{b}\n{a}  {c} 条'},
    grid:{left:36,right:14,top:18,bottom:8},
    xAxis:{type:'category',data:props.periods.map(p=>p.start),show:false},
    yAxis:{type:'value',minInterval:1,splitLine:{lineStyle:{color:'#e6ecf4'}}},
    series:names.value.map(name=>({
      type:'bar',name,stack:'topics',barMaxWidth:60,
      emphasis:{focus:'series'},itemStyle:{color:color(name)},
      data:props.periods.map((p,i)=>({
        value:p.data?.composition.find(c=>c.label===name)?.count ?? null,
        itemStyle:{opacity:props.topic && props.topic!==name ? .38 : i===props.selected ? 1 : .78}
      }))
    }))
  },true)
  distribution.setOption({
    tooltip:{...tooltip,formatter:'{b}\n{c} 条 · {d}%'},
    series:[{type:'pie',radius:'82%',label:{show:false},showEmptyCircle:false,
      itemStyle:{borderWidth:2,borderColor:'#fff'},data:rows.value.map(r=>({
        name:r.label,value:r.count,itemStyle:{color:color(r.label),opacity:props.topic && props.topic!==r.label ? .48 : 1}
      }))}]
  },true)
}
onMounted(()=>{
  chart=init(bars.value!)
  distribution=init(pie.value!)
  chart.on('click',event=>emit('pick',event.dataIndex,event.seriesName || ''))
  distribution.on('click',event=>emit('pick',props.selected,event.name===props.topic?'':event.name))
  observer=new ResizeObserver(()=>{chart.resize();distribution.resize()})
  observer.observe(bars.value!)
  observer.observe(pie.value!)
  draw()
})
watch(()=>[props.periods,props.selected,props.topic],draw,{flush:'post'})
onBeforeUnmount(()=>{observer.disconnect();chart.dispose();distribution.dispose()})
</script>

<template>
  <div class="plots">
    <div>
      <h3>{{ weekly ? '近 4 周 · 周一开始' : '近 5 天' }} · 上榜帖子数</h3>
      <div ref="bars" class="plot" role="img" aria-label="各期议题堆积柱状图"></div>
      <div class="dates">
        <button v-for="(p,i) in periods" :key="p.start" :disabled="!p.data" :aria-pressed="i===selected"
          :title="p.start" @click="emit('pick',i,'')">{{ p.start.slice(5) }}<small>{{ p.reason || (p.data?.composition.reduce((n,r)=>n+r.count,0) + ' 条') }}</small></button>
      </div>
    </div>
    <div>
      <h3>{{ periods[selected].start }}{{ weekly ? ' 当周' : '' }} · 议题占比</h3>
      <div ref="pie" class="plot" role="img" aria-label="所选期间议题占比饼图"></div>
      <p>{{ total ? '共展示 ' + total + ' 条帖子' : '暂无达到展示门槛的议题' }}</p>
    </div>
  </div>
  <div class="legend"><span v-for="name in names" :key="name"><i :style="{background:color(name)}"/>{{ name }}</span></div>
</template>

<style scoped>
.plots{display:grid;grid-template-columns:minmax(0,1.65fr) minmax(0,1fr);gap:18px}
.plot{height:226px;width:100%}
h3,p{font-size:.88rem;text-align:center;margin:10px 0;color:var(--navy)}
.dates{display:flex;margin:0 14px 0 36px}
.dates button{flex:1;min-width:0;padding:6px 0;border:0;border-radius:9px;background:none;color:var(--navy);font-size:clamp(10px,1vw,13px)}
.dates button[aria-pressed=true]{background:#e6effb;color:#215492;font-weight:650}
small{display:block;margin-top:4px;font-size:inherit}
.legend{display:flex;flex-wrap:wrap;gap:8px 15px;margin-top:18px;color:var(--muted);font-size:.8rem}
i{display:inline-block;width:9px;height:9px;border-radius:3px;margin-right:5px}
@media(max-width:1080px){.plots{grid-template-columns:minmax(0,1fr)}.plot{height:190px}}
</style>
