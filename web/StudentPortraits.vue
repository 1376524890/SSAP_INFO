<script setup lang="ts">
import { computed, onMounted, onBeforeUnmount, ref, watch, nextTick } from 'vue'
import { api, type Answer } from './api'
import PortraitCharts from './PortraitCharts.vue'
import AnswerText from './AnswerText.vue'

const emit = defineEmits<{ask:[question:string]}>()
function continueQuestion() {
  const text = selected.value
    ? '请结合成长记录，分析学号' + selected.value.login + '的成长经历及相关政策依据'
    : scope.value + ' ' + (question.value || '请结合成长记录和学校政策提出教师跟进建议')
  emit('ask', text)
}
const states = {initial:'待生成', pending:'待更新', running:'正在生成', retry:'等待重试', ready:'已更新'}
type Student = {state:keyof typeof states; generated:string|null; changed:string; login:string; name:string; grade:string; classroom:string; major:string; records:[string,string,number][]}
type Directory = {department:string; fields:Record<string,string>; students:Student[]}
const data = ref<Directory>()
const grade = ref(''), classroom = ref(''), search = ref(''), question = ref('')
const page = ref(0), size = 8
const selected = ref<Student>()
const result = ref<Answer>(), error = ref(''), busy = ref(false)
const detail = ref<HTMLElement>()
let pending: AbortController | undefined
function reset() {
  pending?.abort()
  busy.value = false
  error.value = ''
  result.value = undefined
}
async function load() {
  reset()
  data.value = undefined
  grade.value = classroom.value = search.value = ''
  selected.value = undefined
  const controller = pending = new AbortController()
  try {
    data.value = await api<Directory>('/api/staff/portraits', {signal:controller.signal})
  } catch (reason) {
    if (!controller.signal.aborted) error.value = (reason as Error).message
  }
}
onMounted(load)
onBeforeUnmount(() => pending?.abort())
const all = computed(() => data.value?.students ?? [])
const unique = (items:string[]) => [...new Set(items)].sort((a,b) => a.localeCompare(b,'zh-CN',{numeric:true}))
const grades = computed(() => unique(all.value.map(s => s.grade)).reverse())
const year = computed(() => all.value.filter(s => !grade.value || s.grade === grade.value))
const classes = computed(() => unique(year.value.map(s => s.classroom)))
const group = computed(() => year.value.filter(s => !classroom.value || s.classroom === classroom.value))
const scope = computed(() => [data.value?.department, grade.value, classroom.value].filter(Boolean).join(' · '))
const matched = computed(() => group.value.filter(s => [s.name,s.login,s.major].some(t => t.includes(search.value.trim()))))
const visible = computed(() => matched.value.slice(page.value * size,(page.value+1)*size))
watch([grade,classroom,search], () => { page.value = 0 })
watch([grade,classroom], () => {
  reset()
  selected.value = undefined
  search.value = question.value = ''
})
function chooseYear(value:string) {
  classroom.value = ''
  grade.value = value
}
const count = (s:Student) => s.records.reduce((n,r) => n+r[2],0)
const covered = (items:Student[]) => items.filter(s => s.records.length).length
const pct = (n:number,total=group.value.length) => total ? Math.round(1000*n/total)/10 : 0
const coverage = computed(() => covered(group.value))
const categories = computed(() => Object.entries(data.value?.fields ?? {}).map(([key,label]) => ({
  label, n:group.value.filter(s => s.records.some(r => r[0]===key)).length
})).sort((a,b) => b.n-a.n))
const terms = computed(() => {
  const sums = new Map<string,number>()
  for (const s of group.value) for (const [,term,n] of s.records) sums.set(term,(sums.get(term) ?? 0)+n)
  const max = Math.max(1,...sums.values())
  return [...sums].sort(([a],[b]) => a.localeCompare(b,'en')).map(([term,n]) => ({term,n,height:100*n/max}))
})
function selectGroup(label:string) {
  if (grade.value) classroom.value = label
  else chooseYear(label)
}
const comparisons = computed(() => (grade.value ? classes.value : grades.value).map(label => {
  const list = year.value.filter(s => (grade.value ? s.classroom : s.grade)===label)
  return {label,n:list.length,covered:covered(list),rate:pct(covered(list),list.length)}
}))
async function analyse(person?:Student) {
  reset()
  selected.value = person
  busy.value = true
  const controller = pending = new AbortController()
  await nextTick()
  if (controller.signal.aborted) return
  detail.value?.scrollIntoView({block:'nearest'})
  try {
    const answer = await api<Answer & {generatedAt?:string}>('/api/staff/portraits/analyse', {
      method:'POST', signal:controller.signal, headers:{'Content-Type':'application/json'},
      body:JSON.stringify({grade:grade.value,classroom:classroom.value,login:person?.login || '',question:person ? '' : question.value})
    })
    if (!controller.signal.aborted) {
      result.value = answer
      if (person && answer.generatedAt) {
        person.generated = answer.generatedAt
        person.state = 'ready'
      }
    }
  } catch (reason) {
    if (!controller.signal.aborted) error.value = (reason as Error).message
  } finally { if (!controller.signal.aborted) busy.value = false }
}
</script>

<template>
  <div class="portraits">
    <div class="line heading">
      <div><h1>学生画像</h1><span>{{ scope || '成长档案' }}</span></div>
      <div class="filters">
        <select aria-label="入学年级" :value="grade" @change="chooseYear(($event.target as HTMLSelectElement).value)">
          <option value="">全部年级</option><option v-for="g in grades" :key="g" :value="g">{{ g }}</option>
        </select>
        <select v-model="classroom" aria-label="班级"><option value="">全部班级</option><option v-for="c in classes" :key="c">{{ c }}</option></select>
        <button @click="load">刷新数据</button>
      </div>
    </div>
    <p v-if="!data" role="status">{{ error || '正在读取本院名册与成长记录…' }}</p>
    <p v-else-if="!all.length" class="panel">本院暂无在读学生，请核对学生名册和学院归属。</p>
    <template v-else>
      <section class="summary">
        <div><span>在读学生</span><strong>{{ group.length }} <small>人</small></strong></div>
        <div><span>已有成长记录</span><strong>{{ coverage }} <small>人</small></strong></div>
        <div><span>成长记录总量</span><strong>{{ group.reduce((n,s) => n+count(s),0) }} <small>条</small></strong></div>
        <div class="ringbox"><div><span>档案覆盖率</span><strong>{{ pct(coverage) }}%</strong></div>
          <i :style="{background:'conic-gradient(#69e1cd '+pct(coverage)+'%,#ffffff30 0)'}"></i>
        </div>
      </section>
      <div class="charts">
        <section class="panel">
          <div class="line"><h2>成长领域</h2><span>有记录人数 / 在读人数</span></div>
          <div v-for="c in categories" :key="c.label" class="bar">
            <b>{{ c.label }}</b><meter min="0" :max="group.length" :value="c.n" :aria-label="c.label"></meter>
            <span>{{ c.n }} 人</span><strong>{{ pct(c.n) }}%</strong>
          </div>
        </section>
        <section class="panel history">
          <div class="line"><h2>学期分布</h2><span>成长记录 · 条</span></div>
          <div v-if="terms.length" class="columns">
            <div v-for="t in terms" :key="t.term" :title="t.term+' · '+t.n+' 条'">
              <b>{{ t.n }}</b><i :style="{height:t.height+'%'}"></i><span>{{ t.term }}</span>
            </div>
          </div>
          <p v-else>当前范围暂无成长记录。</p>
          <span>同一名学生可涉及多个领域。缺少记录的经历无法纳入统计。</span>
        </section>
      </div>
      <section class="panel compare">
        <div class="line"><h2>{{ grade ? '班级' : '年级' }}对比</h2><span>选择分组查看详情 · 有记录人数 / 总人数</span></div>
        <div class="tiles">
          <button v-for="g in comparisons" :key="g.label" :aria-pressed="classroom===g.label"
            @click="selectGroup(g.label)">
            <b>{{ g.label }}</b><strong>{{ g.rate }}%</strong>
            <meter min="0" max="100" :value="g.rate" :aria-label="g.label"></meter>{{ g.covered }} / {{ g.n }} 人
          </button>
        </div>
      </section>
      <section ref="detail" class="panel analyst" :aria-busy="busy">
        <div class="line"><h2>{{ selected ? selected.name+' · 个人成长画像' : '综合研判' }}</h2>
          <button v-if="selected" @click="reset(); selected=undefined">返回群体分析</button>
          <span v-else>{{ scope }}</span>
        </div>
        <form v-if="!selected" @submit.prevent="analyse()">
          <input v-model="question" minlength="2" aria-label="分析关注点" maxlength="1000" :disabled="busy" placeholder="直接生成综合评估，或输入关注点，例如科研与竞赛有哪些共同参与情况？">
          <button class="primary" :disabled="busy">生成分析</button>
        </form>
        <p v-else>{{ selected.login }} · {{ selected.major }} · {{ selected.grade }} · {{ selected.classroom }}</p>
        <p v-if="busy" role="status">正在核对可用记录、分析成长经历与资料依据…</p>
        <p v-if="error" role="alert">{{ error }} <button v-if="selected" @click="analyse(selected)">重新分析</button></p>
        <article v-if="result" aria-live="polite">
          <PortraitCharts v-if="result.portrait?.evidence.length" :groups="result.portrait.evidence" :links="result.portrait.links" :issues="result.portrait.issues"/>
          <AnswerText :text="result.answer"/>
          <details v-if="result.sources?.length">
            <summary>资料依据 · {{ result.sources.length }} 项</summary>
            <ol><li v-for="source in result.sources" :key="source.title + source.version">
              {{ source.title }} · {{ source.publisher }} · {{ source.version }}
            </li></ol>
          </details>
          <button @click="continueQuestion">带入教师问答，查找相关资料 →</button>
        </article>
      </section>
      <section class="panel">
        <div class="line"><h2>学生名册 <small>{{ matched.length }} 人</small></h2><input v-model="search" type="search" placeholder="搜索姓名、学号或专业" aria-label="搜索学生"></div>
        <div class="scroll">
          <table><thead><tr><th>姓名</th><th>学号</th><th>年级</th><th>专业</th><th>班级</th><th>记录数</th><th>档案状态</th><th>成长档案</th></tr></thead>
            <tbody><tr v-for="s in visible" :key="s.login" :class="{active:selected?.login===s.login}">
              <td>{{ s.name }}</td><td>{{ s.login }}</td><td>{{ s.grade }}</td><td>{{ s.major || '待补充' }}</td><td>{{ s.classroom }}</td><td>{{ count(s) }}</td>
              <td :title="'数据更新于 '+new Date(s.changed).toLocaleString('zh-CN')">
                <b class="status" :class="s.state">{{ states[s.state] }}</b>
                <small v-if="s.generated" :title="'上次生成于 '+new Date(s.generated).toLocaleString('zh-CN')">{{ new Date(s.generated).toLocaleDateString('zh-CN') }}</small>
              </td>
              <td><button @click="analyse(s)">查看画像 →</button></td>
            </tr></tbody>
          </table>
        </div>
        <div v-if="matched.length" class="pager"><button :disabled="!page" @click="page--">上一页</button>{{ page+1 }} / {{ Math.ceil(matched.length/size) }}<button :disabled="(page+1)*size>=matched.length" @click="page++">下一页</button></div>
        <p v-else>当前范围内没有匹配的学生。</p>
      </section>
    </template>
  </div>
</template>

<style scoped>
.portraits { display:grid; grid-template-columns:minmax(0,1fr); gap:16px; color:#152e4e; font-variant-numeric:tabular-nums }
.line,.filters,.pager,form,.ringbox { display:flex; align-items:center; gap:10px; flex-wrap:wrap }
.line,.ringbox { justify-content:space-between }
.line { margin-bottom:14px }
.heading { margin:0 }
h1,h2,p { margin:0 }
h1 { font-size:1.75rem; letter-spacing:.025em }
h2 { font-size:1.08rem }
p,article { margin-top:14px; line-height:1.8 }
span,small,.pager { font-size:.84rem; color:#566e88; font-weight:450 }
button,input,select { border:1px solid #d7e2ef; border-radius:10px; padding:9px 14px; font:inherit; font-size:.9rem; background:white; color:#183c61; max-width:100%; min-width:0 }
button,select { cursor:pointer }
button:disabled { opacity:.54; cursor:default }
button:hover:not(:disabled),button[aria-pressed=true],tr.active { background:#edf6ff; border-color:#4384ce }
.summary,.charts { display:grid; gap:16px; grid-template-columns:repeat(2,minmax(0,1fr)) }
.summary { background:radial-gradient(ellipse at 95% 120%,#148680,transparent 53%),linear-gradient(114deg,#132e57,#235691); border-radius:20px; padding:26px 0; grid-template-columns:repeat(4,1fr); gap:0; color:white }
.summary>div { padding-inline:clamp(16px,2.4vw,40px) }
.summary>div+div { border-left:1px solid #ffffff33 }
.summary span,.summary small { color:#deedff }
.summary strong { display:block; font-size:clamp(1.6rem,2.5vw,2.45rem); margin-top:7px; line-height:1.2 }
.ringbox i { width:56px; aspect-ratio:1; border-radius:50%; mask:radial-gradient(closest-side,transparent 72%,black 74%) }
.panel { background:white; border:1px solid #e0e9f4; box-shadow:0 4px 14px #243d6205; border-radius:18px; padding:clamp(15px,1.65vw,26px); min-width:0 }
.bar { display:grid; grid-template-columns:5em 1fr 5em 4em; gap:10px; align-items:center; font-size:.87rem; margin-top:12px }
.bar strong,.bar span { text-align:right }
.bar b { font-weight:500 }
meter { width:100%; height:14px; border:none; background:transparent; accent-color:#3678c7 }
meter::-webkit-meter-bar { background:#edf3fa; border:none }
meter::-webkit-meter-optimum-value { background:linear-gradient(90deg,#3685df,#61aedf); border-radius:8px }
.history { display:flex; flex-direction:column; gap:12px }
.columns { display:flex; flex:1; align-items:center; overflow:auto; min-height:198px; padding:25px 0 28px; background:repeating-linear-gradient(0deg,#eaf0f7 0 1px,transparent 1px 25%) center/100% calc(100% - 53px) no-repeat }
.columns div { flex:1 0 76px; display:flex; flex-direction:column; justify-content:end; align-items:center; height:145px }
.columns i { flex-shrink:0; width:min(54%,54px); background:linear-gradient(#46b9ad,#22898c); border-radius:7px 7px 0 0; min-height:2px }
.columns span { margin-bottom:-24px; line-height:24px }
.columns b { font-size:.85rem; line-height:22px }
.tiles { display:flex; overflow:auto; gap:12px; padding:3px }
.tiles button { flex:1 0 175px; text-align:left; font-size:.84rem; line-height:1.8; max-width:320px }
.tiles strong { float:right; color:#237176 }
.tiles meter { display:block; margin:6px 0 }
.analyst { scroll-margin-top:105px; border-color:#c3d9f0; background:linear-gradient(110deg,#f8fbff,white) }
form input { flex:1 1 260px }
form .primary { background:#1e5598; color:white; border-color:transparent }
form .primary:hover:not(:disabled) { background:#153f77 }
.scroll,article { overflow:auto }
table { width:100%; white-space:nowrap; border-collapse:collapse; font-size:.9rem }
th,td { text-align:left; padding:10px 12px; border-bottom:1px solid #edf1f6 }
th { background:#f3f7fc }
td button { border:0; color:#18589f; padding:5px 0; background:transparent }
.pager { margin-top:14px; justify-content:end }
@media(max-width:980px) { .charts { grid-template-columns:100% } .ringbox i { display:none } }
@media(max-width:690px) {
  .summary { grid-template-columns:repeat(2,1fr); row-gap:20px }
  .summary>div:nth-child(3) { border:0 }
  .bar { gap:4px; grid-template-columns:4.4em 1fr 4em 3.8em; font-size:.8rem }
  .filters>* { flex:1; padding-inline:6px; white-space:nowrap }
  .line input,form button { width:100% }
}
.status { font-size:.8rem; font-weight:500; color:#885311; background:#fff4df; border-radius:6px; padding:3px 6px; margin-right:6px }
.status.ready { color:#116650; background:#e1f6ef }
.status.running { color:#1b5696; background:#e5f1ff }
.status.retry { color:#99351b; background:#ffece7 }
</style>
