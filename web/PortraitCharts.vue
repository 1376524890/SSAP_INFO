<script setup lang="ts">
import { computed, defineAsyncComponent, ref } from 'vue'
import type { Answer } from './api'
const Trend = defineAsyncComponent(() => import('./Trend.vue'))
type Group = NonNullable<Answer['portrait']>['evidence'][number]
type Portrait = NonNullable<Answer['portrait']>
const props = defineProps<{ groups:Group[]; links?:Portrait['links']; issues?:Portrait['issues'] }>()
function showSource(id:number) {
  const group = props.groups.find(g => g.id===id)
  if (group) reveal(group)
}
const selected = ref<number>()
const terms = computed(() => [...new Set(props.groups.map(g => g.term).filter(t => /^20\d{2}-[12]$/.test(t)))].sort())
const categories = computed(() => [...new Set(props.groups.map(g => g.category))])
const count = computed(() => props.groups.reduce((n,g) => n + g.rows.length, 0))
const highlights = computed(() => props.groups.filter(g => g.category==='荣誉').flatMap(g =>
  g.rows.map(row => ({group:g, row}))).reverse().slice(0,4))
const awardColors = ['#245ba7','#168478','#8759ac','#c37b24','#667993']
const awards = computed(() => {
  const counts = new Map<string,number>()
  const awardTerms = new Set<string>()
  for (const group of props.groups) {
    if (group.category !== '荣誉') continue
    awardTerms.add(group.term)
    for (const row of group.rows) counts.set(row.item, (counts.get(row.item) ?? 0)+1)
  }
  const entries = Array.from(counts, ([name,n]) => ({name,n})).sort((a,b)=>b.n-a.n)
  const total = entries.reduce((sum,entry)=>sum+entry.n,0)
  if (entries.length>5) {
    const rest = entries.splice(4)
    entries.push({name:'其他荣誉',n:rest.reduce((sum,e)=>sum+e.n,0)})
  }
  let offset=0
  const segments=entries.map(({name,n},i)=>{
    const length=100*n/total
    const segment={name,n,length,offset,color:awardColors[i]}
    offset+=length
    return segment
  })
  return {total,segments,term:awardTerms.size===1 ? [...awardTerms][0] : ''}
})
const groupsByCategory = computed(() => categories.value.map(category => {
  const groups = props.groups.filter(g => g.category===category)
  return {category, groups, total:groups.reduce((n,g) => n+g.rows.length,0)}
}).sort((a,b) => b.total-a.total))
const period = computed(() => {
  const dates = terms.value
  if (!dates.length) return []
  const start = Number(dates[0].slice(0,4))*2 + Number(dates[0].at(-1))-1
  const end = Number(dates.at(-1)!.slice(0,4))*2 + Number(dates.at(-1)!.at(-1))-1
  return Array.from({length:end-start+1}, (_,i) => Math.floor((start+i)/2)+'-'+((start+i)%2+1))
})
const charts = computed(() => (['mean','credits'] as const).map(key => {
  const points = period.value.map(term => props.groups.find(g => g.term===term && g[key]!=null))
  const title = key==='mean' ? '已登记课程平均分' : '当期登记学分'
  return {key, points, title, series:[{name:title,style:key==='mean'?0:2, values:points.map(g=>g?.[key]??null)}]}
}).filter(chart=>chart.points.filter(Boolean).length>=2))
const details = ref<HTMLDetailsElement[]>([])
function reveal(group:Group) {
  selected.value=group.id
  const el=details.value.find(element=>element.dataset.group===String(group.id))
  if (!el) return
  el.open=true
  el.scrollIntoView({block:'nearest'})
  el.querySelector('summary')?.focus({preventScroll:true})
}
</script>
<template>
  <section class="growth" aria-label="成长图表与依据">
    <header><h3>档案记录分布</h3><span>{{ count }} 条记录 · {{ categories.length }} 个领域 · {{ terms.length }} 个明确学期</span></header>
    <figure v-if="awards.total" class="award-chart" aria-label="荣誉分布图">
      <svg viewBox="0 0 148 148" role="img" :aria-label="'按奖项名称统计，共 '+awards.total+' 条荣誉记录'">
        <g transform="rotate(-90 74 74)" fill="none" stroke-width="16">
          <circle v-for="part in awards.segments" :key="part.offset" cx="74" cy="74" r="61" pathLength="100"
            :stroke="part.color" :stroke-dasharray="(part.length - (awards.segments.length>1 ? Math.min(0.8, part.length/5) : 0))+' 100'"
            :stroke-dashoffset="-part.offset"><title>{{ part.name }} · {{ part.n }} 条</title></circle>
        </g>
        <text x="74" y="78" text-anchor="middle" fill="#143d69" font-size="32" font-weight="650">{{ awards.total }}</text>
        <text x="74" y="99" text-anchor="middle" fill="#53697f" font-size="13">荣誉记录</text>
      </svg>
      <figcaption>
        <h4>荣誉分布<span v-if="awards.term"> · {{ awards.term }}</span></h4>
        <div v-for="part in awards.segments" :key="part.offset" class="award-key">
          <i :style="{backgroundColor:part.color}"></i><span>{{ part.name }}</span><b>{{ part.n }} 条</b>
        </div>
      </figcaption>
    </figure>
    <section v-if="links?.length || issues?.length" class="relationships">
      <h4>成长经历之间的联系</h4>
      <article v-for="(link,i) in links" :key="i">
        <div class="path">
          <button type="button" @click="showSource(link.start.group)">{{ link.start.term }} · {{ link.start.category }}<strong>{{ link.start.item }}</strong></button>
          <span>{{ link.relation }}</span>
          <button type="button" @click="showSource(link.end.group)">{{ link.end.term }} · {{ link.end.category }}<strong>{{ link.end.item }}</strong></button>
        </div>
        <p v-if="link.task">个人任务 · {{ link.task }}</p>
        <p v-if="link.skill">涉及能力 · {{ link.skill }}</p>
        <small>关联依据 · {{ link.basis }}</small>
      </article>
      <div v-for="(issue,i) in issues" :key="i"><button type="button" @click="showSource(issue.group)">待核实 · {{ issue.item }} · {{ issue.reason }}</button></div>
    </section>
    <small v-if="categories.length>1 || links?.length || terms.length>1">时间先后和材料关联只能说明经历的联系，尚无法确定其中的因果关系。</small>
    <div v-if="categories.length>1" class="bars">
      <div v-for="item in groupsByCategory" :key="item.category" class="bar">
        <span>{{ item.category }}</span>
        <div><i :style="{width:100*item.total/groupsByCategory[0].total+'%'}"></i></div>
        <b>{{ item.total }} 条</b>
      </div>
      <small>按已入档条数统计，记录数量不代表能力水平。</small>
    </div>
    <div v-if="categories.length===1 && !charts.length && !highlights.length" class="bars">
      <div v-for="group in groups" :key="group.id" class="bar">
        <button type="button" @click="reveal(group)">{{ group.term }}</button>
        <div><i :style="{width:100*group.rows.length/count+'%'}"></i></div>
        <b>{{ group.category }} · {{ group.rows.length }} 条</b>
      </div>
    </div>
    <div v-if="highlights.length" class="honours">
      <h4>荣誉时间线</h4>
      <button v-for="{group,row} in highlights" :key="group.id+'-'+row.item" type="button" @click="reveal(group)">
        <span>{{ group.term }}</span><strong>{{ row.item }}</strong><span>{{ row.value }}</span>
        <small v-if="row.payment">{{ row.payment }}</small>
      </button>
    </div>
    <section v-for="chart in charts" :key="chart.key" class="metric">
      <h4>{{ chart.title }}</h4>
      <Trend :type="chart.key==='mean'?'line':'bar'" :title="chart.title" :labels="period" :series="chart.series" hide-values />
      <div class="points">
        <template v-for="(group,i) in chart.points" :key="period[i]">
          <button v-if="group" type="button" @click="reveal(group)">{{ group.term }} · {{ group[chart.key] }}{{ chart.key==='mean'?' 分':' 学分' }}（{{ group.rows.length }} 条）</button>
          <span v-else>{{ period[i] }} 暂无数据</span>
        </template>
      </div>
      <small v-if="chart.key==='mean'">按各学期已登记的数字成绩计算算术平均值，课程构成可能不同。</small>
    </section>
    <h4>成长记录与来源</h4>
    <details v-for="group in groups" :key="group.id" ref="details" :data-group="group.id" :class="{active:selected===group.id}">
      <summary>〔{{ group.id }}〕{{ group.term }} · {{ group.category }}（{{ group.rows.length }} 条）</summary>
      <ul>
        <li v-for="row in group.rows" :key="row.item">
          <strong>{{ row.item }}</strong> · {{ row.value }}<template v-if="row.payment"> · {{ row.payment }}</template>
          <span v-for="(value,key) in row.attributes" :key="key"> · {{ key }} {{ value }}</span>
          <small>{{ row.source }} · 批次 {{ row.batch }}</small>
        </li>
      </ul>
    </details>
  </section>
</template>
<style scoped>
.award-chart { margin:12px 0; padding:14px; border:1px solid var(--border); border-radius:12px; background:var(--surface); display:flex; align-items:center; flex-wrap:wrap; justify-content:center; gap:12px 22px }
.award-chart svg { flex:0 1 148px; width:148px; max-width:100%; height:auto }
.award-chart figcaption { flex:1 1 205px; min-width:0 }
.award-chart h4 { margin:0 0 10px }
.award-key { display:grid; grid-template-columns:10px minmax(0,1fr) auto; align-items:center; gap:8px; padding:5px 0 }
.award-key i { width:10px; height:10px; border-radius:3px }
.award-key b { font-variant-numeric:tabular-nums }
.growth { margin:8px 0 18px; border-bottom:1px solid var(--border); padding-bottom:12px; overflow-wrap:anywhere; font-size:.86rem; min-width:0 }
header,.points { display:flex; flex-wrap:wrap; align-items:center; gap:6px 12px }
header { justify-content:space-between }
h3,h4 { font-size:.94rem; margin:0; color:var(--navy) }
h4 { margin:16px 0 8px }
header span,small,.points span { font-size:.79rem; color:var(--muted) }
small { display:block; margin-top:5px }
.bars,.metric { margin-top:10px; padding:12px; border-radius:10px; background:var(--surface) }
.bar { display:grid; grid-template-columns:5em 1fr auto; align-items:center; gap:10px; margin-bottom:8px; font-variant-numeric:tabular-nums }
.bar div,.bar i { height:9px; border-radius:5px; background:#e1eaf4 }
.bar i { display:block; background:#3875b3 }
.bar:nth-child(even) i { background:#23827c }
button { cursor:pointer; font:inherit; color:var(--blue); background:transparent; border:0 }
.honours button { display:grid; grid-template-columns:5em minmax(0,1fr) auto; gap:3px 10px; text-align:left; width:calc(100% - 8px); margin-left:7px; position:relative; border-left:2px solid #accae2; padding:9px 0 9px 15px; border-radius:0 }
.honours button::before { content:''; width:10px; height:10px; border-radius:50%; background:#287ab3; position:absolute; left:-6px; top:14px }
.honours small { grid-column:2/-1; margin:0 }
.honours button:hover,.points button:hover { background:#eaf3fc }
.points button { padding:5px; background:white; border-radius:6px }
.metric h4 { margin:0 }
.metric :deep(.trend) { height:190px }
details { margin:6px 0; padding:8px; background:var(--surface); border-radius:8px }
details.active[open] { box-shadow:inset 3px 0 #3875b3 }
summary { cursor:pointer; color:var(--blue); font-weight:600 }
ul { padding-left:22px; max-height:18rem; overflow:auto }
li { margin-bottom:10px }
 .relationships article { padding:12px; margin:8px 0; background:var(--surface); border-radius:10px }
.path { display:grid; grid-template-columns:minmax(0,1fr) auto minmax(0,1fr); align-items:center; gap:8px }
.path span { color:#14665b; font-weight:600 }
.path button { border:1px solid var(--border); border-radius:8px; padding:8px; text-align:left; background:white; overflow-wrap:anywhere }
.path strong { display:block; margin-top:4px }
.relationships p { margin:8px 0 0 }
@media(max-width:550px) {
  .path { grid-template-columns:1fr }
  .path span { text-align:center }
  .honours button { grid-template-columns:1fr }
  .honours small { grid-column:auto }
}
</style>
