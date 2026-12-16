<script setup lang="ts">
import { computed, ref, onMounted, onBeforeUnmount } from 'vue'
import { api } from './api'

const props = defineProps<{teacher?:boolean}>()
const endpoint = props.teacher ? '/api/staff/tasks' : '/api/admin/tasks'
const reviewUrl = props.teacher ? '/staff/materials?view=review&ticket=' : '/admin/?view=review&ticket='
interface Task {
  id:number; kind:string; title:string; state:string; started:string; phase?:string
  depth?:number; page_limit?:number; single_page?:boolean; reused?:number; added?:number; revised?:number
  total?:number; completed?:number; daily?:boolean; daily_time?:string; next_run?:string; message?:string
  articles?:number; errors?:number; scope?:string; board?:string; run_id?:string
  result_id?:string; collection_status?:string
}
interface Page {
  id:number; title:string; url:string; parent_url?:string; stage:string; issued?:string; ticket?:number; checked?:string
  status?:string; state?:string; indexed?:boolean; index_error?:boolean; extraction_ok?:boolean; auto_approved?:boolean
  effective_on?:string; expires_on?:string
}
interface Queue {items:Task[]; pages:Page[]; history:{started:string;state:string;total:number}[]; today:string}
const labels:Record<string,string> = {
  queued:'等待执行', running:'执行中', paused:'已暂停', done:'已完成', partial:'部分完成',
  failed:'执行失败', retry:'等待重试', timeout:'索引超时', interrupted:'未确认完成',
  pending:'待审核', needs_edit:'已退回', rejected:'已拒绝', approved:'审核通过',
  published:'已发布', superseded:'已替换', withdrawn:'已撤回'
}
const kinds = props.teacher ? ['信息采集'] : ['全部','信息采集','数据分析','态势研判']
const filter = ref(kinds[0])
const selected = ref(Number(new URLSearchParams(location.search).get('selected')) || 0)
const data = ref<Queue>()
const rows = computed(() => data.value?.items.filter(row => filter.value === '全部' || filter.value === row.kind))
const error = ref('')
const pending = ref(false)
const stamp = (value:string) => new Date(value).toLocaleString('zh-CN',{timeZone:'Asia/Shanghai',hour12:false})
let timer:number
let sequence = 0
async function refresh() {
  const request = ++sequence
  try {
    const response = await api<Queue>(endpoint+'?selected='+selected.value)
    if (sequence === request) { data.value = response; error.value = '' }
  } catch (e) {
    if (sequence === request) { data.value = undefined; error.value = (e as Error).message }
  }
}
function expand(id:number) {
  selected.value = selected.value === id ? 0 : id
  if (data.value) { data.value.pages = []; data.value.history = [] }
  void refresh()
}
async function change(row:Task, action:string) {
  pending.value = true
  try {
    const wall = row.kind === '态势研判'
    await api(wall ? '/api/staff/campus-wall/'+action : endpoint+'/'+row.id+'/'+action, {
      method:'POST', headers:{'Content-Type':'application/json'},
      body:wall ? JSON.stringify({scope:row.scope,board:row.board,run_id:row.run_id}) : undefined
    })
    await refresh()
  } catch(e) { error.value = (e as Error).message }
  finally { pending.value = false }
}
const clocks = ref<Record<number,string>>({})
async function schedule(row:Task) {
  pending.value=true
  try {
    await api(endpoint+'/'+row.id+'/schedule', {method:'PUT',headers:{'Content-Type':'application/json'},
      body:JSON.stringify({time:clocks.value[row.id] || row.daily_time})})
    await refresh()
  } catch(e) { error.value=(e as Error).message }
  finally {pending.value=false}
}
async function cancel(row:Task) {
  const lines = [`取消「${row.title}」？任务会从队列移除，不再采集剩余网页，执行记录一并删除。`]
  if (['running','queued'].includes(row.state)) lines.push('正在处理的这一页会先完成。')
  if (row.articles) lines.push(`已关联的 ${row.articles} 张工单保留在资料审核中。`)
  if (!window.confirm(lines.join('\n'))) return
  if (selected.value === row.id) selected.value = 0
  await change(row, 'cancel')
}
function publication(page:Page) {
  if (!page.status) return ''
  if (page.status !== 'approved') return labels[page.status] + (page.extraction_ok === false ? ' · 需补充资料' : '')
  const day = data.value!.today
  const state = page.expires_on && page.expires_on < day ? '已过期'
    : page.effective_on && page.effective_on > day ? '待生效'
    : page.state === 'pending' ? '待发布' : labels[page.state!]
  return (page.auto_approved ? '自动通过，未经人工审核' : '审核通过') + ' · '+state+' · '+(page.index_error?'索引异常':page.indexed?'索引就绪':'索引未就绪')
}
onMounted(() => {
  void refresh()
  timer = window.setInterval(() => { if (!document.hidden && !pending.value) void refresh() }, 5000)
})
onBeforeUnmount(() => { clearInterval(timer); sequence++ })
</script>
<template>
  <section class="card queue" aria-label="任务进度">
    <div class="toolbar">
      <button v-for="kind in kinds" :key="kind" :aria-pressed="filter===kind" @click="filter=kind">{{ kind }}</button>
      <button class="refresh" @click="refresh">刷新</button>
    </div>
    <p v-if="error" role="alert">{{ error }}</p>
    <p v-else-if="!rows" role="status">正在读取任务…</p>
    <p v-else-if="!rows.length">暂无相关任务。可在提交资料时选择目录采集。</p>
    <article v-for="row in rows" :key="row.kind+row.id">
      <div class="summary">
        <div>
          <small>{{ row.kind }} · {{ stamp(row.started) }}</small>
          <h2>{{ row.title }}</h2>
          <small v-if="row.kind==='信息采集'">任务 #{{ row.id }} ·
            <template v-if="row.single_page">单页附件</template>
            <template v-else>深度 {{ row.depth || '不限' }} · {{ row.page_limit ? '最多 ' + row.page_limit + ' 页' : '页数不限' }}</template>
            {{ row.daily ? '' : ' · 仅本次' }}
          </small>
          <small v-if="row.daily">每日 {{ row.daily_time }}（UTC+8）<span v-if="['done','partial','failed'].includes(row.state) && row.next_run"> · 下次 {{ stamp(row.next_run) }}</span></small>
        </div>
        <div>
          <strong :data-state="row.state">{{ labels[row.state] }}</strong> {{ row.phase }}
          <template v-if="row.total">
            <progress :max="row.total" :value="row.completed"></progress>
            <small>{{ row.completed }} / {{ row.total }} 项
              <template v-if="row.articles !== undefined"> · 关联工单 {{ row.articles }} · 失败 {{ row.errors }}</template>
            </small>
          </template>
          <small v-if="row.kind==='信息采集'">新增 {{ row.added }} · 修订 {{ row.revised }} · 复用 {{ row.reused }}</small>
          <p v-if="row.message">{{ row.message }}</p>
        </div>
        <div class="actions" v-if="row.kind==='信息采集'">
          <button :aria-expanded="selected===row.id" @click="expand(row.id)">{{ selected===row.id?'收起':'查看明细' }}</button>
          <button v-if="['running','queued'].includes(row.state)" :disabled="pending" @click="change(row,'pause')">暂停后续网页</button>
          <button v-else-if="row.state==='paused'" :disabled="pending" @click="change(row,'resume')">继续采集</button>
          <button v-else :disabled="pending" @click="change(row,'restart')">重新采集</button>
          <label v-if="!teacher">北京时间 <input type="time" :value="clocks[row.id] || row.daily_time" @input="clocks[row.id]=($event.target as HTMLInputElement).value"></label>
          <button v-if="!teacher" :disabled="pending" @click="schedule(row)">保存每日时间</button>
          <button v-if="row.daily" :disabled="pending" @click="change(row,'daily')">{{ row.daily?'停止定期采集':'开启每日采集' }}</button>
          <button class="danger" :disabled="pending" @click="cancel(row)">取消任务</button>
        </div>
        <div class="actions" v-else-if="row.kind==='态势研判'">
          <button v-if="row.state==='timeout'" :disabled="pending" @click="change(row,'index-retry')">重试索引</button>
          <button v-if="row.state==='failed' && row.collection_status==='complete'" :disabled="pending" @click="change(row,'analysis-retry')">重试研判</button>
        </div>
      </div>
      <div v-if="row.kind==='信息采集' && selected===row.id" class="pages">
        <details v-if="data?.history.length">
          <summary>最近执行记录</summary>
          <p v-for="run in data.history" :key="run.started">{{ stamp(run.started) }} · {{ labels[run.state] }} · {{ run.total }} 项</p>
        </details>
        <div v-for="p in data?.pages" :key="p.id">
          <a :href="p.url" target="_blank" rel="noreferrer">{{ p.parent_url ? '附件 · ' : '' }}{{ p.title || p.url }}</a>
          <small>{{ p.issued?'发布日期 '+p.issued:'' }} {{ p.checked?'核查于 '+stamp(p.checked):'' }}</small>
          <span>{{ labels[p.stage] || p.stage }} {{ publication(p) }}</span>
          <a v-if="p.ticket" :href="reviewUrl+p.ticket">工单 #{{ p.ticket }}</a>
        </div>
      </div>
    </article>
  </section>
</template>
<style scoped>
.queue{padding:clamp(16px,3vw,32px);overflow:auto;min-width:0;color:#192b41}
.toolbar,.actions{display:flex;align-items:center;gap:8px;flex-wrap:wrap}
.toolbar{margin-bottom:18px}
.refresh{margin-left:auto}
button,.actions a{padding:7px 12px;border:1px solid #dce3ea;background:white;border-radius:10px;font:inherit;font-size:14px;color:inherit;cursor:pointer}
button.danger{color:#a43626}
button[aria-pressed=true],button:hover{background:#162941;color:white}
article{border-top:1px solid #e5ebf1;padding:20px 0}
.summary{display:grid;grid-template-columns:minmax(0,1.3fr) 1fr 1fr;align-items:center;gap:20px;font-size:14px}
h2{font-size:16px;line-height:1.5;margin:5px 0}
h2,a{overflow-wrap:anywhere}
small{color:#596a7e;font-size:13px}
strong,a{color:#215fb3}
strong[data-state=done]{color:#147259}
strong[data-state=failed],[role=alert]{color:#a43626}
progress{display:block;width:100%;height:8px;accent-color:#276cc2;margin:8px 0}
.pages{margin-top:16px;background:#f6f8fb;border-radius:14px;padding:0 16px;max-height:55vh;overflow:auto}
.pages div{display:grid;gap:6px;padding:14px 0;border-bottom:1px solid #dce3ea;font-size:14px}
@media(max-width:900px){.summary{grid-template-columns:1fr;gap:12px}.refresh{margin-left:0}}
</style>
