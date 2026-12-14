<script setup lang="ts">
import {computed, onBeforeUnmount, onMounted, ref, watch} from 'vue'
import {init, use, graphic, color as tint, type EChartsType} from 'echarts/core'
import {CustomChart, type CustomSeriesOption} from 'echarts/charts'
import {GridComponent, TooltipComponent} from 'echarts/components'
import {CanvasRenderer} from 'echarts/renderers'
import type {PeriodEntry} from './campus-wall-types'

use([CustomChart, GridComponent, TooltipComponent, CanvasRenderer])
const props = defineProps<{periods:PeriodEntry[]; selected:number; topic:string; weekly:boolean}>()
const emit = defineEmits<{pick:[index:number, topic:string]}>()
const bars = ref<HTMLDivElement>()
const pie = ref<HTMLDivElement>()
const names = computed(() => [...new Set(props.periods.flatMap(p => p.data?.composition.map(c => c.label) ?? []))])
const rows = computed(() => props.periods[props.selected]?.data?.composition ?? [])
const total = computed(() => rows.value.reduce((sum, row) => sum + row.count, 0))
const palette = ['#3875df','#22a9a3','#8b78df','#ed9860','#58a6df','#cf709c','#61ad86','#5562af','#c5a342','#3787a5','#9e6baf','#7293c1']
function color(name:string) {
  const i = names.value.indexOf(name)
  return palette[i] ?? 'hsl(' + (175 + i * 47 % 165) + ',43%,' + (40 + i % 4 * 8) + '%)'
}
const totals = computed(() => props.periods.map(p => p.data?.composition.reduce((n,row)=>n+row.count,0) ?? 0))
const gradient = (base:string) => new graphic.LinearGradient(0,0,1,1,[
  {offset:0,color:tint.lift(base,.18)}, {offset:1,color:base}
])
const preview = (i:number, name:string, count:number) => ({
  formatter: () => props.periods[i].start + (props.weekly ? ' 当周' : '') + '\n' + name +
    '   ' + count + ' 条 · ' + (count * 100 / totals.value[i]).toFixed(1) + '%'
})
let chart:EChartsType, distribution:EChartsType, observer:ResizeObserver
type Render = NonNullable<CustomSeriesOption['renderItem']>

// Project each interval from the same value axis. Only the final interval has a cap.
const column:Render = (params,api) => {
  const [index,low,high] = [0,1,2].map(dim=>Number(api.value(dim)))
  const [cx,bottom] = api.coord([index,low])
  const top = api.coord([index,high])[1]
  const width = Math.min(58,(api.size!([1,0]) as number[])[0] * .5)
  const depth = Math.min(10,width * .25)
  const x = cx - (width + depth)/2
  const edge = x + width
  const base = color(params.seriesName)
  const opacity = props.topic && props.topic!==params.seriesName ? .42 : index===props.selected ? 1 : .84
  const face = (points:number[][],fill:string|ReturnType<typeof gradient>) => ({
    type:'polygon' as const, shape:{points}, style:{fill,opacity}, emphasis:{style:{opacity:1}}
  })
  const children = [
    face([[x,bottom],[x,top],[edge,top],[edge,bottom]],gradient(base)),
    face([[edge,bottom],[edge,top],[edge+depth,top-depth*.55],[edge+depth,bottom-depth*.55]],tint.lerp(.22,[base,'#10274c']))
  ]
  if (high===totals.value[index]) children.push(face([
    [x,top],[edge,top],[edge+depth,top-depth*.55],[x+depth,top-depth*.55]
  ],tint.lift(base,.36)))
  return {type:'group',children}
}

// Front-facing arcs form the side wall. The top and edge share one hit target.
const slice:Render = (params,api) => {
  const row = rows.value[params.dataIndex]
  const start = Number(api.value(0)), end = Number(api.value(1))
  const r = Math.min(api.getWidth()*.43,api.getHeight()*.52)
  const base = color(row.label)
  const active = props.topic===row.label
  const offset = active ? 7 : 0
  const angle = (start+end)/2
  const rise = Math.min(16,r*.15)
  const opacity = props.topic && !active ? .56 : 1
  const shape = {cx:0,cy:0,r,r0:0,startAngle:start,endAngle:end,clockwise:true}
  const left = Math.max(start,0), right = Math.min(end,Math.PI)
  const children = []
  if (right>left) {
    const steps = Math.ceil((right-left)*r/3)
    const arc = Array.from({length:steps+1},(_,i)=>{
      const a = left+(right-left)*i/steps
      return [Math.cos(a)*r,Math.sin(a)*r]
    })
    children.push({type:'polygon' as const, shape:{points:[...arc,...arc.map(([x,y])=>[x,y+rise]).reverse()]},
      style:{fill:tint.lerp(.27,[base,'#10274c']),opacity},emphasis:{style:{opacity:1}}})
  }
  children.push({type:'sector' as const,z2:2,shape,
    style:{fill:gradient(base),opacity,stroke:'#fff',lineWidth:1.6},
    emphasis:{style:{opacity:1,stroke:'#fff',lineWidth:3}}})
  return {type:'group',x:api.getWidth()/2+Math.cos(angle)*offset,
    y:api.getHeight()/2-rise*.4+Math.sin(angle)*offset*.78,scaleY:.78,children}
}
function draw() {
  const fontFamily = getComputedStyle(bars.value!).fontFamily
  const tooltip = {trigger:'item',renderMode:'richText',confine:true,backgroundColor:'#172a49',
    borderWidth:0,padding:[10,14],textStyle:{fontFamily,color:'#fff',fontSize:13,lineHeight:21}}
  const levels = props.periods.map(()=>0)
  chart.setOption({
    animation:false,textStyle:{fontFamily},tooltip,grid:{left:36,right:14,top:18,bottom:8},
    xAxis:{type:'category',data:props.periods.map(p=>p.start),show:false},
    yAxis:{type:'value',minInterval:1,axisLabel:{color:'#6d7e95'},splitLine:{lineStyle:{color:'#e6ecf4',type:'dashed'}}},
    series:names.value.map(name=>({
      type:'custom',name,renderItem:column,encode:{x:0,y:[1,2]},itemStyle:{color:color(name)},
      data:props.periods.flatMap((period,i)=>{
        const count = period.data?.composition.find(c=>c.label===name)?.count
        if (!count) return []
        const low = levels[i]
        levels[i]+=count
        return [{value:[i,low,levels[i]],tooltip:preview(i,name,count)}]
      })
    }))
  },true)
  let cursor = -Math.PI/2
  distribution.setOption({
    animation:false,tooltip,series:[{type:'custom',coordinateSystem:'none',renderItem:slice,
      data:rows.value.map(row=>{
        const start = cursor
        cursor+=2*Math.PI*row.count/total.value
        return {name:row.label,value:[start,cursor],tooltip:preview(props.selected,row.label,row.count)}
      })}]
  },true)
}
onMounted(()=>{
  chart=init(bars.value!)
  distribution=init(pie.value!)
  chart.on('click',event=>{
    if (Array.isArray(event.value) && event.seriesName) emit('pick',Number(event.value[0]),event.seriesName)
  })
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
          :title="p.start" @click="emit('pick',i,'')">{{ p.start.slice(5) }}<small>{{ p.reason || (totals[i] + ' 条') }}</small></button>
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
.plots{display:grid;grid-template-columns:minmax(0,1.65fr) minmax(0,1fr);gap:18px}.plots>div{min-width:0}.plots>div:last-child .plot{filter:drop-shadow(0 12px 9px #2343771a)}
.plot{height:clamp(222px,18vw,282px);width:100%}
h3,p{font-size:.88rem;text-align:center;margin:10px 0;color:var(--navy)}
.dates{display:flex;margin:0 14px 0 36px}
.dates button{flex:1;min-width:0;padding:6px 0;border:0;border-radius:9px;background:none;color:var(--navy);font-size:clamp(10px,1vw,13px)}
.dates button:enabled:hover{background:#ebf3ff}.dates button[aria-pressed=true]:enabled{background:#e2eeff;color:#174989;font-weight:650}
small{display:block;margin-top:4px;font-size:inherit}
.legend{display:flex;flex-wrap:wrap;gap:8px 15px;margin-top:18px;padding-top:16px;border-top:1px solid #e8eef8;color:var(--muted);font-size:.8rem}
i{display:inline-block;width:9px;height:9px;border-radius:3px;margin-right:5px}
@media(max-width:1080px){.plots{grid-template-columns:minmax(0,1fr)}.plot{height:218px}}
</style>
