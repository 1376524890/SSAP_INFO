<script setup lang="ts">
import {computed, defineAsyncComponent, ref} from 'vue'
import TeacherAnswerText from './TeacherAnswerText.vue'
import {api, type Analysis} from './api'

const Trend = defineAsyncComponent(() => import('./Trend.vue'))
const props = defineProps<{result: Analysis; answer: string}>()
const chartType = ref<'line' | 'bar'>('bar')
const reportOpen = ref(false)
const report = ref('')
const revision = ref(0)
const error = ref('')
const saved = ref('')
const busy = ref(false)
const isRate = computed(() => props.result.metric === 'attendance_rate')
const format = (value: number | null) => value === null ? '暂无可用数据' : isRate.value ?
  new Intl.NumberFormat('zh-CN', {style: 'percent', maximumFractionDigits: 2}).format(value) : String(value)
const series = computed(() => [{name: props.result.label, style: 0, values: props.result.periods.map(row =>
  row.value === null ? null : isRate.value ? row.value * 100 : row.value)}])
const url = computed(() => '/api/staff/data/results/' + props.result.id)
const kinds: Record<string, string> = {roster: '学生名册', activities: '活动清单', registrations: '报名明细', attendance: '签到明细', scholarships: '奖学金评定'}

async function openReport() {
  if (reportOpen.value) { reportOpen.value = false; return }
  busy.value = true
  error.value = ''
  saved.value = ''
  try {
    const entry = await api<{text: string; revision: number}>(url.value + '/report')
    report.value = entry.revision ? entry.text : '# ' + props.result.label + '\n\n' + props.answer
    revision.value = entry.revision
    reportOpen.value = true
  } catch (failure) { error.value = (failure as Error).message }
  finally { busy.value = false }
}
async function save() {
  busy.value = true
  error.value = ''
  saved.value = ''
  try {
    const entry = await api<{text: string; revision: number}>(url.value + '/report', {method: 'PUT',
      headers: {'Content-Type': 'application/json'}, body: JSON.stringify({text: report.value, revision: revision.value})})
    revision.value = entry.revision
    saved.value = '已保存'
  } catch (failure) { error.value = (failure as Error).message }
  finally { busy.value = false }
}
</script>

<template>
  <section class="analysis-result" aria-label="表格分析结果">
    <p>{{ result.department }} · {{ result.definition }} · 覆盖 {{ result.coverage }}/{{ result.periods.length }} 个期间</p>
    <p v-if="result.major">专业 {{ result.major }}</p>
    <p v-if="result.category">类别 {{ result.category }}</p>
    <table>
      <caption>{{ result.label }}</caption>
      <thead><tr><th scope="col">月份</th><th scope="col">统计值</th><th v-if="isRate" scope="col">到场报名 / 报名</th></tr></thead>
      <tbody><tr v-for="row in result.periods" :key="row.month"><th scope="row">{{ row.month || '期间未标注' }}</th>
        <td>{{ format(row.value) }}<small v-if="row.missing.length"> · 缺{{ row.missing.map(kind => kinds[kind]).join('、') }}</small><small v-if="row.reason"> · {{ row.reason }}</small></td>
        <td v-if="isRate">{{ row.numerator ?? '—' }} / {{ row.denominator ?? '—' }}</td>
      </tr></tbody>
    </table>
    <p v-if="result.comparison !== null">末期与首期差值 {{ isRate ? Number((result.comparison * 100).toFixed(2)) + ' 个百分点' : result.comparison }}</p>
    <details v-if="result.coverage">
      <summary>查看图表</summary>
      <label>图表类型 <select v-model="chartType"><option value="bar">柱形图</option><option value="line">折线图</option></select></label>
      <Trend :type="chartType" :title="result.label" :unit="isRate ? '%' : ''" :labels="result.periods.map(row => row.month)" :series="series" hide-values />
    </details>
    <table v-if="result.periods.some(period => period.groups?.length)">
      <caption>按审核状态分组</caption>
      <thead><tr><th>期间</th><th>状态</th><th>数值</th></tr></thead>
      <tbody>
        <template v-for="period in result.periods" :key="period.month">
          <tr v-for="group in period.groups" :key="group.label">
            <td>{{ period.month || '期间未标注' }}</td><td>{{ group.label }}</td>
            <td>{{ group.reason || format(group.value) }}</td>
          </tr>
        </template>
      </tbody>
    </table>
    <details v-if="result.sources.length"><summary>数据来源及版本</summary>
      <ul><li v-for="source in result.sources" :key="source.version">{{ source.month || '期间未标注' }} · {{ kinds[source.kind] }}
        · {{ source.file }} / {{ source.sheet }} · 版本 {{ source.version }}
        <a v-if="source.reference_url" :href="source.reference_url">查看数据依据</a>
        <span v-if="source.catalog_id"> · 知识库目录 {{ source.catalog_id }}{{ source.indexed ? '（已索引）' : '（等待索引）' }}</span>
      </li></ul>
    </details>
    <a class="button secondary" :href="url + '/excel'" download>下载 Excel</a>
    <button type="button" class="button secondary" :disabled="busy" @click="openReport">{{ reportOpen ? '收起报告' : '编辑报告' }}</button>
    <div v-if="reportOpen">
      <label>报告正文 <textarea v-model="report" rows="8" maxlength="20000" :disabled="busy"></textarea></label>
      <details><summary>预览报告正文</summary><TeacherAnswerText :text="report" /></details>
      <button type="button" class="button secondary" :disabled="busy" @click="save">保存报告</button>
      <p v-if="saved" role="status">{{ saved }}</p>
    </div>
    <p v-if="error" role="alert">{{ error }}</p>
  </section>
</template>

<style scoped>
.analysis-result { display: grid; gap: 8px; margin: 8px 0; }
.analysis-result table { width: 100%; }
.analysis-result th, .analysis-result td, .analysis-result caption { text-align: left; }
.analysis-result textarea { display: block; width: 100%; }
.analysis-result .button { justify-self: start; }
</style>
