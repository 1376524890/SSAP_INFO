<script setup lang="ts">
import {computed, ref, watch} from 'vue'
import {api, type AnalysisQuery} from './api'

const query = defineModel<AnalysisQuery | undefined>()
const metric = ref('attendance_rate')
const enabled = ref(false)
const periods = ref('')
const category = ref('')
const months = computed(() => [...new Set(periods.value.split(/[\s,，]+/).filter(Boolean))])
const valid = computed(() => months.value.length >= 1 && months.value.length <= 12 &&
  months.value.every(item => /^20\d{2}-(0[1-9]|1[0-2])$/.test(item)))
watch([enabled, metric, valid, months, category], () => {
  query.value = enabled.value && valid.value ? {metric: metric.value, months: months.value,
    category: metric.value === 'students' ? '' : category.value.trim()} : undefined
})

const kinds = {roster: '学生名册', activities: '活动清单', registrations: '报名明细', attendance: '签到明细'}
const kind = ref<keyof typeof kinds>('activities')
const month = ref('')
const student = ref('学号')
const activity = ref('活动编号')
const activityType = ref('活动类别')
const file = ref<File>()
const sheet = ref('')
const uploadStatus = ref('')
const error = ref('')
const uploading = ref(false)

async function upload() {
  if (!file.value || !month.value || uploading.value) return
  uploading.value = true
  uploadStatus.value = ''
  error.value = ''
  const form = new FormData()
  form.set('file', file.value)
  form.set('month', month.value)
  form.set('kind', kind.value)
  form.set('sheet', sheet.value.trim())
  const fields: Record<string,string> = {}
  if (kind.value !== 'activities') fields.student_id = student.value.trim()
  if (kind.value !== 'roster') fields.activity_id = activity.value.trim()
  if (kind.value === 'activities') fields.category = activityType.value.trim()
  form.set('mapping', JSON.stringify(fields))
  try {
    const receipt = await api<{version: number; rows: number; duplicate: boolean}>('/api/staff/data/versions',
      {method: 'POST', body: form})
    uploadStatus.value = (receipt.duplicate ? '已存在' : '已登记') + '版本 ' + receipt.version + '，有效记录 ' + receipt.rows + ' 条'
  } catch (failure) { error.value = (failure as Error).message }
  finally { uploading.value = false }
}
function choose(event: Event) {
  file.value = (event.target as HTMLInputElement).files?.[0]
}
defineExpose({valid: computed(() => !enabled.value || valid.value)})
</script>

<template>
  <details class="analysis-options">
    <summary>表格分析与导入</summary>
    <label><input v-model="enabled" type="checkbox"> 对当前问题使用表格统计</label>
    <div v-if="enabled" class="analysis-fields">
      <label>统计指标
        <select v-model="metric">
          <option value="students">学生人数</option><option value="activities">活动场次</option>
          <option value="registrations">报名人次</option><option value="attendance">到场人次</option>
          <option value="attendance_rate">到场率</option>
        </select>
      </label>
      <label>统计月份 <input v-model="periods" placeholder="2026-10, 2026-11" maxlength="100"></label>
      <label v-if="metric !== 'students'">活动类别（可选） <input v-model="category" maxlength="80"></label>
      <p v-if="!valid" role="status">输入 1 至 12 个 YYYY-MM 格式的月份，以逗号分隔。</p>
    </div>
    <details>
      <summary>导入数据版本</summary>
      <p>按类型和月份提交完整表格。新版本用于之后的计算，已经保存的结果保留原版本。</p>
      <div class="analysis-fields">
        <label>数据类型 <select v-model="kind"><option v-for="(name, key) in kinds" :key="key" :value="key">{{ name }}</option></select></label>
        <label>数据月份 <input v-model="month" type="month"></label>
        <label>XLSX/CSV <input type="file" accept=".xlsx,.csv" @change="choose"></label>
        <label>工作表名 <input v-model="sheet" placeholder="有多个工作表时填写" maxlength="100"></label>
        <label v-if="kind !== 'activities'">学生编号对应表头 <input v-model="student" maxlength="80"></label>
        <label v-if="kind !== 'roster'">活动编号对应表头 <input v-model="activity" maxlength="80"></label>
        <label v-if="kind === 'activities'">活动类别对应表头 <input v-model="activityType" maxlength="80"></label>
      </div>
      <button type="button" class="button secondary" :disabled="!file || !month || uploading" @click="upload">
        {{ uploading ? '正在校验并导入' : '校验并导入' }}
      </button>
      <p v-if="uploadStatus" role="status">{{ uploadStatus }}</p><p v-if="error" role="alert">{{ error }}</p>
    </details>
  </details>
</template>

<style scoped>
.analysis-options { margin-bottom: 8px; padding: 8px; border: 1px solid #d8e4f0; border-radius: 8px; }
.analysis-options details { margin-top: 6px; }
.analysis-options summary { cursor: pointer; }
.analysis-fields { display: flex; flex-wrap: wrap; gap: 6px 12px; margin: 8px 0; }
.analysis-fields label { display: grid; gap: 3px; }
.analysis-fields input, .analysis-fields select { max-width: 100%; }
</style>
