<script setup lang="ts">
import {computed, ref, useId, watch} from 'vue'
import {api, type AnalysisQuery} from './api'
import FilePicker from './FilePicker.vue'
import UploadConfirm from './UploadConfirm.vue'

const props = defineProps<{uploadOnly?: boolean; batchFile?: File}>()
const query = defineModel<AnalysisQuery | undefined>()
const emit = defineEmits<{imported: []}>()
const metric = ref('attendance_rate')
const enabled = ref(false)
const periods = ref('')
const category = ref('')
const major = ref('')
const reviewStatus = ref('')
const periodUnknown = ref(false)
const scholarshipSearch = computed(() => metric.value.startsWith('scholarship_'))
const states = ['已通过', '草稿', '待辅导员审核', '待学院审核', '待学校审核', '审核中', '未通过', '已退回']
const months = computed(() => [...new Set(periods.value.split(/[\s,，]+/).filter(Boolean))])
const valid = computed(() => (scholarshipSearch.value && periodUnknown.value) ||
  (months.value.length >= 1 && months.value.length <= 12 &&
    months.value.every(item => /^20\d{2}-(0[1-9]|1[0-2])$/.test(item))))
watch([enabled, metric, valid, months, category, reviewStatus, periodUnknown, major], () => {
  query.value = enabled.value && valid.value ? {metric: metric.value,
    months: scholarshipSearch.value && periodUnknown.value ? [] : months.value,
    category: metric.value === 'students' ? '' : category.value.trim(),
    review_status: scholarshipSearch.value ? reviewStatus.value : '',
    major: scholarshipSearch.value || metric.value === 'students' ? major.value.trim() : ''} : undefined
})

const kinds = {roster: '学生名册', activities: '活动清单', registrations: '报名明细',
  attendance: '签到明细', scholarships: '奖学金评定'}
const fieldLabels: Record<string,string> = {
  student_id: '学号', activity_id: '活动编号', category: '活动类别', grade: '年级',
  major: '专业名称', class_name: '班级', award_name: '奖学金名称', review_status: '审核状态',
  award_level: '评定等级', application_level: '申请等级', amount: '金额', department: '学院',
}
const required: Record<keyof typeof kinds, string[]> = {
  roster: ['student_id'], activities: ['activity_id', 'category'], registrations: ['activity_id', 'student_id'],
  attendance: ['activity_id', 'student_id'], scholarships: ['award_name', 'review_status', 'award_level', 'amount'],
}
const optional: Partial<Record<keyof typeof kinds, string[]>> = {
  roster: ['grade', 'major', 'class_name'], scholarships: ['student_id', 'application_level', 'department'],
}
const kind = ref<keyof typeof kinds>('activities')
const month = ref('')
const mapping = ref<Record<string, string>>({})
const fields = computed(() => [...required[kind.value], ...(optional[kind.value] || [])])
const file = ref<File | undefined>(props.batchFile)
const headerId = useId()

const attachment = ref<{id:string; filename:string}>()
const selected = computed(() => file.value || attachment.value)
const importPanel = ref<HTMLDetailsElement>()
const panel = ref<HTMLDetailsElement>()
const sheet = ref('')
const uploadStatus = ref('')
const error = ref('')
const recognizing = ref(false)
const uploading = ref(false)
const proposalId = ref('')
const headers = ref<string[]>([])
const recognition = ref('')

function resetMapping() {
  mapping.value = Object.fromEntries(required[kind.value].map(field => [field, fieldLabels[field]]))
}
resetMapping()

watch([file, sheet, attachment], () => {
  proposalId.value = ''
  headers.value = []
  recognition.value = ''
})

function changeKind() {
  resetMapping()
  proposalId.value = ''
}

async function recognize() {
  if (!selected.value || recognizing.value || uploading.value) return
  recognizing.value = true
  error.value = ''
  recognition.value = ''
  proposalId.value = ''
  const form = new FormData()
  if (attachment.value) form.set('attachment_id', attachment.value.id)
  else if (file.value) form.set('file', file.value)
  form.set('sheet', sheet.value.trim())
  try {
    const result = await api<{kind: keyof typeof kinds | 'unknown'; mapping: Record<string,string>;
      headers: string[]; proposal_id?: string}>('/api/staff/data/recognize', {method: 'POST', body: form})
    headers.value = result.headers
    if (result.kind === 'unknown') {
      recognition.value = '信息 Agent 未能确定表型，请手工核对。'
    } else {
      kind.value = result.kind
      mapping.value = result.mapping
      proposalId.value = result.proposal_id || ''
      recognition.value = '已填入信息 Agent 建议。请确认表型、统计月份和字段映射，再导入。'
      return proposalId.value
    }
  } catch (failure) { error.value = (failure as Error).message }
  finally { recognizing.value = false }
}

const confirmTable = ref<InstanceType<typeof UploadConfirm>>()
const tablePreview = ref<{filename:string; sheet:string; count:number; sample: Record<string,unknown>[]}>()
const sampleCols = computed(() => [...new Set(tablePreview.value?.sample.flatMap(row => Object.keys(row)) || [])])
const tableReviewRows = computed(() => [
  {label:'文件', value:tablePreview.value?.filename || file.value?.name || attachment.value?.filename || ''},
  {label:'工作表', value:tablePreview.value?.sheet || sheet.value || '首张工作表'},
  {label:'类型 / 月份', value:kinds[kind.value] + ' · ' + (month.value || '未标注')},
  {label:'有效记录', value:String(tablePreview.value?.count || 0) + ' 条'},
  {label:'字段映射', value:fields.value.filter(f => mapping.value[f]?.trim())
    .map(f => fieldLabels[f] + ' ← ' + mapping.value[f]).join('；')},
])
function uploadForm() {
  const form = new FormData()
  if (attachment.value) form.set('attachment_id', attachment.value.id)
  else if (file.value) form.set('file', file.value)
  form.set('month', month.value)
  form.set('kind', kind.value)
  form.set('sheet', sheet.value.trim())
  form.set('mapping', JSON.stringify(Object.fromEntries(fields.value
    .map(field => [field, (mapping.value[field] || '').trim()])
    .filter(([, value]) => value))))
  if (proposalId.value) form.set('proposal_id', proposalId.value)
  return form
}
async function upload(preview = false) {
  if (!selected.value || (kind.value !== 'scholarships' && !month.value) || uploading.value || recognizing.value) return
  uploading.value = true
  uploadStatus.value = ''
  error.value = ''
  try {
    if (preview) {
      tablePreview.value = await api<NonNullable<typeof tablePreview.value>>('/api/staff/data/versions?preview=true',
        {method:'POST',body:uploadForm()})
      confirmTable.value?.show()
      return
    }
    const receipt = await api<{version: number; rows: number; duplicate: boolean}>('/api/staff/data/versions',
      {method: 'POST', body: uploadForm()})
    uploadStatus.value = (receipt.duplicate ? '已存在' : '已登记') + '版本 ' + receipt.version + '，有效记录 ' + receipt.rows + ' 条'
    if (attachment.value) emit("imported")
  } catch (failure) { error.value = (failure as Error).message }
  finally { uploading.value = false }
}
function choose(event: Event) {
  attachment.value = undefined
  file.value = (event.target as HTMLInputElement).files?.[0]
}
function useAttachment(item: {id:string; filename:string}) {
  attachment.value = item
  file.value = undefined
  if (panel.value) panel.value.open = true
  if (importPanel.value) importPanel.value.open = true
}
defineExpose({recognize, valid: computed(() => !enabled.value || valid.value), useAttachment})
</script>

<template>
  <details :open="uploadOnly" ref="panel" class="analysis-options" :class="{ 'data-table-upload': uploadOnly }">
    <summary><span>{{ batchFile?.name || (uploadOnly ? '数据表格' : '业务表格') }}</span></summary>
    <template v-if="!uploadOnly">
    <label><input v-model="enabled" type="checkbox"> 设置统计条件</label>
    <div v-if="enabled" class="analysis-fields">
      <label>统计指标
        <select v-model="metric">
          <option value="students">学生人数</option><option value="activities">活动场次</option>
          <option value="registrations">报名人次</option><option value="attendance">到场人次</option>
          <option value="attendance_rate">到场率</option>
          <option value="scholarship_records">奖学金记录数</option>
          <option value="scholarship_amount">奖学金记录金额</option>
          <option value="scholarship_approved_records">审核通过记录数</option>
          <option value="scholarship_approved_amount">审核通过记录金额</option>
          <option value="scholarship_students">获奖人数</option>
        </select>
      </label>
      <label v-if="scholarshipSearch"><input v-model="periodUnknown" type="checkbox"> 查询期间未标注的表</label>
      <label v-if="!scholarshipSearch || !periodUnknown">统计月份
        <input v-model="periods" placeholder="2026-10, 2026-11" maxlength="100">
      </label>
      <label v-if="metric !== 'students'">{{ scholarshipSearch ? '奖学金名称' : '活动类别' }}（可选）
        <input v-model="category" maxlength="80">
      </label>
      <label v-if="scholarshipSearch || metric === 'students'">专业名称（可选） <input v-model="major" maxlength="80"></label>
      <label v-if="scholarshipSearch">审核状态
        <select v-model="reviewStatus"><option value="">全部</option>
          <option v-for="state in states" :key="state">{{ state }}</option>
        </select>
      </label>
      <p v-if="!valid" role="status">输入 1 至 12 个 YYYY-MM 格式的月份，以逗号分隔。</p>
    </div>
    </template>
    <details :open="uploadOnly" ref="importPanel">
      <summary>选择表格与字段</summary>
      <p v-if="attachment">已选对话表格 {{ attachment.filename }}</p>
      <p>按类型和月份提交完整表格。新版本用于之后的计算，已经保存的结果保留原版本。</p>
      <fieldset :disabled="recognizing || uploading" class="analysis-fields">
        <label v-if="!batchFile">XLSX/CSV <FilePicker label="选择数据表格" accept=".xlsx,.csv" :name="file?.name" @change="choose" /></label>
        <label>工作表名 <input v-model="sheet" placeholder="有多个工作表时填写" maxlength="100"></label>
        <button type="button" class="button secondary" :disabled="!file" @click="recognize">
          {{ recognizing ? '正在识别' : '让信息 Agent 识别字段' }}
        </button>
        <label>数据类型 <select v-model="kind" @change="changeKind"><option v-for="(name, key) in kinds" :key="key" :value="key">{{ name }}</option></select></label>
        <label>数据月份 {{ kind === 'scholarships' ? '（未标注时可留空）' : '' }} <input v-model="month" type="month"></label>
        <label v-for="field in fields" :key="field">
          {{ fieldLabels[field] }}对应表头{{ required[kind].includes(field) ? '' : '（可选）' }}
          <input v-model="mapping[field]" :list="headers.length ? headerId : undefined" maxlength="80">
        </label>
        <datalist :id="headerId"><option v-for="header in headers" :key="header" :value="header" /></datalist>
      </fieldset>
      <p v-if="recognition" role="status">{{ recognition }}</p>
      <button type="button" class="button secondary"
        :disabled="!selected || (kind !== 'scholarships' && !month) || uploading || recognizing" @click="upload(!!props.uploadOnly)">
        {{ uploading ? '正在校验…' : uploadOnly ? '检查并预览' : '确认映射并导入' }}
      </button>
      <UploadConfirm v-if="uploadOnly" ref="confirmTable" title="确认导入数据表格"
        submit-label="确认导入" :rows="tableReviewRows" @confirm="upload()">
        <div v-if="tablePreview?.sample?.length" class="table-confirm-sample">
          <p>前 {{ tablePreview.sample.length }} 条有效记录预览（只显示已映射字段）</p>
          <div class="scroll"><table><thead><tr><th v-for="key in sampleCols" :key="key">{{ fieldLabels[key] || key }}</th></tr></thead>
            <tbody><tr v-for="(row,i) in tablePreview.sample" :key="i"><td v-for="key in sampleCols" :key="key">{{ row[key] ?? '—' }}</td></tr></tbody>
          </table></div>
        </div>
      </UploadConfirm>
      <p v-if="uploadStatus" role="status">{{ uploadStatus }}</p><p v-if="error" role="alert">{{ error }}</p>
    </details>
  </details>
</template>

<style scoped>
.analysis-options { margin-bottom: 8px; padding: 8px; border: 1px solid #d8e4f0; border-radius: 8px; }
.analysis-options details { margin-top: 6px; }
.analysis-options summary { cursor: pointer; }
.analysis-fields { display: flex; flex-wrap: wrap; gap: 6px 12px; margin: 8px 0; }
.analysis-fields { border: 0; padding: 0; }
.analysis-fields label { display: grid; gap: 3px; }
.analysis-fields input, .analysis-fields select { max-width: 100%; }
</style>
