<script setup lang="ts">
import { computed, ref, onMounted, onBeforeUnmount } from 'vue'
import CollectionAuth from './CollectionAuth.vue'
import ScheduleDialog from './ScheduleDialog.vue'
import { api } from './api'

const props = defineProps<{teacher?:boolean}>()
const endpoint = props.teacher ? '/api/staff/tasks' : '/api/admin/tasks'
const reviewUrl = props.teacher ? '/staff/materials?view=review&ticket=' : '/admin/?view=review&ticket='
interface Task {
  auth_required?:boolean; auto_login?:boolean; login_retries?:number; login_error?:string
  id:number; kind:string; title:string; state:string; started:string; phase?:string
  depth?:number; page_limit?:number; single_page?:boolean; reused?:number; added?:number; revised?:number
  total?:number; completed?:number; daily?:boolean; daily_time?:string; next_run?:string; message?:string
  articles?:number; errors?:number; scope?:string; board?:string; run_id?:string
  operation?:'archive'|'cleanup'|'both'; trigger_kind?:string; archived?:number; removed?:number; requeued?:number; finished?:string
  result_id?:string; collection_status?:string
  category?:string; version?:string; document?:string; requested_by?:string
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
  archived:'已归档', published:'已发布', superseded:'已替换', withdrawn:'已撤回'
}
const kinds = props.teacher ? ['全部','信息采集','索引入库'] : ['全部','信息采集','索引入库','数据分析','态势研判','知识归档','过期清理','维护记录']
const filter = ref(!props.teacher && new URLSearchParams(location.search).get('kind')==='maintenance' ? '维护记录' : kinds[0])
// 审核通过 → 上传到知识库 → 建立索引 → 可检索: the states of a material on its way into the libraries.
const indexLabels:Record<string,string> = {queued:'排队中', pending:'待生效', running:'建立索引中', failed:'索引失败', done:'已可检索'}
const indexCounts = computed(() => {
  const count = {queued:0, running:0, failed:0, done:0, total:0}
  for (const row of data.value?.items || []) if (row.kind==='索引入库') { count.total++; if (row.state in count) count[row.state as keyof typeof count]++ }
  return count
})
const selected = ref(Number(new URLSearchParams(location.search).get('selected')) || 0)
const data = ref<Queue>()
const auth = ref<InstanceType<typeof CollectionAuth>>()
let prompted = 0
function requestAuth(event:Event) {
  selected.value = (event as CustomEvent<number>).detail
  prompted = 0
  void refresh()
}
const rows = computed(() => data.value?.items.filter(row => filter.value === '全部' || filter.value === row.kind ||
  (filter.value==='维护记录' && row.operation) ||
  (row.operation==='both' && ['知识归档','过期清理'].includes(filter.value))))
const error = ref('')
const pending = ref(false)
const stamp = (value:string) => new Date(value).toLocaleString('zh-CN',{timeZone:'Asia/Shanghai',hour12:false})
let timer:number
let sequence = 0
let refreshing = false
const detailLimit = ref(100)
async function refresh() {
  refreshing = true
  const request = ++sequence
  try {
    const response = await api<Queue>(endpoint+'?selected='+selected.value+'&detail_limit='+detailLimit.value)
    if (sequence === request) {
      data.value = response
      error.value = ''
      const waiting = response.items.find(row => row.auth_required && row.id === selected.value)
      const manual = waiting && (!waiting.auto_login || (waiting.login_retries || 0) >= 3)
      if (manual && prompted !== waiting.id) {
        prompted = waiting.id
        auth.value?.open(waiting.id)
      }
      if (!manual) prompted = 0
    }
  } catch (e) {
    if (sequence === request) error.value = (e as Error).message
  } finally {
    if (sequence === request) refreshing = false
  }
}
function expand(id:number) {
  detailLimit.value = 100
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
const clock = ref<InstanceType<typeof ScheduleDialog>>()
const editing = ref(0)
function configure(row:Task) {
  editing.value = row.id
  clock.value?.open({frequency:row.daily?'daily':'off',weekday:1,clock:row.daily_time || '08:00'})
}
async function schedule(plan:{frequency:string;clock:string}) {
  pending.value = true
  try {
    await api(endpoint+'/'+editing.value+'/schedule',{method:'PUT',headers:{'Content-Type':'application/json'},
      body:JSON.stringify({time:plan.clock,enabled:plan.frequency==='daily'})})
    await refresh()
  } finally { pending.value=false }
}
async function retry(row:Task) {
  pending.value=true
  try {
    await api('/api/admin/maintenance',{method:'POST',headers:{'Content-Type':'application/json'},
      body:JSON.stringify({operation:row.operation})})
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
  if (page.state==='archived') return '已归档 · 仅供参考'
  const day = data.value!.today
  const state = page.expires_on && page.expires_on < day ? '已过期'
    : page.effective_on && page.effective_on > day ? '待生效'
    : page.state === 'pending' ? '待发布' : labels[page.state!]
  return (page.auto_approved ? '自动通过，未经人工审核' : '审核通过') + ' · '+state+' · '+(page.index_error?'索引异常':page.indexed?'索引就绪':'索引未就绪')
}
onMounted(() => {
  window.addEventListener('collection-auth',requestAuth)
  void refresh()
  timer = window.setInterval(() => { if (!document.hidden && !pending.value && !refreshing) void refresh() }, 5000)
})
onBeforeUnmount(() => {
  window.removeEventListener('collection-auth',requestAuth)
  clearInterval(timer)
  sequence++
})
</script>
<template>
  <section class="card queue" aria-label="任务进度">
    <CollectionAuth ref="auth" @finished="refresh" />
    <ScheduleDialog v-if="!teacher" ref="clock" :save="schedule" />
    <div class="toolbar">
      <button v-for="kind in kinds" :key="kind" :aria-pressed="filter===kind" @click="filter=kind">{{ kind }}</button>
      <button class="refresh" @click="refresh">刷新</button>
    </div>
    <p v-if="indexCounts.total && ['全部','索引入库'].includes(filter)" class="queue-index-summary">
      资料入库与索引：排队 {{ indexCounts.queued }} · 建立索引中 {{ indexCounts.running }} · 失败 {{ indexCounts.failed }} · 24 小时内可检索 {{ indexCounts.done }}
      <template v-if="filter==='全部'">（在「索引入库」里查看）</template>
    </p>
    <p v-if="error" role="alert">{{ error }}</p>
    <p v-else-if="!rows" role="status">正在读取任务…</p>
    <p v-else-if="!rows.length">暂无相关任务。</p>
    <article v-for="row in rows" :key="row.kind+row.id">
      <div class="summary">
        <div>
          <small>{{ row.kind }} · {{ stamp(row.started) }}</small>
          <h2>{{ row.title }}</h2>
          <small v-if="row.operation">任务 #{{ row.id }} · {{ row.trigger_kind==='scheduled'?'定时执行':'手动执行' }}
            <template v-if="row.finished"> · 结束于 {{ stamp(row.finished) }}</template>
          </small>
          <small v-if="row.kind==='索引入库'">版本 {{ row.version }} · {{ row.category }}<template v-if="row.requested_by"> · 发起 {{ row.requested_by }}</template><template v-if="row.state==='done'"> · 审核通过 {{ stamp(row.started) }}</template></small>
          <small v-if="row.kind==='信息采集'">任务 #{{ row.id }} ·
            <template v-if="row.single_page">单页附件</template>
            <template v-else>深度 {{ row.depth || '不限' }} · {{ row.page_limit ? '最多 ' + row.page_limit + ' 页' : '页数不限' }}</template>
            {{ row.daily ? '' : ' · 仅本次' }}
          </small>
          <small v-if="row.daily">每日 {{ row.daily_time }}（UTC+8）<span v-if="['done','partial','failed'].includes(row.state) && row.next_run"> · 下次 {{ stamp(row.next_run) }}</span></small>
        </div>
        <div>
          <strong :data-state="row.state">{{ row.kind==='索引入库' ? indexLabels[row.state] : labels[row.state] }}</strong> {{ row.phase }}
          <template v-if="row.total">
            <progress :max="row.total" :value="row.completed"></progress>
            <small>{{ row.completed }} / {{ row.total }} 项
              <template v-if="row.articles !== undefined"> · 关联工单 {{ row.articles }} · 失败 {{ row.errors }}</template>
            </small>
          </template>
          <small v-if="row.kind==='信息采集'">新增 {{ row.added }} · 修订 {{ row.revised }} · 复用 {{ row.reused }}</small>
          <p v-if="row.message">{{ row.message }}</p>
          <p v-if="row.auth_required && row.auto_login && (row.login_retries || 0) < 3" class="login-note">
            自动登录中 · 已尝试 {{ row.login_retries || 0 }} 次（掉线后最多重试 3 次）
          </p>
          <p v-if="row.auth_required && row.login_error" class="login-error">{{ row.login_error }}</p>
        </div>
        <div class="actions" v-if="row.kind==='信息采集'">
          <button :aria-expanded="selected===row.id" @click="expand(row.id)">{{ selected===row.id?'收起':'查看明细' }}</button>
          <button v-if="['running','queued'].includes(row.state)" :disabled="pending" @click="change(row,'pause')">暂停后续网页</button>
          <button v-else-if="row.auth_required" :disabled="pending" @click="auth?.open(row.id)">完成认证</button>
          <button v-else-if="row.state==='paused'" :disabled="pending" @click="change(row,'resume')">继续采集</button>
          <button v-else :disabled="pending" @click="change(row,'restart')">重新采集</button>
          <button v-if="!teacher" :disabled="pending" @click="configure(row)">定时任务配置</button>
          <button v-else-if="row.daily" :disabled="pending" @click="change(row,'daily')">停止定期采集</button>
          <button class="danger" :disabled="pending" @click="cancel(row)">取消任务</button>
        </div>
        <div v-else-if="row.operation && !teacher">
          <small>归档 {{ row.archived }} · 清理 {{ row.removed }} · 索引重试 {{ row.requeued }}</small>
          <div class="actions">
            <a href="?view=materials">数据维护</a>
            <button v-if="row.state==='failed'" :disabled="pending" @click="retry(row)">重新执行</button>
          </div>
        </div>
        <div class="actions" v-else-if="row.kind==='索引入库'">
          <a v-if="!teacher" :href="'?view=materials&q=' + encodeURIComponent(row.document || '')">数据维护</a>
          <a v-else href="/staff/materials">工作资料库</a>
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
        <button v-if="data && data.pages.length < (row.total || 0)" type="button"
          @click="detailLimit += 100; refresh()">加载更多（{{ data.pages.length }} / {{ row.total }}）</button>
      </div>
    </article>
  </section>
</template>
<style scoped>
.queue{padding:clamp(16px,3vw,32px);overflow:auto;min-width:0;color:#192b41}
.toolbar,.actions{display:flex;align-items:center;gap:8px;flex-wrap:wrap}
.toolbar{margin-bottom:18px}
.queue-index-summary{margin:0 0 14px;font-size:13px;color:#596a7e}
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
strong[data-state=failed],[role=alert],.login-error{color:#a43626}
.login-note{color:#506680}
progress{display:block;width:100%;height:8px;accent-color:#276cc2;margin:8px 0}
.pages{margin-top:16px;background:#f6f8fb;border-radius:14px;padding:0 16px;max-height:55vh;overflow:auto}
.pages div{display:grid;gap:6px;padding:14px 0;border-bottom:1px solid #dce3ea;font-size:14px}
@media(max-width:900px){.summary{grid-template-columns:1fr;gap:12px}.refresh{margin-left:0}}
</style>
