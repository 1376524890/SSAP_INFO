<script setup lang="ts">
import AnswerText from './AnswerText.vue'
import { computed, defineAsyncComponent, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import TaskQueue from './TaskQueue.vue'
import TeacherAsk from './TeacherAsk.vue'
import MaterialCatalog from './MaterialCatalog.vue'
import { type LiveResponse, type WallPeriod } from './campus-wall-types'
import Icon from './Icon.vue'
import { api, route, type Insights, type Material, type Profile, type Topic } from './api'

const Trend = defineAsyncComponent(() => import('./Trend.vue'))
const MaterialReview = defineAsyncComponent(() => import('./MaterialReview.vue'))
const Unplaced = defineAsyncComponent(() => import('./Unplaced.vue'))
const CampusWallDashboard = defineAsyncComponent(() => import('./CampusWallDashboard.vue'))
const MaterialSubmit = defineAsyncComponent(() => import('./MaterialSubmit.vue'))

const props = defineProps<{profile: Profile}>()
const emit = defineEmits<{logout: []; switchSpace: [role: Profile['role']]}>()

const account = ref<HTMLDetailsElement>()
function closeAccount(restoreFocus = false) {
  if (!account.value?.open) return
  account.value.open = false
  if (restoreFocus) account.value.querySelector('summary')?.focus()
}
function switchToStudent() {
  closeAccount(true)
  emit('switchSpace', 'student')
}
function logout() {
  closeAccount(true)
  emit('logout')
}
function dismissAccount(event: PointerEvent) {
  if (event.target instanceof Node && !account.value?.contains(event.target)) closeAccount()
}
const wallClock = ref(new Date())
const clockZone = {timeZone: 'Asia/Shanghai'}
const beijingTime = new Intl.DateTimeFormat('zh-CN', {...clockZone, hour: '2-digit', minute: '2-digit', hourCycle: 'h23'})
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

const current = ref(new URL(location.href))
const path = computed(() => current.value.pathname)
const params = computed(() => current.value.searchParams)
const board = ref<WallPeriod>(params.value.get('board') === 'week' ? 'week' : 'today')
const boardLabel = computed(() => board.value === 'week' ? '校友圈本周榜' : '校友圈今日榜')
const boardUrl = computed(() => route('/staff/', {board: board.value}))
const menu = [
  {path: '/staff/', title: '议题看板', short: '看板', icon: 'topics', detail: '快速查看榜单议题分布与需要跟进的事项。'},
  {path: '/staff/ask', title: '教师问答', short: '问答', icon: 'ask', detail: '查询本院聚合数据、现行政策与岗位授权资料。'},
  {path: '/staff/materials', title: '工作资料库', short: '资料库', icon: 'guide', detail: '按标题、发布部门或主题查找当前岗位可见资料。'},
  {path: '/staff/reports', title: '周报与趋势', short: '周报', icon: 'calendar', detail: '在同一口径下比较近期变化，并回看各周简报。'},
]
const page = computed(() => menu.find(item => item.path === path.value))
const methodLink = '/staff/reports?view=method#statistical-method'
const isDashboard = computed(() => path.value === '/staff/')
const reportsPage = computed(() => path.value === '/staff/reports')
const askPage = computed(() => path.value === '/staff/ask')
const catalogPage = computed(() => path.value === '/staff/materials' && params.value.get('view') === 'catalog')
const reviewPage = computed(() => path.value === '/staff/materials' && params.value.get('view') === 'review')
const uploadPage = computed(() => path.value === '/staff/materials' && params.value.get('view') === 'submit')
const unplacedPage = computed(() => path.value === '/staff/materials' && params.value.get('view') === 'unplaced')
const libraryPage = computed(() => path.value === '/staff/materials' && !catalogPage.value && !reviewPage.value && !uploadPage.value && !unplacedPage.value)
// Pages that fill the viewport and scroll inside their own panes instead of the document.
const desktopWorkspace = computed(() => askPage.value || libraryPage.value || reviewPage.value || unplacedPage.value)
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
const trendView = ref('topics')
const wall = ref<LiveResponse>()
const snapshot = computed(() => wall.value?.data)
const localTime = (value: string) => new Date(value).toLocaleString('zh-CN', {...clockZone, hour12: false})
const activeReport = computed(() => {
  if (reportsPage.value) return insights.value?.reports[period.value]
  const data = snapshot.value
  if (!data) return
  const topics = data.composition.map(({label, count}) => {
    const prior = data.previousCounts[label]
    return {topic: label, count, change: prior == null ? null : count - prior, unanswered: null,
      work: data.analysisByTopic[label], sources: [{name: data.detail.boardLabel, count}]}
  })
  return {start: data.observedAt, end: data.observedAt, topics, total: topics.reduce((sum, item) => sum + item.count, 0)}
})
const selectedTopic = computed(() => activeReport.value?.topics.find(topic => topic.topic === params.value.get('name')))
const categories = [...(props.profile.insights ? ['校园墙明细'] : []), '政策', '办事指引', '工作资料', '活动', '官方入口', '就业实习', '新闻', '学工数据', '通用知识', '学生信息', '校园热点']
const matches = computed(() => (library.value ?? []).filter(item => (category.value === '校园墙明细'
  ? item.wall_observation_id != null
  : (!category.value || category.value === item.category) && (item.wall_observation_id == null || !!filter.value.trim()))
  && [item.title, item.publisher, ...item.keywords, ...(item.wall_observation_id ? [item.body] : [])].some(value => value.toLowerCase().includes(filter.value.trim().toLowerCase()))))
const reader = ref<HTMLElement>()
// On a desktop the list and the reader are two scroll areas side by side. Picking another document
// from the list must open it at its top, not wherever the previous one was left; the list keeps its
// own scroll position. On a phone the page scrolls and selectMaterial() moves focus to the heading.
watch(selectedDocument, async () => {
  if (window.matchMedia('(max-width: 850px)').matches) return
  await nextTick()
  reader.value?.scrollTo({top: 0})
})
const selected = computed(() => matches.value.find(item => item.document === selectedDocument.value) ?? matches.value[0])
const pageSize = 40
const visibleLimit = ref(pageSize)
watch([filter, category], () => {
  visibleLimit.value = pageSize
  materialRows.value?.closest('.document-index')?.scrollTo({top: 0})
  materialRows.value?.scrollTo({top: 0})
})
const visibleMaterials = computed(() => matches.value.slice(0, visibleLimit.value))
async function showMoreMaterials(event: MouseEvent) {
  const start = visibleLimit.value
  visibleLimit.value += pageSize
  await nextTick()
  // Keep keyboard users at the newly loaded results, not at the end of the enlarged list.
  if (event.detail === 0 || visibleLimit.value >= matches.value.length)
    materialRows.value?.children[start]?.querySelector('button')?.focus()
}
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
const askUrl = (q: string) => route('/staff/ask', {q})

let request: AbortController | undefined
onBeforeUnmount(() => request?.abort())
async function loadDashboard() {
  request?.abort()
  if (!props.profile.insights) return
  const controller = new AbortController()
  request = controller
  const options = {signal: controller.signal}
  boardLoading.value = true
  error.value = ''
  wall.value = undefined
  try {
    if (reportsPage.value) {
      const result = await api<Insights>('/api/staff/insights', options)
      if (!controller.signal.aborted) insights.value = result
    } else {
      const result = await api<LiveResponse>('/api/staff/campus-wall/dashboard?board=' + board.value, options)
      if (controller.signal.aborted) return
      wall.value = result
    }
  }
  catch (failure) {
    if (!controller.signal.aborted) error.value = (failure as Error).message
  }
  finally { if (!controller.signal.aborted) boardLoading.value = false }
}

async function loadLibrary() {
  if (libraryLoading.value) return
  libraryLoading.value = true
  libraryError.value = ''
  try { library.value = await api<Material[]>('/api/staff/materials') }
  catch (failure) { libraryError.value = (failure as Error).message || '暂时无法读取资料。' }
  finally { libraryLoading.value = false }
}

watch([current, insights], () => {
  if (reportsPage.value && params.value.get('view') === 'method' && insights.value) {
    document.getElementById('statistical-method')?.scrollIntoView({block: 'nearest'})
  }
}, {flush: 'post'})

// Keep the shell and session mounted for internal links. Native link gestures
// (new tabs, downloads and external resources) stay with the browser.
function syncLocation() {
  closeAccount()
  current.value = new URL(location.href)
}
function navigate(event: MouseEvent) {
  if (event.defaultPrevented || event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return
  const link = event.target instanceof Element && event.target.closest('a[href]')
  if (!(link instanceof HTMLAnchorElement) || link.target || link.hasAttribute('download')) return
  const url = new URL(link.href)
  if (url.origin !== location.origin || !['/staff/', '/staff/topic', '/staff/materials', '/staff/reports', '/staff/ask'].includes(url.pathname)) return
  event.preventDefault()
  if (link.closest('.staff-navigation') && link.getAttribute('aria-current') && path.value === '/staff/materials') return
  if (url.href === location.href) return
  history.pushState(null, '', url)
  syncLocation()
  window.scrollTo({top: 0, behavior: 'instant'})
}
onMounted(() => window.addEventListener('popstate', syncLocation))
onBeforeUnmount(() => window.removeEventListener('popstate', syncLocation))

watch(current, () => {
  document.title = (path.value === '/staff/topic' ? '专题研判详情' : page.value?.title || '教师工作台') + ' · 智慧学工'
  request?.abort()
  boardLoading.value = false
  period.value = 0
  board.value = params.value.get('board') === 'week' ? 'week' : 'today'
  if (libraryPage.value) void loadLibrary()
  if (path.value === '/staff/topic') void loadDashboard()
  if (reportsPage.value) void loadDashboard()
}, {immediate: true})
</script>

<template>
  <header class="staff-banner" @click="navigate">
    <a href="/staff/" class="wordmark"><span class="brand-mark" aria-hidden="true"></span>智慧学工</a>
    <nav class="staff-navigation" aria-label="教师工作台导航">
      <a v-for="item in menu" :key="item.path" :href="item.path === '/staff/' ? boardUrl : item.path" :aria-label="item.title"
        :aria-current="(path === item.path || path === '/staff/topic' && item.path === '/staff/') ? 'page' : undefined">
        <Icon :name="item.icon" /><span class="navigation-title">{{ item.title }}</span><span class="navigation-short">{{ item.short }}</span>
      </a>
    </nav>
    <details ref="account" class="teacher-account" @keydown.esc.stop="closeAccount(true)">
      <summary aria-label="账号设置" aria-controls="teacher-account-panel" :title="profile.login">
        <span class="account-avatar" aria-hidden="true">{{ profile.login.slice(0, 1).toUpperCase() }}</span>
        <span class="account-name">{{ profile.login }}</span><span class="account-chevron" aria-hidden="true">⌄</span>
      </summary>
      <section id="teacher-account-panel" class="account-panel" aria-label="教师账号信息">
        <strong>账号信息</strong>
        <dl><dt>用户名</dt><dd>{{ profile.login }}</dd><dt>身份</dt><dd>教师</dd><dt>院系</dt><dd>{{ profile.department || '未设置' }}</dd><dt>岗位</dt><dd>{{ profile.position || '未设置' }}</dd></dl>
        <h2>访问权限</h2>
        <p>{{ profile.insights ? '可查看本院聚合数据' : '研判数据待授权' }}</p>
        <a v-if="profile.insights" :href="methodLink">查看数据口径与授权范围</a>
        <div class="account-actions">
          <button v-if="profile.available_roles?.includes('student')" type="button" class="link-button" @click="switchToStudent">切换为学生</button>
          <a class="link-button" href="/profile">个人信息</a>
          <button type="button" class="link-button" @click="logout">退出登录</button>
        </div>
      </section>
    </details>
  </header>
  <div class="staff-shell" @click="navigate" :class="{'overview': isDashboard, 'staff-viewport': desktopWorkspace}">
    <main class="staff-content" :class="{'staff-page-fill': desktopWorkspace}">
      <header class="page-heading dashboard-heading">
        <img v-if="isDashboard" src="./folio.webp" class="overview-art" alt="" aria-hidden="true">
        <div>
          <p v-if="isDashboard" class="page-scope">教师工作台 <span aria-hidden="true">/</span> 全校 · {{ boardLabel }}</p>
          <h1>{{ path === '/staff/topic' ? '专题研判详情' : page?.title }}</h1>
          <p v-if="!isDashboard && !askPage && path !== '/staff/materials'" class="page-description">{{ page?.detail || '查看议题证据、统计范围与工作参考。' }}</p>
        </div>
        <div v-if="isDashboard" class="page-meta">
          <span class="workspace-clock"><time :datetime="wallClock.toISOString()">{{ beijingTime.format(wallClock) }}</time><span>北京时间</span></span>
        </div>
      </header>
      <p v-if="error && path === '/staff/topic'" role="alert" class="notice">{{ error }}</p>
      <KeepAlive :max="2">
        <TeacherAsk v-if="askPage" :key="current.search" :profile="profile" />
      </KeepAlive>
        <nav v-if="path === '/staff/materials'" class="material-tabs" aria-label="工作资料库视图">
          <a href="/staff/materials" :aria-current="!reviewPage && !uploadPage && !catalogPage ? 'page' : undefined">已发布资料</a>
          <a href="/staff/materials?view=catalog" :aria-current="catalogPage ? 'page' : undefined">共享原件与版本索引</a>
          <a href="/staff/materials?view=review" :aria-current="reviewPage ? 'page' : undefined">待审核</a>
          <a href="/staff/materials?view=unplaced" :aria-current="unplacedPage ? 'page' : undefined">待归置</a>
          <a href="/staff/materials?view=submit" :aria-current="uploadPage ? 'page' : undefined">提交资料</a>
        </nav>
      <KeepAlive>
        <section v-if="uploadPage">
          <MaterialSubmit :can-import-tables="profile.insights" />
          <TaskQueue teacher />
        </section>
      </KeepAlive>
      <CampusWallDashboard @board="board = $event" v-if="isDashboard" :key="current.search" :authorized="profile.insights" />
      <section v-else-if="path === '/staff/materials'" class="document-workspace">
        <MaterialCatalog v-if="catalogPage" />
        <MaterialReview :key="current.search" v-else-if="reviewPage" />
        <Unplaced :key="current.search" v-else-if="unplacedPage" />
        <div v-else-if="!uploadPage" class="document-grid" :class="{'library-blank': !selected}">
          <section class="card document-index" aria-labelledby="document-index-title" :aria-busy="libraryLoading">
            <div class="work-section-header"><h2 id="document-index-title">资料检索结果</h2>
              <span v-if="library" role="status">{{ matches.length }} 份</span>
            </div>
            <div v-if="library?.length || filter || category" class="document-filters">
              <label class="sr-only" for="material-search">搜索工作资料</label>
              <input id="material-search" ref="materialSearch" v-model="filter" type="search" placeholder="搜索标题、部门或关键词">
              <label class="sr-only" for="material-category">资料类型</label>
              <div class="document-filter-row">
                <select id="material-category" v-model="category"><option value="">常规资料</option><option v-for="name in categories" :key="name">{{ name }}</option></select>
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
            <template v-else-if="matches.length">
            <ul ref="materialRows" class="document-list">
              <li v-for="item in visibleMaterials" :key="item.document">
                <button type="button" :aria-pressed="selected?.document === item.document" @click="selectMaterial(item.document)">
                  <strong>{{ item.title }}</strong>
                  <span>{{ item.category }} · {{ item.publisher }}</span>
                </button>
              </li>
            </ul>
            <div v-if="matches.length > pageSize" class="library-page-controls">
              <span role="status">显示 {{ visibleMaterials.length }} / {{ matches.length }} 份</span>
              <button v-if="visibleLimit < matches.length" type="button" class="button secondary" @click="showMoreMaterials">加载更多资料</button>
            </div>
            </template>
            <div v-else-if="library" class="material-state" role="status">
              <strong>{{ library.length ? '没有匹配的资料' : '当前暂无已发布资料' }}</strong>
              <p>{{ library.length ? '可更换关键词或选择校园墙明细。' : '审核通过的资料会显示在这里。' }}</p>
              <a v-if="!library.length" class="button" href="/staff/materials?view=submit">提交第一份资料</a>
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
                <a v-if="selected.category !== '官方入口'" class="button secondary" :href="route('/staff/ask', {document: selected.document, q: '请说明《' + selected.title + '》的适用范围'})">带入教师问答</a>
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
        </div>
      </section>
      <p v-else-if="!askPage && !profile.insights" role="status" class="card">当前账号未获本院研判数据授权。</p>
      <section v-else-if="reportsPage" class="archive-workspace" aria-label="周报与趋势内容">
        <section class="card report-chart" aria-labelledby="report-chart-title" :aria-busy="boardLoading">
          <header class="report-chart-header">
            <div><h2 id="report-chart-title">最近四个统计周</h2></div>
            <label v-if="topicOptions.length" class="report-filter" for="weekly-topic">
              <span>趋势议题</span><select id="weekly-topic" v-model="trendView"><option value="topics">按议题对比</option><option value="total">全部议题合计</option><option v-for="name in topicOptions" :key="name" :value="'topic:' + name">{{ name }}</option></select>
            </label>
          </header>
          <template v-if="error">
            <div class="report-state" role="alert"><p>周报暂未加载：{{ error }}</p>
              <button type="button" class="button secondary" @click="loadDashboard">重新加载</button>
            </div>
          </template>
          <template v-else-if="!insights">
            <div class="empty-trend"><div class="empty-trend-plot" aria-hidden="true"></div><p class="empty-trend-label" role="status">正在加载周报与趋势…</p></div>
          </template>
          <template v-else>
            <p v-if="topicOptions.length" class="trend-subtitle">单位：事件。未达到门槛的周期留空，不当作零；本周为截至统计日的累计。</p>
            <Trend v-if="trendSeries.some(item => item.values.some(value => value !== null))" :key="trendView" :labels="labels" :series="trendSeries" />
            <div v-else class="empty-trend"><div class="empty-trend-plot" aria-hidden="true"></div><p class="empty-trend-label" role="status">{{ chartReports.length ? '近四周暂无达到展示门槛的议题。' : '当前没有可显示的统计周期。' }}</p></div>
          </template>
        </section>
        <div v-if="activeReport && insights && topicOptions.length" class="report-grid">
          <aside class="card report-index" aria-labelledby="report-index-title">
            <div class="work-section-header"><h2 id="report-index-title">简报存档</h2><span>{{ insights.reports.length }} 期</span></div>
            <ol><li v-for="(report, index) in insights.reports" :key="report.start">
              <button type="button" :aria-pressed="index === period" @click="selectReport(index)">
                <strong>{{ index === 0 ? '本周研判简报' : '历史简报' }}</strong>
                <span>{{ timeRange(report) }}</span>
              </button>
            </li></ol>
          </aside>
          <article ref="reportBrief" class="card report-brief" aria-labelledby="report-brief-title" aria-live="polite">
            <header><h2 id="report-brief-title" tabindex="-1">{{ period === 0 ? '本周工作参考' : '历史工作参考' }}</h2><p>{{ timeRange(activeReport) }}</p></header>
            <ul v-if="activeReport.topics.length"><li v-for="topic in activeReport.topics" :key="topic.topic"><h3>{{ topic.topic }}</h3><AnswerText :text="topic.work" /></li></ul>
            <p v-else>该统计窗口暂无达到展示门槛的议题。</p>
          </article>
        </div>
        <details v-if="insights" id="statistical-method" class="card report-method" :open="params.get('view') === 'method'">
          <summary>统计口径与来源</summary>
          <p>按来源去重，按事件计数（不等于人数）。至少 {{ insights.threshold }} 个合格事件才单独展示。对照周采用相同星期范围，来源覆盖变化时不显示环比。</p>
          <div class="table-wrap"><table><thead><tr><th scope="col">来源类型</th><th scope="col">数据用途</th><th scope="col">计数方式</th></tr></thead><tbody><tr v-for="row in insights.definitions" :key="row[0]"><th scope="row">{{ row[0] }}</th><td v-for="(cell, i) in row.slice(1)" :key="i">{{ cell }}</td></tr></tbody></table></div>
        </details>
      </section>
      <p v-else-if="path === '/staff/topic' && !activeReport && !error" role="status">{{ boardLoading ? '正在加载研判数据' : '暂无已发布的观测' }}</p>
      <template v-else-if="!askPage && activeReport && snapshot">
        <section v-if="path === '/staff/topic'">
          <template v-if="selectedTopic">
            <div class="toolbar"><h2>{{ selectedTopic.topic }}</h2><span class="chip compact">{{ boardLabel + ' · ' + localTime(snapshot.observedAt) }}</span></div>
            <div class="two-columns wide-left">
              <div class="card"><h2>本次观察</h2><p>共 {{ selectedTopic.count }} 条帖子。较上次可比观测变化：{{ formatChange(selectedTopic) }}。</p></div>
              <div class="card"><h2>统计范围</h2><p>{{ snapshot.scope }} ／ 按帖子计数</p><p>分母：本期纳入展示的 {{ activeReport.total }} 条帖子。</p></div>
              <div class="card"><h2>来源及证据</h2><table v-if="selectedTopic.sources.length"><thead><tr><th>来源</th><th>帖子数</th></tr></thead><tbody><tr v-for="source in selectedTopic.sources" :key="source.name"><td>{{ source.name }}</td><td>{{ source.count }}</td></tr></tbody></table><p v-else>来源明细依小样本规则隐藏。</p><a :href="boardUrl">查看观测依据</a></div>
              <div class="card"><h2>工作参考</h2><AnswerText :text="selectedTopic.work" /><a href="/staff/materials">查阅有效资料</a></div>
            </div>
            <div class="actions"><a class="button secondary" :href="boardUrl">返回议题看板</a><a class="button" :href="askUrl(boardLabel + selectedTopic.topic + '有哪些具体帖子？')">查询榜单帖子</a></div>
          </template>
          <p v-else role="status" class="card">该议题暂无可展示的数据。<a :href="boardUrl">返回议题看板</a></p>
        </section>

      </template>
    </main>
  </div>
</template>

<style scoped src="./staff-workspace.css"></style>
