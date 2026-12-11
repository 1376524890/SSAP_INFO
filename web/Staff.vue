<script setup lang="ts">
import { computed, defineAsyncComponent, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import TeacherAsk from './TeacherAsk.vue'
import MaterialCatalog from './MaterialCatalog.vue'
import CampusWall from './CampusWall.vue'
import Icon from './Icon.vue'
import { api, params, route, type Insights, type Material, type Profile, type Topic } from './api'

const Trend = defineAsyncComponent(() => import('./Trend.vue'))
const MaterialReview = defineAsyncComponent(() => import('./MaterialReview.vue'))
const CampusWallDashboard = defineAsyncComponent(() => import('./CampusWallDashboard.vue'))
const MaterialSubmit = defineAsyncComponent(() => import('./MaterialSubmit.vue'))

const props = defineProps<{profile: Profile}>()
defineEmits<{logout: []; switchSpace: [role: Profile['role']]}>()

const account = ref<HTMLDetailsElement>()
function closeAccount(restoreFocus = false) {
  if (!account.value?.open) return
  account.value.open = false
  if (restoreFocus) account.value.querySelector('summary')?.focus()
}
function dismissAccount(event: PointerEvent) {
  if (event.target instanceof Node && !account.value?.contains(event.target)) closeAccount()
}
const wallClock = ref(new Date())
const clockZone = {timeZone: 'Asia/Shanghai'}
const beijingTime = new Intl.DateTimeFormat('zh-CN', {...clockZone, hour: '2-digit', minute: '2-digit', hourCycle: 'h23'})
const beijingDate = new Intl.DateTimeFormat('zh-CN', {...clockZone, month: 'long', day: 'numeric', weekday: 'long'})
let clockTimer: number | undefined
function updateClock() {
  const now = Date.now()
  wallClock.value = new Date(now)
  clockTimer = window.setTimeout(updateClock, 60000 - now % 60000)
}
onMounted(() => {
  document.addEventListener('pointerdown', dismissAccount)
  updateClock()
})
onBeforeUnmount(() => {
  document.removeEventListener('pointerdown', dismissAccount)
  window.clearTimeout(clockTimer)
})

const path = location.pathname
const campusWallPage = path === '/staff/' && params.get('view') === 'campus-wall'
const menu = [
  {path: '/staff/', title: '议题看板', icon: 'topics', detail: '快速查看本周议题分布与需要跟进的事项。'},
  ...(props.profile.insights ? [{path: '/staff/?view=campus-wall', title: '校园议题观察', icon: 'trend', detail: '查看榜单样本的议题变化与研判依据。'}] : []),
  {path: '/staff/ask', title: '教师 Agent 问答', icon: 'ask', detail: '查询本院聚合数据、现行政策与岗位授权资料。'},
  {path: '/staff/materials', title: '工作资料库', icon: 'guide', detail: '按标题、发布部门或主题查找当前岗位可见资料。'},
  {path: '/staff/reports', title: '周报与趋势', icon: 'trend', detail: '在同一口径下比较近期变化，并回看各周简报。'},
]
const page = menu.find(item => item.path === (campusWallPage ? '/staff/?view=campus-wall' : path))
const methodLink = '/staff/reports?view=method#statistical-method'
const isDashboard = path === '/staff/' && !campusWallPage
const reportsPage = path === '/staff/reports'
const askPage = path === '/staff/ask'
const catalogPage = path === '/staff/materials' && params.get('view') === 'catalog'
const reviewPage = path === '/staff/materials' && params.get('view') === 'review'
const uploadPage = path === '/staff/materials' && params.get('view') === 'submit'
const desktopWorkspace = campusWallPage || askPage || path === '/staff/materials' || path === '/staff/reports'
const insights = ref<Insights>()
const boardLoading = ref(false)
const library = ref<Material[]>()
const libraryLoading = ref(false)
const libraryError = ref('')
const materialSearch = ref<HTMLInputElement>()
const materialRows = ref<HTMLUListElement>()
const error = ref('')
const filter = ref('')
const category = ref('')
const selectedDocument = ref('')
const period = ref(0)
const reportBrief = ref<HTMLElement>()
async function selectReport(index: number) {
  period.value = index
  if (!window.matchMedia('(max-width: 850px)').matches) return
  await nextTick()
  reportBrief.value?.querySelector('h2')?.focus({preventScroll: true})
  reportBrief.value?.scrollIntoView({block: 'start'})
}
const topicFilter = ref('')
const trendView = ref('topics')
const activeReport = computed(() => insights.value?.reports[period.value])
const selectedTopic = computed(() => activeReport.value?.topics.find(topic => topic.topic === params.get('name')))
const preview = computed(() => topicFilter.value
  ? activeReport.value?.topics.find(topic => topic.topic === topicFilter.value)
  : visibleTopics.value[0])
const categories = ['政策', '办事指引', '工作资料', '活动', '官方入口']
const matches = computed(() => (library.value ?? []).filter(item => (!category.value || category.value === item.category)
  && [item.title, item.publisher, ...item.keywords].some(value => value.toLowerCase().includes(filter.value.trim().toLowerCase()))))
const reader = ref<HTMLElement>()
watch(selectedDocument, () => { if (reader.value) reader.value.scrollTop = 0 })
const selected = computed(() => matches.value.find(item => item.document === selectedDocument.value) ?? matches.value[0])
function clearMaterialFilters() {
  filter.value = ''
  category.value = ''
  materialSearch.value?.focus()
}
async function selectMaterial(document: string) {
  selectedDocument.value = document
  if (!window.matchMedia('(max-width: 850px)').matches) return
  await nextTick()
  const heading = reader.value?.querySelector('h2')
  heading?.focus({preventScroll: true})
  reader.value?.scrollIntoView({block: 'start'})
}
function backToMaterials() {
  const row = materialRows.value?.querySelector<HTMLButtonElement>('button[aria-pressed="true"]')
  ;(row ?? materialSearch.value)?.focus()
}
const timeRange = (report: {start: string; end: string}) => report.start + ' 至 ' + report.end
const formatChange = (topic: Topic) => topic.change === null ? '暂无可比数据' : topic.change > 0 ? '+' + topic.change : String(topic.change)
const chartReports = computed(() => [...(insights.value?.reports ?? [])].reverse())
const labels = computed(() => chartReports.value.map(report => report.start.slice(5)))
const visibleTopics = computed(() => [...(activeReport.value?.topics ?? [])].sort((a, b) => b.count - a.count))
const comparison = computed(() => {
  const item = preview.value
  if (!item) return []
  // change is computed by the API using the same weekday and source coverage.
  // Do not subtract totals across reports or infer an undisclosed prior count.
  const prior = item.change === null ? null : item.count - item.change
  return [{label: '上周同期', value: prior}, {label: '本周同期', value: item.count}]
})
const comparisonMax = computed(() => Math.max(1, ...comparison.value.map(bar => bar.value ?? 0)))
const share = (count: number) => activeReport.value?.total ? count / activeReport.value.total * 100 : 0
const topicOptions = computed(() => [...new Set(insights.value?.reports.flatMap(report => report.topics.map(topic => topic.topic)))])
const trendSeries = computed(() => {
  if (trendView.value === 'total') {
    return [{name: '全部议题合计', style: 0, values: chartReports.value.map(report => report.total || null)}]
  }
  return [...topicOptions.value].sort((a, b) => a.localeCompare(b, 'zh-CN'))
    .map((name, style) => ({name, style, values: chartReports.value.map(report =>
      report.topics.find(topic => topic.topic === name)?.count ?? null)}))
    .filter(item => trendView.value === 'topics' || trendView.value === 'topic:' + item.name)
})
const detailUrl = (name: string) => route('/staff/topic', {name})
const askUrl = (q: string) => route('/staff/ask', {q})

async function loadDashboard() {
  if (!props.profile.insights || boardLoading.value) return
  boardLoading.value = true
  error.value = ''
  try { insights.value = await api<Insights>('/api/staff/insights') }
  catch (failure) { error.value = (failure as Error).message }
  finally { boardLoading.value = false }
}

async function loadLibrary() {
  if (libraryLoading.value) return
  libraryLoading.value = true
  libraryError.value = ''
  try { library.value = await api<Material[]>('/api/staff/materials') }
  catch (failure) { libraryError.value = (failure as Error).message || '暂时无法读取资料。' }
  finally { libraryLoading.value = false }
}

async function loadReports() {
  await loadDashboard()
  if (insights.value && params.get('view') === 'method') {
    await nextTick()
    document.getElementById('statistical-method')?.scrollIntoView({block: 'nearest'})
  }
}

onMounted(async () => {
  if (path === '/staff/materials' && !reviewPage && !uploadPage && !catalogPage) { await loadLibrary(); return }
  if (isDashboard) { await loadDashboard(); return }
  if (reportsPage) { await loadReports(); return }
  if (path === '/staff/topic') await loadDashboard()
})
</script>

<template>
  <header class="staff-banner">
    <a href="/staff/" class="wordmark"><span class="brand-mark"><Icon name="topics" /></span>智汇学工</a>
    <span class="staff-banner-label">教师工作台</span>
    <details ref="account" class="teacher-account" @keydown.esc.stop="closeAccount(true)">
      <summary aria-label="账号设置" :title="profile.login">
        <span class="account-avatar" aria-hidden="true">{{ profile.login.slice(0, 1).toUpperCase() }}</span>
        <span class="account-name">{{ profile.login }}</span><span class="account-chevron" aria-hidden="true">⌄</span>
      </summary>
      <section class="account-panel" aria-label="教师账号信息">
        <strong>账号信息</strong>
        <dl><dt>用户名</dt><dd>{{ profile.login }}</dd><dt>身份</dt><dd>教师</dd><dt>院系</dt><dd>{{ profile.department || '未设置' }}</dd><dt>岗位</dt><dd>{{ profile.position || '未设置' }}</dd></dl>
        <h2>访问权限</h2>
        <p>{{ profile.insights ? '可查看本院聚合数据' : '研判数据待授权' }}</p>
        <a v-if="profile.insights" :href="methodLink">查看数据口径与授权范围</a>
      </section>
    </details>
    <button v-if="profile.available_roles?.includes('student')" type="button" class="button secondary" @click="$emit('switchSpace', 'student')">切换为学生</button>
    <button type="button" class="button secondary" @click="$emit('logout')">退出登录</button>
  </header>
  <div class="staff-shell" :class="{'staff-viewport': desktopWorkspace && !campusWallPage}">
    <aside class="staff-sidebar">
      <div class="side-title"><strong>教师工作台</strong><p>{{ profile.department || '部门待授权' }}</p></div>
      <nav aria-label="教师工作台导航">
        <a v-for="item in menu" :key="item.path" :href="item.path"
          :aria-current="(campusWallPage ? item.path === '/staff/?view=campus-wall' : path === item.path || path === '/staff/topic' && item.path === '/staff/') ? 'page' : undefined"><Icon :name="item.icon" />{{ item.title }}</a>
      </nav>
      <div class="workspace-clock">
        <div class="clock-heading"><Icon name="calendar" /><span>北京时间</span></div>
        <time :datetime="wallClock.toISOString()"><strong>{{ beijingTime.format(wallClock) }}</strong><span>{{ beijingDate.format(wallClock) }}</span></time>
      </div>
    </aside>
    <main class="staff-content" :class="{'staff-page-fill': desktopWorkspace && !campusWallPage}">
      <div class="page-heading dashboard-heading">
        <h1>{{ path === '/staff/topic' ? '专题研判详情' : page?.title }}</h1>
        <p>{{ page?.detail || '查看议题证据、统计范围与工作参考。' }}</p>
      </div>
      <p v-if="error && !isDashboard && !reportsPage" role="alert" class="notice">{{ error }}</p>
      <CampusWallDashboard v-if="campusWallPage" :authorized="profile.insights" />
      <TeacherAsk v-else-if="askPage" :profile="profile" />
      <section v-else-if="path === '/staff/materials'" class="document-workspace">
        <nav class="material-tabs" aria-label="工作资料库视图">
          <a href="/staff/materials" :aria-current="!reviewPage && !uploadPage && !catalogPage ? 'page' : undefined">已发布资料</a>
          <a href="/staff/materials?view=catalog" :aria-current="catalogPage ? 'page' : undefined">版本与索引</a>
          <a href="/staff/materials?view=review" :aria-current="reviewPage ? 'page' : undefined">待审核</a>
          <a href="/staff/materials?view=submit" :aria-current="uploadPage ? 'page' : undefined">提交资料</a>
        </nav>
        <MaterialCatalog v-if="catalogPage" />
        <MaterialReview v-else-if="reviewPage" />
        <MaterialSubmit v-else-if="uploadPage" />
        <div v-else class="document-grid">
          <section class="card document-index" aria-labelledby="document-index-title" :aria-busy="libraryLoading">
            <div class="work-section-header"><h2 id="document-index-title">资料检索结果</h2>
              <span v-if="library" role="status">{{ matches.length }} 份</span>
            </div>
            <div class="document-filters">
              <label class="sr-only" for="material-search">搜索工作资料</label>
              <input id="material-search" ref="materialSearch" v-model="filter" type="search" placeholder="搜索标题、部门或关键词">
              <label class="sr-only" for="material-category">资料类型</label>
              <div class="document-filter-row">
                <select id="material-category" v-model="category"><option value="">全部类型</option><option v-for="name in categories" :key="name">{{ name }}</option></select>
                <button type="button" class="material-clear" :disabled="!filter && !category" @click="clearMaterialFilters">清除筛选</button>
              </div>
            </div>
            <div v-if="libraryError" class="material-state" role="alert">
              <strong>工作资料暂未加载</strong><p>{{ libraryError }}</p>
              <button type="button" class="button secondary" @click="loadLibrary">重新加载</button>
            </div>
            <div v-else-if="libraryLoading" class="material-state" role="status">
              <p>正在加载工作资料…</p>
              <div class="material-skeleton" aria-hidden="true"><i v-for="index in 4" :key="index"></i></div>
            </div>
            <ul v-else-if="matches.length" ref="materialRows" class="document-list">
              <li v-for="item in matches" :key="item.document">
                <button type="button" :aria-pressed="selected?.document === item.document" @click="selectMaterial(item.document)">
                  <strong>{{ item.title }}</strong>
                  <span>{{ item.category }} · {{ item.publisher }} · {{ item.version }}</span>
                </button>
              </li>
            </ul>
            <div v-else-if="library" class="material-state" role="status">
              <strong>{{ library.length ? '没有匹配的资料' : '当前暂无已发布资料' }}</strong>
              <p>{{ library.length ? '试试换个关键词，或切回全部类型。' : '资料发布后会显示在这里。' }}</p>
            </div>
          </section>
          <article v-if="selected" :key="selected.document" ref="reader" class="card document-reader" aria-labelledby="material-reader-title">
            <button type="button" class="material-back" @click="backToMaterials">‹ 返回资料列表</button>
            <header>
              <div class="reader-heading">
                <p class="eyebrow">{{ selected.category }} · {{ selected.version }}</p>
                <h2 id="material-reader-title" tabindex="-1">{{ selected.title }}</h2>
                <p>{{ selected.publisher }} · {{ selected.source }}</p>
              </div>
              <div class="actions reader-actions"><a class="button secondary" :href="selected.citation_url || selected.original_url" target="_blank" rel="noopener noreferrer">打开原文 ↗</a>
                <a v-if="selected.category !== '官方入口'" class="button secondary" :href="route('/staff/ask', {document: selected.document, q: '请说明《' + selected.title + '》的适用范围'})">带入教师 Agent</a>
              </div>
            </header>
            <dl class="reader-meta">
              <div><dt>适用范围</dt><dd>{{ selected.audience }}</dd></div>
              <div><dt>有效期</dt><dd>{{ selected.effective_on }} 至 {{ selected.expires_on || '以原文为准' }}</dd></div>
            </dl>
            <section class="reader-copy" aria-label="资料正文">
              <h3>资料正文</h3><p class="preserve reader-body">{{ selected.body }}</p>
            </section>
          </article>
          <div v-else class="card document-reader reader-empty">
            <Icon name="guide" /><strong>资料预览</strong>
            <p>{{ libraryLoading ? '正在准备预览。' : libraryError ? '重新加载后可查看资料。' : '有可读资料时，正文与原文入口会显示在这里。' }}</p>
          </div>
        </div>
      </section>
      <p v-else-if="!profile.insights" role="status" class="card">当前账号未获本院研判数据授权。</p>
      <section v-else-if="isDashboard && !activeReport" class="staff-dashboard">
        <div class="dashboard-summary placeholder-summary" aria-hidden="true">
          <div v-for="index in 4" :key="index"><i></i><i></i></div>
        </div>
        <div class="card trend-panel dashboard-placeholder" :aria-busy="!error">
          <template v-if="error">
            <p role="alert">研判数据暂未加载：{{ error }}</p>
            <button type="button" class="button secondary board-retry" @click="loadDashboard">重新加载</button>
          </template>
          <template v-else-if="insights && !boardLoading">
            <p role="status">当前没有可显示的统计周期。</p>
          </template>
          <template v-else>
            <p role="status">正在加载研判数据…</p>
            <div class="placeholder-chart" aria-hidden="true"><i></i><i></i></div>
            <div class="placeholder-rows" aria-hidden="true"><i v-for="index in 3" :key="index"></i></div>
          </template>
        </div>
        <CampusWall />
      </section>
      <section v-else-if="reportsPage" class="archive-workspace" aria-label="周报与趋势内容">
        <section class="card report-chart" aria-labelledby="report-chart-title" :aria-busy="boardLoading">
          <header class="report-chart-header">
            <div><p class="eyebrow">跨周观察 · {{ profile.department || '当前授权范围' }}</p><h2 id="report-chart-title">最近四个统计周</h2></div>
            <label v-if="insights && chartReports.length" class="report-filter" for="weekly-topic">
              <span>趋势议题</span><select id="weekly-topic" v-model="trendView"><option value="topics">按议题对比</option><option value="total">全部议题合计</option><option v-for="name in topicOptions" :key="name" :value="'topic:' + name">{{ name }}</option></select>
            </label>
          </header>
          <template v-if="error">
            <div class="report-state" role="alert"><p>周报暂未加载：{{ error }}</p>
              <button type="button" class="button secondary" @click="loadReports">重新加载</button>
            </div>
          </template>
          <template v-else-if="!insights">
            <div class="empty-trend"><div class="empty-trend-plot" aria-hidden="true"></div><p class="empty-trend-label" role="status">正在加载周报与趋势…</p></div>
          </template>
          <template v-else>
            <p class="trend-subtitle">单位：事件。未达到门槛的周期留空，不当作零；本周为截至统计日的累计。</p>
            <Trend v-if="trendSeries.some(item => item.values.some(value => value !== null))" :key="trendView" :labels="labels" :series="trendSeries" />
            <div v-else class="empty-trend"><div class="empty-trend-plot" aria-hidden="true"></div><p class="empty-trend-label" role="status">{{ chartReports.length ? '暂无可展示的周趋势。' : '当前没有可显示的统计周期。' }}</p></div>
          </template>
        </section>
        <div v-if="activeReport && insights" class="report-grid">
          <aside class="card report-index" aria-labelledby="report-index-title">
            <div class="work-section-header"><h2 id="report-index-title">简报存档</h2><span>{{ insights.reports.length }} 期</span></div>
            <ol><li v-for="(report, index) in insights.reports" :key="report.start">
              <button type="button" :aria-pressed="index === period" @click="selectReport(index)">
                <strong>{{ index === 0 ? '本周研判简报' : report.start + ' 起 · 历史简报' }}</strong>
                <span>{{ timeRange(report) }}</span>
              </button>
            </li></ol>
          </aside>
          <article ref="reportBrief" class="card report-brief" aria-labelledby="report-brief-title" aria-live="polite">
            <header><h2 id="report-brief-title" tabindex="-1">{{ period === 0 ? '本周工作参考' : '历史工作参考' }}</h2><p>{{ timeRange(activeReport) }}</p></header>
            <ul v-if="activeReport.topics.length"><li v-for="topic in activeReport.topics" :key="topic.topic"><h3>{{ topic.topic }}</h3><p>{{ topic.work }}</p></li></ul>
            <p v-else>该统计窗口暂无达到展示门槛的议题。</p>
          </article>
        </div>
        <details v-if="insights" id="statistical-method" class="card report-method" :open="params.get('view') === 'method'">
          <summary>统计口径与来源</summary>
          <p>按来源去重，按事件计数（不等于人数）。至少 {{ insights.threshold }} 个合格事件才单独展示。对照周采用相同星期范围，来源覆盖变化时不显示环比。</p>
          <div class="table-wrap"><table><thead><tr><th scope="col">来源类型</th><th scope="col">数据用途</th><th scope="col">计数方式</th></tr></thead><tbody><tr v-for="row in insights.definitions" :key="row[0]"><th scope="row">{{ row[0] }}</th><td v-for="(cell, i) in row.slice(1)" :key="i">{{ cell }}</td></tr></tbody></table></div>
        </details>
      </section>
      <p v-else-if="!activeReport && !error" role="status">正在加载研判数据</p>
      <template v-else-if="activeReport && insights">
        <section v-if="path === '/staff/'" class="staff-dashboard">
          <dl class="dashboard-summary" aria-label="本周统计概览">
            <div class="summary-metric"><dt>纳入展示的事件</dt><dd>{{ activeReport.total }} <span>个</span></dd></div>
            <div class="summary-metric"><dt>达到门槛的议题</dt><dd>{{ activeReport.topics.length }} <span>项</span></dd></div>
            <div class="summary-window"><dt>统计窗口</dt><dd>{{ timeRange(activeReport) }}</dd></div>
            <div><dt>统计范围</dt><dd>{{ profile.department }}</dd></div>
          </dl>
          <div class="two-columns wide-left dashboard-grid">
            <div class="dashboard-feed" tabindex="0" role="region" aria-label="本周议题分布与重点议题">
              <div class="card trend-panel">
                <header class="board-title">
                  <div><p class="eyebrow">本周观察 · 同期对比</p><h2>本周议题分布</h2></div>
                  <div class="board-select"><label for="dashboard-topic">选择观察议题</label>
                    <select id="dashboard-topic" v-model="topicFilter"><option value="">最多事件议题</option><option v-for="topic in visibleTopics" :key="topic.topic">{{ topic.topic }}</option></select>
                  </div>
                </header>
                <figure v-if="preview" class="board-compare" aria-labelledby="compare-caption" aria-live="polite">
                  <figcaption id="compare-caption"><strong>{{ preview.topic }}</strong><span>{{ preview.change === null ? '暂无可比同期' : '较上周同期 ' + formatChange(preview) + ' 个事件' }}</span></figcaption>
                  <div v-for="(bar, i) in comparison" :key="bar.label" class="board-bar" :class="{'is-current': i === 1}">
                    <span>{{ bar.label }}</span><span class="board-track" aria-hidden="true"><i v-if="bar.value !== null" :style="{width: (bar.value / comparisonMax * 100) + '%'}"></i></span>
                    <strong>{{ bar.value === null ? '不可比' : bar.value }}</strong>
                  </div>
                  <p>同星期范围 · 以事件计数。不可比数据留空。</p>
                </figure>
                <div v-else class="board-compare board-empty" role="status">本周暂无达到展示门槛的议题。</div>
                <div class="board-table-caption"><h3>本周议题明细</h3><span>点一行切换上方对比</span></div>
                <div class="board-table-wrap">
                  <table class="topic-rank">
                    <caption class="sr-only">本周议题明细</caption>
                    <thead><tr><th scope="col">议题</th><th scope="col">事件数</th><th scope="col">展示占比</th><th scope="col">较上周同期</th></tr></thead>
                    <tbody><tr v-for="topic in visibleTopics" :key="topic.topic" class="selectable-topic"
                      :class="{ selected: preview?.topic === topic.topic }" @click="topicFilter = topic.topic">
                      <th scope="row">
                        <button type="button" class="board-topic" :aria-label="'观察' + topic.topic" :aria-pressed="preview?.topic === topic.topic"
                          @click.stop="topicFilter = topic.topic">{{ topic.topic }}</button>
                        <span v-if="preview?.topic === topic.topic" class="topic-current" aria-hidden="true">查看中</span>
                      </th>
                      <td>{{ topic.count }}</td>
                      <td><span class="rank-bar" aria-hidden="true"><span :style="{width: share(topic.count) + '%'}"></span></span>{{ share(topic.count).toFixed(1) }}%</td>
                      <td>{{ formatChange(topic) }}</td>
                    </tr>
                    <tr v-if="!visibleTopics.length"><td colspan="4">暂无可展示数据</td></tr></tbody>
                  </table>
                </div>
                <footer class="board-footer"><span>占比以本期纳入展示的事件为分母。</span><a href="/staff/reports">查看跨周趋势 ›</a></footer>
              </div>
            </div>
            <aside class="card topic-focus">
              <div class="focus-head"><span class="eyebrow">议题观察</span><Icon name="topics" /></div>
              <h2>{{ preview?.topic || topicFilter || '本期暂无可展示议题' }}</h2>
              <template v-if="preview">
                <dl class="focus-facts">
                  <div><dt>未答量</dt><dd>{{ preview.unanswered ?? '依小样本规则隐藏' }}</dd></div>
                  <div><dt>可展示来源</dt><dd>{{ preview.sources.length ? preview.sources.length + ' 类' : '暂无明细' }}</dd></div>
                </dl>
                <details v-if="preview.sources.length" class="focus-sources">
                  <summary>查看来源分布</summary>
                  <ul><li v-for="source in preview.sources" :key="source.name"><span>{{ source.name }}</span><strong>{{ source.count }} 个</strong></li></ul>
                </details>
                <div class="focus-work"><h3>工作参考</h3><p>{{ preview.work }}</p></div>
              </template>
              <template v-else>
                <p class="focus-note">当前范围内没有达到展示门槛的议题。可调整筛选，或查看其他统计周。</p>
                <dl class="focus-facts">
                  <div><dt>展示门槛</dt><dd>{{ insights.threshold }} 个合格事件</dd></div>
                  <div><dt>统计单位</dt><dd>事件，不是人数</dd></div>
                </dl>
              </template>
              <div class="focus-actions">
                <a v-if="preview" class="focus-action" :href="detailUrl(preview.topic)">查看议题简报 <Icon name="arrow" /></a>
                <a v-else class="focus-action" :href="methodLink">查看统计口径 <Icon name="arrow" /></a>
                <a class="focus-action" :href="askUrl(preview ? '本院' + preview.topic + '议题有哪些数据和工作参考？' : topicFilter ? '本院' + topicFilter + '议题的数据覆盖和统计口径是什么？' : '本院本期可查看哪些议题？')">问教师 Agent <Icon name="arrow" /></a>
              </div>
            </aside>
          </div>
          <CampusWall />
        </section>
        <section v-else-if="path === '/staff/topic'">
          <template v-if="selectedTopic">
            <div class="toolbar"><h2>{{ selectedTopic.topic }}</h2><span class="chip compact">{{ timeRange(activeReport) }}</span></div>
            <div class="two-columns wide-left">
              <div class="card"><h2>本周观察</h2><p>共 {{ selectedTopic.count }} 个事件。较上周变化：{{ formatChange(selectedTopic) }}。</p></div>
              <div class="card"><h2>统计范围</h2><p>{{ profile.department }} ／ 按事件计数</p><p>分母：本期纳入展示的 {{ activeReport.total }} 个事件。</p><p>未答量：{{ selectedTopic.unanswered ?? '依小样本规则隐藏' }}</p></div>
              <div class="card"><h2>来源及证据</h2><table v-if="selectedTopic.sources.length"><thead><tr><th>来源</th><th>事件数</th></tr></thead><tbody><tr v-for="source in selectedTopic.sources" :key="source.name"><td>{{ source.name }}</td><td>{{ source.count }}</td></tr></tbody></table><p v-else>来源明细依小样本规则隐藏。</p><a :href="methodLink">查看统计口径</a></div>
              <div class="card"><h2>工作参考</h2><p>{{ selectedTopic.work }}</p><a href="/staff/materials">查阅有效资料</a></div>
            </div>
            <div class="actions"><a class="button secondary" href="/staff/">返回议题看板</a><a class="button" :href="askUrl(selectedTopic.topic + '的统计口径是什么？')">用教师 Agent 查数据</a></div>
          </template>
          <p v-else role="status" class="card">该议题暂无可展示的数据。<a href="/staff/">返回议题看板</a></p>
        </section>

      </template>
    </main>
  </div>
</template>

<style scoped>
.staff-banner {
  position: sticky; top: 0; z-index: 20;
  min-height: 68px; padding-inline: clamp(18px, 2.3vw, 42px);
  background: #12243b; border-color: #2a4666;
}
.staff-banner .brand-mark { border: 1px solid #739cc480; color: #dcefff; background: #203c5c; }
.staff-banner .button { border-color: #7290ab; }
.staff-shell {
  --navy: #132740; --blue: #1d5593; --border: #dae3ec; --muted: #485e74;
  width: 100%; min-height: calc(100dvh - 68px); margin: 0; border: 0; border-radius: 0;
  box-shadow: none; background: #f3f6fa;
  grid-template-columns: clamp(196px, 15vw, 252px) minmax(0, 1fr);
}
.staff-sidebar {
  gap: 20px; align-self: stretch; background: #fff;
  border-radius: 0; padding: 25px 15px 20px;
}
.side-title { border: 0; margin: 0 4px; padding: 3px 8px 17px; border-bottom: 1px solid var(--border); }
.side-title strong { font-size: .97rem; letter-spacing: .045em; }
.side-title p { margin-top: 4px; font-size: .8rem; }
.staff-sidebar nav { gap: 5px; }
.staff-sidebar nav a { position: relative; padding-inline: 12px; min-height: 44px; white-space: nowrap; }
.staff-sidebar nav a[aria-current="page"] { background: #e8f0fa; color: #203f66; }
.staff-sidebar nav a[aria-current="page"]::before {
  content: ""; position: absolute; inset: 10px auto 10px 0; width: 3px; border-radius: 4px; background: #305d8d;
}
.workspace-clock { margin: auto 4px 0; padding: 12px 11px; border-top: 1px solid var(--border); color: #425b74; }
.clock-heading { display: flex; gap: 5px; align-items: center; font-size: .73rem; }
.clock-heading .ui-icon { width: 14px; height: 14px; }
.workspace-clock time { display: grid; gap: 2px; margin-top: 5px; }
.workspace-clock time strong { color: #193651; font-size: 1.3rem; letter-spacing: .035em; line-height: 1.2; font-variant-numeric: tabular-nums; }
.workspace-clock time span { font-size: .75rem; }
@media (max-width: 850px) { .workspace-clock { display: none; } }
.staff-content { padding: clamp(18px, 2.6vw, 42px); color: var(--navy); }
.staff-content > * + *, .staff-content section > * + * { margin-top: 18px; }
.page-heading {
  position: relative; isolation: isolate; overflow: hidden; border: 1px solid #d5e2f0; border-radius: 16px;
  padding: 15px clamp(16px, 1.7vw, 24px); background: linear-gradient(105deg, #fff 23%, #eef4fc 100%);
}
.page-heading::after {
  position: absolute; z-index: -1; content: ""; inset: 0 0 0 42%; pointer-events: none;
  background: repeating-radial-gradient(ellipse at 100% 130%, transparent 0 34px, #6d9ac62b 35px 36px, transparent 37px 59px);
  mask-image: linear-gradient(90deg, transparent, #000);
}
.page-heading .eyebrow { color: #365a81; letter-spacing: .14em; }
.page-heading h1 { margin: 4px 0 4px; font-size: clamp(1.45rem, 2.2vw, 2rem); line-height: 1.2; }
.page-heading > p:last-child { color: #455d78; }

.dashboard-heading {
  padding: 2px 0 13px; border: 0; border-bottom: 1px solid #d8e3ef; border-radius: 0; background: transparent;
}
.dashboard-heading::after { display: none; }
.dashboard-heading h1 { font-size: clamp(1.15rem, 1.75vw, 1.55rem); margin-block: 3px; }
.dashboard-heading .eyebrow { font-size: .66rem; letter-spacing: .09em; }
.dashboard-heading > p:last-child { font-size: .8rem; }
.dashboard-summary {
  margin: 0; border: 1px solid #d7e3ef; border-radius: 9px; background: #fff;
  display: flex; align-items: stretch; flex-wrap: wrap; gap: 0; padding: 0 12px;
}
.dashboard-summary > div { min-width: 0; padding: 10px 13px; border-right: 1px solid #e6edf5; }
.dashboard-summary dt { font-size: .7rem; color: #526982; }
.dashboard-summary dd { margin-top: 2px; font-size: .89rem; color: #193651; font-weight: 650; font-variant-numeric: tabular-nums; }
.dashboard-summary dd span { font-size: .74rem; font-weight: 400; }
.dashboard-summary .summary-link { border: 0; margin-left: auto; display: grid; align-items: center; }
.summary-link a, .focus-action { display: inline-flex; align-items: center; gap: 4px; font-size: .81rem; font-weight: 650; }
.summary-link .ui-icon, .focus-action .ui-icon { width: 13px; height: 13px; }
.staff-content .card { border-color: #dae4ef; border-radius: 11px; padding: clamp(13px, 1.35vw, 19px); }
.staff-content .card h2 { color: #182f4a; }
.staff-content :deep(.ask-welcome) { border-style: solid; background: #f9fbff; }
.staff-content :deep(.ask-form) { border-radius: 12px; }
.staff-content .dashboard-grid { align-items: start; gap: 12px; }
.staff-content .dashboard-feed :deep(.trend) { min-width: 0; overflow: hidden; }
.staff-content .trend-panel {
  border-color: #c3d5e8; border-top: 3px solid #2f6499;
  box-shadow: 0 5px 16px #182f4a0b;
}
.trend-panel .toolbar { align-items: start; margin-bottom: 2px; }
.staff-content .trend-panel h2 { font-size: 1.1rem; }
.trend-subtitle { color: #506a83; font-size: .74rem; }
.trend-panel select { font-size: .8rem; margin-left: auto; }
.dashboard-feed .card:not(.trend-panel) h2 { font-size: .95rem; }
.dashboard-feed th, .dashboard-feed td { padding: 7px 8px; font-size: .82rem; }
.empty-trend { position: relative; display: grid; place-items: center; min-height: 190px; isolation: isolate; margin-top: 6px; padding: 14px; }
.empty-trend-plot {
  position: absolute; inset: 8px 8px 10px; z-index: -1; border-left: 1px solid #dae4ef; border-bottom: 1px solid #dae4ef;
  background-image: linear-gradient(to bottom, #e9eff6 1px, transparent 1px);
  background-size: 100% 25%;
}
.empty-trend-label { text-align: center; padding: 8px 11px; border: 1px solid #e0e9f3; border-radius: 8px; background: #f9fbfe; }
.empty-trend-label .ui-icon { color: #557b9d; width: 17px; height: 17px; }
.empty-trend-label .empty { padding: 0; margin: 0; color: #4d657d; font-size: .8rem; }
.staff-content .topic-focus { background: #f8fbff; color: #1f3d59; border: 1px solid #d5e2f0; }
.topic-focus .focus-head { display: flex; align-items: center; justify-content: space-between; gap: 7px; color: #517398; }
.focus-head .ui-icon { width: 16px; height: 16px; }
.staff-content .topic-focus h2 { font-size: 1rem; }
.staff-content .topic-focus p { color: #4b627c; font-size: .82rem; }
.topic-focus .focus-facts { display: grid; grid-template-columns: 1fr; gap: 0; margin: 10px 0 0; }
.focus-facts > div { display: flex; flex-wrap: wrap; justify-content: space-between; gap: 3px 12px; padding: 6px 0; border-bottom: 1px solid #dfe9f4; }
.focus-facts dt, .focus-facts dd { color: #48627d; font-size: .78rem; }
.focus-facts dd { color: #203b56; font-weight: 600; }
.focus-work h3 { font-size: .81rem; margin-bottom: 4px; }
.focus-actions { display: grid; gap: 3px; }
.focus-actions .focus-action { min-height: 33px; justify-content: space-between; padding: 4px 8px; border-radius: 7px; background: #eaf2fb; }
.focus-actions .focus-action:hover { background: #dfebf8; }
@media (min-width: 851px) {
  .staff-content .dashboard-grid { grid-template-columns: minmax(0, 2.15fr) minmax(230px, 1fr); align-items: start; }
  .dashboard-feed { min-width: 0; }
  .staff-content .dashboard-grid .topic-focus { align-self: start; }
  .topic-focus .focus-actions { margin-top: 13px; }
}
@media (max-width: 850px) {
  .empty-trend { min-height: 150px; }
  .dashboard-summary { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); padding: 2px 7px; }
  .dashboard-summary > div { border: 0; padding: 6px 7px; }
  .dashboard-summary .summary-link { grid-column: 1 / -1; margin-left: 0; }
}
.staff-content th { background: #eff4f9; }
.staff-content table { line-height: 1.45; }
.staff-content tbody tr:hover { background: #f6f9fd; }
.staff-content .toolbar select, .staff-content .toolbar input { max-width: 100%; }
@media (max-width: 850px) {
  .staff-shell { grid-template-columns: minmax(0, 1fr); }
  .staff-sidebar { padding: 10px 12px; min-width: 0; }
  .side-title { display: none; }
  .staff-sidebar nav { display: flex; flex-wrap: wrap; gap: 4px; }
  .staff-sidebar nav a { padding: 8px; min-height: 42px; font-size: .83rem; }
  .staff-sidebar nav a[aria-current="page"]::before { inset: auto 9px 0; width: auto; height: 2px; }
  .staff-content { padding: 16px 14px 24px; }
}
@media (max-width: 520px) {
  .staff-banner { padding-inline: 12px; gap: 8px; }
  .staff-banner .wordmark { gap: 6px; }
  .staff-banner .button { padding-inline: 8px; font-size: .8rem; }
  .staff-banner .button + .button { margin-left: 0; }
}

/* Fill the workspace, not each individual content card. */
.document-grid, .report-grid { display: grid; gap: 14px; align-items: stretch; }
.report-grid { grid-template-columns: minmax(205px, 270px) minmax(0, 1fr); }
.document-grid { grid-template-columns: minmax(224px, 290px) minmax(0, 1fr); }
.document-grid > *, .report-grid > * { min-width: 0; min-height: 0; }
.report-method { font-size: .83rem; }
.report-method summary { cursor: pointer; color: #204b73; font-weight: 700; min-height: 25px; }
.report-method p { margin-block: 9px; }
.report-method .table-wrap { overflow: auto; }
.report-method table { min-width: 440px; }
@media (min-width: 851px) and (min-height: 620px) {
  .staff-viewport { height: calc(100dvh - 68px); }
  .staff-page-fill { display: flex; flex-direction: column; gap: 0; min-height: 0; padding-block: 23px; }
  .staff-page-fill > .page-heading, .staff-page-fill > .notice { flex: none; }
  .staff-page-fill > .teacher-chat, .staff-page-fill > .document-workspace, .staff-page-fill > .archive-workspace { flex: 1; min-height: 0; }
  .document-workspace { display: flex; flex-direction: column; }
  .document-grid { flex: 1; min-height: 0; }
  .document-index, .report-index { display: flex; flex-direction: column; }
  .document-index .document-list, .report-index ol { overflow: auto; overscroll-behavior-y: contain; }
  .staff-content .document-reader { min-height: 0; overflow: auto; overscroll-behavior-y: contain; }
  .archive-workspace { overflow-y: auto; overscroll-behavior-y: contain; padding: 1px 3px 2px 1px; }
}
.work-section-header { display: flex; align-items: baseline; justify-content: space-between; gap: 8px; }
.work-section-header span { flex: none; color: var(--muted); font-size: .76rem; }
.document-filters { display: grid; grid-template-columns: minmax(0,1fr); gap: 6px; margin-top: 12px; }
.document-filters input, .document-filters select { width: 100%; font-size: .84rem; }
.document-filter-row { display: grid; grid-template-columns: minmax(0, 1fr) auto; gap: 8px; }
.material-clear, .material-back { padding: 6px 8px; border: 0; border-radius: 6px; background: transparent; color: #275783; font-size: .81rem; }
.material-clear:disabled { opacity: .6; }
.material-clear:not(:disabled):hover, .material-back:hover { background: #eaf2fc; }
.document-list { margin: 10px 0 0; }
.material-state { display: grid; justify-items: start; gap: 6px; margin-top: 12px; padding: 11px; border-radius: 8px; background: #f3f7fc; font-size: .82rem; overflow-wrap: anywhere; }
.material-state p { margin: 0; }
.material-skeleton { display: grid; width: 100%; gap: 8px; margin-top: 4px; }
.material-skeleton i { height: 32px; border-radius: 6px; background: #e3ecf6; }
.document-list button[aria-pressed="true"] { box-shadow: inset 3px 0 #336a9f; }
.document-list, .report-index ol, .report-brief ul { padding: 0; list-style: none; }
.document-list li + li, .report-index li + li { margin-top: 4px; }
.document-list button, .report-index button {
  display: grid; gap: 2px; width: 100%; min-height: 48px; padding: 8px 9px; text-align: left;
  border: 1px solid transparent; border-radius: 7px; background: #f5f8fc; color: #233f5d;
  overflow-wrap: anywhere;
}
.document-list button:hover, .report-index button:hover { background: #eaf2fc; }
.document-list button[aria-pressed="true"], .report-index button[aria-pressed="true"] { border-color: #bdd3ec; background: #e8f1fb; }
.document-list strong, .report-index strong { font-size: .83rem; }
.document-list span, .report-index span { color: #536c87; font-size: .73rem; }
.staff-content .document-reader { padding: clamp(16px, 2.3vw, 32px); border-top: 2px solid #aec6df; min-height: 330px; }
.document-reader header { display: flex; align-items: start; flex-wrap: wrap; column-gap: 18px; row-gap: 6px; }
.reader-heading { flex: 1 1 15rem; min-width: 0; }
.document-reader header h2 { font-size: 1.125rem; font-weight: 680; line-height: 1.4; margin: 3px 0; overflow-wrap: anywhere; }
.reader-heading p { margin: 0; font-size: .81rem; }
.reader-heading p:not(.eyebrow), .reader-meta { color: #4a647f; font-size: .82rem; }
.reader-meta { display: flex; flex-wrap: wrap; gap: 5px 22px; margin: 12px 0; padding: 0; overflow-wrap: anywhere; }
.reader-meta div { display: flex; flex-wrap: wrap; gap: 2px 8px; }
.reader-meta dt { color: #52677e; }
.reader-meta dd { margin: 0; }
.reader-actions { display: flex; gap: 6px; flex-wrap: wrap; margin: 3px 0 0; }
.reader-actions .button { margin: 0; min-height: 34px; padding: 6px 10px; font-size: .8rem; }
.reader-copy { border-top: 1px solid #d9e5f1; padding: 16px 0 2px; }
.reader-copy h3 { display: flex; align-items: center; gap: 8px; font-size: .84rem; color: #315779; margin: 0 0 8px; }
.reader-copy h3::before { content: ''; width: 3px; height: 13px; border-radius: 2px; background: #3d76aa; }
.reader-body { max-width: 42em; margin: 0; color: #1a3047; font-size: clamp(1.0625rem, 1rem + .3vw, 1.1875rem); line-height: 1.85; overflow-wrap: anywhere; }
.material-back { display: none; }
.reader-empty { display: grid; justify-items: center; align-content: center; gap: 8px; color: #4f6880; }
.reader-empty .ui-icon { width: 26px; height: 26px; }
.document-index .work-section-header h2, .report-index .work-section-header h2 { font-size: .94rem; }

.topic-rank { width: 100%; margin-top: 16px; font-variant-numeric: tabular-nums; }
.topic-rank th:first-child { width: 39%; }
.topic-rank td:first-child a { font-weight: 700; }
.topic-rank td { vertical-align: middle; }
.rank-bar { display: inline-block; width: clamp(22px, 5vw, 70px); vertical-align: middle; height: 5px; overflow: hidden; background: #eaf1fa; border-radius: 20px; margin-inline-end: 6px; }
.rank-bar span { display: block; height: 100%; background: #4077ad; border-radius: 20px; }
.topic-rank .selected { background: #eef5fd; }

.archive-workspace { display: grid; align-content: start; gap: 14px; min-width: 0; grid-template-columns: minmax(0, 1fr); }
.staff-content .report-chart { border-top: 3px solid #305f96; padding: clamp(14px, 2vw, 25px); }
.report-chart-header { display: flex; justify-content: space-between; align-items: flex-end; flex-wrap: wrap; gap: 9px 18px; }
.report-chart-header .eyebrow { margin: 0 0 4px; }
.report-chart-header h2 { margin: 0; font-size: clamp(1.13rem, 1.5vw, 1.35rem); }
.report-filter { display: flex; align-items: center; gap: 6px; font-size: .81rem; color: #405f79; min-width: 0; }
.report-filter select { width: min(10rem, 47vw); font-size: .84rem; }
.report-chart .trend-subtitle { margin: 8px 0 0; font-size: .82rem; }
.report-chart :deep(.trend) { width: 100%; min-width: 0; overflow: hidden; height: clamp(185px, 28dvh, 285px); }
.report-chart :deep(.trend-periods) { gap: 7px; }
.report-chart :deep(.trend-periods > div) { display: grid; gap: 3px; padding: 8px 10px; background: #f4f7fb; }
.report-chart :deep(.trend-periods > div:last-child) { background: #e9f1fb; box-shadow: inset 0 2px #7ca4d0; }
.report-chart :deep(.trend-periods dd) { margin: 0; color: #213e5e; font-size: .9rem; overflow-wrap: anywhere; }
.report-chart :deep(.trend-periods dt) { font-size: .75rem; }
.report-state { min-height: 145px; display: grid; align-content: center; justify-items: start; gap: 7px; }
.report-index { align-self: start; }
.report-index ol, .report-brief ul { margin: 10px 0 0; }
.report-brief { scroll-margin-top: 80px; }
.report-brief header { display: flex; flex-wrap: wrap; align-items: baseline; justify-content: space-between; gap: 4px 12px; }
.report-brief header h2 { font-size: 1rem; margin: 0; }
.report-brief header p { color: #536c87; font-size: .81rem; margin: 0; }
.report-brief ul li { padding: 10px 0; border-top: 1px solid #dce7f1; }
.report-brief ul li h3 { font-size: .9rem; margin: 0; }
.report-brief ul li p { margin: 3px 0 0; color: #3c5873; overflow-wrap: anywhere; }
@media (max-width: 450px) {
  .report-chart :deep(.trend-periods > div) { padding: 6px 4px; }
  .report-chart :deep(.trend-periods dd) { font-size: .78rem; }
}
@media (max-width: 850px) {
  .document-grid, .report-grid { grid-template-columns: minmax(0,1fr); }
  .document-list, .report-index ol { max-height: 250px; overflow-y: auto; }
  .material-back { display: inline-block; margin-bottom: 6px; }
  .document-reader { scroll-margin-top: 80px; }
}
.teacher-account { position: relative; z-index: 3; margin-left: auto; }
.teacher-account summary { display: flex; align-items: center; gap: 7px; border-radius: 8px; min-height: 39px; padding: 4px 7px; color: #eaf4ff; cursor: pointer; list-style: none; }
.teacher-account summary::-webkit-details-marker { display: none; }
.teacher-account[open] summary, .teacher-account summary:hover { background: #254363; }
.account-name { max-width: 12ch; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; font-size: .84rem; }
.account-avatar { display: grid; place-items: center; width: 29px; height: 29px; border-radius: 50%; background: #cfe4fa; color: #1c3b5d; font-weight: 750; font-size: .78rem; flex: none; }
.account-panel { position: absolute; top: calc(100% + 7px); right: 0; width: min(263px, calc(100vw - 24px)); padding: 14px 16px; color: #18334f; background: #fff; border: 1px solid #d4e3f1; border-radius: 12px; box-shadow: 0 10px 35px #10243e30; }
.account-panel dl { grid-template-columns: 4em minmax(0,1fr); font-size: .8rem; overflow-wrap: anywhere; margin: 12px 0; }
.account-panel h2 { padding-top: 10px; border-top: 1px solid #e1eaf3; margin-bottom: 6px; font-size: .9rem; }
.account-panel p { color: #50677e; font-size: .79rem; }
.account-panel a { display: inline-block; margin-top: 5px; font-size: .79rem; }
.staff-banner .teacher-account ~ .button { margin-left: 0; }
@media (max-width: 420px) {
  .teacher-account summary { padding-inline: 4px; }
  .teacher-account .account-name { max-width: 7ch; }
  .teacher-account .account-chevron { display: none; }
  .teacher-account .account-panel { right: -55px; }
}
@media (max-width: 359px) { .teacher-account .account-avatar { display: none; } }

.material-tabs { display:flex; flex-wrap: wrap; gap:6px; margin:0 0 12px; flex:none; }
.material-tabs a { padding:8px 13px; border:1px solid #dae5f0; border-radius:7px; background:#fff; color:#334f69; font-size:.84rem; text-decoration:none; }
.material-tabs a[aria-current="page"] { color:#174879; background:#e7f0fb; border-color:#a7c3e0; font-weight:700; }
.staff-content .trend-panel { display:grid; gap:15px; min-height:clamp(385px,56dvh,520px); align-content:start; }
.board-title { display:flex; justify-content:space-between; align-items:center; flex-wrap:wrap; column-gap:16px; row-gap:8px; }
.board-title .eyebrow { margin:0; color:#496989; font-size:.69rem; }.board-title h2 { margin:.25rem 0 0; }
.board-select { display:flex; align-items:center; gap:6px; color:#405f7a; font-size:.76rem; }
.board-select select { margin:0; max-width:min(210px,52vw); }
.board-compare { margin:0; border:1px solid #dbe7f4; border-radius:9px; background:linear-gradient(120deg,#edf5fd,#f7faff); padding:clamp(11px,1.5vw,20px); }
.board-compare figcaption { display:flex; justify-content:space-between; align-items:baseline; flex-wrap:wrap; gap:3px 8px; margin-bottom:10px; color:#163963; }
.board-compare figcaption strong { font-size:1.18rem; }.board-compare figcaption span { color:#285681; font-size:.83rem; font-weight:650; }
.board-bar { display:grid; grid-template-columns:60px minmax(0,1fr) 3.4rem; align-items:center; gap:8px; margin:8px 0; color:#3c5877; font-size:.78rem; }
.board-bar strong { text-align:right; font-variant-numeric:tabular-nums; }
.board-track { min-width:0; height:15px; border-radius:4px; background:#e3edf8; overflow:hidden; }
.board-track i { display:block; height:100%; border-radius:4px; background:#91afd0; }
.is-current .board-track i { background:linear-gradient(90deg,#2a5e98,#407cb7); }.is-current strong { color:#174b7e; }
.board-compare p { font-size:.73rem; color:#486482; margin:6px 0 0; }.board-empty { min-height:134px; display:grid; place-content:center; color:#405f7a; }
.board-table-wrap { overflow-x:auto; min-width:0; }.board-table-wrap .topic-rank { margin-top:0; }
.board-table-wrap .topic-rank tbody th { background:none; }
.board-topic { padding:4px 2px; color:#214f7b; border:0; background:transparent; font-weight:700; text-align:left; }
.board-topic:hover { text-decoration:underline; }
.board-footer { display:flex; justify-content:space-between; gap:4px 10px; flex-wrap:wrap; border-top:1px solid #e5edf6; padding-top:8px; color:#4e657e; font-size:.76rem; }
@media (max-width:550px) {
  .staff-content .trend-panel { min-height:0; gap:10px; }
  .dashboard-feed th,.dashboard-feed td { padding:5px 3px; font-size:.72rem; }
  .rank-bar { display:none; }
}

/* Dashboard only: a strong comparison panel, compact context, and stable loading height. */
.staff-dashboard .dashboard-summary { display: grid; grid-template-columns: .9fr .95fr 1.55fr 1fr; padding: 0 8px; }
.staff-dashboard .dashboard-summary > div { display: grid; align-content: center; min-height: 68px; padding: 8px 12px; }
.staff-dashboard .dashboard-summary > div:last-child { border-right: 0; }
.staff-dashboard .summary-metric dd { font-size: clamp(1.18rem, 2vw, 1.56rem); line-height: 1.2; color: #184d7f; }
.staff-dashboard .summary-window dd { overflow-wrap: anywhere; }
.staff-dashboard .board-compare { background: linear-gradient(142deg,#e9f2fc,#f5f9fe 75%); }
.staff-dashboard .board-track { height: 18px; border-radius: 4px; }
.staff-dashboard .board-bar { grid-template-columns: 63px minmax(0,1fr) 3.1rem; }
.staff-dashboard .board-compare figcaption span { padding: 3px 7px; border-radius: 5px; background: #fff; border: 1px solid #d3e2f1; }
.staff-dashboard .board-table-caption { display: flex; align-items: baseline; justify-content: space-between; gap: 8px; margin: 1px 0 -7px; }
.board-table-caption h3 { color: #193e62; font-size: .94rem; margin: 0; }
.board-table-caption span { font-size: .73rem; color: #516a83; }
.staff-dashboard .topic-rank tr.selected { background: #edf5ff; }
.staff-dashboard .topic-rank tbody td { font-variant-numeric: tabular-nums; }
.staff-dashboard .selectable-topic { cursor: pointer; }
.staff-dashboard .selectable-topic:hover, .staff-dashboard .selectable-topic:focus-within { background: #e9f2fc; }
.staff-dashboard .selectable-topic.selected { background: #e0edfc; }
.selectable-topic .board-topic { cursor: pointer; min-height: 28px; }
.selectable-topic .board-topic:focus-visible { outline: 2px solid #28639d; outline-offset: 1px; border-radius: 4px; }
.topic-current { display: inline-block; padding: 2px 5px; margin-inline-start: 3px; border-radius: 5px; background: #ccdef4; color: #234f7c; font-size: .66rem; white-space: nowrap; }
.staff-dashboard .focus-work { border-left: 2px solid #a4bdd7; padding-inline-start: 9px; }
.staff-dashboard .focus-sources { margin-block: 10px; font-size: .78rem; color: #274f78; }
.focus-sources summary { cursor: pointer; font-weight: 650; }
.focus-sources ul { margin: 5px 0 0; padding: 0; list-style: none; }
.focus-sources li { display: flex; justify-content: space-between; gap: 8px; border-bottom: 1px solid #dfe9f4; padding-block: 4px; }
.staff-dashboard .dashboard-placeholder { color: #385773; margin-top: 12px; align-content: start; }
.dashboard-placeholder .board-retry { justify-self: start; }
.placeholder-summary i, .placeholder-chart i, .placeholder-rows i { display: block; background: #e4edf7; height: 9px; border-radius: 4px; }
.placeholder-summary i:first-child { width: 62%; margin-bottom: 7px; }
.placeholder-summary i:last-child { width: 78%; height: 13px; }
.placeholder-chart { min-height: 135px; padding: 24px 12%; background: #f3f8fe; border-radius: 8px; }
.placeholder-chart i { width: 67%; height: 14px; margin: 12px 0; }
.placeholder-chart i + i { width: 85%; }
.placeholder-rows i { height: 24px; margin-block: 8px; }
@media (max-width: 850px) {
  .staff-dashboard .dashboard-summary { grid-template-columns: repeat(2, minmax(0, 1fr)); }
  .staff-dashboard .dashboard-summary > div { min-height: 47px; }
}
@media (max-width: 420px) {
  .staff-dashboard .board-select { width: 100%; }
  .staff-dashboard .board-select select { flex: 1; max-width: none; min-width: 0; }
}
@media (min-width: 851px) and (min-height: 620px) {
  .staff-shell:not(.staff-viewport) .staff-sidebar {
    position: sticky; top: 68px; align-self: start; max-height: calc(100dvh - 68px);
    overflow-y: auto; scrollbar-width: thin;
  }
}
</style>
