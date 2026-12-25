<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { api, dateTime } from './api'
import FilePicker from './FilePicker.vue'

const base = '/api/admin/record-intake'
const JSON_HEADERS = { 'Content-Type': 'application/json' }
const KINDS: Record<string, string> = {
  awards: '获奖', grades: '成绩', credits: '学分', courses: '选课', competitions: '竞赛', research: '科研',
  student_work: '学生工作', practice: '实习实践', hardship: '困难认定', funding: '资助申请与审核',
  disbursement: '实际发放', discipline: '处分', activities: '活动安排',
}
const STATUS_FILTERS: Record<string, string> = { pending: '待确认', applied: '已生效', dismissed: '已忽略', '': '全部' }
const STATE_ORDER = ['new', 'update', 'same', 'conflict', 'stale', 'unmatched', 'invalid', 'applied', 'skipped']
const STATES: Record<string, string> = {
  new: '新增', update: '更新', same: '已有相同记录', conflict: '同日不一致', stale: '旧表',
  unmatched: '学号未匹配', invalid: '无法识别', applied: '已写入', skipped: '已跳过',
}
const WAITING = ['new', 'update', 'conflict', 'same', 'unmatched', 'invalid']
const WITHDRAWABLE = ['pending', 'published', 'archived']

interface Library { version_id: number; state: string; indexed: boolean | null }
interface Summary {
  id: string; kind: 'workbook' | 'document'; filename: string; title?: string | null; data_date: string
  automatic: boolean; status: string; created_at: string; counts: Record<string, number>
  waiting: number; skipped: number; written: number; material: Library | null; sheet?: string | null
}
interface Row {
  id: number; row_no: number; locator: string; evidence: string; person_id: number | null; login: string
  name_in_source: string; field: string; term: string; item: string; value: string; attrs: Record<string, string>
  state: string; old_value: string | null; old_attrs: object | null; message: string; state_label: string
  kind: string; restricted: boolean
}
interface Detail {
  id: string; kind: string; filename: string; title?: string | null; data_date: string; automatic: boolean
  status: string; note: string; source: { sheet?: string; [name: string]: unknown }; counts: Record<string, number>; kinds: string[]; written: number
  waiting?: number
  material?: { status: string; title: string; version_id: number; state: string; category: string; indexed: boolean | null; workbook: boolean }
  rows: Row[]
}
interface Staged extends Detail {
  created: boolean
  others?: { id: string; sheet?: string | null; kind: string; created: boolean; waiting: number }[]
  unread?: string[]
}
interface Change {
  id: number; field: string; term: string; item: string; action: 'insert' | 'update' | 'delete'; action_label: string
  old_value: string | null; new_value: string | null; old_attrs: object | null; new_attrs: object | null
  import_id: string | null; data_date: string; changed_at: string; source: string; kind: string
  old_field?: string | null; old_term?: string | null; old_item?: string | null
}
interface Outcome { applied: number; skipped: number; stale: number; status: string }

const beijing = (now: Date) => new Date(now.getTime() + 8 * 3600e3).toISOString().slice(0, 10)
const file = ref<File>()
const dataDate = ref(beijing(new Date()))
const kind = ref('')
const ticket = ref<number>()
const materialDate = ref(dataDate.value)
const status = ref('')
const imports = ref<Summary[]>([])
let listOffset = 0
const detail = ref<Detail>()
const filter = ref('')
let offset = 0
const includeConflict = ref(false)
const withdrawSource = ref(false)
const logins = ref<Record<number, string>>({})
const outcome = ref('')
const busy = ref(false)
const message = ref('')
const failed = ref(false)
const historyDialog = ref<HTMLDialogElement>()
const historyName = ref('')
const history = ref<Change[]>()
const historyError = ref('')

// An unattended list was applied when it was made: its unmatched rows were skipped there, so the platform says how many wait.
const waiting = computed(() => detail.value?.automatic ? (detail.value.waiting || 0)
  : WAITING.reduce((n, state) => n + (detail.value?.counts[state] || 0), 0))
const tabs = computed(() => STATE_ORDER.filter(state => (detail.value?.counts[state] || 0) > 0))
const visible = computed(() => (detail.value?.rows || []).filter(row => matches(row.state)))
const total = computed(() => countFor(filter.value))
const canWithdraw = computed(() => !!detail.value?.material && WITHDRAWABLE.includes(detail.value.material.state))

function matches(state: string) {
  return filter.value === 'all' ? true : filter.value ? state === filter.value : state !== 'applied'
}
function countFor(state: string) {
  const counts = detail.value?.counts || {}
  return Object.entries(counts).filter(([name]) => state === 'all' || (state ? name === state : name !== 'applied'))
    .reduce((n, [, count]) => n + count, 0)
}
function library(material: Library | null) {
  if (!material) return { text: '不涉及知识库', tone: 'none' }
  if (material.state === 'withdrawn') return { text: '已从知识库撤下', tone: 'off' }
  return material.indexed === true ? { text: '知识库已索引', tone: 'ok' } : { text: '知识库未索引', tone: 'off' }
}
const attrs = (value: object | null) => value && Object.keys(value).length
  ? '（' + Object.entries(value).map(([key, item]) => key + ' ' + item).join('、') + '）' : ''
const origin = (automatic: boolean) => automatic ? '自动' : '管理员'

async function perform(action: () => Promise<void>) {
  if (busy.value) return
  busy.value = true
  message.value = '正在处理…'
  failed.value = false
  try {
    await action()
  } catch (e) {
    failed.value = true
    message.value = (e as Error).message
  } finally {
    busy.value = false
  }
}
async function loadList(append = false) {
  const query = new URLSearchParams({ offset: String(append ? listOffset : 0) })
  if (status.value) query.set('status', status.value)
  const rows = await api<Summary[]>(base + '?' + query)
  imports.value = append ? [...imports.value, ...rows] : rows
  listOffset = imports.value.length
}
function accept(value: Detail) {
  if (value.id !== detail.value?.id) {
    filter.value = ''
    includeConflict.value = false
    withdrawSource.value = value.material?.category === '学生信息'
    logins.value = {}
    outcome.value = ''
  }
  if (filter.value && filter.value !== 'all' && !(value.counts[filter.value] > 0)) filter.value = ''
  // A row without a 学号 that named exactly one student comes with that student's 学号 to confirm.
  for (const row of value.rows) if (row.state === 'unmatched' && row.old_value && !logins.value[row.id]) logins.value[row.id] = row.old_value
  detail.value = value
  offset = value.rows.length
}
async function loadDetail(append = false) {
  if (!detail.value) return
  const query = new URLSearchParams({ offset: String(append ? offset : 0), limit: '500' })
  if (filter.value && filter.value !== 'all') query.set('state', filter.value)
  const value = await api<Detail>(base + '/' + detail.value.id + '?' + query)
  if (append) value.rows = [...new Map([...detail.value.rows, ...value.rows].map(row => [row.id, row])).values()]
  accept(value)
}
async function select(row: Summary) {
  if (busy.value) return
  detail.value = undefined
  accept(await api<Detail>(base + '/' + row.id + '?limit=500'))
}
function filterStatus(value: string) {
  status.value = value
  void perform(() => loadList())
}
function setFilter(state: string) {
  filter.value = state
  void perform(() => loadDetail())
}
function choose(event: Event) {
  file.value = (event.target as HTMLInputElement).files?.[0]
}
async function staged(value: Staged) {
  accept(value)
  await loadList()
  const unread = value.unread?.length ? '；未读取：' + value.unread.join('、') : ''
  const one = (sheet: string | null | undefined, created: boolean, count: number) =>
    `「${sheet || '工作表'}」${created ? count + ' 行待核对' : '此前已生成过'}`
  if (value.others?.length) {
    // One workbook may hold a sheet of awards and a sheet of grades: each is its own change list.
    message.value = `已生成 ${value.others.length + 1} 份变更清单，每份分别确认后写入：`
      + [one(value.source.sheet, value.created, waiting.value), ...value.others.map(list => one(list.sheet, list.created, list.waiting))].join('、') + unread
  } else {
    message.value = (value.created ? '已生成变更清单，请核对后写入' : '这份文件之前已生成过变更清单') + unread
  }
}
async function stageWorkbook() {
  if (!file.value) return
  const body = new FormData()
  body.append('file', file.value)
  const query = new URLSearchParams({ data_date: dataDate.value })
  if (kind.value) query.set('kind', kind.value)
  await staged(await api<Staged>(base + '/workbook?' + query, { method: 'POST', body }))
}
async function stageMaterial() {
  await staged(await api<Detail & { created: boolean }>(base + '/material', { method: 'POST', headers: JSON_HEADERS,
    body: JSON.stringify({ ticket_id: ticket.value, data_date: materialDate.value || undefined }) }))
}
async function act(row: Row, action: 'match' | 'accept' | 'skip') {
  if (!detail.value) return
  await api(base + '/' + detail.value.id + '/rows/' + row.id, { method: 'POST', headers: JSON_HEADERS,
    body: JSON.stringify(action === 'match' ? { action, login: logins.value[row.id] || '' } : { action }) })
  await Promise.all([loadList(), loadDetail()])
  message.value = action === 'match' ? '已指定学生，行已重新对比' : action === 'accept' ? '已标记以这份为准' : '已跳过这一行'
}
async function apply() {
  if (!detail.value) return
  const value = await api<Detail & { result: Outcome; withdrawn: boolean }>(base + '/' + detail.value.id + '/apply', {
    method: 'POST', headers: JSON_HEADERS,
    body: JSON.stringify({ include_conflict: includeConflict.value, withdraw_source: withdrawSource.value }) })
  filter.value = ''
  accept(value)
  await Promise.all([loadList(), loadDetail()])
  message.value = outcome.value = `已写入 ${value.result.applied} 行，跳过 ${value.result.skipped} 行，旧表 ${value.result.stale} 行`
    + (value.withdrawn ? '；来源资料已从知识库撤下' : '')
}
async function dismiss() {
  if (!detail.value || !confirm('忽略这份资料？不会写入任何记录，之后可以重新生成。')) return
  await api(base + '/' + detail.value.id + '/dismiss', { method: 'POST' })
  outcome.value = ''
  message.value = '已忽略这份资料'
  await Promise.all([loadList(), loadDetail()])
}
async function openHistory(row: Row) {
  if (!row.person_id) return
  historyName.value = row.name_in_source || row.login
  history.value = undefined
  historyError.value = ''
  historyDialog.value?.showModal()
  try {
    history.value = await api<Change[]>(base + '/student/' + row.person_id)
  } catch (e) {
    historyError.value = (e as Error).message
  }
}
onMounted(() => { void perform(() => loadList()) })
</script>
<template>
  <section class="sheet intake" aria-labelledby="intake-title">
    <h2 id="intake-title">学生档案入库</h2>
    <p class="intake-lead">表格或已审核资料 → 识别类型、按学号匹配、与已有记录对比 → 确认后写入学生档案。每行保留原文证据，每次更正保留旧值。</p>
    <form class="fields" aria-label="从表格生成变更清单" @submit.prevent="perform(stageWorkbook)">
      <label>表格文件（xlsx / xls / csv）<FilePicker label="选择表格文件" accept=".xlsx,.xls,.csv" :name="file?.name" :disabled="busy" @change="choose" /></label>
      <label>资料日期<input type="date" v-model="dataDate" required :disabled="busy" /></label>
      <label>资料类型<select v-model="kind" :disabled="busy">
        <option value="">自动识别</option><option v-for="(label, key) in KINDS" :key="key" :value="key">{{ label }}</option>
      </select></label>
      <div class="line intake-submit"><button class="primary" :disabled="busy || !file">生成变更清单</button></div>
    </form>
    <form class="fields intake-material" aria-label="从已审核资料生成变更清单" @submit.prevent="perform(stageMaterial)">
      <label>已审核资料编号<input type="number" v-model.number="ticket" min="1" step="1" required :disabled="busy" /></label>
      <label>资料日期<input type="date" v-model="materialDate" required :disabled="busy" /></label>
      <div class="line intake-submit"><button :disabled="busy || !ticket">从已审核资料生成</button></div>
    </form>
    <p class="intake-note" :class="{ feedback: message, failed }" aria-live="polite">{{ message }}</p>
  </section>

  <section class="sheet intake-list" aria-labelledby="intake-list-title">
    <div class="chart-heading">
      <div><h2 id="intake-list-title">变更清单</h2><p>三个状态各自独立：等待确认的行、已写入档案的条数、来源资料在知识库里的状态。</p></div>
      <nav class="ai-switch" aria-label="按状态筛选变更清单">
        <button v-for="(label, key) in STATUS_FILTERS" :key="key" type="button" :aria-pressed="status === key" :disabled="busy" @click="filterStatus(key)">{{ label }}</button>
      </nav>
    </div>
    <div class="scroll">
      <table v-if="imports.length">
        <thead><tr><th scope="col">资料</th><th scope="col">资料日期</th><th scope="col">来源</th><th scope="col">状态</th></tr></thead>
        <tbody>
          <tr v-for="row in imports" :key="row.id" class="clickable" :aria-current="detail?.id === row.id ? 'true' : undefined" @click="select(row)">
            <td><button type="button" class="material-title" :disabled="busy" @click.stop="select(row)">{{ row.title || row.filename }}</button>
              <small>{{ row.title ? row.filename + ' · ' : '' }}{{ row.sheet ? '工作表「' + row.sheet + '」 · ' : '' }}{{ row.kind === 'workbook' ? '表格' : '文档' }} · {{ dateTime(row.created_at) }}</small></td>
            <td>{{ row.data_date }}</td>
            <td>{{ origin(row.automatic) }}</td>
            <td><div class="intake-chips">
              <span class="chip waiting" :class="{ emphasised: row.waiting > 0 }">待确认 {{ row.waiting }} 行</span>
              <span v-if="row.skipped" class="chip">已跳过 · 不在本院名册 {{ row.skipped }} 行</span>
              <span class="chip written">档案可查 {{ row.written }} 条</span>
              <span class="chip" :class="'library-' + library(row.material).tone">{{ library(row.material).text }}</span>
            </div></td>
          </tr>
        </tbody>
      </table>
      <p v-else-if="!busy && !failed">暂无变更清单</p>
      <p v-if="imports.length && imports.length % 50 === 0" class="intake-more">已显示 {{ imports.length }} 份
        <button type="button" :disabled="busy" @click="perform(() => loadList(true))">加载更多</button></p>
    </div>
  </section>

  <section v-if="detail" class="sheet intake-detail" aria-labelledby="intake-detail-title">
    <div class="chart-heading">
      <div><h2 id="intake-detail-title">{{ detail.title || detail.filename }}</h2>
        <p>{{ detail.filename }} · 资料日期 {{ detail.data_date }} · 来源 {{ origin(detail.automatic) }} · {{ STATUS_FILTERS[detail.status] || detail.status }}<template v-if="detail.note"> · {{ detail.note }}</template></p></div>
      <span class="chip" :class="detail.status === 'pending' ? 'waiting emphasised' : 'written'">{{ STATUS_FILTERS[detail.status] || detail.status }}</span>
    </div>
    <nav class="ai-switch intake-tabs" aria-label="按处理状态筛选行">
      <button type="button" :aria-pressed="filter === ''" @click="setFilter('')">未写入 {{ countFor('') }}</button>
      <button v-for="state in tabs" :key="state" type="button" :aria-pressed="filter === state" @click="setFilter(state)">{{ STATES[state] || state }} {{ detail.counts[state] }}</button>
      <button type="button" :aria-pressed="filter === 'all'" @click="setFilter('all')">全部 {{ countFor('all') }}</button>
    </nav>
    <div class="scroll">
      <table v-if="visible.length">
        <thead><tr><th scope="col">学号</th><th scope="col">姓名</th><th scope="col">类别</th><th scope="col">学期</th><th scope="col">项目</th><th scope="col">结果</th><th scope="col">处理</th><th scope="col">操作</th></tr></thead>
        <tbody>
          <tr v-for="row in visible" :key="row.id">
            <td><button v-if="row.person_id" type="button" class="material-title" @click="openHistory(row)">{{ row.login }}</button><template v-else>{{ row.login || '—' }}</template></td>
            <td><button v-if="row.person_id" type="button" class="material-title" @click="openHistory(row)">{{ row.name_in_source || row.login }}</button><template v-else>{{ row.name_in_source || '—' }}</template></td>
            <td>{{ row.kind }}<span v-if="row.restricted" class="restricted">受限</span></td>
            <td>{{ row.term || '—' }}</td>
            <td>{{ row.item }}</td>
            <td>{{ row.value }}<span v-if="attrs(row.attrs)" class="attrs">{{ attrs(row.attrs) }}</span></td>
            <td>{{ row.state_label }}<small v-if="row.old_value">已有：{{ row.old_value }}{{ attrs(row.old_attrs) }}</small><small v-if="row.message">{{ row.message }}</small>
              <details v-if="row.evidence" class="evidence"><summary>原文{{ row.locator ? ' · ' + row.locator : '' }}</summary><pre>{{ row.evidence }}</pre></details></td>
            <td><div class="intake-actions">
              <template v-if="row.state === 'unmatched' || row.state === 'invalid'">
                <input v-model="logins[row.id]" aria-label="学号" placeholder="学号" maxlength="24" :disabled="busy" @keyup.enter="perform(() => act(row, 'match'))" />
                <button type="button" :disabled="busy" @click="perform(() => act(row, 'match'))">指定学生</button>
                <button type="button" :disabled="busy" @click="perform(() => act(row, 'skip'))">跳过</button>
              </template>
              <template v-else-if="row.state === 'stale' || row.state === 'conflict'">
                <button type="button" :disabled="busy" @click="perform(() => act(row, 'accept'))">以这份为准</button>
                <button type="button" :disabled="busy" @click="perform(() => act(row, 'skip'))">跳过</button>
              </template>
            </div></td>
          </tr>
        </tbody>
      </table>
      <p v-else-if="!busy">没有符合条件的行</p>
    </div>
    <p v-if="visible.length < total" class="intake-more">已显示 {{ visible.length }} / {{ total }} 行
      <button type="button" :disabled="busy" @click="perform(() => loadDetail(true))">加载更多</button></p>
    <p v-if="outcome" class="feedback intake-outcome">{{ outcome }}</p>
    <div class="line intake-footer">
      <label><input type="checkbox" v-model="includeConflict" :disabled="busy" />同日不一致的行也以这份为准</label>
      <label v-if="canWithdraw"><input type="checkbox" v-model="withdrawSource" :disabled="busy" />写入后把这份资料从知识库撤下（原件保留为证据）</label>
      <button type="button" class="primary" :disabled="busy || detail.status !== 'pending' || !waiting" @click="perform(apply)">写入档案</button>
      <button v-if="detail.status === 'pending' && !detail.written" type="button" :disabled="busy" @click="perform(dismiss)">忽略这份资料</button>
    </div>
  </section>

  <dialog class="sheet record-history" ref="historyDialog" aria-labelledby="record-history-title">
    <div class="chart-heading">
      <div><h2 id="record-history-title">{{ historyName }} 的档案变更</h2><p>最新在前 · 每次更正保留旧值</p></div>
      <button type="button" @click="historyDialog?.close()">关闭</button>
    </div>
    <p v-if="historyError" class="feedback failed" role="alert">{{ historyError }}</p>
    <p v-else-if="!history" role="status">正在读取档案变更…</p>
    <div v-else class="scroll">
      <table v-if="history.length">
        <thead><tr><th scope="col">时间</th><th scope="col">类别</th><th scope="col">学期</th><th scope="col">项目</th><th scope="col">动作</th><th scope="col">旧值 → 新值</th><th scope="col">来源</th><th scope="col">资料日期</th></tr></thead>
        <tbody><tr v-for="change in history" :key="change.id">
          <td>{{ dateTime(change.changed_at) }}</td><td>{{ change.kind }}</td><td>{{ change.term || '—' }}</td>
          <td>{{ change.item }}<small v-if="change.old_item && (change.old_item !== change.item || change.old_term !== change.term || change.old_field !== change.field)">（原：{{ change.old_term }} · {{ change.old_item }}）</small></td>
          <td>{{ change.action_label }}</td>
          <td>{{ change.old_value || '—' }}<span v-if="attrs(change.old_attrs)" class="attrs">{{ attrs(change.old_attrs) }}</span> → {{ change.new_value ?? '—' }}<span v-if="attrs(change.new_attrs)" class="attrs">{{ attrs(change.new_attrs) }}</span></td>
          <td>{{ change.source }}</td><td>{{ change.data_date }}</td>
        </tr></tbody>
      </table>
      <p v-else>这个学生还没有档案变更</p>
    </div>
  </dialog>
</template>
<style scoped>
.intake-lead { margin: -6px 0 14px; color: #506680; font-size: 14px; }
.intake-submit { margin: 0; align-self: end; }
.intake-material { grid-template-columns: repeat(2, minmax(150px, 1fr)) auto; }
@media (max-width: 650px) { .intake-material { grid-template-columns: minmax(0, 1fr); } }
.intake-note { margin: 0; }
.intake-note.feedback { margin: 12px 0 0; }
.intake-list, .intake-detail { min-width: 0; }
.intake-list tr.clickable { cursor: pointer; }
.intake-list tr[aria-current] { background: #e9f1fb; }
.intake-list td small { display: block; color: #536c85; }
.intake-tabs { flex-wrap: wrap; margin: 14px 0; }
.intake-chips { display: flex; flex-wrap: wrap; gap: 6px; }
.chip { display: inline-block; border-radius: 6px; padding: 2px 8px; font-size: 12px; background: #eef2f7; color: #3d5872; white-space: nowrap; }
.chip.waiting { background: #fff1d6; color: #8a5a0b; }
.chip.waiting.emphasised { background: #f5c34a; color: #4d3200; font-weight: 700; }
.chip.written { background: #e1f2e9; color: #176653; }
.chip.library-ok { background: #e3effc; color: #1d4f8f; }
.chip.library-off { background: #f6e6e3; color: #9a3b30; }
.intake-detail td small { display: block; color: #536c85; }
.attrs { color: #536c85; }
.restricted { margin-left: 6px; padding: 0 5px; border-radius: 4px; background: #fbe3e4; color: #9a3b30; font-size: 12px; white-space: nowrap; }
.evidence summary { color: #205b9c; font-weight: 600; font-size: 13px; }
.evidence pre { max-height: 160px; overflow: auto; white-space: pre-wrap; overflow-wrap: anywhere; font: inherit; margin: 4px 0 0; }
.intake-actions { display: flex; flex-wrap: wrap; align-items: center; gap: 4px; }
.intake-actions input { width: 9em; }
.intake-more { margin: 10px 0 0; color: #506680; font-size: 14px; }
.intake-outcome { margin: 14px 0 0; }
.intake-footer { margin-bottom: 0; }
.sheet.record-history { position: fixed; inset: 0; margin: auto; width: min(980px, 94vw); max-height: 88dvh; box-sizing: border-box; overflow: auto; }
.sheet.record-history::backdrop { background: #12264078; }
.record-history h2 { overflow-wrap: anywhere; }
</style>
