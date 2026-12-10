<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import Icon from './Icon.vue'
import { api, ApiError, UPLOAD_FILE_BYTES, UPLOAD_FILE_MIB } from './api'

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
const title = ref('')
const busy = ref(false)
const error = ref('')
const interruptedTicket = ref('')
const receipt = ref<Receipt>()
const creating = ref(false)
const sourceFormOpen = ref(false)
const draft = ref<SourceDraft>({key: '', name: '', owner: '', homepage: '', department: ''})
const controller = new AbortController()

const ready = computed(() => Boolean(version.value.trim() && !busy.value && (
  mode.value === 'file' ? file.value : mode.value === 'text' ? pasted.value.trim() : url.value.trim())))
const accept = '.md,.txt,.pdf,.docx,.xlsx,.csv,.json,.pptx'
const size = (value: number) => value > 1024 * 1024 ? (value / 1024 / 1024).toFixed(1) + ' MiB' : Math.round(value / 1024) + ' KiB'
const slug = (value: string) => value.toLowerCase().replace(/[^a-z0-9_-]+/g, '-').replace(/^-+|-+$/g, '').slice(0, 64)
const modes: {id: Mode; title: string; hint: string}[] = [
  {id: 'file', title: '上传附件', hint: 'Markdown、文本、PDF、Word、Excel、PowerPoint、CSV、JSON；单份最多 ' + UPLOAD_FILE_MIB + ' MiB'},
  {id: 'text', title: '粘贴正文', hint: '直接粘贴资料正文，保存为平台原文'},
  {id: 'url', title: '指定网址', hint: '填写能从当前环境打开的 http(s) 地址'},
]

function pick(event: Event) {
  const input = event.target as HTMLInputElement
  const selected = input.files?.[0]
  error.value = ''
  receipt.value = undefined
  if (selected && (!selected.size || selected.size > UPLOAD_FILE_BYTES)) {
    input.value = ''
    file.value = undefined
    error.value = `单份文件须大于 0 且不超过 ${UPLOAD_FILE_MIB} MiB。`
    return
  }
  file.value = selected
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

function suggestKey() {
  if (!draft.value.key) draft.value.key = slug(draft.value.name)
}

async function registerSource() {
  creating.value = true
  error.value = ''
  try {
    const created = await api<Source>('/api/staff/material-sources', {
      method: 'POST', headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({...draft.value, key: draft.value.key || slug(draft.value.name)}),
    })
    sources.value = [...sources.value.filter(item => item.source_id !== created.source_id), created]
    sourceId.value = created.source_id
    sourceFormOpen.value = false
    draft.value = {key: '', name: '', owner: '', homepage: '', department: departments.value[0] || ''}
  } catch (reason) {
    error.value = reason instanceof Error ? reason.message : '登记资料来源失败。'
  } finally {
    creating.value = false
  }
}

async function submit() {
  if (!ready.value) return
  busy.value = true
  error.value = ''
  receipt.value = undefined
  interruptedTicket.value = ''
  try {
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
    error.value = reason instanceof Error ? reason.message : '提交失败，请重试。'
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
    <div class="work-section-header"><h2 id="submit-title">提交资料</h2><span v-if="receipt">智能体已提单</span></div>
    <p class="submit-lede">把资料交给信息 Agent 录入知识库：Agent 会研判资料来源、类别、发布单位与适用范围，
      核验出处并整理检索摘要，然后按它的流程建立审核工单。研判结果都可以在工单里修改或指正。
      全过程在这里完成，不需要使用 Dify Studio。</p>
    <p v-if="!intakeConfigured" class="submit-note" role="status">当前部署未配置资料整理服务，请联系管理员完成 Dify 部署后再提交。</p>

    <form class="submit-form" @submit.prevent="submit">
      <fieldset class="submit-modes">
        <legend>提交方式</legend>
        <div class="submit-mode-tabs">
          <button v-for="item in modes" :key="item.id" type="button" :aria-pressed="mode === item.id"
                  :disabled="busy" @click="mode = item.id">{{ item.title }}</button>
        </div>
        <p class="submit-hint">{{ modes.find(item => item.id === mode)?.hint }}</p>

        <label v-if="mode === 'file'" class="submit-file">资料文件
          <input type="file" :accept="accept" required :disabled="busy" @change="pick">
        </label>
        <label v-else-if="mode === 'text'">资料正文
          <textarea v-model="pasted" rows="12" required :disabled="busy"
                    placeholder="粘贴资料正文，建议保留标题、发布单位、适用对象、生效日期与版本"></textarea>
        </label>
        <label v-else>资料网址
          <input v-model="url" type="url" required :disabled="busy" placeholder="https://… 或当前环境可打开的地址">
        </label>
        <p v-if="mode === 'file' && file" class="submit-hint">已选择 {{ file.name }}（{{ size(file.size) }}）</p>
        <p v-if="mode === 'text'" class="submit-hint">已输入 {{ pasted.length }} 字</p>
      </fieldset>

      <fieldset class="submit-source">
        <legend>资料来源</legend>
        <p class="submit-hint">留空时由信息 Agent 研判来源；研判结果会写进工单，你可以修改或指正。</p>
        <label>指定已登记的来源 <span class="submit-optional">选填</span>
          <select v-model="sourceId" :disabled="busy">
            <option value="">交给智能体研判</option>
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
              <input v-model="draft.key" placeholder="小写字母、数字、- 或 _" maxlength="64"
                     pattern="[a-z0-9][a-z0-9_-]{0,63}">
            </label>
            <button class="button secondary" type="button"
                    :disabled="creating || !draft.name || !draft.owner || !draft.homepage" @click="registerSource">
              {{ creating ? '登记中…' : '登记并选用此来源' }}</button>
          </div>
        </details>
      </fieldset>

      <label>版本
        <input v-model="version" required :disabled="busy" maxlength="60" @input="versionTouched = true">
      </label>
      <label>资料编号 <span class="submit-optional">选填</span>
        <input v-model="document" placeholder="改版时填写原编号，沿用同一份资料" maxlength="64"
               pattern="[a-z0-9][a-z0-9_-]{0,63}" :disabled="busy" @input="refreshVersion">
      </label>
      <p class="submit-hint">版本默认取提交当日日期，同一天再次提交会自动加序号；同一资料改版请填写原编号，这样新版本会取代旧版本。</p>

      <button class="button" type="submit" :disabled="!ready">{{ busy ? '智能体研判并提单中…' : '提交给智能体录入知识库' }}</button>
    </form>

    <p v-if="error" class="review-message" role="alert">{{ error }}
      <a v-if="interruptedTicket" :href="'/staff/materials?view=review&ticket=' + encodeURIComponent(interruptedTicket)">打开审核工单</a>
    </p>
    <div v-if="receipt" class="submit-receipt" role="status">
      <Icon name="guide" />
      <div>
        <p><strong>{{ receipt.created ? '智能体已提交审核工单' : '该资料版本已有工单' }}</strong> 编号 {{ receipt.ticket_id }}</p>
        <p>资料 {{ receipt.document }} · {{ receipt.version }} · 正文 {{ receipt.characters }} 字 · Dify 运行 {{ receipt.run_id }}</p>
        <p><a :href="'/staff/materials?view=review&ticket=' + encodeURIComponent(receipt.ticket_id)">打开审核工单</a>
          {{ receipt.suggestion || '核对资料内容后决定是否入库。' }}</p>
      </div>
    </div>
  </section>
</template>

<style scoped>
.submit-panel { display: grid; gap: 12px; }
.submit-lede { margin: 0; color: #52697e; font-size: .9rem; line-height: 1.65; }
.submit-note { margin: 0; padding: 9px 12px; border-radius: 7px; background: #fff7ed; color: #9a3412; font-size: .85rem; }
.submit-form { display: grid; gap: 14px; max-width: 640px; }
.submit-form label { display: grid; gap: 6px; font-size: .85rem; color: #1e354e; font-weight: 600; }
.submit-form select, .submit-form input:not([type="file"]), .submit-form textarea {
  min-height: 38px; border: 1px solid #cbd8e6; border-radius: 7px; padding: 6px 10px; font: inherit; background: #fff; }
.submit-form textarea { font-weight: 400; line-height: 1.6; resize: vertical; }
.submit-form input[type="file"] { font: inherit; font-weight: 400; }
.submit-form fieldset { display: grid; gap: 10px; margin: 0; padding: 0; border: 0; }
.submit-form legend { margin-bottom: 2px; padding: 0; font-size: .85rem; color: #1e354e; font-weight: 600; }
.submit-mode-tabs { display: flex; gap: 8px; flex-wrap: wrap; }
.submit-mode-tabs button { min-height: 34px; padding: 5px 14px; border: 1px solid #cbd8e6; border-radius: 7px;
  background: #fff; color: #234160; font: inherit; font-size: .85rem; cursor: pointer; }
.submit-mode-tabs button[aria-pressed="true"] { background: #e7f0fb; border-color: #1556af; color: #1556af; font-weight: 600; }
.submit-hint { margin: 0; color: #52697e; font-size: .8rem; line-height: 1.6; }
.submit-optional { font-weight: 400; color: #52697e; }
.submit-new-source { border: 1px solid #e6eef7; border-radius: 8px; background: #f8fafd; padding: 10px 12px; }
.submit-new-source summary { cursor: pointer; font-size: .85rem; color: #1556af; font-weight: 600; }
.submit-source-fields { display: grid; gap: 10px; margin-top: 12px; }
.submit-form .button { justify-self: start; }
.submit-receipt { display: flex; gap: 10px; padding: 12px; border: 1px solid #bfdbfe; border-radius: 8px;
  background: #eff6ff; font-size: .85rem; }
.submit-receipt p { margin: 0 0 4px; }
.submit-receipt p:last-child { margin-bottom: 0; }
</style>
