<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import ScheduleDialog from './ScheduleDialog.vue'
import FilePicker from './FilePicker.vue'
import UploadConfirm from './UploadConfirm.vue'
import { api, ApiError } from './api'

const props = withDefaults(defineProps<{canImportTables?:boolean}>(), {canImportTables:true})
interface Source { source_id: string; name: string; department: string; homepage: string }
interface Receipt { auth_required?:boolean; shared?:boolean; collection_id?:number; attachment_count?:number; ticket_id?: string; created: boolean; run_id: string; document: string; version: string; characters: number; suggestion?: string }
interface SourceList { items: Source[]; departments: string[]; intake_configured: boolean; next_version: string }
interface SourceDraft { key: string; name: string; owner: string; homepage: string; department: string }

const today = () => new Date().toLocaleDateString('sv-SE', {timeZone: 'Asia/Shanghai'})
const sources = ref<Source[]>([])
const departments = ref<string[]>([])
const intakeConfigured = ref(true)
const sourceId = ref('')
const version = ref(today())
const versionTouched = ref(false)
const document = ref('')
const pasted = ref('')
const url = ref('')
const rootUrl = ref('')
const management = location.pathname === '/admin/'
const reviewUrl = management ? '/admin/?view=review&ticket=' : '/staff/materials?view=review&ticket='
const directory = ref(new URL(location.href).searchParams.get('mode') === 'directory')
function setMode(value: boolean) {
  directory.value = value
  const target = new URL(location.href)
  if (value) target.searchParams.set('mode', 'directory')
  else target.searchParams.delete('mode')
  history.replaceState(history.state, '', target)
}
const tasksUrl = management ? '/admin/?view=tasks&selected=' : '/staff/materials?view=submit&selected='
const mixed = computed(() => !directory.value)
const files = ref<File[]>([])
const links = computed(() => [...new Set(url.value.split(/\r?\n/).map(line => line.trim()).filter(Boolean))])
const table = (file: File) => /\.(csv|xlsx|xls)$/i.test(file.name)
type Entry = {label:string; file?:File; text?:string; url?:string; status:string; collection?:number; ticket?:string; shared?:string; failed?:boolean}
const results = ref<Entry[]>([])
const batch = ref<{summary:string; review:string}>()
const batchError = ref('')
const summarizing = ref(false)
async function summarize() {
  const entries = results.value.flatMap((item,i) => item.ticket && results.value.findIndex(entry => entry.ticket === item.ticket) === i ?
    [{number:i+1, ticket:item.ticket}] : [])
  if (entries.length < 2 || summarizing.value) return
  summarizing.value = true
  batchError.value = ''
  try {
    batch.value = await api<{summary:string; review:string}>('/api/staff/materials/batch-review', {
      method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify({entries}),
    })
  } catch (failure) {
    batchError.value = (failure as Error).message
  } finally { summarizing.value = false }
}
const unpacking = ref(false)
const ignored = ref<string[]>([])
async function addFiles(event: Event) {
  const input = event.target as HTMLInputElement
  const selected = Array.from(input.files || [])
  input.value = ''
  unpacking.value = true
  ignored.value = []
  error.value = ''
  try {
    for (const file of selected) {
      const remaining = 40 - entries.value.length
      if (remaining <= 0) throw new Error('本批已达到 40 项。')
      if (!/\.(zip|rar|7z)$/i.test(file.name)) {
        files.value.push(file)
        continue
      }
      const body = new FormData()
      body.set('file', file)
      body.set('limit', String(remaining))
      const response = await fetch('/api/staff/materials/unpack', {method:'POST', body, signal:controller.signal})
      if (!response.ok) throw new Error(file.name + ' · ' + (await response.json()).detail)
      const archive = await response.formData()
      for (const member of archive.getAll('files')) {
        if (typeof member !== 'string') files.value.push(member)
      }
      ignored.value.push(...archive.getAll('ignored').map(String))
    }
  } catch (reason) {
    if (!controller.signal.aborted) report((reason as Error).message)
  } finally { unpacking.value = false }
  void routeTables()
}
// One upload entry: each table is read first and sent where it belongs — an account roster to the
// account import (never to the knowledge library), a table of records to the record intake, the rest
// on to the review queue as before.
interface RoutedSheet { title:string; kind:'roster'|'records'|'material'; role?:string|null; records?:string|null; rows:number; reason?:string }
interface Routed { kind:'roster'|'records'|'mixed'|'material'; sheets:RoutedSheet[]; roster:{sheet:string; role:string; rows:number}|null; records:{sheet:string; kind:string; rows:number}[]; reason:string }
interface ImportRow { login:string; name:string; role:string; department:string; action:string; changes:string[] }
interface ImportPreview { count:number; sheet?:string; unread?:string[]; confirmation:string; rows:ImportRow[] }
const KIND_NAMES: Record<string,string> = { awards:'获奖', grades:'成绩', credits:'学分', courses:'选课', competitions:'竞赛', research:'科研',
  student_work:'学生工作', practice:'实习实践', hardship:'困难认定', funding:'资助申请与审核', disbursement:'实际发放', discipline:'处分', contact:'联系方式' }
const routed = ref<Record<string, Routed>>({})
const done = ref<Record<string, {roster?:boolean; records?:boolean}>>({})
const rosterPreview = ref<Record<string, ImportPreview>>({})
const routing = ref(false), importing = ref(''), note = ref('')
const sheetsOf = (file: File, kind: 'roster'|'records') => routed.value[file.name]?.sheets.filter(sheet => sheet.kind === kind) || []
const department = () => encodeURIComponent(draft.value.department || departments.value[0] || '')
async function routeTables() {
  routing.value = true
  try {
    for (const file of files.value) {
      if (routed.value[file.name] || !/\.(xlsx|xlsm|xls|csv)$/i.test(file.name)) continue
      const body = new FormData()
      body.set('file', file)
      try { routed.value[file.name] = await api<Routed>('/api/staff/materials/route', {method:'POST', body}) }
      catch (failure) { routed.value[file.name] = {kind:'material', sheets:[], roster:null, records:[], reason:(failure as Error).message} }
    }
    // A teacher's roster goes to the students of the teacher's own college (ssap_roster_import decides).
  } finally { routing.value = false }
}
async function previewRoster(file: File) {
  importing.value = file.name
  try {
    const body = new FormData()
    body.set('file', file)
    rosterPreview.value[file.name] = await api<ImportPreview>((management ? '/api/admin/import' : '/api/staff/roster/import') + '?preview=true' + (management ? '&default_department=' + department() : ''), {method:'POST', body})
  } catch (failure) { report((failure as Error).message) } finally { importing.value = '' }
}
async function confirmRoster(file: File) {
  const preview = rosterPreview.value[file.name]
  if (!preview) return
  importing.value = file.name
  try {
    const body = new FormData()
    body.set('file', file)
    const result = await api<{count:number; changed?:number}>((management ? '/api/admin/import' : '/api/staff/roster/import') + '?preview=false' + (management ? '&default_department=' + department() : '') + '&confirmation=' + encodeURIComponent(preview.confirmation), {method:'POST', body})
    note.value = '已导入 ' + (result.changed ?? result.count) + ' 个账号（' + file.name + (management ? '' : '，学生归入本学院') + '）。'
    finish(file, 'roster')
  } catch (failure) { report((failure as Error).message) } finally { importing.value = '' }
}
async function stageRecords(file: File) {
  importing.value = file.name
  try {
    const body = new FormData()
    body.set('file', file)
    const result = await api<{id:string; counts:Record<string,number>; others?:{sheet?:string|null; waiting:number}[]; unread?:string[]}>(
      '/api/admin/record-intake/workbook?data_date=' + today(), {method:'POST', body})
    const waiting = Object.entries(result.counts || {}).filter(([state]) => ['new','update','conflict','same','unmatched','invalid'].includes(state)).reduce((n, [,v]) => n + Number(v), 0)
      + (result.others || []).reduce((n, other) => n + other.waiting, 0)
    note.value = '已为「' + file.name + '」生成 ' + (1 + (result.others?.length || 0)) + ' 份变更清单，' + waiting + ' 行待核对，到「档案入库」确认后写入。'
    finish(file, 'records')
  } catch (failure) { report((failure as Error).message) } finally { importing.value = '' }
}
// A workbook may hold a roster sheet and record sheets: each part goes its way, and the file leaves the
// list only when nothing of it is left to handle, so it is never sent to the knowledge library.
function finish(file: File, part: 'roster'|'records') {
  const state = done.value[file.name] = { ...(done.value[file.name] || {}), [part]: true }
  const left = routed.value[file.name]?.sheets.some(sheet => sheet.kind === 'roster' && !state.roster || sheet.kind === 'records' && !state.records)
  if (!left) files.value = files.value.filter(item => item !== file)
}
function keepAsMaterial(file: File) {
  const result = routed.value[file.name]
  if (!result) return
  result.kind = 'material'
  result.sheets.forEach(sheet => { sheet.kind = 'material' })
}

const entries = computed<Entry[]>(() => [
  ...files.value.map(file => ({label:file.name, file, status:'等待处理'})),
  ...(pasted.value.trim() ? [{label:'粘贴正文', text:pasted.value.trim(), status:'等待处理'}] : []),
  ...links.value.map(url => ({label:url, url, status:'等待处理'})),
])
const materialCount = computed(() => entries.value.length)
const daily = ref(false)
const dailyTime = ref('08:00')
const clock = ref<InstanceType<typeof ScheduleDialog>>()
async function setClock(plan:{frequency:string;clock:string}) {
  daily.value = plan.frequency === 'daily'
  dailyTime.value = plan.clock
}
const depth = ref(10)
const limit = ref(5000)
const busy = ref(false)
const error = ref('')
const failure = ref<HTMLDialogElement>()
const interruptedTicket = ref('')
const creating = ref(false)
const sourceFormOpen = ref(false)
const draft = ref<SourceDraft>({key: '', name: '', owner: '', homepage: '', department: ''})
const controller = new AbortController()
interface CampusLogin {
  configured: boolean; campus_account: string; has_password: boolean; enabled: boolean
  status: 'unconfigured'|'offline'|'logging_in'|'online'|'error'
  last_error: string; last_login_at: string | null; last_checked_at: string | null
  waiting_jobs: number; max_retries: number; retry_limit: number
}
const campus = ref<CampusLogin>()
const campusAccount = ref('')
const campusPassword = ref('')
const campusEnabled = ref(true)
const campusBusy = ref(false)
const campusNote = ref('')
const campusError = ref('')
let campusInitialized = false
let campusTimer: number | undefined
const campusStatusText = computed(() => {
  const value = campus.value
  if (!value || !value.configured) return '未配置校园账号'
  if (value.status === 'online') return '已登录'
  if (value.status === 'logging_in') return '自动登录中（掉线后最多重试 ' + value.retry_limit + ' 次）'
  if (value.status === 'error') return '自动登录未成功'
  return value.enabled ? '未登录 · 采集需要时自动登录' : '未登录 · 自动登录已关闭'
})
const campusStamp = (value?: string | null) =>
  value ? new Date(value).toLocaleString('zh-CN', {timeZone:'Asia/Shanghai', hour12:false}) : ''
async function loadCampus(initial = false) {
  try {
    const result = await api<CampusLogin>('/api/staff/campus-login')
    campus.value = result
    if (initial && !campusInitialized) {
      campusInitialized = true
      campusAccount.value = result.campus_account || ''
      campusEnabled.value = result.configured ? result.enabled : true
    }
  } catch {
    // The upload form keeps working even when the optional campus account view cannot load.
  }
}
async function saveCampus() {
  campusBusy.value = true; campusNote.value = ''; campusError.value = ''
  try {
    const result = await api<CampusLogin>('/api/staff/campus-login', {
      method:'PUT', headers:{'Content-Type':'application/json'},
      body:JSON.stringify({account:campusAccount.value.trim(), password:campusPassword.value, enabled:campusEnabled.value}),
    })
    campus.value = result; campusInitialized = true
    campusPassword.value = ''
    campusNote.value = result.enabled
      ? '已保存校园账号，采集任务需要学校认证时会自动登录。'
      : '已保存校园账号，自动登录已关闭。'
  } catch (reason) {
    campusError.value = (reason as Error).message
  } finally { campusBusy.value = false }
}
async function checkCampus() {
  campusBusy.value = true; campusNote.value = ''; campusError.value = ''
  try {
    campus.value = await api<CampusLogin>('/api/staff/campus-login/check', {method:'POST'})
    campusNote.value = '已检测登录状态。'
  } catch (reason) {
    campusError.value = (reason as Error).message
  } finally { campusBusy.value = false }
}
async function clearCampus() {
  if (!window.confirm('清除已保存的校园账号和学校密码？已经登录的学校会话也会结束。')) return
  campusBusy.value = true; campusNote.value = ''; campusError.value = ''
  try {
    const result = await api<CampusLogin>('/api/staff/campus-login', {method:'DELETE'})
    campus.value = result
    campusPassword.value = ''
    campusNote.value = '已清除校园账号。'
  } catch (reason) {
    campusError.value = (reason as Error).message
  } finally { campusBusy.value = false }
}

const ready = computed(() => Boolean((directory.value || version.value.trim()) && !busy.value && !unpacking.value && (
  directory.value ? rootUrl.value.trim() : entries.value.length)))
const accept = '.zip,.rar,.7z,.md,.txt,.pdf,.doc,.dot,.dotx,.rtf,.docx,.json,.pptx,.png,.jpg,.jpeg,.webp'
const size = (value: number) => value > 1024 * 1024 ? (value / 1024 / 1024).toFixed(1) + ' MiB' : Math.round(value / 1024) + ' KiB'
const slug = (value: string) => value.toLowerCase().replace(/[^a-z0-9_-]+/g, '-').replace(/^-+|-+$/g, '').slice(0, 64)
const KEY = /^[a-z0-9][a-z0-9_\-]{0,63}$/
// A name written only in Chinese (经济学院) has no readable slug, so the default key falls back to a
// short digest of the name. The teacher may replace it; the server still rejects a duplicate key.
const digest = (value: string) => {
  let hash = 0x811c9dc5
  for (const byte of new TextEncoder().encode(value)) hash = Math.imul(hash ^ byte, 0x01000193) >>> 0
  return hash.toString(16).padStart(8, '0')
}
const sourceKey = (name: string) => slug(name) || 'source-' + digest(name.trim())
async function load(documentKey = '') {
  try {
    const result = await api<SourceList>(
      '/api/staff/material-sources' + (documentKey ? '?document=' + encodeURIComponent(documentKey) : ''))
    sources.value = result.items
    departments.value = result.departments || []
    intakeConfigured.value = result.intake_configured
    if (!versionTouched.value) version.value = result.next_version
    if (!draft.value.department) draft.value.department = departments.value[0] || ''
  } catch (reason) {
    error.value = reason instanceof Error ? reason.message : '无法加载已登记的资料来源。'
  }
}

let versionTimer: ReturnType<typeof setTimeout> | undefined
function refreshVersion() {
  clearTimeout(versionTimer)
  versionTimer = setTimeout(() => {
    const key = document.value.trim()
    if (!key) { if (!versionTouched.value) version.value = today(); return }
    api<SourceList>('/api/staff/material-sources?document=' + encodeURIComponent(key))
      .then(result => { if (!versionTouched.value) version.value = result.next_version })
      .catch(() => {})
  }, 300)
}

let suggestedKey = ''
// Follow the name until the teacher edits the key by hand.
function suggestKey() {
  if (draft.value.key && draft.value.key !== suggestedKey) return
  if (!draft.value.name.trim()) return
  suggestedKey = sourceKey(draft.value.name)
  draft.value.key = suggestedKey
}
const keyInvalid = computed(() => Boolean(draft.value.key) && !KEY.test(draft.value.key))

// A request the teacher initiated failed: keep the red note under the form and stop them with a dialog,
// because the note alone can sit below the fold.
function report(message: string) {
  error.value = message
  if (failure.value && !failure.value.open) failure.value.showModal()
}

async function registerSource() {
  creating.value = true
  error.value = ''
  try {
    const created = await api<Source>('/api/staff/material-sources', {
      method: 'POST', headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({...draft.value, key: draft.value.key || sourceKey(draft.value.name)}),
    })
    sources.value = [...sources.value.filter(item => item.source_id !== created.source_id), created]
    sourceId.value = created.source_id
    sourceFormOpen.value = false
    draft.value = {key: '', name: '', owner: '', homepage: '', department: departments.value[0] || ''}
  } catch (reason) {
    report(reason instanceof Error ? reason.message : '登记资料来源失败。')
  } finally {
    creating.value = false
  }
}

const materialConfirm = ref<InstanceType<typeof UploadConfirm>>()
const confirmationRows = computed(() => {
  if (mixed.value) {
    const items = entries.value.map((item, i) => ({
      label: String(i + 1) + ' · ' + (item.file ? table(item.file) ? '表格' : '附件' : item.url ? '网页' : '正文'),
      value: item.text ? item.text.slice(0,140) : item.label,
    }))
    if (materialCount.value) {
      items.push({label:'资料来源', value:sources.value.find(s => s.source_id===sourceId.value)?.name || '自动整理来源'})
      items.push({label:'版本', value:version.value.trim()})
      if (materialCount.value === 1 && document.value.trim()) items.push({label:'资料编号',value:document.value.trim()})
    }
    return items
  }
  const rows = [{label:'提交方式',value:'目录采集'},
    {label:'资料来源',value:sources.value.find(s => s.source_id===sourceId.value)?.name || '自动整理来源'}]
  rows.push({label:'根目录网址',value:rootUrl.value.trim()}, {label:'采集范围',
    value:'深度 '+(depth.value || '不限')+' · '+(limit.value ? '最多 '+limit.value+' 页' : '页数不限')+' · '+(daily.value ? '每日 '+dailyTime.value+' 采集':'单次采集')})
  return rows
})
function prepareSubmit() {
  if (!ready.value) return
  if (mixed.value && materialCount.value > 1 && document.value.trim()) return report('已填写原资料编号。请清空编号或单独提交该资料。')
  if (mixed.value && entries.value.length > 40) return report('每批最多提交 40 项资料。')
  if (mixed.value && !props.canImportTables && files.value.some(table)) return report('当前账号没有表格导入权限。请移除表格后继续。')
  const pending = files.value.find(file => routed.value[file.name] && routed.value[file.name].kind !== 'material'
    && routed.value[file.name].sheets.some(sheet => sheet.kind === 'roster' && !done.value[file.name]?.roster || sheet.kind === 'records' && !done.value[file.name]?.records))
  if (pending) return report('「' + pending.name + '」识别为账号名册或记录表，请先处理（或选择仍按知识资料提交）。')
  materialConfirm.value?.show()
}

async function submitEntry(item: Entry) {
  item.status = item.file && table(item.file) ? '正在识别工作表和字段…' : '正在整理…'
  item.failed = false
  const body = new FormData()
  body.set('source_id', sourceId.value)
  body.set('version', version.value.trim())
  body.set('version_explicit', String(versionTouched.value))
  body.set('document', materialCount.value === 1 ? document.value.trim() : '')
  if (item.file) body.set('file', item.file)
  if (item.text) body.set('text', item.text)
  if (item.url) body.set('url', item.url)
  try {
    const result = await api<Receipt>('/api/staff/materials/submit', {method:'POST', body})
    if (result.shared) {
      item.shared = result.ticket_id
      item.ticket = undefined
      item.status = result.suggestion || '文件已共享至本学院'
      return
    }
    item.ticket = result.ticket_id
    item.collection = result.collection_id
    if (result.auth_required && result.collection_id) {
      item.status = '等待学校统一身份认证'
      if (!management) window.dispatchEvent(new CustomEvent('collection-auth', {detail:result.collection_id}))
      return
    }
    const progress = result.collection_id ? '已登记 '+result.attachment_count+' 份附件' : ''
    item.status = result.ticket_id ? [progress, result.created ? '待审核' : '已有工单', result.document, result.version, result.suggestion].filter(Boolean).join(' · ') : progress
  } catch (reason) {
    item.ticket = reason instanceof ApiError ? reason.ticketId : undefined
    const duplicate = reason instanceof ApiError && reason.code === 'duplicate_material'
    item.failed = !duplicate && !item.ticket
    item.status = (duplicate ? '重复资料 · ' : '') + (reason as Error).message
  }
}

async function submitMixed() {
  batch.value = undefined
  batchError.value = ''
  results.value = entries.value.map(item => ({...item}))
  for (const item of results.value) await submitEntry(item)
  await summarize()
  const waiting = results.value.find(item => item.collection && item.status === '等待学校统一身份认证')
  if (management && waiting && !results.value.some(item => item.failed)) window.location.assign(tasksUrl + waiting.collection)
  files.value = results.value.flatMap(item => item.failed && item.file ? [item.file] : [])
  url.value = results.value.filter(item => item.failed && item.url).map(item => item.url).join('\n')
  if (!results.value.some(item => item.failed && item.text)) pasted.value = ''
  if (!results.value.some(item => item.failed)) document.value = ''
}

async function submit() {
  if (!ready.value) return
  busy.value = true
  error.value = ''
  interruptedTicket.value = ''
  try {
    if (mixed.value) return await submitMixed()
    if (directory.value) {
      const task = await api<{id:number}>(management ? '/api/admin/tasks' : '/api/staff/tasks', {
        method: 'POST', headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({root:rootUrl.value.trim(), source_id:sourceId.value, depth:depth.value,
          page_limit:limit.value, daily:daily.value, daily_time:dailyTime.value})
      })
      window.location.assign(tasksUrl + task.id)
    }
  } catch (reason) {
    report(reason instanceof Error ? reason.message : '提交失败，请重试。')
    if (reason instanceof ApiError && reason.ticketId) interruptedTicket.value = reason.ticketId
  } finally {
    busy.value = false
  }
}

onMounted(() => {
  void load()
  void loadCampus(true)
  campusTimer = window.setInterval(() => {
    if (!window.document.hidden && !campusBusy.value) void loadCampus(false)
  }, 10000)
})
onBeforeUnmount(() => {
  controller.abort()
  clearInterval(campusTimer)
})
</script>

<template>
  <section class="card submit-panel" aria-labelledby="submit-title">
    <div class="work-section-header"><h2 id="submit-title">提交资料</h2></div>
    <p v-if="mixed" class="submit-lede">一次可录入最多 40 项。系统逐项整理，取得至少两份有效结果后归纳本批资料。请保持页面打开，待处理完成后再离开。</p>
    <p v-else class="submit-lede">同一目录可以创建多个独立任务。新任务使用本次参数，原任务和每日计划保持不变。相同资料复用已有工单，内容变化时提交新版本审核。</p>
    <p v-if="!intakeConfigured" class="submit-note" role="status">资料整理服务暂不可用，请联系管理员。</p>

    <ScheduleDialog ref="clock" :save="setClock" />
    <form class="submit-form" @submit.prevent="prepareSubmit">
      <fieldset class="submit-modes">
        <legend>提交方式</legend>
        <div class="submit-mode-tabs">
          <button type="button" :disabled="busy" :aria-pressed="!directory" @click="setMode(false)">混合录入</button>
          <button type="button" :disabled="busy" :aria-pressed="directory" @click="setMode(true)">目录采集</button>
        </div>
        <template v-if="mixed">
          <p class="submit-hint">支持 ZIP、RAR、7Z、Word、PDF 等资料。压缩包自动展开，按文件逐项审核。每份资料单独查重并核对版本。网页中的同站文档附件将单独采集。<span v-if="canImportTables">Excel 和 CSV 先识别：账号名册进账号导入（教师只能导本学院学生），记录表进档案入库，其余按知识资料整理并在审核工单中确认入库。</span></p>
          <label>文档附件与表格
            <FilePicker multiple label="选择资料文件" :name="files.length ? '已选 ' + files.length + ' 个文件' : ''"
              :accept="canImportTables ? accept + ',.xlsx,.xls,.csv' : accept" :disabled="busy || unpacking" @change="addFiles" />
          </label>
          <p v-if="unpacking || routing" role="status">{{ unpacking ? '正在展开压缩包并检查文件…' : '正在识别表格是账号名册、记录表还是知识资料…' }}</p>
          <p v-if="note" class="submit-note" role="status">{{ note }}</p>
          <div v-for="file in files.filter(f => routed[f.name] && routed[f.name].kind !== 'material')" :key="'route-' + file.name" class="submit-route">
            <template v-if="sheetsOf(file, 'roster').length && !done[file.name]?.roster">
              <p><strong>账号名册</strong>（{{ routed[file.name].roster?.role === 'teacher' ? '教师' : '学生' }} · {{ routed[file.name].roster?.rows }} 行）不进知识库，只用来建立或补充账号。
                <button type="button" class="link-button" :disabled="!!importing" @click="previewRoster(file)">{{ rosterPreview[file.name] ? '重新预览' : '预览账号导入' }}</button>
                <span v-if="!management" class="submit-hint">教师导入的名册只建本学院的学生账号，不改动已有账号的密码和授权。</span></p>
              <div v-if="rosterPreview[file.name]" class="scroll">
                <p class="submit-hint">识别到 {{ rosterPreview[file.name].count }} 条，尚未写入。<span v-if="rosterPreview[file.name].sheet">读取工作表「{{ rosterPreview[file.name].sheet }}」。</span><span v-if="rosterPreview[file.name].unread?.length">未读取：{{ rosterPreview[file.name]?.unread?.join('、') }}。</span></p>
                <table><thead><tr><th>姓名</th><th>学号 / 工号</th><th>处理</th><th>变更</th></tr></thead>
                  <tbody><tr v-for="(row,i) in rosterPreview[file.name].rows.slice(0,8)" :key="i"><td>{{ row.name }}</td><td>{{ row.login }}</td><td>{{ row.action }}</td><td>{{ row.changes.join('，') }}</td></tr></tbody></table>
                <button type="button" class="button" :disabled="!!importing" @click="confirmRoster(file)">{{ importing === file.name ? '正在导入…' : '确认导入账号' }}</button>
              </div>
            </template>
            <p v-if="sheetsOf(file, 'records').length && !done[file.name]?.records"><strong>记录表</strong>：{{ sheetsOf(file, 'records').map(s => (KIND_NAMES[s.records || ''] || s.records) + ' ' + s.rows + ' 行').join('、') }}
              <template v-if="management">→ 写入学生档案。<button type="button" class="link-button" :disabled="!!importing" @click="stageRecords(file)">生成变更清单</button><button type="button" class="link-button" @click="keepAsMaterial(file)">仍按知识资料提交</button></template>
              <template v-else>→ 审核通过后自动进入档案入库。</template></p>
            <p v-if="routed[file.name]?.sheets.some(s => s.kind === 'material' && s.reason)" class="submit-hint">{{ routed[file.name]?.sheets.filter(s => s.kind === 'material' && s.reason).map(s => '「' + s.title + '」' + s.reason).join('；') }}</p>
          </div>
          <p v-if="ignored.length" class="review-message">已跳过空文件或暂不支持的格式 · {{ ignored.join('、') }}</p>
          <div v-for="(entry,i) in files" :key="i" class="batch-item">
            <span>{{ table(entry) ? '表格' : '附件' }} · {{ entry.name }} · {{ size(entry.size) }}</span>
            <button type="button" class="link-button" :disabled="busy" @click="files.splice(i,1)">移除</button>
          </div>
          <label>资料正文<textarea v-model="pasted" rows="5" maxlength="300000" :disabled="busy" placeholder="粘贴正文，建议保留资料标题和日期"></textarea></label>
          <label>资料网址<textarea v-model="url" rows="3" :disabled="busy" placeholder="每行一个 http 或 https 网址，重复网址自动合并"></textarea></label>
        </template>
        <template v-else>
          <label>根目录网址<input v-model="rootUrl" type="url" required :disabled="busy" placeholder="https://…"></label>
          <p class="submit-hint">可填写栏目、列表或网页地址。需要学校认证时，请在弹窗中完成登录。深度和网页数分别填 0 表示不限，全部填 0 将持续采集至目录内没有新网址。根目录计入页数，同站文档附件不占页数。</p>
          <div class="collection-fields">
            <label>链接深度<input v-model.number="depth" type="number" min="0" max="2147483647" required></label>
            <label>每次最多采集网页数<input v-model.number="limit" type="number" min="0" max="2147483647" required></label>
            <label>执行计划<input type="button" class="button" aria-haspopup="dialog"
              :value="'定时任务配置 · '+(daily ? '每日 '+dailyTime : '仅本次')"
              @click="clock?.open({frequency:daily?'daily':'off',weekday:1,clock:dailyTime})" /></label>
          </div>
        </template>
      </fieldset>

      <fieldset class="submit-campus" :disabled="busy">
        <legend>校园账号（采集任务登录）</legend>
        <p class="submit-hint">复用学校统一身份认证，为本账号的采集任务登录。密码加密保存、不回显；学校要求输入验证码时请在任务页手动完成认证。掉线后自动重试 3 次。</p>
        <div class="campus-status" :data-state="campus?.status || 'unconfigured'">
          <strong>{{ campusStatusText }}</strong>
          <span v-if="campus?.configured && campus.campus_account">账号 {{ campus.campus_account }}</span>
          <small v-if="campus?.last_checked_at">最近检测 {{ campusStamp(campus.last_checked_at) }}</small>
          <small v-if="campus?.configured && campus.waiting_jobs">等待认证任务 {{ campus.waiting_jobs }} 个</small>
        </div>
        <p v-if="campus?.last_error" class="submit-hint campus-error">{{ campus.last_error }}</p>
        <div class="campus-fields">
          <label>学号或工号
            <input v-model.trim="campusAccount" autocomplete="off" maxlength="128" :disabled="campusBusy"
              placeholder="学校统一身份认证账号">
          </label>
          <label>学校密码
            <input v-model="campusPassword" type="password" autocomplete="new-password" maxlength="512"
              :disabled="campusBusy" :placeholder="campus?.has_password ? '已保存，留空则保持不变' : '学校统一身份认证密码'">
          </label>
        </div>
        <label class="campus-toggle">
          <input v-model="campusEnabled" type="checkbox" :disabled="campusBusy">
          启用自动登录（采集任务需要学校认证时自动登录，掉线后重试 3 次）
        </label>
        <div class="campus-actions">
          <button type="button" class="button secondary" :disabled="campusBusy" @click="saveCampus">
            {{ campusBusy ? '处理中…' : '保存校园账号' }}
          </button>
          <button type="button" class="button secondary" :disabled="campusBusy || !campus?.configured" @click="checkCampus">检测登录状态</button>
          <button type="button" class="link-button" :disabled="campusBusy || !campus?.configured" @click="clearCampus">清除</button>
        </div>
        <p v-if="campusNote" class="submit-note" role="status">{{ campusNote }}</p>
        <p v-if="campusError" class="review-message" role="alert">{{ campusError }}</p>
      </fieldset>

      <fieldset v-if="!mixed || materialCount || !entries.length" :disabled="busy" class="submit-source">
        <legend>资料来源</legend>
        <p class="submit-hint">留空时，平台会根据资料内容整理来源信息。整理结果会写入审核工单，你可以修改。</p>
        <label>指定已登记的来源 <span class="submit-optional">选填</span>
          <select v-model="sourceId" :disabled="busy">
            <option value="">自动整理来源</option>
            <option v-for="source in sources" :key="source.source_id" :value="source.source_id">
              {{ source.department || '全校' }} · {{ source.name }}
            </option>
          </select>
        </label>
        <details class="submit-new-source" :open="sourceFormOpen"
                 @toggle="sourceFormOpen = ($event.target as HTMLDetailsElement).open">
          <summary>登记新的资料来源</summary>
          <div class="submit-source-fields">
            <label>来源名称
              <input v-model="draft.name" placeholder="例如 信息学院教务办公室" maxlength="120"
                     :required="sourceFormOpen" @input="suggestKey">
            </label>
            <label>发布单位
              <input v-model="draft.owner" placeholder="对本资料负责的单位" maxlength="120" :required="sourceFormOpen">
            </label>
            <label>来源主页
              <input v-model="draft.homepage" type="url" placeholder="https://…" :required="sourceFormOpen">
            </label>
            <label>所属院系
              <select v-model="draft.department" :required="sourceFormOpen">
                <option v-for="name in departments" :key="name" :value="name">{{ name }}</option>
              </select>
            </label>
            <label>来源标识 <span class="submit-optional">选填，默认由名称生成</span>
              <input v-model="draft.key" placeholder="小写字母、数字、- 或 _" maxlength="64" :pattern="KEY.source">
            </label>
            <p v-if="keyInvalid" class="submit-hint">来源标识需以小写字母或数字开头，只能包含小写字母、数字、- 或 _。</p>
            <button class="button secondary" type="button"
                    :disabled="creating || !draft.name || !draft.owner || !draft.homepage || keyInvalid" @click="registerSource">
              {{ creating ? '登记中…' : '登记并选用此来源' }}</button>
          </div>
        </details>
      </fieldset>

      <template v-if="!directory && (!mixed || materialCount || !entries.length)">
      <label>版本
        <input v-model="version" required :disabled="busy" maxlength="60" @input="versionTouched = true">
      </label>
      <label v-if="!mixed || materialCount <= 1 || document.trim()">资料编号 <span class="submit-optional">选填</span>
        <input v-model="document" placeholder="改版时填写原编号，沿用同一份资料" maxlength="64"
               pattern="[a-z0-9][a-z0-9_-]{0,63}" :disabled="busy" @input="refreshVersion">
      </label>
      <p class="submit-hint">默认使用提交日期，同日改版自动增加序号。需要指定原资料编号时，请单独提交该资料。</p>

      </template>
      <button class="button" type="submit" :disabled="!ready || summarizing">{{ directory ? (busy ? '正在创建任务…' : '创建采集任务') : busy ? '正在整理资料并创建审核工单…' : '提交资料' }}</button>
    </form>

    <section v-if="results.length" aria-live="polite">
      <h3>本次录入 · {{ results.length }} 项</h3>
      <div v-for="(item,i) in results" :key="i" class="batch-item">
        <div><strong>{{ i + 1 }}. {{ item.label }}</strong><p :class="item.failed ? 'review-message' : 'submit-hint'">{{ item.status }}</p></div>
        <a v-if="item.collection" :href="tasksUrl + item.collection">{{ item.status === '等待学校统一身份认证' ? '查看采集进度' : '查看附件进度' }}</a>
        <a v-if="item.shared" :href="'/api/staff/files/' + item.shared" download>下载共享原件</a>
        <a v-if="item.ticket" :href="reviewUrl + encodeURIComponent(item.ticket)">审核工单 {{ item.ticket }}</a>
      </div>
      <p v-if="summarizing">正在归纳已生成工单的资料…</p>
      <div v-if="batch" class="batch-summary">
        <h3>本批归纳</h3>
        <p>{{ batch.summary }}</p>
        <h4>版本与审核建议</h4>
        <p>{{ batch.review }}</p>
      </div>
      <p v-if="batchError" class="review-message">{{ batchError }} <button type="button" class="link-button" @click="summarize">重新归纳</button></p>
      <p v-if="!busy && results.some(item => item.failed)" class="submit-hint">未成功的资料已保留在表单中，可修改后重新提交。</p>
    </section>
    <p v-if="error" class="review-message" role="alert">{{ error }}
      <a v-if="interruptedTicket" :href="reviewUrl + encodeURIComponent(interruptedTicket)">打开审核工单</a>
    </p>
    <UploadConfirm ref="materialConfirm"
      :title="directory ? '确认创建采集任务' : '确认提交资料'"
      :submit-label="directory ? '确认创建' : '确认提交'" :rows="confirmationRows" @confirm="submit" />
    <dialog ref="failure" class="submit-failure" aria-labelledby="submit-failure-title">
      <h2 id="submit-failure-title">操作未成功</h2>
      <p>{{ error }}</p>
      <a v-if="interruptedTicket" :href="reviewUrl + encodeURIComponent(interruptedTicket)">打开审核工单</a>
      <form method="dialog"><button class="button">知道了</button></form>
    </dialog>
  </section>
</template>

<style scoped>
.submit-route { display:grid; gap:8px; padding:10px 12px; border:1px solid var(--border); border-radius:8px; background:#f8fafd; font-size:.85rem; }
.submit-route p { margin:0; line-height:1.6; }
.submit-route table { font-size:.8rem; }
.batch-summary { margin-top:14px; padding:14px 18px; background:var(--tint); border-radius:12px; }
.batch-summary p { white-space:pre-line; line-height:1.7; overflow-wrap:anywhere; }
.batch-item { display:flex; align-items:center; justify-content:space-between; gap:12px; overflow-wrap:anywhere; padding:10px 0; border-bottom:1px solid var(--border); font-size:.85rem; }
.batch-item a, .batch-item button { flex:none; }
.submit-panel { display: grid; gap: 12px; }
.submit-lede { margin: 0; color: var(--muted); font-size: .9rem; line-height: 1.65; }
.submit-note { margin: 0; padding: 9px 12px; border-radius: 7px; background: #fff7ed; color: #9a3412; font-size: .85rem; }
.submit-form { display: grid; gap: 14px; max-width: 640px; }
.submit-form label { display: grid; gap: 6px; font-size: .85rem; color: var(--blue); font-weight: 600; }
.submit-form select, .submit-form input:not([type="file"]), .submit-form textarea {
  min-height: 38px; border: 1px solid var(--border); border-radius: 7px; padding: 6px 10px; font: inherit; background: #fff; }
.submit-form textarea { font-weight: 400; line-height: 1.6; resize: vertical; }
.submit-form input[type="file"] { font: inherit; font-weight: 400; }
.submit-form fieldset { display: grid; gap: 10px; margin: 0; padding: 0; border: 0; }
.submit-form legend { margin-bottom: 2px; padding: 0; font-size: .85rem; color: var(--blue); font-weight: 600; }
.collection-fields { display: grid; gap: 10px; }
.collection-fields :is(label, input, select) { min-width: 0; }
.collection-fields :is(input, select) { width: 100%; height: 42px; }
@media (min-width: 940px) {
  .collection-fields { grid-template-columns: 1fr 1fr 1.35fr; align-items: end; }
}
.submit-mode-tabs { display: flex; gap: 8px; flex-wrap: wrap; }
.submit-mode-tabs button { min-height: 34px; padding: 5px 14px; border: 1px solid var(--border); border-radius: 7px;
  background: #fff; color: var(--blue); font: inherit; font-size: .85rem; cursor: pointer; }
.submit-mode-tabs button[aria-pressed="true"] { background: var(--tint); border-color: var(--border); color: var(--blue); font-weight: 650; }
.submit-hint { margin: 0; color: var(--muted); font-size: .8rem; line-height: 1.6; }
.submit-optional { font-weight: 400; color: var(--muted); }
.review-message { margin: 0; padding: 10px 12px; border: 1px solid #f0c9c2; border-radius: 8px; background: #fdf3f1;
  color: #a43626; font-size: .85rem; font-weight: 600; line-height: 1.6; }
.review-message a { color: inherit; margin-left: 8px; }
.submit-failure { max-width: min(440px, calc(100vw - 32px)); margin: auto; padding: 20px 22px; border: 1px solid #e7b4ac;
  border-radius: 14px; background: #fff; color: #192b41; box-shadow: 0 18px 48px #181c1333; }
.submit-failure::backdrop { background: #181c1366; }
.submit-failure h2 { margin: 0 0 8px; font-size: 1.05rem; color: #a43626; }
.submit-failure p { margin: 0 0 16px; color: #a43626; font-weight: 600; line-height: 1.65; overflow-wrap: anywhere; }
.submit-failure a { color: var(--blue); margin-right: 12px; }
.submit-failure form { display: flex; align-items: center; justify-content: flex-end; gap: 8px; }
.submit-new-source { border: 1px solid var(--surface); border-radius: 8px; background: #f8fafd; padding: 10px 12px; }
.submit-campus { border: 1px solid var(--surface); border-radius: 8px; background: #f8fafd; padding: 10px 12px; }
.campus-status { display: flex; flex-wrap: wrap; align-items: baseline; gap: 6px 12px; font-size: .85rem; }
.campus-status strong { color: var(--blue); }
.campus-status[data-state="online"] strong { color: #147259; }
.campus-status[data-state="error"] strong { color: #a43626; }
.campus-status small, .campus-status span { color: var(--muted); }
.campus-fields { display: grid; gap: 10px; }
@media (min-width: 640px) { .campus-fields { grid-template-columns: 1fr 1fr; } }
.submit-form .campus-toggle { display: flex; align-items: center; gap: 8px; font-weight: 500; color: var(--ink); }
.submit-form .campus-toggle input { width: auto; min-height: 0; margin: 0; }
.campus-actions { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; }
.campus-error { color: #a43626; }
.submit-new-source summary { cursor: pointer; font-size: .85rem; color: var(--blue); font-weight: 600; }
.submit-source-fields { display: grid; gap: 10px; margin-top: 12px; }
.submit-form .button { justify-self: start; }
.submit-receipt { display: flex; gap: 10px; padding: 12px; border: 1px solid var(--border); border-radius: 8px;
  background: var(--surface); font-size: .85rem; }
.submit-receipt p { margin: 0 0 4px; }
.submit-receipt p:last-child { margin-bottom: 0; }
</style>
