<script setup lang="ts">
import WallAssessment from './WallAssessment.vue'
import { computed, onMounted, onUnmounted, ref, watch } from 'vue'
import { api } from './api'
import WallChart from './WallChart.vue'
import { statuses, type LiveResponse, type WallPeriod } from './campus-wall-types'

const emit = defineEmits<{board: [period: WallPeriod]}>()
const props = defineProps<{authorized: boolean}>()
const view = ref<'overview' | 'detail'>('overview')
const period = ref<WallPeriod>(new URLSearchParams(location.search).get('board') === 'week' ? 'week' : 'today')
const topic = ref('')
const selectedDate = ref('')
const focusDetail = ref(false)
const evidence = ref<HTMLElement>()
const formatTime = new Intl.DateTimeFormat('zh-CN', {
  timeZone: 'Asia/Shanghai', month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', hourCycle: 'h23',
}).format
function time(value: string) { return formatTime(new Date(value)) }
function showEvidence() {
  evidence.value?.focus({preventScroll: true})
  evidence.value?.scrollIntoView({block: 'nearest'})
}

const live = ref<LiveResponse>()
const busy = ref(false)
const loadError = ref('')
const refresh = ref(0)
const retrying = ref(false)
const retryError = ref<{period: WallPeriod; message: string}>()
async function retry(kind: 'index' | 'analysis') {
  const runId = kind === 'index' ? live.value?.indexWait?.runId : live.value?.analysisRetry?.runId
  if (!runId || retrying.value) return
  const selectedPeriod = period.value
  retrying.value = true
  retryError.value = undefined
  try {
    await api(`/api/staff/campus-wall/${kind}-retry`, {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({board: selectedPeriod, run_id: runId}),
    })
    refresh.value++
  } catch (error) {
    retryError.value = {period: selectedPeriod, message: (error as Error).message}
    refresh.value++
  } finally {
    retrying.value = false
  }
}
let timer: ReturnType<typeof setInterval> | undefined
watch([() => props.authorized, period, refresh], async (_, previous, cleanup) => {
  if (!props.authorized) {
    live.value = undefined
    busy.value = false
    return
  }
  if (previous?.[1] !== period.value) {
    live.value = undefined
    retryError.value = undefined
  }
  const controller = new AbortController()
  cleanup(() => controller.abort())
  busy.value = true
  loadError.value = ''
  try {
    const params = new URLSearchParams({board: period.value})
    const response = await api<LiveResponse>('/api/staff/campus-wall/dashboard?' + params, {signal: controller.signal})
    if (controller.signal.aborted) return
    live.value = response
    if (!response.periods?.some(p => p.start === selectedDate.value && p.data)) selectedDate.value = ''
    if (!data.value?.topics.some(item => item.id === topic.value)) topic.value = ''
  } catch (error) {
    if (!controller.signal.aborted) loadError.value = (error as Error).message
  } finally {
    if (!controller.signal.aborted) busy.value = false
  }
}, {immediate: true})
onMounted(() => { timer = setInterval(() => {
  if (!busy.value && ['analyzing', 'indexing'].includes(live.value?.status ?? '')) refresh.value++
}, 10000) })
onUnmounted(() => clearInterval(timer))
const periods = computed(() => live.value?.periods ?? [])
const selected = computed(() => selectedDate.value
  ? periods.value.findIndex(p => p.start === selectedDate.value) : periods.value.length - 1)
const data = computed(() => periods.value[selected.value]?.data)
const topicOptions = computed(() => data.value?.topics ?? [])
const composition = computed(() => data.value?.composition ?? [])
const selectedRow = computed(() => composition.value.find(row => row.id === topic.value))
const displayedCount = computed(() => composition.value.reduce((total, row) => total + row.count, 0))
const picked = computed(() => topic.value || topicOptions.value[0]?.id || '')
const assessment = computed(() => topic.value || view.value === 'detail'
  ? data.value?.analysisByTopic[picked.value] || '该议题暂无已发布研判。' : data.value?.summary)
const question = computed(() => '/staff/ask?q=' + encodeURIComponent(
  periods.value[selected.value].start + ' ' + data.value?.detail.boardLabel + '（快照 ' +
  data.value?.resultId + '）中' + (topic.value || '校园议题') + '有哪些具体帖子和待核实事项？'))
function pick(index:number, name:string) {
  const entry = periods.value[index]
  if (!entry?.data) return
  selectedDate.value = entry.start
  topic.value = name
}
function change(label:string, count:number) {
  const prior = data.value?.previousCounts[label]
  return prior == null ? '暂无可比数据' : (count > prior ? '+' : '') + (count - prior)
}
function resetFocus() { topic.value = '' }
const detailHeading = ref<HTMLElement>()
watch([detailHeading, focusDetail], ([heading, pending]) => {
  if (heading && pending) {
    heading.focus()
    focusDetail.value = false
  }
}, {flush: 'post'})
function changeView(value: 'overview' | 'detail', focus = false) {
  if (value === 'detail') topic.value = picked.value
  focusDetail.value = focus
  view.value = value
}
function changePeriod(value: WallPeriod) {
  if (period.value === value) return
  selectedDate.value = ''
  period.value = value
  focusDetail.value = false
  const url = new URL(location.href)
  url.searchParams.delete('view')
  url.searchParams.set('board', value)
  history.replaceState(history.state, '', url)
  emit('board', value)
  resetFocus()
  changeView('overview')
}
function selectTopic(value: string, openDetail = false) {
  topic.value = value
  if (!value) changeView('overview')
  if (openDetail) changeView('detail', true)
}
</script>

<template>
  <section v-if="authorized" class="wall" aria-label="校园议题观察">
    <header class="wall-control">
      <nav class="wall-tabs" aria-label="议题观察视图">
        <button type="button" :aria-current="view === 'overview' ? 'page' : undefined" @click="changeView('overview')">热点总览</button>
        <button type="button" :aria-current="view === 'detail' ? 'page' : undefined" @click="changeView('detail')">议题深挖</button>
      </nav>
      <div class="wall-filters">
        <div class="wall-period" role="group" aria-label="统计周期">
          <button type="button" :aria-pressed="period === 'today'" @click="changePeriod('today')">近 5 天</button>
          <button type="button" :aria-pressed="period === 'week'" @click="changePeriod('week')">近 4 周</button>
        </div>
        <label v-if="topicOptions.length"><span class="sr-only">议题筛选</span><select :value="topic" @change="selectTopic(($event.target as HTMLSelectElement).value)">
          <option value="">全部议题</option>
          <option v-for="item in topicOptions" :key="item.id" :value="item.id">{{ item.label }}</option>
        </select></label>
      </div>
      <div class="wall-actions">
        <button type="button" class="button secondary" :disabled="busy" @click="refresh++">刷新</button>
      </div>
    </header>

    <div v-if="live?.status === 'index_timeout'" class="wall-notice wall-index">
      <p role="status">知识库索引超时，本次研判已暂停。{{ data ? '下方仍显示上一次已发布的结果。' : '' }}</p>
      <button type="button" class="button secondary" :disabled="busy || retrying || !live.indexWait"
        @click="retry('index')">{{ retrying ? '正在重试索引' : '重试知识库索引' }}</button>
    </div>
    <div v-if="live?.analysisRetry" class="wall-notice wall-index">
      <p role="status">{{ live.analysisRetry.phase }}连续失败 {{ live.analysisRetry.attempts }} 次，{{ live.analysisRetry.reason }}。
        <template v-if="live.analysisRetry.nextAttempt">计划于 {{ time(live.analysisRetry.nextAttempt) }}（北京时间）重试。</template>
        <template v-else>研判已暂停。</template>
        {{ data ? '下方仍显示上一次已发布的结果。' : '' }}
      </p>
      <button v-if="live.status === 'analysis_failed'" type="button" class="button secondary"
        :disabled="busy || retrying" @click="retry('analysis')">{{ retrying ? '正在提交' : '重试研判' }}</button>
    </div>
    <p v-if="retryError?.period === period" class="wall-notice" role="alert">{{ retryError.message }}</p>
    <p v-if="live?.status === 'indexing' && live.indexWait?.deadline" class="wall-notice" role="status">
      等待知识库索引，截止时间 {{ time(live.indexWait.deadline) }}（北京时间）。
    </p>

    <section v-if="!data" class="card wall-empty" aria-label="数据接入状态" :aria-busy="busy" aria-live="polite">
      <h2>{{ busy ? '正在读取校园议题研判' : loadError ? '读取校园议题失败' : statuses[live?.status ?? 'missing'] }}</h2>
      <p v-if="loadError" role="alert">{{ loadError }}</p>
      <p v-if="live?.latestObservation">最近观测 {{ time(live.latestObservation.observed_at) }}</p>
    </section>

    <template v-else>
      <div class="wall-publication">
        <span class="wall-tag">{{ statuses[live?.status ?? 'published'] }}</span>
        <span>{{ data.scope }}</span>
        <span v-if="live?.data?.observedAt">榜单提取于 {{ time(data.observedAt) }}</span>
        <span v-if="live?.data">发布于 {{ time(data.updatedAt) }}</span>
        <p v-if="live?.latestObservation" class="wall-notice" role="status">
          最近采集：{{ ({complete: '完整', partial: '不完整', failed: '失败'})[live.latestObservation.status] ?? live.latestObservation.status }}
          · {{ time(live.latestObservation.observed_at) }}
          <span v-if="live.latestObservation.run_id !== data.sourceRunId"> · 当前展示较早的研判</span>
          <span v-if="data.method === 'legacy'"> · 历史快照（规则分类）</span>
        </p>
        <span v-if="data.notice" class="wall-sample">{{ data.notice }}</span>
      </div>
      <p v-if="loadError" role="alert">{{ loadError }}</p>
      <div v-if="view === 'overview'" class="wall-grid wall-overview" :aria-busy="busy">
        <div class="wall-column">
          <section class="card wall-card wall-trend">
            <header><h2>榜单议题分布</h2><span>悬停预览 · 点击查看研判</span></header>
            <WallChart :periods="periods" :selected="selected" :topic="topic" :weekly="period === 'week'" @pick="pick" />
          </section>
          <section class="card wall-card wall-composition">
            <header><h2>榜单议题明细</h2><span>{{ data.detail.boardLabel }} · 快照 {{ data.resultId }}</span></header>
            <div class="wall-table" v-if="composition.length">
              <table><thead><tr><th>议题</th><th>帖子数</th><th>展示占比</th><th>较上次可比观测</th></tr></thead>
                <tbody><tr v-for="row in composition" :key="row.id" @click="selectTopic(row.id)">
                  <th><button class="link-button" :aria-pressed="topic === row.id">{{ row.label }}</button></th>
                  <td>{{ row.count }}</td><td>{{ (100 * row.count / displayedCount).toFixed(1) }}%</td>
                  <td>{{ change(row.label,row.count) }}</td>
                </tr></tbody>
              </table>
            </div>
            <p v-else class="wall-muted">本期没有达到展示门槛的议题。</p>
            <p class="wall-muted">占比按本期展示帖子计算。展示门槛 {{ data.threshold }} 条。对照时间 {{ data.previousAt ? time(data.previousAt) : '暂无可比观测' }}</p>
          </section>
        </div>
        <div class="wall-column">
          <section class="card wall-card wall-agent" aria-live="polite">
            <header><h2>态势研判</h2><span>{{ time(data.observedAt) }}</span></header>
            <strong>{{ topic || '全部议题' }}</strong>
            <p v-if="selectedRow" class="wall-muted">{{ selectedRow.count }} 条 · 占展示帖子 {{ (selectedRow.count * 100 / displayedCount).toFixed(1) }}%</p>
            <WallAssessment :text="assessment ?? ''" />
            <button v-if="picked" type="button" class="link-button" @click="selectTopic(picked, true)">查看议题简报与依据 →</button>
            <p><a :href="question">向教师助手提问 →</a></p>
          </section>
          <section class="card wall-card wall-keywords" aria-labelledby="wall-cloud-title">
            <header><h2 id="wall-cloud-title">关键词</h2><span v-if="data.keywords.length">点击可筛选</span></header>
            <div v-if="data.keywords.length" class="wall-cloud" aria-label="关键词词云">
              <button v-for="item in data.keywords" :key="item.topicId + item.label" type="button"
                :class="['word', 'weight-' + item.weight]"
                :aria-pressed="topic === item.topicId" @click="selectTopic(topic === item.topicId ? '' : item.topicId)">{{ item.label }}</button>
            </div>
            <p v-else class="wall-muted">暂无达到展示门槛的关键词。</p>
          </section>
        </div>
      </div>

      <div v-else class="wall-grid wall-detail" :aria-busy="busy">
        <div class="wall-detail-main">
          <section class="card wall-card" aria-labelledby="wall-rank-title">
            <header><h2 id="wall-rank-title" ref="detailHeading" tabindex="-1">{{ picked || '暂无达到门槛的议题' }}</h2><span>{{ data.detail.boardLabel }}</span></header>
            <p class="wall-muted">快照 {{ data.resultId }} · {{ time(data.observedAt) }}</p>
          </section>
          <section ref="evidence" tabindex="-1" class="card wall-card wall-evidence-details" aria-labelledby="wall-evidence-title">
            <header><h2 id="wall-evidence-title">榜单证据</h2><span>脱敏快照</span></header>
            <div v-if="picked && data.observations.length" class="wall-table" tabindex="0" role="region" aria-label="榜单证据表">
              <table>
                <thead><tr><th scope="col">榜单</th><th scope="col">观测时点</th><th scope="col">记录</th></tr></thead>
                <tbody><tr v-for="row in data.observations" :key="row.id"><td>{{ data.detail.boardLabel }}</td><td>{{ time(row.at) }}</td><td><template v-if="row.ranks[picked] != null">最佳名次 {{ row.ranks[picked] }} · 去重条目 {{ row.counts[picked] }}</template><template v-else>{{ row.comparable ? '未达到展示门槛或未上榜' : '本次观测不可比' }}</template></td></tr></tbody>
              </table>
            </div>
            <p v-else class="wall-muted">暂无可展开的快照。</p>
          </section>
        </div>
        <section class="card wall-card wall-agent" aria-labelledby="wall-analysis-title">
          <header><h2 id="wall-analysis-title">态势研判</h2><span>关联榜单证据</span></header>
          <WallAssessment class="wall-analysis" :text="assessment ?? ''" />
          <p><a :href="question">向教师助手提问 →</a></p>
          <button v-if="picked && data.observations.length" type="button" class="link-button" @click="showEvidence">查看依据</button>
        </section>
      </div>
      <p class="wall-foot">统计时间为北京时间。趋势只比较同口径、有对应议题的观测。</p>
    </template>
  </section>
  <p v-else class="notice" role="status">当前账号没有研判数据权限。</p>
</template>

<style scoped>
.wall { display: grid; gap: 12px; min-width: 0; }
.wall-control, .wall-tabs, .wall-filters, .wall-actions, .wall-publication, .wall-card header {
  display: flex; align-items: center; flex-wrap: wrap; gap: 6px 10px;
}
.wall-control { justify-content:space-between; padding:10px 14px; background:#ffffffbf;
  border:1px solid #fff; border-radius:20px; box-shadow:0 6px 22px #304e8110; }
.wall-card header { justify-content: space-between; }
.wall-tabs, .wall-period { display: inline-flex; gap: 2px; padding: 3px; border-radius: 26px; background: var(--surface); }
.wall-tabs button, .wall-period button {
  min-height: 36px; padding: 5px 11px; border: 0; border-radius: 22px;
  background: transparent; color: var(--navy); font-size: .83rem;
}
.wall-tabs button[aria-current], .wall-period button[aria-pressed="true"] { color: var(--paper); background: var(--navy); }
.wall-filters select { min-height: 36px; padding-block: 5px; max-width: min(220px, 78vw); font-size: .84rem; }
.wall-actions .button { min-height: 38px; }
.wall-publication, .wall-card header span, .wall-muted, .wall-foot { font-size: .82rem; color: var(--muted); }
.wall-tag { padding: 3px 8px; border-radius: 20px; background: var(--insight); color: var(--navy); font-weight: 650; }
.wall-card { min-width:0; border-radius:22px; background:white; border:1px solid #e6edf7;
  box-shadow:0 8px 30px #2a4c7b09; }
.wall-publication { gap:6px 16px; padding:2px 6px; font-variant-numeric:tabular-nums; }
.wall-publication .wall-tag { background:#ddf4ec; color:#136654; }
.wall-publication .wall-notice { display:inline; }
.wall-filters select { border-radius:12px; border-color:#dde5f2; }
.wall-actions button { background:#e6efff; border-color:transparent; }
.wall-table tbody tr { cursor:pointer; }
.wall-table tbody tr:is(:hover,:has([aria-pressed=true])) { background:#f0f6ff; }
.wall-table button[aria-pressed=true] { font-weight:700;text-decoration:underline }
.wall-grid { display: grid; grid-template-columns: minmax(0, 2.35fr) minmax(235px, 1fr); gap: 16px; align-items: start; }
.wall-column { display: grid; min-width: 0; grid-template-columns: minmax(0, 1fr); gap: 16px; }
.wall-card, .wall-empty { padding: clamp(14px, 2vw, 28px); }
.wall-empty { min-height: 180px; display: grid; align-content: center; justify-items: center; background: var(--surface); border-color: transparent; text-align: center; }
.wall-empty p { color: var(--muted); }
.wall-card h2, .wall-evidence-details { scroll-margin-top: 138px; }
.wall-card header { margin-bottom: 10px; }
.wall-cloud { display: flex; align-items: baseline; flex-wrap: wrap; gap: 4px 8px; }
.word { min-height: 40px; color: var(--blue); border: 1px solid transparent; border-radius: 22px; background: var(--surface); font-weight: 630; padding: 3px 10px; }
.word[aria-pressed="true"], .word:hover { background: var(--insight); border-color: #c8d8b7; }
.weight-1 { font-size: .88rem; } .weight-2 { font-size: 1rem; } .weight-3 { font-size: 1.12rem; } .weight-4 { font-size: 1.26rem; } .weight-5 { font-size: 1.4rem; }
.wall-agent { background:linear-gradient(145deg,#e1efff,#f7faff); border-color:white; }
.wall-agent p { color: var(--navy); line-height: 1.75; overflow-wrap: anywhere; }
.wall-agent .link-button { min-height: 40px; }
.wall-detail-main { display: grid; gap: 16px; min-width: 0; }
.wall-table { overflow: auto; }
.wall-table table { border-collapse: collapse; }
.wall-table th, .wall-table td { border-bottom: 1px solid var(--border); }
.wall-index { display:flex; align-items:center; justify-content:space-between; gap:8px 14px; flex-wrap:wrap; }
.wall-index p { margin:0; }
.wall-notice { margin: 0; color: var(--muted); font-size: .84rem; }
.wall-sample { margin: 0; }
@media (max-width: 850px) {
  .wall-grid { grid-template-columns: minmax(0, 1fr); }
  .wall-filters { order:3; width:100%; justify-content:space-between; }
  .wall-filters select { max-width:min(220px,66vw); }
  .wall-control { padding:8px; }
  .wall-column { display: contents; }
  .wall-trend { grid-area: trend; }
  .wall-overview .wall-agent { grid-area: analysis; }
  .wall-composition { grid-area: composition; }
  .wall-keywords { grid-area: keywords; }
  .wall-overview { grid-template-areas: "trend" "analysis" "composition" "keywords"; }
}
</style>
