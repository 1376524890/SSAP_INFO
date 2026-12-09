<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import Icon from './Icon.vue'
import { dateTime } from './api'
import { decideReview, getReview, listReviews, ReviewError, type ReviewDecision, type ReviewRow, type ReviewStatus, type ReviewTicket } from './materialReview'

const label: Record<ReviewStatus, string> = {pending: '待审核', approved: '已同意', needs_edit: '已退回', rejected: '已拒绝'}
const publication = {not_published: '未发布', indexing: '正在同步索引', published: '已发布并可检索', index_failed: '索引同步失败'}
const actions: {id: ReviewDecision; title: string}[] = [
  {id: 'approved', title: '同意入库'}, {id: 'needs_edit', title: '退回修改'}, {id: 'rejected', title: '拒绝入库'},
]
const filter = ref<ReviewStatus | 'all'>('pending')
const rows = ref<ReviewRow[]>([])
const selectedId = ref('')
const ticket = ref<ReviewTicket>()
const cursor = ref<string | null>(null)
const loading = ref(false)
const loadingDetail = ref(false)
const busy = ref(false)
const refreshRequired = ref(false)
const queueError = ref('')
const detailError = ref('')
const decisionError = ref('')
const result = ref('')
const action = ref<ReviewDecision>()
const note = ref('')
let queueRequest: AbortController | undefined
let detailRequest: AbortController | undefined
let writeRequest: AbortController | undefined
const message = (error: unknown) => error instanceof Error ? error.message : '操作失败，请重试。'
const sourceLink = computed(() => {
  const value = ticket.value?.source_url
  if (!value) return null
  try {
    const url = new URL(value)
    return ['http:', 'https:'].includes(url.protocol) && !url.username && !url.password ? url.href : null
  } catch { return null }
})
function formatDate(value: string) {
  return Number.isFinite(Date.parse(value)) ? dateTime(value) : '时间未提供'
}

async function load(append = false, preserve = false) {
  queueRequest?.abort()
  const controller = queueRequest = new AbortController()
  loading.value = true
  queueError.value = ''
  if (!append && !preserve) {
    rows.value = []
    cursor.value = null
    clearDetail()
    result.value = ''
  }
  try {
    const page = await listReviews(filter.value, controller.signal, append ? cursor.value ?? undefined : undefined)
    if (controller.signal.aborted) return
    const items = new Map((append ? rows.value : []).map(item => [item.id, item]))
    for (const item of page.items) items.set(item.id, item)
    rows.value = [...items.values()]
    cursor.value = page.next_cursor
  } catch (error) {
    if (!controller.signal.aborted) {
      queueError.value = message(error)
      if (error instanceof ReviewError && [401, 403].includes(error.status)) {
        rows.value = []
        clearDetail()
      }
    }
  } finally {
    if (!controller.signal.aborted) loading.value = false
  }
}
function clearDetail(id = '') {
  detailRequest?.abort()
  selectedId.value = id
  ticket.value = undefined
  loadingDetail.value = false
  action.value = undefined
  note.value = ''
  detailError.value = decisionError.value = ''
  refreshRequired.value = false
}
async function open(id: string) {
  clearDetail(id)
  result.value = ''
  const controller = detailRequest = new AbortController()
  loadingDetail.value = true
  try {
    const data = await getReview(id, controller.signal)
    if (!controller.signal.aborted) ticket.value = data
  } catch (error) {
    if (!controller.signal.aborted) detailError.value = message(error)
  } finally {
    if (!controller.signal.aborted) loadingDetail.value = false
  }
}
async function submit() {
  const current = ticket.value
  const decision = action.value
  if (!current?.can_decide || current.status !== 'pending' || !decision || busy.value || refreshRequired.value) return
  if (decision !== 'approved' && !note.value.trim()) {
    decisionError.value = '退回或拒绝时，请填写具体原因。'
    return
  }
  busy.value = true
  decisionError.value = ''
  const controller = writeRequest = new AbortController()
  try {
    const updated = await decideReview(current, decision, note.value.trim(), controller.signal)
    if (controller.signal.aborted) return
    if (updated.id !== current.id || updated.status !== decision || updated.revision <= current.revision) {
      refreshRequired.value = true
      throw new Error('未收到有效提交结果，请刷新工单确认状态。')
    }
    ticket.value = updated
    result.value = '审核决定已登记：' + label[updated.status] + '。'
    action.value = undefined
    note.value = ''
    await load(false, true)
  } catch (error) {
    if (!controller.signal.aborted) {
      decisionError.value = message(error)
      if (error instanceof ReviewError && [0, 401, 403, 404, 409].includes(error.status)) refreshRequired.value = true
      if (error instanceof ReviewError && error.status >= 500) refreshRequired.value = true
    }
  } finally {
    busy.value = false
  }
}
onMounted(() => { void load() })
onBeforeUnmount(() => { queueRequest?.abort(); detailRequest?.abort(); writeRequest?.abort() })
</script>

<template>
  <div class="review-grid" aria-label="资料审核工作区">
    <section class="card review-queue" aria-labelledby="review-queue-title">
      <header class="review-header"><div><p class="eyebrow">资料质量</p><h2 id="review-queue-title">审核工单</h2></div>
        <button class="button secondary" type="button" :disabled="loading || busy" @click="load()">刷新</button>
      </header>
      <label class="review-filter">工单状态
        <select v-model="filter" :disabled="loading || busy" @change="load()">
          <option value="pending">待审核</option><option value="all">全部状态</option>
          <option value="approved">已同意</option><option value="needs_edit">已退回</option><option value="rejected">已拒绝</option>
        </select>
      </label>
      <p v-if="queueError" class="review-message" role="alert">{{ queueError }}</p>
      <p v-else-if="loading && !rows.length" class="review-message" role="status">正在载入工单…</p>
      <p v-else-if="!rows.length" class="review-message" role="status">当前筛选下没有工单。</p>
      <ul v-if="rows.length" class="review-list">
        <li v-for="row in rows" :key="row.id">
          <button type="button" :disabled="busy" :aria-pressed="selectedId === row.id" @click="open(row.id)">
            <strong>{{ row.title }}</strong><span>{{ row.category }} · {{ row.source_name }}</span>
            <span>{{ formatDate(row.submitted_at) }} · {{ label[row.status] }}</span>
          </button>
        </li>
      </ul>
      <button v-if="cursor" class="button secondary" type="button" :disabled="loading || busy" @click="load(true)">加载更多</button>
    </section>
    <article class="card review-detail" aria-label="工单详情">
      <p v-if="result" class="review-success" role="status">{{ result }}</p>
      <p v-if="loadingDetail" class="review-message" role="status">正在载入工单详情…</p>
      <div v-else-if="detailError" class="review-message"><p role="alert">{{ detailError }}</p><button type="button" class="button secondary" @click="open(selectedId)">重新加载详情</button></div>
      <template v-else-if="ticket">
        <header class="review-header"><div><p class="eyebrow">{{ ticket.category }} · {{ ticket.department }}</p><h2>{{ ticket.title }}</h2></div><span class="review-badge">{{ label[ticket.status] }}</span></header>
        <dl class="ticket-meta">
          <dt>资料来源</dt><dd>{{ ticket.source_name }} <a v-if="sourceLink" :href="sourceLink" target="_blank" rel="noopener noreferrer">打开原文 ↗</a></dd>
          <dt>适用对象</dt><dd>{{ ticket.audience || '待确认' }}</dd>
          <dt>有效期</dt><dd>{{ ticket.effective_on || '待确认' }}{{ ticket.expires_on ? ' 至 ' + ticket.expires_on : '' }}</dd>
          <dt>版本变化</dt><dd>{{ ticket.version_note || '暂无说明' }}</dd>
        </dl>
        <section class="review-evidence"><h3>信息 Agent 摘要</h3><p class="preserve">{{ ticket.summary || '暂无摘要' }}</p>
          <template v-if="ticket.quality_flags.length"><h3>需核对</h3><ul><li v-for="(flag, i) in ticket.quality_flags" :key="i">{{ flag }}</li></ul></template>
        </section>
        <details class="review-source"><summary>展开资料正文</summary><p class="preserve">{{ ticket.document_text || '暂无提取正文，请核对原文。' }}</p></details>
        <form v-if="ticket.can_decide && ticket.status === 'pending'" class="review-form" @submit.prevent="submit">
          <fieldset :disabled="busy || refreshRequired">
            <legend>审核决定</legend>
            <div class="review-decisions"><label v-for="choice in actions" :key="choice.id"><input v-model="action" type="radio" name="decision" :value="choice.id"> {{ choice.title }}</label></div>
            <label class="review-note">审核意见 <span>{{ action && action !== 'approved' ? '（必填）' : '（选填）' }}</span>
              <textarea v-model="note" rows="3" maxlength="2000" placeholder="写明需要核对或修改的内容"></textarea>
            </label>
            <button class="button" type="submit" :disabled="!action">{{ busy ? '提交中…' : '确认提交' }}</button>
          </fieldset>
          <p v-if="decisionError" class="review-message" role="alert">{{ decisionError }}</p>
          <button v-if="refreshRequired" class="button secondary" type="button" @click="open(selectedId)">刷新工单状态</button>
        </form>
        <p v-else-if="ticket.status === 'pending'" class="review-message" role="status">当前工单仅可查看。</p>
        <section v-else class="review-evidence">
          <h3>处理结果</h3>
          <p>{{ label[ticket.status] }} · {{ publication[ticket.publication_status] }}</p>
          <p v-if="ticket.reviewer_note" class="preserve">{{ ticket.reviewer_note }}</p>
          <button v-if="ticket.status === 'approved'" class="button secondary" type="button"
                  @click="open(selectedId)">刷新发布状态</button>
        </section>
      </template>
      <div v-else class="review-empty"><Icon name="guide" /><h2>审核详情</h2><p>从左侧选择工单，查看来源、正文和审阅建议。</p></div>
    </article>
  </div>
</template>

<style scoped>
.review-grid { display:grid; grid-template-columns:minmax(225px, .78fr) minmax(0, 2fr); gap:14px; align-items:stretch; min-height:360px; flex:1; }
.review-queue,.review-detail { min-width:0; min-height:0; overflow-wrap:anywhere; border:1px solid #d8e4f1; border-radius:12px; padding:clamp(13px,1.8vw,23px); background:#fff; }
.review-detail { border-top:3px solid #31669d; }
.review-header { display:flex; justify-content:space-between; align-items:flex-start; gap:10px; margin-bottom:13px; }
.review-header h2 { margin:2px 0; font-size:1.12rem; }
.review-header .eyebrow { margin:0; font-size:.72rem; color:#496987; }
.review-header .button,.review-grid > section > .button { min-height:34px; padding:4px 10px; flex:none; }
.review-filter { display:grid; gap:4px; color:#375473; font-size:.8rem; }
.review-filter select { width:100%; }
.review-list { padding:0; list-style:none; display:grid; gap:5px; margin:10px 0; }
.review-list button { width:100%; text-align:left; display:grid; gap:4px; padding:10px; color:#234160; background:#f4f7fc; border:1px solid #e6eef7; border-radius:7px; overflow-wrap:anywhere; }
.review-list button[aria-pressed="true"] { background:#e7f0fb; border-color:#9fbddd; }
.review-list span,.review-note span { font-size:.75rem; color:#4d6481; }
.review-badge { flex:none; border-radius:5px; padding:4px 8px; background:#e9f1fb; color:#214c77; font-size:.76rem; }
.ticket-meta { display:grid; grid-template-columns:auto 1fr; gap:7px 14px; background:#f3f7fc; padding:11px; margin-block:10px; border-radius:7px; font-size:.86rem; }
.ticket-meta dt { color:#486582; }.ticket-meta dd { margin:0; }
.review-evidence,.review-source { padding:10px 0; border-bottom:1px solid #e4edf6; font-size:.88rem; line-height:1.65; }
.review-evidence h3 { font-size:.9rem; margin:0 0 5px; }.review-evidence p,.review-source p { margin-top:5px; }
.review-source summary { cursor:pointer; font-weight:650; color:#244e76; }
.review-form fieldset { min-inline-size:0; border:0; margin:12px 0 0; padding:0; }
.review-form legend { font-weight:700; font-size:.9rem; }
.review-decisions { display:flex; flex-wrap:wrap; gap:6px; margin:7px 0; }
.review-decisions label { display:inline-flex; align-items:center; gap:3px; font-size:.85rem; padding:6px 8px; background:#f3f7fc; border-radius:6px; }
.review-note { display:grid; gap:4px; font-size:.83rem; margin:9px 0; }.review-note textarea { width:100%; resize:vertical; }
.review-message,.review-success { padding:9px; border-radius:7px; margin:10px 0; background:#f3f7fc; color:#405975; font-size:.83rem; }
.review-message[role="alert"], .review-message [role="alert"] { color:#8d3d23; }
.review-success { background:#eaf7f1; color:#1e5b47; }
.review-empty { min-height:230px; display:grid; place-content:center; justify-items:center; padding:10px; color:#496582; text-align:center; }
.review-empty .ui-icon { width:30px; height:30px; }.review-empty h2 { margin:8px 0 4px; }.review-empty p { margin:0; }
@media (min-width:851px) and (min-height:620px) { .review-queue,.review-detail { overflow:auto; overscroll-behavior:contain; } }
@media (max-width:760px) { .review-grid { grid-template-columns:minmax(0,1fr); } }
</style>
