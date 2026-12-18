<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { api, dateTime } from './api'

// 「待归置」：no entry knew what to do with these. The information Agent says what each one most likely
// is; an administrator places it (a column's words are learned, a sheet is read again) or dismisses it.
interface Item { id:number; created_at:string; origin:string; origin_label:string; department:string; filename:string; locator:string
  evidence:string; seen:Record<string,unknown>; reason:string; suggestion:Record<string,string>; state:string; note:string; decided_by:string|null }
interface Page { items:Item[]; counts:Record<string,number> }
const PLACEMENT: Record<string,string> = { records:'成长记录表', activities:'活动安排', contact:'联系方式', roster:'名册或名册扩展', library:'知识资料', ignore:'不是资料' }
const KIND: Record<string,string> = { credits:'学分', courses:'选课', grades:'成绩', awards:'获奖', discipline:'处分', competitions:'竞赛', research:'科研',
  student_work:'学生工作', practice:'实习实践', hardship:'困难认定', funding:'资助申请与审核', disbursement:'实际发放', contact:'联系方式', activities:'活动安排' }
const base = location.pathname.startsWith('/admin') ? '/api/admin/unplaced' : '/api/staff/unplaced'
const state = ref('pending'), data = ref<Page>(), busy = ref(false), message = ref(''), failed = ref(false), selected = ref<number[]>([])
const items = computed(() => data.value?.items || [])
const pending = computed(() => data.value?.counts.pending || 0)
async function load() {
  busy.value = true; failed.value = false; message.value = ''
  try { data.value = await api<Page>(base + '?state=' + state.value + '&limit=200') }
  catch (e) { failed.value = true; message.value = (e as Error).message }
  finally { busy.value = false }
}
function toggle(id:number) { selected.value = selected.value.includes(id) ? selected.value.filter(x => x !== id) : [...selected.value, id] }
async function act(action:'accept'|'dismiss'|'reask') {
  busy.value = true; failed.value = false; message.value = ''
  try {
    const result = await api<{decided:number; placed:number; left:number[]}>(`${base}?state=${state.value}`, { method:'POST',
      headers:{'Content-Type':'application/json'}, body:JSON.stringify({ids:selected.value, action}) })
    message.value = action === 'accept' ? `已处理 ${result.decided} 项，其中 ${result.placed} 项已归置` + (result.left.length ? `，${result.left.length} 项需要人工处理（见备注）` : '')
      : action === 'dismiss' ? `已忽略 ${result.decided} 项` : '已重新交给 Agent'
    selected.value = []
    await load()
  } catch (e) { failed.value = true; message.value = (e as Error).message }
  finally { busy.value = false }
}
function describe(s:Record<string,string>) {
  if (!s || !Object.keys(s).length) return 'Agent 处理中…'
  if (s.asked && !s.placement) return 'Agent 没有给出建议，请人工处理'
  return [PLACEMENT[s.placement] || s.placement, KIND[s.kind] || '', s.header ? `列「${s.header}」` : '', s.role ? `作 ${s.role}` : '',
          s.confidence ? `（${s.confidence}）` : ''].filter(Boolean).join(' · ') + (s.reason ? '：' + s.reason : '')
}
onMounted(() => { void load() })
</script>
<template>
  <section class="sheet unplaced" aria-labelledby="unplaced-title">
    <div class="chart-heading">
      <div><h2 id="unplaced-title">待归置</h2><p>上传或采集时平台没认出来的内容：不认识的列、读不出记录的工作表、读不出的页面或附件。没有丢弃——信息 Agent 判断它是什么，教师处理本学院的、管理员处理全部，确认后归置。</p></div>
      <nav class="ai-switch" aria-label="按状态筛选">
        <button v-for="(label, key) in {pending:'待处理', accepted:'已归置', dismissed:'已忽略'}" :key="key" type="button" :aria-pressed="state===key" :disabled="busy" @click="state=key; load()">{{ label }}<template v-if="key==='pending' && pending"> {{ pending }}</template></button>
      </nav>
    </div>
    <p v-if="message" class="feedback" :class="{ failed }" role="status">{{ message }}</p>
    <p v-else-if="!data" role="status">正在读取…</p>
    <p v-else-if="!items.length">没有{{ state==='pending' ? '待归置的' : '' }}内容。</p>
    <div class="scroll" v-else>
      <table>
        <thead><tr><th scope="col">选择</th><th scope="col">来源</th><th scope="col">内容</th><th scope="col">平台为什么没认出</th><th scope="col">Agent 建议</th><th scope="col">备注</th></tr></thead>
        <tbody><tr v-for="row in items" :key="row.id">
          <td><input v-if="state==='pending'" type="checkbox" :checked="selected.includes(row.id)" :disabled="busy || !Object.keys(row.suggestion||{}).length || !!row.suggestion.asked && !row.suggestion.placement" @change="toggle(row.id)" :aria-label="'选择待归置 ' + row.id" /></td>
          <td><small>{{ row.origin_label }} · {{ dateTime(row.created_at) }}</small><br />{{ row.filename || '' }}<br /><small>{{ row.locator }}</small></td>
          <td><pre>{{ row.evidence }}</pre></td>
          <td>{{ row.reason }}</td>
          <td>{{ describe(row.suggestion) }}</td>
          <td>{{ row.note }}</td>
        </tr></tbody>
      </table>
    </div>
    <div class="line unplaced-actions" v-if="state==='pending' && items.length">
      <button type="button" class="primary" :disabled="busy || !selected.length" @click="act('accept')">按建议归置</button>
      <button type="button" :disabled="busy || !selected.length" @click="act('dismiss')">忽略</button>
      <button type="button" :disabled="busy || !selected.length" @click="act('reask')">重新问 Agent</button>
      <button type="button" :disabled="busy" @click="act('accept')">全部按建议归置</button>
    </div>
  </section>
</template>
<style scoped>
.unplaced { min-width: 0; }
.unplaced td { vertical-align: top; }
.unplaced pre { margin: 0; max-height: 120px; overflow: auto; white-space: pre-wrap; overflow-wrap: anywhere; font: inherit; font-size: 12px; }
.unplaced-actions { justify-content: flex-start; margin-top: 14px; }
</style>
