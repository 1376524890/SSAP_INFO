<script setup lang="ts">
import AnswerText from './AnswerText.vue'
import { computed, nextTick, onBeforeUnmount, onMounted, ref } from 'vue'
import FilePicker from './FilePicker.vue'
import UploadConfirm from './UploadConfirm.vue'
import AnalysisOptions from './AnalysisOptions.vue'
import Icon from './Icon.vue'
import { api, ApiError } from './api'

type Mode = 'file' | 'text' | 'url'
interface Source { source_id: string; name: string; department: string; homepage: string }
interface Receipt { ticket_id: string; created: boolean; run_id: string; document: string; version: string; characters: number; suggestion?: string }
interface SourceList { items: Source[]; departments: string[]; intake_configured: boolean; next_version: string }
interface SourceDraft { key: string; name: string; owner: string; homepage: string; department: string }

const today = () => new Date().toLocaleDateString('sv-SE', {timeZone: 'Asia/Shanghai'})
const sources = ref<Source[]>([])
const departments = ref<string[]>([])
const intakeConfigured = ref(true)
const mode = ref<Mode>('file')
const sourceId = ref('')
const version = ref(today())
const versionTouched = ref(false)
const document = ref('')
const file = ref<File>()
const pasted = ref('')
const url = ref('')
const rootUrl = ref('')
const management = location.pathname === '/admin/'
const reviewUrl = management ? '/admin/?view=review&ticket=' : '/staff/materials?view=review&ticket='
const recursive = ref(false)
const directory = computed(() => management && recursive.value)
const mixed = computed(() => management && !directory.value)
const files = ref<File[]>([])
const links = computed(() => [...new Set(url.value.split(/\r?\n/).map(line => line.trim()).filter(Boolean))])
const table = (file: File) => /\.(csv|xlsx)$/i.test(file.name)
type Entry = {label:string; file?:File; text?:string; url?:string; status:string; ticket?:string; proposal?:string; failed?:boolean}
const results = ref<Entry[]>([])
const tables = ref<File[]>([])
const panels = new Map<number, InstanceType<typeof AnalysisOptions>>()
const batch = ref<{summary:string; review:string}>()
const batchError = ref('')
const summarizing = ref(false)
async function summarize() {
  const entries = results.value.flatMap((item,i) => item.ticket || item.proposal ?
    [{number:i+1, ticket:item.ticket, table:item.proposal}] : [])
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
function addFiles(event: Event) {
  const input = event.target as HTMLInputElement
  files.value.push(...Array.from(input.files || []))
  input.value = ''
}
const entries = computed<Entry[]>(() => [
  ...files.value.map(file => ({label:file.name, file, status:'等待处理'})),
  ...(pasted.value.trim() ? [{label:'粘贴正文', text:pasted.value.trim(), status:'等待处理'}] : []),
  ...links.value.map(url => ({label:url, url, status:'等待处理'})),
])
const materialCount = computed(() => entries.value.filter(item => !item.file || !table(item.file)).length)
const daily = ref(false)
const depth = ref(3)
const limit = ref(100)
const busy = ref(false)
const error = ref('')
const failure = ref<HTMLDialogElement>()
const interruptedTicket = ref('')
const receipt = ref<Receipt>()
const creating = ref(false)
const sourceFormOpen = ref(false)
const draft = ref<SourceDraft>({key: '', name: '', owner: '', homepage: '', department: ''})
const controller = new AbortController()

const ready = computed(() => Boolean((directory.value || version.value.trim()) && !busy.value && (
  directory.value ? rootUrl.value.trim() : mixed.value ? entries.value.length :
  mode.value === 'file' ? file.value : mode.value === 'text' ? pasted.value.trim() : url.value.trim())))
const accept = '.md,.txt,.pdf,.docx,.json,.pptx,.png,.jpg,.jpeg,.webp'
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
const modes: {id: Mode; title: string; hint: string}[] = [
  {id: 'file', title: '上传附件', hint: 'Markdown、文本、PDF、Word、Excel、PowerPoint、CSV、JSON'},
  {id: 'text', title: '粘贴正文', hint: '直接粘贴资料正文，保存为平台原文'},
  {id: 'url', title: '指定网址', hint: '填写能从当前环境打开的 http(s) 地址'},
]

function pick(event: Event) {
  file.value = (event.target as HTMLInputElement).files?.[0]
  error.value = ''
  receipt.value = undefined
}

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
  const rows = [{label:'提交方式',value:directory.value ? '目录采集' : modes.find(m => m.id===mode.value)?.title || ''},
    {label:'资料来源',value:sources.value.find(s => s.source_id===sourceId.value)?.name || '自动整理来源'}]
  if (!directory.value && mode.value === 'file' && file.value) rows.push({label:'资料文件',value:file.value.name + '（' + size(file.value.size) + '）'})
  else if (mode.value === 'text') rows.push({label:'正文',value:pasted.value.trim().slice(0,140) + (pasted.value.trim().length>140 ? '…' : '')})
  else if (mode.value === 'url') rows.push({label:'网址',value:url.value.trim()})
  if (directory.value) rows.push({label:'根目录网址',value:rootUrl.value.trim()}, {label:'采集范围',value:'深度 '+depth.value+' · 最多 '+limit.value+' 页 · '+(daily.value ? '每日采集':'单次采集')})
  else {
    rows.push({label:'版本',value:version.value.trim()})
    if (document.value.trim()) rows.push({label:'资料编号',value:document.value.trim()})
  }
  return rows
})
function prepareSubmit() {
  if (!ready.value) return
  if (mixed.value && materialCount.value > 1 && document.value.trim()) return report('已填写原资料编号。请清空编号或单独提交该资料。')
  if (mixed.value && entries.value.length > 40) return report('每批最多提交 40 项资料。')
  if (management) materialConfirm.value?.show()
  else void submit()
}

async function submitEntry(item: Entry) {
  item.status = '信息 Agent 正在整理…'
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
    item.ticket = result.ticket_id
    item.status = [result.created ? '待审核' : '已有工单', result.document, result.version, result.suggestion].filter(Boolean).join(' · ')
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
  for (const item of results.value) {
    if (item.file && table(item.file)) {
      const index = tables.value.push(item.file) - 1
      item.status = '信息 Agent 正在识别表头…'
      await nextTick()
      item.proposal = await panels.get(index)!.recognize()
      item.status = item.proposal ? '表头已识别，请在下方核对月份和字段' : '请在下方检查表格识别结果'
    } else await submitEntry(item)
  }
  await summarize()
  files.value = results.value.flatMap(item => item.failed && item.file ? [item.file] : [])
  url.value = results.value.filter(item => item.failed && item.url).map(item => item.url).join('\n')
  if (!results.value.some(item => item.failed && item.text)) pasted.value = ''
  if (!results.value.some(item => item.failed)) document.value = ''
}

async function submit() {
  if (!ready.value) return
  busy.value = true
  error.value = ''
  receipt.value = undefined
  interruptedTicket.value = ''
  try {
    if (mixed.value) return await submitMixed()
    if (directory.value) {
      const task = await api<{id:number}>('/api/admin/tasks', {
        method: 'POST', headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({root:rootUrl.value.trim(), source_id:sourceId.value, depth:depth.value,
          page_limit:limit.value, daily:daily.value})
      })
      window.location.assign('/admin/?view=tasks&selected=' + task.id)
      return
    }
    const body = new FormData()
    body.append('version', version.value.trim())
    body.append('document', document.value.trim())
    body.append('source_id', sourceId.value)
    body.append('version_explicit', versionTouched.value ? 'true' : 'false')
    if (mode.value === 'file') body.append('file', file.value!)
    else if (mode.value === 'text') body.append('text', pasted.value)
    else body.append('url', url.value.trim())
    receipt.value = await api<Receipt>('/api/staff/materials/submit', {method: 'POST', body})
    file.value = undefined
    pasted.value = ''
    url.value = ''
    document.value = ''
  } catch (reason) {
    report(reason instanceof Error ? reason.message : '提交失败，请重试。')
    if (reason instanceof ApiError && reason.ticketId) interruptedTicket.value = reason.ticketId
  } finally {
    busy.value = false
  }
}

onMounted(() => load())
onBeforeUnmount(() => controller.abort())
</script>

<template>
  <section class="card submit-panel" aria-labelledby="submit-title">
    <div class="work-section-header"><h2 id="submit-title">提交资料</h2><span v-if="receipt">已创建审核工单</span></div>
    <p v-if="management" class="submit-lede">一次可录入最多 40 项。信息 Agent 逐项整理，取得至少两份有效结果后归纳本批资料。请保持页面打开，待处理完成后再离开。</p>
    <p v-else class="submit-lede">提交资料后，平台会整理资料来源、类别、发布单位和适用范围，并生成审核工单。你可以在审核页面检查和修改整理结果。</p>
    <p v-if="!intakeConfigured" class="submit-note" role="status">资料整理服务暂不可用，请联系管理员。</p>

    <form class="submit-form" @submit.prevent="prepareSubmit">
      <fieldset class="submit-modes">
        <legend>提交方式</legend>
        <div v-if="management" class="submit-mode-tabs">
          <button type="button" :disabled="busy" :aria-pressed="!recursive" @click="recursive=false">混合录入</button>
          <button type="button" :disabled="busy" :aria-pressed="recursive" @click="recursive=true">目录采集</button>
        </div>
        <div v-else class="submit-mode-tabs">
          <button v-for="item in modes" :key="item.id" type="button" :aria-pressed="mode === item.id"
                  :disabled="busy" @click="mode = item.id">{{ item.title }}</button>
        </div>
        <p v-if="!management" class="submit-hint">{{ modes.find(item => item.id === mode)?.hint }}</p>

        <template v-if="mixed">
          <p class="submit-hint">可同时添加多份附件、正文和多个网址。每份资料单独查重并核对版本。Excel 和 CSV 自动识别表头，核对后导入。</p>
          <label>文档附件与表格
            <FilePicker multiple label="选择资料文件" :name="files.length ? '已选 ' + files.length + ' 个文件' : ''"
              :accept="accept + ',.xlsx,.csv'" :disabled="busy" @change="addFiles" />
          </label>
          <div v-for="(entry,i) in files" :key="i" class="batch-item">
            <span>{{ table(entry) ? '表格' : '附件' }} · {{ entry.name }} · {{ size(entry.size) }}</span>
            <button type="button" class="link-button" :disabled="busy" @click="files.splice(i,1)">移除</button>
          </div>
          <label>资料正文<textarea v-model="pasted" rows="5" maxlength="50000" :disabled="busy" placeholder="粘贴正文，建议保留资料标题和日期"></textarea></label>
          <label>资料网址<textarea v-model="url" rows="3" :disabled="busy" placeholder="每行一个 http 或 https 网址，重复网址自动合并"></textarea></label>
        </template>
        <label v-else-if="!directory && mode === 'file'" class="submit-file">资料文件
          <FilePicker label="选择资料文件" :name="file?.name" :accept="accept" :disabled="busy" @change="pick" />
        </label>
        <label v-else-if="mode === 'text'">资料正文
          <textarea v-model="pasted" rows="12" required :disabled="busy"
                    placeholder="粘贴资料正文，建议保留标题、发布单位、适用对象、生效日期与版本"></textarea>
        </label>
        <template v-else>
          <label>{{ directory ? '根目录网址' : '资料网址' }}
          <input v-if="directory" v-model="rootUrl" type="url" required :disabled="busy" placeholder="https://…/">
          <input v-else v-model="url" type="url" required :disabled="busy" placeholder="https://… 或当前环境可打开的地址">
        </label>
          <template v-if="directory">
            <p class="submit-hint">填写以 / 结尾的公开栏目地址。仅访问目录内的 HTML 网页，按正文变化生成审核工单。根目录计入网页数量。</p>
            <label>链接深度<input v-model.number="depth" type="number" min="1" max="6" required></label>
            <label>每次最多采集网页数<input v-model.number="limit" type="number" min="1" max="500" required></label>
            <label>执行频率<select v-model="daily"><option :value="false">仅本次</option><option :value="true">每日 08:00（北京时间，可在任务管理修改）</option></select></label>
          </template>
        </template>
        <p v-if="mode === 'file' && file" class="submit-hint">已选择 {{ file.name }}（{{ size(file.size) }}）</p>
        <p v-if="mode === 'text'" class="submit-hint">已输入 {{ pasted.length }} 字</p>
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
        <a v-if="item.ticket" :href="reviewUrl + encodeURIComponent(item.ticket)">审核工单 {{ item.ticket }}</a>
      </div>
      <p v-if="summarizing">信息 Agent 正在归纳已取得工单和表头识别结果的资料…</p>
      <div v-if="batch" class="batch-summary">
        <h3>信息 Agent · 本批归纳</h3>
        <p>{{ batch.summary }}</p>
        <h4>版本与审核建议</h4>
        <p>{{ batch.review }}</p>
      </div>
      <p v-if="batchError" class="review-message">{{ batchError }} <button type="button" class="link-button" @click="summarize">重新归纳</button></p>
      <p v-if="!busy && results.some(item => item.failed)" class="submit-hint">未成功的资料已保留在表单中，可修改后重新提交。</p>
    </section>
    <section v-for="(entry,i) in tables" :key="i" class="sheet upload-table">
      <AnalysisOptions upload-only :batch-file="entry"
        :ref="panel => { if (panel) panels.set(i, panel as InstanceType<typeof AnalysisOptions>); else panels.delete(i) }" />
    </section>
    <p v-if="error" class="review-message" role="alert">{{ error }}
      <a v-if="interruptedTicket" :href="reviewUrl + encodeURIComponent(interruptedTicket)">打开审核工单</a>
    </p>
    <UploadConfirm v-if="management" ref="materialConfirm"
      :title="directory ? '确认创建采集任务' : '确认提交资料'"
      :submit-label="directory ? '确认创建' : '确认提交'" :rows="confirmationRows" @confirm="submit" />
    <dialog ref="failure" class="submit-failure" aria-labelledby="submit-failure-title">
      <h2 id="submit-failure-title">操作未成功</h2>
      <p>{{ error }}</p>
      <a v-if="interruptedTicket" :href="reviewUrl + encodeURIComponent(interruptedTicket)">打开审核工单</a>
      <form method="dialog"><button class="button">知道了</button></form>
    </dialog>
    <div v-if="receipt" class="submit-receipt" role="status">
      <Icon name="guide" />
      <div>
        <p><strong>{{ receipt.created ? '已提交审核工单' : '该资料版本已有工单' }}</strong> 编号 {{ receipt.ticket_id }}</p>
        <p>资料 {{ receipt.document }} · {{ receipt.version }} · 正文 {{ receipt.characters }} 字</p>
        <p><a :href="reviewUrl + encodeURIComponent(receipt.ticket_id)">打开审核工单</a></p>
        <AnswerText :text="receipt.suggestion || '核对资料内容后决定是否入库。'" />
      </div>
    </div>
  </section>
</template>

<style scoped>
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
.submit-new-source summary { cursor: pointer; font-size: .85rem; color: var(--blue); font-weight: 600; }
.submit-source-fields { display: grid; gap: 10px; margin-top: 12px; }
.submit-form .button { justify-self: start; }
.submit-receipt { display: flex; gap: 10px; padding: 12px; border: 1px solid var(--border); border-radius: 8px;
  background: var(--surface); font-size: .85rem; }
.submit-receipt p { margin: 0 0 4px; }
.submit-receipt p:last-child { margin-bottom: 0; }
</style>
