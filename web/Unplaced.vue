<script setup lang="ts">
import { computed, nextTick, onMounted, ref } from 'vue'
import { api, dateTime } from './api'

import Icon from './Icon.vue'
interface Item { id:number; created_at:string; origin:string; origin_label:string; department:string; filename:string; locator:string
  evidence:string; seen:Record<string,unknown>; reason:string; suggestion:Record<string,string>; state:string; note:string; decided_at:string|null; decided_by:string|null }
interface Page { items:Item[]; counts:Record<string,number> }
const PLACEMENT: Record<string,string> = { records:'成长记录表', activities:'活动安排', contact:'联系方式', roster:'名册或名册扩展', library:'知识资料', ignore:'建议忽略' }
const KIND: Record<string,string> = { credits:'学分', courses:'选课', grades:'成绩', awards:'获奖', discipline:'处分', competitions:'竞赛', research:'科研',
  student_work:'学生工作', practice:'实习实践', hardship:'困难认定', funding:'资助申请与审核', disbursement:'实际发放', contact:'联系方式', activities:'活动安排' }
const base = location.pathname.startsWith('/admin') ? '/api/admin/unplaced' : '/api/staff/unplaced'
const roles: Record<string,string> = {item:'项目', value:'结果', attrs:'补充属性', login:'学号', name:'姓名', term:'学期'}
const confidence: Record<string,string> = {high:'高', medium:'中', low:'低'}
const labels = {pending:'待处理', accepted:'已归置', dismissed:'已忽略'}
type State = keyof typeof labels
type Action = 'accept' | 'dismiss' | 'reask'
const state = ref<State>('pending')
const size = 20
const page = ref(1)
const data = ref<Page>()
const rows = computed(() => data.value?.items ?? [])
const total = computed(() => data.value?.counts[state.value] ?? 0)
const pages = computed(() => Math.max(1, Math.ceil(total.value / size)))
const active = ref<number>()
const current = computed(() => rows.value.find(row => row.id === active.value))
const selected = ref<number[]>([])
const targets = computed(() => selected.value.length ? rows.value.filter(row => selected.value.includes(row.id))
  : current.value ? [current.value] : [])
const loading = ref(false), saving = ref(false)
const busy = computed(() => loading.value || saving.value)
const error = ref(''), result = ref('')
const list = ref<HTMLElement>(), detail = ref<HTMLElement>(), queue = ref<HTMLElement>()
function eligible(row:Item) {
  return row.origin === 'record_column' && !!row.suggestion.kind && !!row.suggestion.header && row.suggestion.placement !== 'ignore'
}
function suggestion(row:Item) {
  const s = row.suggestion
  if (!Object.keys(s).length) return '等待分析'
  return [PLACEMENT[s.placement], KIND[s.kind], s.header].filter(Boolean).join(' · ') || '需人工核对'
}
async function open(row:Item) {
  active.value = row.id
  await nextTick()
  if (detail.value) detail.value.scrollTop = 0
  if (matchMedia('(max-width:760px)').matches) detail.value?.scrollIntoView({block:'start'})
}
async function load(targetPage = page.value, keep = true, afterAction = false) {
  loading.value = true
  error.value = ''
  if (!afterAction) result.value = ''
  selected.value = []
  const previous = keep ? active.value : undefined
  const index = keep ? rows.value.findIndex(row => row.id === previous) : 0
  if (!keep || afterAction) { data.value = undefined; active.value = undefined }
  try {
    const read = (n:number) => api<Page>(base + '?state=' + state.value + '&limit=' + size + '&offset=' + (n-1)*size)
    let response = await read(targetPage)
    const last = Math.max(1, Math.ceil((response.counts[state.value] || 0) / size))
    if (targetPage > last) { targetPage = last; response = await read(last) }
    data.value = response
    page.value = targetPage
    const next = rows.value.find(row => row.id === previous) ?? rows.value[Math.max(0, Math.min(index, rows.value.length-1))]
    active.value = next?.id
    await nextTick()
    if (!keep && list.value) list.value.scrollTop = 0
    if (detail.value && previous !== active.value) detail.value.scrollTop = 0
    if (keep) list.value?.querySelector('[aria-pressed="true"]')?.scrollIntoView({block:'nearest'})
  } catch (e) { error.value = (e as Error).message }
  finally { loading.value = false }
}
async function act(action:Action) {
  const ids = targets.value.map(row => row.id)
  if (busy.value || !ids.length) return
  const verb = {accept:'按建议归置', dismiss:'忽略', reask:'重新分析'}[action]
  if ((action === 'dismiss' || ids.length > 1) && !confirm('确认' + verb + '所选的 ' + ids.length + ' 项资料？')) return
  saving.value = true
  error.value = result.value = ''
  try {
    const response = await api<{decided:number; placed:number; left:number[]}>(base, {
      method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify({ids, action}) })
    result.value = action === 'accept' ? '已归置 ' + response.placed + ' 项' + (response.left.length ? '，另有 ' + response.left.length + ' 项需要人工核对' : '')
      : action === 'dismiss' ? '已忽略 ' + response.decided + ' 项' : '已提交重新分析，稍后刷新查看建议。'
    await load(page.value, true, true)
  } catch (e) { error.value = (e as Error).message }
  finally { saving.value = false }
}
onMounted(() => load(1, false))
</script>
<template>
  <div class="review-grid unplaced" aria-label="资料归置工作区">
    <section ref="queue" class="card review-queue" aria-labelledby="unplaced-title">
      <header class="review-header">
        <h2 id="unplaced-title">归置列表</h2>
        <button type="button" class="button secondary" :disabled="busy" @click="load()">刷新</button>
      </header>
      <label class="review-filter">处理状态
        <select v-model="state" :disabled="busy" @change="load(1,false)">
          <option v-for="(label,key) in labels" :key="key" :value="key">{{ label }}{{ data ? '（' + (data.counts[key] || 0) + '）' : '' }}</option>
        </select>
      </label>
      <p v-if="error" role="alert" class="review-message">{{ error }}</p>
      <p v-if="loading && !data" class="review-message" role="status">正在读取资料…</p>
      <p v-else-if="data && !rows.length" class="review-message" role="status">暂无{{ labels[state] }}的资料。</p>
      <label v-if="state==='pending' && rows.length" class="select-page">
        <input type="checkbox" :disabled="busy" :checked="selected.length===rows.length" :indeterminate="selected.length>0 && selected.length<rows.length"
          @change="selected = selected.length===rows.length ? [] : rows.map(row => row.id)">全选本页 · 已选 {{ selected.length }} 项
      </label>
      <ul v-if="rows.length" class="review-list" ref="list">
        <li v-for="row in rows" :key="row.id">
          <input v-if="state==='pending'" v-model="selected" type="checkbox" :value="row.id" :disabled="busy" :aria-label="'选择待归置 ' + row.id">
          <button type="button" :disabled="busy" :aria-pressed="row.id===active" @click="open(row)">
            <strong>{{ row.filename || row.locator || row.origin_label }}</strong>
            <span>{{ row.origin_label }} · {{ dateTime(row.created_at) }}</span>
            <span v-if="state==='pending'" class="review-relevance" :class="eligible(row) ? 'approve' : 'review'">{{ suggestion(row) }}</span>
          </button>
        </li>
      </ul>
      <nav v-if="rows.length" class="review-pages" aria-label="归置列表翻页">
        <button class="button secondary" type="button" :disabled="busy || page===1" @click="load(page-1,false)">上一页</button>
        <span>{{ page }} / {{ pages }}</span>
        <button class="button secondary" type="button" :disabled="busy || page>=pages" @click="load(page+1,false)">下一页</button>
      </nav>
    </section>
    <article ref="detail" class="card review-detail" aria-label="归置详情" tabindex="-1">
      <button v-if="current" type="button" class="button secondary review-back" @click="queue?.scrollIntoView({block:'start'})">返回归置列表</button>
      <p v-if="result" class="review-success" role="status">{{ result }}</p>
      <template v-if="current">
        <header class="review-header">
          <div><p class="eyebrow">{{ current.origin_label }} · #{{ current.id }}</p><h2>{{ current.filename || current.locator || '资料详情' }}</h2></div>
          <span class="review-badge">{{ labels[state] }}</span>
        </header>
        <dl class="ticket-meta">
          <dt>所属学院</dt><dd>{{ current.department || '未指定' }}</dd>
          <dt>登记时间</dt><dd>{{ dateTime(current.created_at) }}</dd>
          <template v-if="current.locator"><dt>原文位置</dt><dd>{{ current.locator }}</dd></template>
          <template v-if="current.decided_at"><dt>处理时间</dt><dd>{{ dateTime(current.decided_at) }}</dd></template>
          <template v-if="current.decided_by"><dt>处理人</dt><dd>{{ current.decided_by }}</dd></template>
        </dl>
        <section class="review-evidence"><h3>未能归置的原因</h3><p>{{ current.reason || current.origin_label }}</p></section>
        <section v-if="state==='pending' || current.suggestion.placement" class="review-evidence">
          <h3>归置建议</h3><p>{{ suggestion(current) }}</p>
          <p v-if="current.suggestion.reason">{{ current.suggestion.reason }}</p>
          <p v-if="eligible(current)">下次导入同类表格时，将此列识别为“{{ roles[current.suggestion.role] || '补充属性' }}”。</p>
          <p v-if="current.suggestion.confidence">置信度 {{ confidence[current.suggestion.confidence] || current.suggestion.confidence }}</p>
        </section>
        <section class="review-evidence"><h3>原始内容</h3><p class="preserve">{{ current.evidence || '未提取到正文。' }}</p></section>
        <p v-if="current.note" class="review-message">{{ current.note }}</p>
        <div v-if="state==='pending'" class="actions">
          <strong>{{ selected.length ? '处理勾选的 ' + selected.length + ' 项' : '处理当前资料' }}</strong>
          <button class="button" type="button" :disabled="busy || !targets.every(eligible)" @click="act('accept')">按建议归置</button>
          <button class="button secondary" type="button" :disabled="busy" @click="act('reask')">重新分析</button>
          <button class="button secondary" type="button" :disabled="busy" @click="act('dismiss')">忽略</button>
          <p v-if="!targets.every(eligible)" class="eligibility">仅识别出记录类别和表头的列可直接归置。</p>
        </div>
      </template>
      <div v-else-if="data" class="review-empty"><Icon name="guide" /><h2>{{ state==='pending' ? '暂无待处理资料' : '暂无处理记录' }}</h2>
        <p>{{ state==='pending' ? '上传或采集时未能识别的内容会显示在这里。' : '可以切换处理状态查看其他资料。' }}</p>
      </div>
    </article>
  </div>
</template>
<style scoped src="./review-workspace.css"></style>
<style scoped>
.review-queue { scroll-margin-top:115px }
.review-list li,.select-page,.actions { display:flex; align-items:center; gap:8px }
.review-list li,.review-list button,.ticket-meta dd { min-width:0 }
.review-list strong { overflow:hidden; white-space:nowrap; text-overflow:ellipsis }
.review-list button { grid-template-columns:minmax(0,1fr) }
.select-page { margin-top:12px; font-size:.82rem; color:var(--muted) }
.unplaced input[type="checkbox"] { width:16px; height:16px; flex:none; accent-color:var(--blue) }
.preserve { white-space:pre-wrap; overflow-wrap:anywhere }
.actions { flex-wrap:wrap; padding-top:16px; font-size:.84rem }
.eligibility { font-size:.8rem; color:var(--muted) }
.actions strong,.actions p { flex-basis:100%; margin:0 }
.review-empty { height:100% }
</style>
