<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref, watch } from 'vue'
import { api } from './api'
import WallChart from './WallChart.vue'
import type { WallPeriod, WallResult } from './campus-wall-types'

const props = defineProps<{authorized: boolean}>()
const view = ref<'overview' | 'detail'>('overview')
const period = ref<WallPeriod>(new URLSearchParams(location.search).get('board') === 'week' ? 'week' : 'today')
const topic = ref('')
const loadedTopic = ref('')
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

type LiveResult = WallResult & {resultId: number; updatedAt: string; observedAt?: string; sourceRunId: string; catalogId: number | null; method?: 'semantic' | 'legacy'}
type LiveResponse = {
  status: string
  latestObservation: {observed_at: string; status: string; run_id: string} | null
  analysisRetry?: {runId: string; phase: string; reason: string; attempts: number; nextAttempt: string | null}
  indexWait: {runId: string; deadline: string | null} | null
  data: LiveResult | null
}
const statuses: Record<string, string> = {
  missing: '尚未收到榜单数据', partial: '本次采集不完整', failed: '本次采集失败',
  empty: '本次榜单为空', needs_collection: '等待采集包含正文的榜单', unconfigured: '分析服务尚未配置', analyzing: '正在整理或研判',
  indexing: '等待知识库索引', index_timeout: '知识库索引超时', analysis_failed: '研判失败', published: '已发布',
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
watch([() => props.authorized, period, topic, refresh], async (_, previous, cleanup) => {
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
    const requestedTopic = topic.value
    const params = new URLSearchParams({board: period.value, topic: requestedTopic})
    const response = await api<LiveResponse>('/api/staff/campus-wall/dashboard?' + params, {signal: controller.signal})
    if (controller.signal.aborted) return
    live.value = response
    loadedTopic.value = requestedTopic
    if (topic.value && response.data && !response.data.topics.some(item => item.id === topic.value)) topic.value = ''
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
const data = computed(() => live.value?.data)
const awaitingTopic = computed(() => loadedTopic.value !== topic.value)
const topicOptions = computed(() => data.value?.topics ?? [])
const composition = computed(() => data.value?.composition ?? [])
const hasTrend = computed(() => data.value?.trend.some(series => series.values.filter(value => value !== null).length > 1))
const hasRankTrend = computed(() => data.value?.detail.ranks.some(series => series.values.filter(value => value !== null).length > 1))
const displayedCount = computed(() => composition.value.reduce((total, row) => total + row.count, 0))
const maxCount = computed(() => Math.max(1, ...composition.value.map(row => row.count)))

function resetFocus() { topic.value = '' }
const detailHeading = ref<HTMLElement>()
watch([detailHeading, awaitingTopic, focusDetail], ([heading, awaiting, pending]) => {
  if (heading && !awaiting && pending) {
    heading.focus()
    focusDetail.value = false
  }
}, {flush: 'post'})
function changeView(value: 'overview' | 'detail', focus = false) {
  focusDetail.value = focus
  view.value = value
}
function changePeriod(value: WallPeriod) {
  if (period.value === value) return
  period.value = value
  focusDetail.value = false
  const url = new URL(location.href)
  url.searchParams.set('board', value)
  history.replaceState(history.state, '', url)
  resetFocus()
}
function selectTopic(value: string, openDetail = false) {
  topic.value = value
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
          <button type="button" :aria-pressed="period === 'today'" @click="changePeriod('today')">今日</button>
          <button type="button" :aria-pressed="period === 'week'" @click="changePeriod('week')">本周</button>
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
        <span v-if="live?.data?.observedAt">榜单提取于 {{ time(live.data.observedAt) }}</span>
        <span v-if="live?.data">发布于 {{ time(live.data.updatedAt) }}</span>
      </div>
      <p v-if="live?.latestObservation" class="wall-notice" role="status">
        最近采集：{{ ({complete: '完整', partial: '不完整', failed: '失败'})[live.latestObservation.status] ?? live.latestObservation.status }}
        · {{ time(live.latestObservation.observed_at) }}
        <span v-if="live.latestObservation.run_id !== live.data?.sourceRunId"> · 当前展示较早的研判</span>
        <span v-if="live.data?.method === 'legacy'"> · 历史快照（规则分类）</span>
      </p>
      <p v-if="loadError" role="alert">{{ loadError }}</p>
      <p v-if="data.notice && !awaitingTopic" class="wall-muted wall-sample">{{ data.notice }}</p>
      <p v-if="awaitingTopic && busy" class="wall-notice" role="status">正在读取所选议题…</p>
      <p v-else-if="busy" class="sr-only" role="status">正在更新研判</p>

      <div v-if="!awaitingTopic && view === 'overview'" class="wall-grid wall-overview" :class="{'wall-snapshot': !hasTrend}" :aria-busy="busy">
        <section v-if="hasTrend" class="card wall-card wall-trend" aria-labelledby="wall-trend-title">
          <header><h2 id="wall-trend-title">议题上榜趋势</h2></header>
          <p v-if="composition.length" class="wall-metric"><strong>{{ displayedCount.toLocaleString('zh-CN') }}</strong><span>当前筛选的去重后的上榜记录</span></p>
          <WallChart :labels="data.labels" :series="data.trend" label="议题上榜趋势" />
        </section>
        <section :class="['card', 'wall-card', hasTrend ? 'wall-composition' : 'wall-trend']" aria-labelledby="wall-composition-title">
          <header><h2 id="wall-composition-title">{{ hasTrend ? '主题构成' : '本次榜单议题' }}</h2><span v-if="hasTrend">去重后的上榜记录</span></header>
          <p v-if="!hasTrend && composition.length" class="wall-metric"><strong>{{ displayedCount.toLocaleString('zh-CN') }}</strong><span>当前筛选的去重后的上榜记录</span></p>
          <ul v-if="composition.length" class="wall-bars">
            <li v-for="row in composition" :key="row.id">
              <button type="button" :aria-pressed="topic === row.id" @click="selectTopic(topic === row.id ? '' : row.id)">{{ row.label }}</button>
              <span aria-hidden="true" class="wall-bar"><i :style="{width: (row.count / maxCount * 100) + '%', background: row.color}" /></span>
              <strong>{{ row.count }}</strong>
            </li>
          </ul>
          <p v-else class="wall-muted">暂无达到展示门槛的议题。</p>
          <p v-if="!hasTrend && composition.length" class="wall-muted">尚无足够的可比观测。获得同口径的后续数据后可查看趋势。</p>
        </section>
        <section class="card wall-card wall-agent" aria-labelledby="wall-summary-title">
          <header><h2 id="wall-summary-title">态势研判</h2><span>关联榜单证据</span></header>
          <p>{{ data.summary }}</p>
          <button v-if="data.detail.topicId" type="button" class="link-button" @click="selectTopic(data.detail.topicId, true)">查看议题 →</button>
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

      <div v-else-if="!awaitingTopic" class="wall-grid wall-detail" :aria-busy="busy">
        <div class="wall-detail-main">
          <section class="card wall-card" aria-labelledby="wall-rank-title">
            <header><h2 id="wall-rank-title" ref="detailHeading" tabindex="-1">{{ data.detail.title }}</h2><span>{{ data.detail.boardLabel }}<template v-if="hasRankTrend"> · 排名轨迹</template></span></header>
            <WallChart v-if="hasRankTrend" :labels="data.labels" :series="data.detail.ranks" label="排名轨迹" rank />
            <p v-else class="wall-muted">可在下方查看本次上榜记录。排名轨迹需要至少两次可比观测。</p>
          </section>
          <section ref="evidence" tabindex="-1" class="card wall-card wall-evidence-details" aria-labelledby="wall-evidence-title">
            <header><h2 id="wall-evidence-title">榜单证据</h2><span>脱敏快照</span></header>
            <div v-if="data.detail.evidence.length" class="wall-table" tabindex="0" role="region" aria-label="榜单证据表">
              <table>
                <thead><tr><th scope="col">榜单</th><th scope="col">观测时点</th><th scope="col">记录</th></tr></thead>
                <tbody><tr v-for="row in data.detail.evidence" :key="row.id"><td>{{ row.board }}</td><td>{{ time(row.time) }}</td><td>{{ row.display }}</td></tr></tbody>
              </table>
            </div>
            <p v-else class="wall-muted">暂无可展开的快照。</p>
          </section>
        </div>
        <section class="card wall-card wall-agent" aria-labelledby="wall-analysis-title">
          <header><h2 id="wall-analysis-title">态势研判</h2><span>关联榜单证据</span></header>
          <p class="wall-analysis">{{ data.detail.analysis }}</p>
          <button v-if="data.detail.evidence.length" type="button" class="link-button" @click="showEvidence">查看依据</button>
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
.wall-control { justify-content: space-between; padding-bottom: 12px; border-bottom: 1px solid var(--border); }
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
.wall-grid { display: grid; grid-template-columns: minmax(0, 2.35fr) minmax(235px, 1fr); gap: 16px; align-items: start; }
.wall-overview { grid-template-areas: "trend analysis" "composition keywords"; }
.wall-snapshot { grid-template-areas: "trend analysis" "keywords analysis"; }
.wall-trend { grid-area: trend; background: var(--surface); border-color: transparent; }
.wall-overview .wall-agent { grid-area: analysis; }
.wall-composition { grid-area: composition; }
.wall-keywords { grid-area: keywords; }
.wall-card, .wall-empty { padding: clamp(14px, 2vw, 28px); }
.wall-empty { min-height: 180px; display: grid; align-content: center; justify-items: center; background: var(--surface); border-color: transparent; text-align: center; }
.wall-empty p { color: var(--muted); }
.wall-card h2, .wall-evidence-details { scroll-margin-top: 138px; }
.wall-metric { display: grid; justify-items: center; gap: 3px; margin: 12px 0; color: var(--muted); font-size: .85rem; }
.wall-metric strong { font-size: clamp(3rem, 6vw, 5rem); line-height: 1; font-weight: 570; letter-spacing: -.065em; font-variant-numeric: tabular-nums; color: var(--navy); }
.wall-card header { margin-bottom: 10px; }
.wall-cloud { display: flex; align-items: baseline; flex-wrap: wrap; gap: 4px 8px; }
.word { min-height: 40px; color: var(--blue); border: 1px solid transparent; border-radius: 22px; background: var(--surface); font-weight: 630; padding: 3px 10px; }
.word[aria-pressed="true"], .word:hover { background: var(--insight); border-color: #c8d8b7; }
.weight-1 { font-size: .88rem; } .weight-2 { font-size: 1rem; } .weight-3 { font-size: 1.12rem; } .weight-4 { font-size: 1.26rem; } .weight-5 { font-size: 1.4rem; }
.wall-bars { list-style: none; margin: 0; padding: 0; }
.wall-bars li { display: grid; grid-template-columns: minmax(74px, 10em) minmax(0, 1fr) max-content; align-items: center; gap: 8px; padding: 3px 0; border-bottom: 1px solid var(--border); }
.wall-bars button { min-height: 38px; overflow-wrap: anywhere; background: none; border: 0; color: inherit; text-align: left; padding: 3px 0; }
.wall-bars button[aria-pressed="true"] { font-weight: 700; }
.wall-bar { height: 10px; background: var(--border); border-radius: 4px; overflow: hidden; }
.wall-bar i { display: block; height: 100%; }
.wall-bars strong { font-variant-numeric: tabular-nums; text-align: right; }
.wall-agent { background: var(--insight); border-color: transparent; }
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
  .wall-overview { grid-template-areas: "trend" "analysis" "composition" "keywords"; }
  .wall-snapshot { grid-template-areas: "trend" "analysis" "keywords"; }
}
</style>
