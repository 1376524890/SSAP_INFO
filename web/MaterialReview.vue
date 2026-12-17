<script setup lang="ts">
import AnswerText from './AnswerText.vue'
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import Icon from './Icon.vue'
import { dateTime } from './api'
import { decideReview, getReview, listReviews, ReviewError, type ReviewDecision, type ReviewRow, type ReviewStatus, type ReviewTicket, type ReviewUpdate, type MaterialRelation } from './materialReview'

const label: Record<ReviewStatus, string> = {pending: '待审核', approved: '已同意', needs_edit: '已退回', rejected: '已拒绝'}
// The platform files a page that names no publishing or effective date under this date: in
// effect for as long as it is published. See campus_version_payload.LONG_EFFECTIVE.
const LONG_EFFECTIVE = '0001-01-01'
const publication = {archived: '已归入过期知识库，仅供参考', not_published: '未发布', indexing: '正在更新搜索内容', published: '已发布，可搜索', index_failed: '搜索内容更新失败', scheduled: '已安排定时生效'}
const relationNames: Record<MaterialRelation, string> = {
  new_material: '首次收录', new_version: '新版本', duplicate: '重复投递', supersede_pending: '新版本，待生效或已有待审版本',
}
const confidenceNames = {high: '高', medium: '中', low: '低'}
const paragraphNames = {unchanged: '不变', added: '新增', removed: '删除', modified: '修改'}
const categories = ['政策', '办事指引', '活动', '就业实习', '工作资料', '官方入口', '新闻', '学工数据', '通用知识', '学生信息']
const choices = [{id: 'student', text: '学生'}, {id: 'teacher', text: '教师'}, {id: 'all', text: '在校师生'}] as const
const relations = ['new_material', 'new_version', 'supersede_pending'] as const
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
const lastReviewed = ref('')
const action = ref<ReviewDecision>()
const note = ref('')
const relation = ref<ReviewUpdate['relation'] | ''>('')
const correctedDocument = ref('')
const mode = ref<ReviewUpdate['publication_mode']>('immediate')
const confirmed = ref(false)
const effectiveOn = ref('')
const publicationScope = ref<'college' | 'school'>('college')
const category = ref('')
const audience = ref<ReviewUpdate['audience']>()
const teacherOnly = computed(() => ['学生信息', '工作资料'].includes(category.value))
watch(teacherOnly, restricted => { if (restricted) audience.value = 'teacher' })
const activityAt = ref('')
const locationText = ref('')
const reviewTitle = ref('')
const searchSummary = ref('')
const keywords = ref('')
const effective = computed(() => effectiveOn.value || ticket.value?.effective_on || '')
const longLived = computed(() => effective.value === LONG_EFFECTIVE)
const suggestionNames = {approve: '值得收录 · 建议通过', reject: '建议拒绝', review: '请核对'}
const isFuture = computed(() => effective.value > new Date().toLocaleDateString('sv-SE', {timeZone: 'Asia/Shanghai'}))
const currentVersion = computed(() => correctedDocument.value.trim() && correctedDocument.value.trim() !== ticket.value?.document
  ? undefined : ticket.value?.current_version)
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

const starts = ref<string[]>([''])
const list = ref<HTMLElement>()
const detailPane = ref<HTMLElement>()

async function load(pages = starts.value, reset = false) {
  queueRequest?.abort()
  const controller = queueRequest = new AbortController()
  loading.value = true
  queueError.value = ''
  if (reset) {
    clearDetail()
    result.value = ''
    rows.value = []
    starts.value = ['']
    cursor.value = null
  }
  try {
    let page = await listReviews(filter.value, controller.signal, pages[pages.length - 1] || undefined)
    while (!page.items.length && pages.length > 1 && !controller.signal.aborted) {
      pages = pages.slice(0, -1)
      page = await listReviews(filter.value, controller.signal, pages[pages.length - 1] || undefined)
    }
    if (controller.signal.aborted) return false
    starts.value = pages
    rows.value = page.items
    cursor.value = page.next_cursor
    return true
  } catch (error) {
    if (!controller.signal.aborted) {
      queueError.value = message(error)
      if (error instanceof ReviewError && [401, 403].includes(error.status)) {
        rows.value = []
        clearDetail()
      }
    }
    return false
  } finally {
    if (!controller.signal.aborted) loading.value = false
  }
}

async function navigate(pages: string[]) {
  if (!await load(pages)) return
  if (list.value) list.value.scrollTop = 0
  if (rows.value.length) await open(rows.value[0].id)
  else clearDetail()
}

async function refresh() {
  const id = selectedId.value
  if (await load() && id && id === selectedId.value) {
    // Keep unsaved review edits if only the queue was refreshed.
    if (!ticket.value || refreshRequired.value || rows.value.find(row => row.id === id)?.status !== ticket.value.status) await open(id)
  }
}

async function advance(updated: ReviewTicket) {
  const position = rows.value.findIndex(row => row.id === updated.id)
  const following = rows.value.slice(position + 1).find(row => row.status === 'pending')
  lastReviewed.value = updated.id
  const notice = '审核决定已登记 · ' + label[updated.status] +
    (updated.status === 'approved' ? ' · ' + publication[updated.publication_status] : '')
  result.value = notice
  if (!await load()) return
  if (filter.value === 'pending' || filter.value === 'all') {
    let next = rows.value.find(row => row.id === following?.id && row.status === 'pending')
    if (!next && filter.value === 'pending') next = rows.value[Math.max(position, 0)]
    if (!next && filter.value === 'all') {
      filter.value = 'pending'
      if (!await load([''])) return
      next = rows.value[0]
    }
    next ??= rows.value.find(row => row.status === 'pending')
    if (next) {
      await open(next.id)
      result.value = notice
    }
  }
}

function clearDetail(id = '') {
  detailRequest?.abort()
  selectedId.value = id
  const url = new URL(location.href)
  if (id) url.searchParams.set('ticket', id)
  else url.searchParams.delete('ticket')
  window.history.replaceState(window.history.state, '', url)
  ticket.value = undefined
  loadingDetail.value = false
  action.value = undefined
  note.value = ''
  relation.value = ''
  correctedDocument.value = ''
  mode.value = 'immediate'
  confirmed.value = false
  effectiveOn.value = ''
  category.value = ''
  audience.value = undefined
  activityAt.value = locationText.value = ''
  reviewTitle.value = searchSummary.value = keywords.value = ''
  detailError.value = decisionError.value = ''
  refreshRequired.value = false
}
function jumpToReviewPane(target?: HTMLElement | null) {
  if (!target || !window.matchMedia('(max-width: 760px)').matches) return
  target.focus({preventScroll: true})
  target.scrollIntoView({block: 'start'})
}
async function openFromQueue(id: string) {
  const opening = open(id)
  await nextTick()
  jumpToReviewPane(detailPane.value)
  await opening
}
function returnToQueue() {
  jumpToReviewPane(list.value?.querySelector<HTMLElement>('[aria-pressed="true"]'))
}

async function open(id: string) {
  clearDetail(id)
  result.value = ''
  const controller = detailRequest = new AbortController()
  loadingDetail.value = true
  if (detailPane.value) detailPane.value.scrollTop = 0
  await nextTick()
  const selected = list.value?.querySelector<HTMLElement>('[aria-pressed="true"]')
  if (selected && list.value) {
    const box = selected.getBoundingClientRect()
    const area = list.value.getBoundingClientRect()
    if (box.top < area.top) list.value.scrollTop += box.top - area.top
    else if (box.bottom > area.bottom) list.value.scrollTop += box.bottom - area.bottom
  }
  if (controller.signal.aborted) return
  try {
    const data = await getReview(id, controller.signal)
    if (!controller.signal.aborted) {
      ticket.value = data
      publicationScope.value = data.version_evidence?.suggested_scope ?? 'college'
      if (data.extraction_ok === false) {
        effectiveOn.value = data.effective_on === LONG_EFFECTIVE ? '' : data.effective_on || ''
        category.value = data.category
        audience.value = choices.find(option => option.text === data.audience)?.id
        locationText.value = data.location || ''
        reviewTitle.value = data.title
        searchSummary.value = data.search_summary || ''
        keywords.value = (data.keywords || []).join('、')
        if (data.activity_at) activityAt.value = new Date(data.activity_at).toLocaleString('sv-SE', {
          timeZone: 'Asia/Shanghai', hourCycle: 'h23',
        }).replace(' ', 'T').slice(0, 16)
      }
    }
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
  if ((decision !== 'approved' || relation.value) && !note.value.trim()) {
    decisionError.value = '请填写审核意见或关系修正依据。'
    return
  }
  busy.value = true
  decisionError.value = ''
  const controller = writeRequest = new AbortController()
  try {
    const update: ReviewUpdate = {publication_mode: isFuture.value ? mode.value : 'immediate',
      expected_current_version: current.current_version?.id ?? ''}
    if (current.version_evidence?.review_department && !current.version_evidence.scope_locked) {
      update.publication_scope = category.value === '学生信息' ? 'college' : publicationScope.value
    }
    if (relation.value) {
      update.relation = relation.value
      if (correctedDocument.value.trim()) update.corrected_document = correctedDocument.value.trim()
    }
    if (current.extraction_ok === false) {
      update.confirm_incomplete = confirmed.value
      // Left blank, the platform keeps the ticket's own date: a page without one is long-lived.
      if (effectiveOn.value) update.effective_on = effectiveOn.value
      update.category = category.value
      update.audience = audience.value
      update.title = reviewTitle.value.trim()
      update.search_summary = searchSummary.value.trim()
      update.keywords = keywords.value.split(/[、，,]/).map(word => word.trim()).filter(Boolean)
      if (category.value === '活动') {
        update.activity_at = activityAt.value ? activityAt.value + ':00+08:00' : undefined
        update.location = locationText.value
      }
    }
    const updated = await decideReview(current, decision, note.value.trim(), controller.signal,
      decision === 'approved' ? update : undefined)
    if (controller.signal.aborted) return
    if (updated.id !== current.id || updated.status !== decision || updated.revision <= current.revision) {
      refreshRequired.value = true
      throw new Error('未收到有效提交结果，请刷新工单确认状态。')
    }
    ticket.value = updated
    action.value = undefined
    note.value = ''
    await advance(updated)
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
onMounted(async () => {
  await load()
  const requested = new URLSearchParams(window.location.search).get('ticket')
  if (requested && /^\d+$/.test(requested)) await open(requested)
})
onBeforeUnmount(() => { queueRequest?.abort(); detailRequest?.abort(); writeRequest?.abort() })
</script>

<template>
  <div class="review-grid" aria-label="资料审核工作区">
    <section class="card review-queue" aria-labelledby="review-queue-title">
      <header class="review-header"><h2 id="review-queue-title">审核工单</h2>
        <button class="button secondary" type="button" :disabled="loading || busy" @click="refresh">刷新</button>
      </header>
      <label class="review-filter">工单状态
        <select v-model="filter" :disabled="loading || busy" @change="load([''], true)">
          <option value="pending">待审核</option><option value="all">全部状态</option>
          <option value="approved">已同意</option><option value="needs_edit">已退回</option><option value="rejected">已拒绝</option>
        </select>
      </label>
      <p v-if="filter === 'pending'" class="review-hint">目录采集的网页按平台建议自动通过或自动拒绝，不进入待审核；这里留下的都是需要人来判断的工单，并写明原因。</p>
      <p v-if="queueError" class="review-message" role="alert">{{ queueError }}</p>
      <p v-else-if="loading && !rows.length" class="review-message" role="status">正在载入工单…</p>
      <p v-else-if="!rows.length" class="review-message" role="status">当前筛选下没有工单。</p>
      <ul v-if="rows.length" class="review-list" ref="list">
        <li v-for="row in rows" :key="row.id">
          <button type="button" :disabled="busy" :aria-pressed="selectedId === row.id" @click="openFromQueue(row.id)">
            <strong>{{ row.title }}</strong>
            <span v-if="row.status === 'pending' && row.suggestion" class="review-relevance" :class="row.suggestion.action">{{ suggestionNames[row.suggestion.action] }}<template v-if="row.suggestion.reason"> · {{ row.suggestion.reason }}</template></span>
            <span>{{ row.category }} · {{ row.source_name }}</span>
            <span>{{ formatDate(row.submitted_at) }} · {{ label[row.status] }}{{ row.auto_approved ? '（自动通过，未经人工审核）' : '' }}</span>
          </button>
        </li>
      </ul>
      <nav class="review-pages" aria-label="工单翻页">
        <button class="button secondary" type="button" :disabled="busy || loading || starts.length === 1" @click="navigate(starts.slice(0,-1))">上一页</button>
        <span>第 {{ starts.length }} 页</span>
        <button class="button secondary" type="button" :disabled="busy || loading || !cursor" @click="cursor && navigate([...starts, cursor])">下一页</button>
      </nav>
    </section>
    <article class="card review-detail" ref="detailPane" aria-label="工单详情" tabindex="-1">
      <button v-if="selectedId" class="button secondary review-back" type="button" @click="returnToQueue">返回工单列表</button>
      <p v-if="result && ticket?.id !== lastReviewed" class="review-success" role="status">{{ result }}</p>
      <p v-if="result && ticket?.id === lastReviewed" class="review-success" role="status">审核决定已登记</p>
      <p v-if="loadingDetail" class="review-message" role="status">正在载入工单详情…</p>
      <div v-else-if="detailError" class="review-message"><p role="alert">{{ detailError }}</p><button type="button" class="button secondary" @click="open(selectedId)">重新加载详情</button></div>
      <template v-else-if="ticket">
        <header class="review-header"><div><p class="eyebrow">{{ ticket.category }} · {{ ticket.department }}</p><h2>{{ ticket.title }}</h2></div><span class="review-badge">{{ label[ticket.status] }}</span></header>
        <dl class="ticket-meta">
          <dt>资料来源</dt><dd>{{ ticket.source_name }} <a v-if="sourceLink" :href="sourceLink" target="_blank" rel="noopener noreferrer">打开原文 ↗</a></dd>
          <dt>适用对象</dt><dd>{{ ticket.audience || '待确认' }}</dd>
          <dt>有效期</dt><dd>{{ longLived ? '长期有效（正文未标明发布或生效日期）' : ticket.effective_on || '待确认' }}{{ ticket.expires_on ? ' 至 ' + ticket.expires_on : '' }}</dd>
          <dt>资料编号及版本</dt><dd>{{ ticket.document }} · {{ ticket.version }}</dd>
          <dt>比对版本</dt><dd>{{ ticket.version_note || '暂无说明' }}</dd>
          <template v-if="ticket.version_evidence?.relation">
            <dt>{{ ticket.version_evidence.relation_origin === 'agent' ? '资料整理结果' : '规则检查结果' }}</dt>
            <dd>{{ relationNames[ticket.version_evidence.relation] }}<template v-if="ticket.version_evidence.relation_confidence">
              · 置信度{{ confidenceNames[ticket.version_evidence.relation_confidence] }}
            </template></dd>
          </template>
          <template v-if="ticket.runtime_metrics">
            <dt>运行记录</dt><dd>轮次数 {{ ticket.runtime_metrics.rounds ?? '未报告' }} · 模型调用 {{ ticket.runtime_metrics.llm_calls ?? '未报告' }} 次
              <template v-if="ticket.runtime_metrics.elapsed_seconds != null"> · {{ ticket.runtime_metrics.elapsed_seconds.toFixed(1) }} 秒</template>
              <template v-if="ticket.runtime_metrics.limit_reached"> · 达到轮次上限</template>
              <template v-if="ticket.runtime_metrics.timed_out"> · 运行超时</template>
            </dd>
          </template>
        </dl>
        <section class="review-evidence"><h3>资料整理摘要</h3><AnswerText :text="ticket.summary || '暂无摘要'" />
          <template v-if="ticket.quality_flags.length"><h3>需核对</h3><ul><li v-for="(flag, i) in ticket.quality_flags" :key="i">{{ flag }}</li></ul></template>
        </section>
        <section v-if="ticket.version_evidence?.relation" class="review-evidence">
          <h3>代码计算的版本变化</h3>
          <p v-if="ticket.version_evidence.relation_reason" class="preserve">{{ ticket.version_evidence.relation_reason }}</p>
          <p v-if="ticket.version_evidence.effective_conflict?.present" class="review-message">
            {{ ticket.version_evidence.effective_conflict.reasons.join('、') }}
          </p>
          <details v-for="change in ticket.version_evidence.changes" :key="change.field" class="review-source">
            <summary>相对 {{ ticket.version_evidence.compared_version }}：{{ change.field }}
              {{ change.before || '未提供' }} → {{ change.after || '未提供' }}<template v-if="change.impact === 'high'">（影响高）</template>
            </summary>
            <dl class="ticket-meta"><dt>旧版原文</dt><dd class="preserve">{{ change.old_evidence || '未提供' }}</dd>
              <dt>新版原文</dt><dd class="preserve">{{ change.new_evidence || '未提供' }}</dd></dl>
          </details>
          <details v-if="ticket.version_evidence.compared_version && ticket.version_evidence.paragraphs?.length" class="review-source">
            <summary>查看正文段落比对</summary>
            <details v-for="(part, index) in ticket.version_evidence.paragraphs" :key="index" class="review-source">
              <summary>{{ paragraphNames[part.kind] }} · {{ Math.max(part.old.length, part.new.length) }} 段</summary>
              <p v-if="part.old.length" class="preserve">{{ part.old.join('\n') }}</p>
              <p v-if="part.new.length" class="preserve">{{ part.new.join('\n') }}</p>
            </details>
          </details>
          <details v-if="ticket.version_evidence.scores?.length" class="review-source">
            <summary>查看相似度与匹配字段</summary>
            <ul><li v-for="score in ticket.version_evidence.scores" :key="score.version_id">
              {{ score.document }} · {{ score.version }} · 正文 {{ (score.body * 100).toFixed(1) }}% · 标题 {{ (score.title * 100).toFixed(1) }}%
              <template v-if="score.number != null"> · 文号{{ score.number ? '相同' : '不同' }}</template>
              <template v-if="score.hash_equal"> · 正文哈希一致</template>
              <template v-if="score.matched_fields?.length"> · 字段一致 {{ score.matched_fields.join('、') }}</template>
              <template v-if="score.changed_fields?.length"> · 字段变化 {{ score.changed_fields.join('、') }}</template>
            </li></ul>
          </details>
        </section>
        <section v-if="ticket.workbook" class="review-evidence">
          <h3>{{ ticket.workbook.filename }}</h3>
          <a :href="'/api/staff/material-reviews/' + ticket.id + '/workbook'" download>下载原表核对</a>
          <p v-if="currentVersion && ticket.can_decide">审核通过后，新目录完成索引时将替换版本 {{ currentVersion.version }}。</p>
          <p>确认后按学院保存明细，检索目录仅包含表格用途和记录数。</p>
          <article v-for="sheet in ticket.workbook.sheets" :key="sheet.name">
            <h4>{{ sheet.name }} · {{ sheet.purpose }} · {{ sheet.count }} 条记录</h4>
            <p>第 {{ sheet.header }} 行表头 · {{ sheet.headers.map((h,i) => h || '第'+(i+1)+'列').join('、') }}</p>
            <p v-for="link in sheet.links" :key="link.field">通过「{{ link.field }}」匹配《{{ link.target }}》，每条记录均有唯一对应项。</p>
            <p v-if="sheet.statistics">同步更新{{ sheet.month || '期间未标注的' }}统计 · {{ Object.entries(sheet.fields).map(([field, column]) => field + '对应「' + column + '」').join('、') }}</p>
            <p v-if="sheet.note">{{ sheet.note }}</p>
            <p v-if="sheet.warning" class="review-message">{{ sheet.warning }}</p>
          </article>
          <p v-if="ticket.workbook.skipped.length">空白工作表已跳过 · {{ ticket.workbook.skipped.join('、') }}</p>
        </section>
        <details v-else class="review-source"><summary>展开资料正文</summary><p class="preserve">{{ ticket.document_text || '暂无提取正文，请核对原文。' }}</p></details>
        <form v-if="ticket.can_decide && ticket.status === 'pending'" class="review-form" @submit.prevent="submit">
          <fieldset :disabled="busy || refreshRequired">
            <legend>审核决定</legend>
            <div class="review-decisions"><label v-for="choice in actions" :key="choice.id"><input v-model="action" type="radio" name="decision" :value="choice.id"> {{ choice.title }}</label></div>
            <label v-if="action === 'approved' && ticket.version_evidence?.review_department">
              文档发布范围
              <select v-model="publicationScope" v-if="!ticket.version_evidence.scope_locked && category !== '学生信息'">
                <option value="college">{{ ticket.department }}</option>
                <option value="school">全校</option>
              </select>
              <strong v-else>{{ ticket.department }}</strong>
              <span v-if="!ticket.version_evidence.scope_locked && publicationScope === 'school' && category !== '学生信息'">发布后全校教师均可下载原件</span>
            </label>
            <template v-if="action === 'approved' && !ticket.workbook">
              <div class="review-fields">
                <label>修正资料关系
                  <select v-model="relation"><option value="">沿用整理结果</option>
                    <option v-for="item in relations" :key="item" :value="item">{{ relationNames[item] }}</option>
                  </select>
                </label>
                <label v-if="relation">目标资料编号
                  <input v-model="correctedDocument" maxlength="64" pattern="[a-z0-9][a-z0-9_-]{0,63}" :placeholder="ticket.document">
                </label>
              </div>
              <div v-if="ticket.extraction_ok === false" class="review-fields">
                <label>资料标题 <input v-model="reviewTitle" maxlength="180" required></label>
                <label>生效日期 <span class="muted">{{ longLived && !effectiveOn ? '正文未标明日期，留空即按长期有效收录' : '' }}</span>
                  <input v-model="effectiveOn" type="date">
                </label>
                <label>资料类别 <select v-model="category" required><option v-for="item in categories" :key="item">{{ item }}</option></select></label>
                <label>适用对象 <select v-model="audience" :disabled="teacherOnly" required><option v-for="item in choices" :key="item.id" :value="item.id">{{ item.text }}</option></select></label>
                <template v-if="category === '活动'">
                  <label>开始时间（北京时间） <input v-model="activityAt" type="datetime-local" required></label>
                  <label>活动地点 <input v-model="locationText" maxlength="300" required></label>
                </template>
                <label>检索摘要 <textarea v-model="searchSummary" maxlength="400" rows="2"></textarea></label>
                <label>检索关键词 <input v-model="keywords" placeholder="以顿号分隔" required></label>
                <label><input v-model="confirmed" type="checkbox" required> 已核对并补充整理不完整的资料</label>
              </div>
              <label v-if="isFuture" class="review-note">生效方式
                <select v-model="mode" required><option value="immediate" disabled>请选择</option><option value="scheduled">定时生效（{{ effective }}）</option></select>
              </label>
              <p v-if="currentVersion" class="review-message">
                {{ isFuture ? `截至 ${effective} 生效切换前，版本 ${currentVersion.version} 按原有效期继续提供检索。` : '' }}
                同意后，新版本生效并完成索引验证时，版本 {{ currentVersion.version }} 将不再被学生检索到。
              </p>
              <p v-else-if="correctedDocument.trim() && relation !== 'new_material'" class="review-message">
                新版本生效并完成索引验证时，目标资料的现行版本将停止供学生检索。
              </p>
            </template>
            <label class="review-note">审核意见 <span>{{ action && (action !== 'approved' || relation) ? '（必填）' : '（选填）' }}</span>
              <textarea v-model="note" rows="3" maxlength="2000" placeholder="写明需要核对或修改的内容"></textarea>
            </label>
            <button class="button" type="submit" :disabled="!action || (action === 'approved' && isFuture && mode !== 'scheduled')">{{ busy ? '提交中…' : '确认提交' }}</button>
          </fieldset>
          <p v-if="decisionError" class="review-message" role="alert">{{ decisionError }}</p>
          <button v-if="refreshRequired" class="button secondary" type="button" @click="open(selectedId)">刷新工单状态</button>
        </form>
        <p v-else-if="ticket.status === 'pending'" class="review-message" role="status">当前工单仅可查看。</p>
        <section v-else class="review-evidence">
          <h3>处理结果</h3>
          <p>{{ label[ticket.status] }} · {{ publication[ticket.publication_status] }}</p>
          <p v-if="ticket.reviewer_relation">教师修正为{{ relationNames[ticket.reviewer_relation.relation] }} · 资料 {{ ticket.reviewer_relation.document }}
            <template v-if="ticket.reviewer_relation.compared_version"> · 目标版本 {{ ticket.reviewer_relation.compared_version }}</template></p>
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
.review-grid { display:grid; grid-template-columns:clamp(255px, 25vw, 360px) minmax(0, 1fr); gap:14px; align-items:stretch; min-height:360px; flex:1; }
.review-queue,.review-detail { min-width:0; min-height:0; overflow-wrap:anywhere; border:1px solid var(--border); border-radius:12px; padding:clamp(13px,1.8vw,23px); background:#fff; }
.review-header { display:flex; justify-content:space-between; align-items:flex-start; gap:10px; margin-bottom:13px; }
.review-header h2 { margin:2px 0; font-size:1.12rem; }
.review-header .eyebrow { margin:0; font-size:.72rem; color:var(--muted); }
.review-header .button,.review-grid > section > .button { min-height:34px; padding:4px 10px; flex:none; }
.review-filter { display:grid; gap:4px; color:var(--muted); font-size:.8rem; }
.review-hint { margin:8px 0 0; color:var(--muted); font-size:.76rem; line-height:1.5; }
.review-filter select { width:100%; }
.review-list { padding:0; list-style:none; display:grid; gap:5px; margin:10px 0; }
.review-list button { width:100%; text-align:left; display:grid; gap:4px; padding:10px; color:var(--blue); background:var(--surface); border:1px solid transparent; border-radius:7px; overflow-wrap:anywhere; }
.review-list button[aria-pressed="true"] { background:var(--surface); border-color:var(--muted); }
.review-list span,.review-note span { font-size:.75rem; color:var(--muted); }
.review-relevance { justify-self:start; border-radius:5px; padding:2px 7px; background:var(--surface); color:var(--blue); }
.review-relevance.approve { background:var(--insight); }
.review-relevance.reject { color:#8d3d23; }
.review-relevance.review { color:#694313; }.review-badge { flex:none; border-radius:5px; padding:4px 8px; background:var(--surface); color:var(--blue); font-size:.76rem; }
.ticket-meta { display:grid; grid-template-columns:auto 1fr; gap:7px 14px; background:#f3f7fc; padding:11px; margin-block:10px; border-radius:7px; font-size:.86rem; }
.ticket-meta dt { color:var(--muted); }.ticket-meta dd { margin:0; }
.review-evidence,.review-source { padding:10px 0; border-bottom:1px solid var(--surface); font-size:.88rem; line-height:1.65; }
.review-evidence h3 { font-size:.9rem; margin:0 0 5px; }.review-evidence p,.review-source p { margin-top:5px; }
.review-source summary { cursor:pointer; font-weight:650; color:var(--blue); }
.review-form fieldset { min-inline-size:0; border:0; margin:12px 0 0; padding:0; }
.review-form legend { font-weight:700; font-size:.9rem; }
.review-fields { display:flex; gap:10px; flex-wrap:wrap; margin:10px 0; }
.review-fields label { display:grid; gap:4px; }
.review-fields select,.review-fields input,.review-note select { max-width:100%; padding:6px; }
.review-decisions { display:flex; flex-wrap:wrap; gap:6px; margin:7px 0; }
.review-decisions label { display:inline-flex; align-items:center; gap:3px; font-size:.85rem; padding:6px 8px; background:#f3f7fc; border-radius:6px; }
.review-note { display:grid; gap:4px; font-size:.83rem; margin:9px 0; }.review-note textarea { width:100%; resize:vertical; }
.review-message,.review-success { padding:9px; border-radius:7px; margin:10px 0; background:#f3f7fc; color:var(--muted); font-size:.83rem; }
.review-message[role="alert"], .review-message [role="alert"] { color:#8d3d23; }
.review-success { background:#eaf7f1; color:#1e5b47; }
.review-empty { min-height:230px; display:grid; place-content:center; justify-items:center; padding:10px; color:var(--muted); text-align:center; }
.review-empty .ui-icon { width:30px; height:30px; }.review-empty h2 { margin:8px 0 4px; }.review-empty p { margin:0; }
.review-grid { grid-template-rows:minmax(0,1fr); height:calc(100dvh - 250px); flex:0 0 auto; }
@media (min-width:851px) and (min-height:620px) {
  :global(.staff-page-fill .review-grid) { height:auto; min-height:0; flex:1; margin-bottom:16px; }
}
:global(.management .review-grid) { height:calc(100dvh - 145px); }
.review-back { display:none; }
.review-queue { display:flex; flex-direction:column; overflow:auto; }
.review-list { flex:1; min-height:90px; overflow:auto; overscroll-behavior:contain; align-content:start; }
.review-pages { display:flex; align-items:center; justify-content:space-between; gap:4px; font-size:.8rem; }
.review-pages button { padding:5px 8px; min-height:34px; }
.review-detail { overflow:auto; overscroll-behavior:contain; scrollbar-gutter:stable; }
@media (max-width:760px) {
  .review-grid { height:auto; max-height:none; grid-template-rows:auto auto; }
  .review-queue { max-height:43dvh; }
  .review-detail { max-height:none; overflow:visible; scroll-margin-top:115px; }
  .review-back { display:inline-flex; margin-bottom:10px; }
  :global(.management .review-grid) { height:auto; }
  .review-hint { display:none; }
}
@media (max-width:760px) { .review-grid { grid-template-columns:minmax(0,1fr); } }
</style>
