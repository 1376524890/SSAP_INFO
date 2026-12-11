<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref, watch } from 'vue'
import { api } from './api'
import WallChart from './WallChart.vue'
import { campusWallDemo, type WallPeriod, type WallResult } from './campus-wall-demo'

const props = defineProps<{authorized: boolean}>()
const demo = ref(false)
const view = ref<'overview' | 'detail'>('overview')
const period = ref<WallPeriod>(new URLSearchParams(location.search).get('board') === 'week' ? 'week' : 'today')
const board = ref('')
const topic = ref('')
const loadedTopic = ref('')
const focusDetail = ref(false)
let liveSelection = {view: view.value, topic: ''}
const evidence = ref<HTMLElement>()
const formatTime = new Intl.DateTimeFormat('zh-CN', {
  timeZone: 'Asia/Shanghai', month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', hourCycle: 'h23',
}).format
function time(value: string) { return formatTime(new Date(value)) }
function showEvidence() {
  evidence.value?.focus({preventScroll: true})
  evidence.value?.scrollIntoView({block: 'nearest'})
}

type LiveResult = WallResult & {resultId: number; updatedAt: string; sourceRunId: string; catalogId: number; method?: 'semantic' | 'legacy'}
type LiveResponse = {
  status: string
  latestObservation: {observed_at: string; status: string; run_id: string} | null
  data: LiveResult | null
}
const statuses: Record<string, string> = {
  missing: '尚未收到榜单数据', partial: '本次采集不完整', failed: '本次采集失败',
  empty: '本次榜单为空', needs_collection: '等待采集包含正文的榜单', unconfigured: '等待配置 Dify 工作流', analyzing: '正在整理或研判',
  indexing: '等待知识库索引', analysis_failed: '研判失败', published: '已发布',
}
const live = ref<LiveResponse>()
const busy = ref(false)
const loadError = ref('')
const refresh = ref(0)
let timer: ReturnType<typeof setInterval> | undefined
watch([() => props.authorized, period, topic, demo, refresh], async (_, previous, cleanup) => {
  if (!props.authorized || demo.value) {
    live.value = undefined
    busy.value = false
    return
  }
  if (previous?.[1] !== period.value) live.value = undefined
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
const data = computed<WallResult | undefined>(() => demo.value
  ? campusWallDemo(period.value, board.value, topic.value) : live.value?.data ?? undefined)
const awaitingTopic = computed(() => !demo.value && loadedTopic.value !== topic.value)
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
  if (!demo.value) {
    const url = new URL(location.href)
    url.searchParams.set('board', value)
    history.replaceState(history.state, '', url)
  }
  resetFocus()
}
function selectTopic(value: string, openDetail = false) {
  topic.value = value
  if (openDetail) changeView('detail', true)
}
function switchDemo() {
  focusDetail.value = false
  if (demo.value) {
    demo.value = false
    view.value = liveSelection.view
    topic.value = liveSelection.topic
    period.value = new URLSearchParams(location.search).get('board') === 'week' ? 'week' : 'today'
  } else {
    liveSelection = {view: view.value, topic: topic.value}
    demo.value = true
    view.value = 'overview'
    topic.value = ''
    period.value = 'today'
  }
  board.value = ''
}
</script>

<template>
  <section v-if="authorized" class="wall" aria-label="校园议题观察">
    <nav class="wall-tabs" aria-label="议题观察视图">
      <button type="button" :aria-current="view === 'overview' ? 'page' : undefined" @click="changeView('overview')">热点总览</button>
      <button type="button" :aria-current="view === 'detail' ? 'page' : undefined" @click="changeView('detail')">议题深挖</button>
    </nav>

    <section v-if="!data" class="card wall-empty" aria-label="数据接入状态">
      <div class="wall-period" role="group" aria-label="统计周期">
        <button type="button" :aria-pressed="period === 'today'" @click="changePeriod('today')">今日</button>
        <button type="button" :aria-pressed="period === 'week'" @click="changePeriod('week')">本周</button>
      </div>
      <h2>{{ busy ? '正在读取校园议题研判' : loadError ? '读取校园议题失败' : statuses[live?.status ?? 'missing'] }}</h2>
      <p v-if="loadError" role="alert">{{ loadError }}</p>
      <p v-if="live?.latestObservation">最近观测 {{ time(live.latestObservation.observed_at) }}</p>
      <button type="button" class="button secondary" :disabled="busy" @click="refresh++">刷新</button>
      <button type="button" class="button secondary" @click="switchDemo">查看模拟数据</button>
    </section>

    <template v-else>
      <div class="wall-toolbar">
        <div class="wall-filters">
          <div class="wall-period" role="group" aria-label="统计周期">
            <button type="button" :aria-pressed="period === 'today'" @click="changePeriod('today')">今日</button>
            <button type="button" :aria-pressed="period === 'week'" @click="changePeriod('week')">本周</button>
          </div>
          <label v-if="demo"><span class="sr-only">来源榜单</span><select v-model="board" @change="resetFocus">
            <option value="">全部榜单</option>
            <option v-for="item in data.boards" :key="item.id" :value="item.id">{{ item.label }}</option>
          </select></label>
          <label><span class="sr-only">议题筛选</span><select :value="topic" @change="selectTopic(($event.target as HTMLSelectElement).value)">
            <option value="">全部议题</option>
            <option v-for="item in topicOptions" :key="item.id" :value="item.id">{{ item.label }}</option>
          </select></label>
        </div>
        <div class="wall-source">
          <span class="wall-tag">{{ demo ? '模拟数据' : statuses[live?.status ?? 'published'] }}</span><span>{{ data.scope }}</span>
          <span v-if="live?.data">发布于 {{ time(live.data.updatedAt) }}</span>
          <template v-if="demo">
            <button type="button" class="link-button" @click="switchDemo">退出预览</button>
          </template>
          <template v-else>
            <button type="button" class="link-button" :disabled="busy" @click="refresh++">刷新</button>
            <button type="button" class="link-button" @click="switchDemo">查看模拟数据</button>
          </template>
        </div>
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
          <p v-if="composition.length" class="wall-metric"><strong>{{ displayedCount }}</strong><span>当前筛选的去重上榜条目</span></p>
          <WallChart :labels="data.labels" :series="data.trend" label="议题上榜趋势" />
        </section>
        <section :class="['card', 'wall-card', hasTrend ? 'wall-composition' : 'wall-trend']" aria-labelledby="wall-composition-title">
          <header><h2 id="wall-composition-title">{{ hasTrend ? '主题构成' : '本次榜单议题' }}</h2><span v-if="hasTrend">去重上榜条目</span></header>
          <p v-if="!hasTrend && composition.length" class="wall-metric"><strong>{{ displayedCount }}</strong><span>当前筛选的去重上榜条目</span></p>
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
          <header><h2 id="wall-summary-title">态势研判</h2><span>{{ demo ? '模拟研判' : '关联榜单证据' }}</span></header>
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
                <tbody><tr v-for="row in data.detail.evidence" :key="row.id"><td>{{ row.board }}</td><td>{{ demo ? row.time : time(row.time) }}</td><td>{{ row.display }}</td></tr></tbody>
              </table>
            </div>
            <p v-else class="wall-muted">暂无可展开的快照。</p>
          </section>
        </div>
        <section class="card wall-card wall-agent" aria-labelledby="wall-analysis-title">
          <header><h2 id="wall-analysis-title">态势研判</h2><span>{{ demo ? '模拟议题解读' : '关联榜单证据' }}</span></header>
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
.wall{display:grid;gap:14px;min-width:0;color:var(--navy)}
.wall-tabs{display:flex;gap:24px;border-bottom:1px solid #dbe5f0}
.wall-tabs button{background:none;border:0;border-bottom:3px solid transparent;color:#506680;padding:8px 10px 11px;font:inherit;font-weight:650;cursor:pointer}
.wall-tabs button[aria-current]{color:var(--navy);border-color:var(--blue)}
.wall-toolbar,.wall-filters,.wall-source,.wall-card header{display:flex;align-items:center;gap:10px;flex-wrap:wrap}
.wall-toolbar,.wall-card header{justify-content:space-between}
.wall-filters select,.wall-period{border:1px solid #cfdbeb;border-radius:8px;background:white;color:var(--navy);font:inherit}
.wall-filters select{padding:7px 26px 7px 10px;min-height:36px;max-width:100%}
.wall-period{display:inline-flex;width:fit-content}
.wall-period button{border:0;background:none;padding:7px 13px;color:#304969;font:inherit;cursor:pointer;border-radius:7px}
.wall-period button[aria-pressed="true"]{background:var(--tint);color:var(--blue);font-weight:650}
.wall-source,.wall-card header span,.wall-muted,.wall-foot{font-size:.84rem;color:#506783}
.wall-tag{display:inline-flex;border-radius:5px;background:var(--insight);color:var(--blue);font-size:.79rem;padding:3px 7px;font-weight:650}
.wall-grid{display:grid;grid-template-columns:minmax(0,2.25fr) minmax(0,1fr);gap:16px;align-items:start}
.wall-overview{grid-template-areas:"trend analysis" "composition keywords"}
.wall-trend{grid-area:trend}
.wall-snapshot{grid-template-areas:"trend analysis" "keywords analysis"}
.wall-overview .wall-agent{grid-area:analysis}
.wall-composition{grid-area:composition}
.wall-keywords{grid-area:keywords}
.wall-card,.wall-empty{padding:16px 18px;min-width:0}
.wall-card h2:focus,.wall-evidence-details:focus{outline:2px solid #3672c6;outline-offset:3px}
.wall-card h2,.wall-evidence-details{scroll-margin-top:82px}
.wall-metric{display:flex;flex-wrap:wrap;align-items:baseline;gap:3px 10px;margin:8px 0 12px;color:var(--muted);font-size:.8rem}
.wall-metric strong{font-size:clamp(2.3rem,4vw,3.65rem);line-height:1;font-weight:650;letter-spacing:-.055em;font-variant-numeric:tabular-nums;color:var(--navy)}
.wall-card h2{font-size:1.04rem;margin:0;color:var(--navy)}
.wall-empty h2{font-size:1.08rem;margin:10px 0 3px}
.wall-empty p{color:#506783;margin:6px 0 15px}
.wall-card header{min-height:26px;margin-bottom:7px}
.wall-cloud{display:flex;align-content:start;align-items:baseline;flex-wrap:wrap;gap:7px 11px;padding:8px}
.word{color:var(--blue);border:1px solid transparent;border-radius:7px;background:transparent;cursor:pointer;font-weight:680;padding:3px 6px}
.word[aria-pressed="true"],.word:hover{border-color:#bfd3f4;background:#edf4ff}
.weight-1{font-size:.95rem}.weight-2{font-size:1.23rem}.weight-3{font-size:1.58rem}.weight-4{font-size:1.85rem}.weight-5{font-size:2.05rem}
.wall-bars{list-style:none;margin:0;padding:0}
.wall-bars li{display:grid;grid-template-columns:minmax(5em,9em) minmax(0,1fr) 2.4em;align-items:center;gap:10px;margin-top:8px}
.wall-bars button{overflow-wrap:anywhere;background:none;border:0;color:#243c5a;text-align:left;padding:3px 0;cursor:pointer;font:inherit}
.wall-bar{height:10px;background:#e9eff7;border-radius:4px;overflow:hidden}
.wall-bar i{display:block;height:100%;border-radius:4px}
.wall-bars strong{font-variant-numeric:tabular-nums;text-align:right}
.wall-agent{background:var(--insight);border-color:#dde7ce}
.wall-agent p{color:var(--navy);line-height:1.75;margin:7px 0 10px;overflow-wrap:anywhere}
.wall-agent .wall-analysis{font-size:1rem;line-height:1.9}
.wall-detail-main{display:grid;gap:14px;min-width:0}
.wall-table{overflow:auto}
.wall-table table{width:100%;border-collapse:collapse;text-align:left;font-size:.9rem}
.wall-table th,.wall-table td{padding:8px;border-bottom:1px solid #e3ebf4}
.wall-table th{background:#f2f6fc}
.wall-notice{margin:0;background:var(--surface);color:var(--muted);border-radius:7px;padding:8px 12px;font-size:.85rem}
.wall-sample{margin:0;padding-inline:3px}
.wall-foot{margin:0}
@media(max-width:1050px){.wall-grid{grid-template-columns:1fr}.wall-overview{grid-template-areas:"trend" "analysis" "composition" "keywords"}.wall-snapshot{grid-template-areas:"trend" "analysis" "keywords"}}
.wall-empty > .wall-period { width: fit-content; }
.wall-empty > button + button { margin-inline-start: 7px; }
@media(max-width:460px){.wall-tabs{gap:10px}.wall-toolbar{align-items:flex-start}.wall-card,.wall-empty{padding:12px}.wall-filters{gap:7px}}
</style>
