<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import Ask from './Ask.vue'
import Trend from './Trend.vue'
import Icon from './Icon.vue'
import { api, params, route, type Insights, type Material, type Profile, type Topic } from './api'

const props = defineProps<{profile: Profile}>()
defineEmits<{logout: []}>()

const account = ref<HTMLDetailsElement>()
function closeAccount(restoreFocus = false) {
  if (!account.value?.open) return
  account.value.open = false
  if (restoreFocus) account.value.querySelector('summary')?.focus()
}
function dismissAccount(event: PointerEvent) {
  if (event.target instanceof Node && !account.value?.contains(event.target)) closeAccount()
}
onMounted(() => document.addEventListener('pointerdown', dismissAccount))
onBeforeUnmount(() => document.removeEventListener('pointerdown', dismissAccount))

const path = location.pathname
const menu = [
  {path: '/staff/', title: '议题看板', icon: 'topics', detail: '从已授权的问答统计和匿名来源中查看本院共性议题。'},
  {path: '/staff/ask', title: '教师 Agent 问答', icon: 'ask', detail: '查询本院聚合数据、现行政策与岗位授权资料。'},
  {path: '/staff/materials', title: '工作资料库', icon: 'guide', detail: '按标题、发布部门或主题查找当前岗位可见资料。'},
  {path: '/staff/reports', title: '周报与趋势', icon: 'trend', detail: '按周核对议题变化，查看历史简报和工作参考。'},
  {path: '/staff/definitions', title: '数据口径与来源', icon: 'info', detail: '核对统计单位、来源覆盖与当前账号的访问范围。'},
]
const page = menu.find(item => item.path === path)
const insights = ref<Insights>()
const library = ref<Material[]>()
const error = ref('')
const filter = ref('')
const category = ref('')
const selectedDocument = ref('')
const period = ref(0)
const topicFilter = ref('')
const activeReport = computed(() => insights.value?.reports[period.value])
const selectedTopic = computed(() => activeReport.value?.topics.find(topic => topic.topic === params.get('name')))
const preview = computed(() => topicFilter.value
  ? activeReport.value?.topics.find(topic => topic.topic === topicFilter.value)
  : activeReport.value?.topics[0])
const categories = ['政策', '办事指引', '工作资料', '活动', '官方入口']
const matches = computed(() => (library.value ?? []).filter(item => (!category.value || category.value === item.category)
  && [item.title, item.publisher, ...item.keywords].some(value => value.toLowerCase().includes(filter.value.trim().toLowerCase()))))
const selected = computed(() => matches.value.find(item => item.document === selectedDocument.value) ?? matches.value[0])
const timeRange = (report: {start: string; end: string}) => report.start + ' 至 ' + report.end
const formatChange = (topic: Topic) => topic.change === null ? '暂无可比数据' : topic.change > 0 ? '+' + topic.change : String(topic.change)
const chartReports = computed(() => [...(insights.value?.reports ?? [])].reverse())
const labels = computed(() => chartReports.value.map(report => report.start.slice(5)))
const values = computed(() => chartReports.value.map(report =>
  topicFilter.value ? report.topics.find(topic => topic.topic === topicFilter.value)?.count ?? null : report.total || null))
const topicOptions = computed(() => [...new Set(insights.value?.reports.flatMap(report => report.topics.map(topic => topic.topic)))])
const detailUrl = (name: string) => route('/staff/topic', {name})
const askUrl = (q: string) => route('/staff/ask', {q})

onMounted(async () => {
  try {
    if (path === '/staff/materials') library.value = await api<Material[]>('/api/staff/materials')
    if (props.profile.insights && !['/staff/materials', '/staff/ask'].includes(path)) {
      insights.value = await api<Insights>('/api/staff/insights')
    }
  } catch (failure) {
    error.value = (failure as Error).message
  }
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
        <a v-if="profile.insights" href="/staff/definitions">查看数据口径与授权范围</a>
      </section>
    </details>
    <button type="button" class="button secondary" @click="$emit('logout')">退出登录</button>
  </header>
  <div class="staff-shell">
    <aside class="staff-sidebar">
      <div class="side-title"><strong>教师工作台</strong><p>{{ profile.department || '部门待授权' }}</p></div>
      <nav aria-label="教师工作台导航">
        <a v-for="item in menu" :key="item.path" :href="item.path"
          :aria-current="path === item.path || path === '/staff/topic' && item.path === '/staff/' ? 'page' : undefined"><Icon :name="item.icon" />{{ item.title }}</a>
      </nav>
      <div class="scope-box"><strong>{{ profile.position || '教师' }}</strong><p>{{ profile.department || '部门待授权' }}</p><p>{{ profile.insights ? '可查看本院聚合数据' : '研判数据待授权' }}</p></div>
    </aside>
    <main class="staff-content">
      <div class="page-heading"><p class="eyebrow">教师工作台 / 工作空间</p>
        <h1>{{ path === '/staff/topic' ? '专题研判详情' : page?.title }}</h1>
        <p>{{ page?.detail || '查看议题证据、统计范围与工作参考。' }}</p>
      </div>
      <p v-if="error" role="alert" class="notice">{{ error }}</p>
      <section v-if="path === '/staff/ask'">
        <div class="two-columns wide-left"><Ask :student="false" /><aside class="card">
          <h2>当前可查范围</h2>
          <p>{{ profile.insights ? profile.department + '聚合数据与数据口径' : '研判数据待授权' }}</p>
          <p>当前岗位可见的有效政策、工作材料和公开通知。</p>
          <a href="/staff/materials">打开工作资料库</a>
        </aside></div>
      </section>
      <section v-else-if="path === '/staff/materials'">
        <div class="toolbar">
          <label class="sr-only" for="material-search">搜索工作资料</label>
          <input id="material-search" v-model="filter" placeholder="搜索标题、部门或专题关键词">
          <label class="sr-only" for="material-category">资料类型</label>
          <select id="material-category" v-model="category"><option value="">全部类型</option><option v-for="name in categories" :key="name">{{ name }}</option></select>
          <span class="chip compact">现行有效</span><span class="chip compact">岗位可见</span>
        </div>
        <div class="two-columns wide-left">
          <div class="card">
            <h2>资料检索结果</h2>
            <table v-if="matches.length"><thead><tr><th>资料</th><th>发布单位</th><th>版本</th></tr></thead><tbody>
              <tr v-for="item in matches" :key="item.document" :class="{selected: selected?.document === item.document}"><td><button type="button" class="link-button" @click="selectedDocument = item.document">{{ item.title }}</button></td><td>{{ item.publisher }}</td><td>{{ item.version }}</td></tr>
            </tbody></table>
            <p v-else-if="library" role="status">暂无符合条件的已发布资料。</p>
            <p v-else-if="!error" role="status">正在加载工作资料</p>
          </div>
          <article v-if="selected" class="card"><h2>{{ selected.title }}</h2>
            <dl><dt>来源</dt><dd>{{ selected.source }}</dd><dt>发布单位</dt><dd>{{ selected.publisher }}</dd><dt>适用范围</dt><dd>{{ selected.audience }}</dd><dt>有效期</dt><dd>{{ selected.effective_on }} 至 {{ selected.expires_on || '以原文为准' }}</dd></dl>
            <p class="preserve">{{ selected.body }}</p>
            <div class="actions"><a class="button secondary" :href="selected.citation_url || selected.original_url" target="_blank" rel="noopener noreferrer">打开原文 ↗</a>
              <a v-if="selected.category !== '官方入口'" class="button" :href="route('/staff/ask', {document: selected.document, q: '请说明《' + selected.title + '》的适用范围'})">带入教师 Agent</a></div>
          </article>
        </div>
      </section>
      <p v-else-if="!profile.insights" role="status" class="card">当前账号未获本院研判数据授权。</p>
      <p v-else-if="!activeReport && !error" role="status">正在加载研判数据</p>
      <template v-else-if="activeReport && insights">
        <section v-if="path === '/staff/'" class="staff-dashboard">
          <div class="toolbar dashboard-scope"><span class="dashboard-caption">本周概览</span><span class="chip compact">统计范围 · {{ profile.department }}</span><span class="chip compact">{{ timeRange(activeReport) }}</span><a href="/staff/reports">周报与趋势 <Icon name="arrow" /></a></div>
          <div class="metrics">
            <div class="card metric-card"><span>纳入展示的事件</span><Icon name="trend" /><strong>{{ activeReport.total }}</strong></div>
            <div class="card metric-card"><span>达到门槛的议题</span><Icon name="topics" /><strong>{{ activeReport.topics.length }}</strong></div>

          </div>
          <div class="two-columns wide-left dashboard-grid">
            <div class="column dashboard-feed" tabindex="0" role="region" aria-label="议题趋势与重点议题">
              <div class="card trend-panel"><div class="toolbar"><h2>议题趋势</h2><label class="sr-only" for="dashboard-topic">选择图表议题</label><select id="dashboard-topic" v-model="topicFilter"><option value="">全部议题</option><option v-for="name in topicOptions" :key="name">{{ name }}</option></select></div>
                <Trend v-if="values.some(value => value !== null)" :labels="labels" :values="values" />
                <div v-else class="empty-trend">
                  <div class="empty-trend-plot" aria-hidden="true"></div>
                  <div class="empty-trend-label"><Icon name="trend" /><p class="empty">暂无达到展示门槛的趋势数据。</p></div>
                </div>
                <p class="muted chart-note">按事件计数 · <a href="/staff/definitions">查看统计口径</a></p>
              </div>
              <div class="card"><h2>重点议题</h2>
                <table v-if="activeReport.topics.length"><thead><tr><th>议题</th><th>事件数</th><th>较上周</th></tr></thead><tbody><tr v-for="topic in activeReport.topics" :key="topic.topic"><td><a :href="detailUrl(topic.topic)">{{ topic.topic }}</a></td><td>{{ topic.count }}</td><td>{{ formatChange(topic) }}</td></tr></tbody></table>
                <p v-else role="status">本周暂无达到展示门槛的议题。</p>
              </div>
            </div>
            <aside class="card subtle topic-focus"><p class="eyebrow">议题观察</p><h2>{{ preview?.topic || topicFilter || '议题详情' }}</h2>
              <template v-if="preview"><p>按事件计数，本周 {{ preview.count }} 个事件。</p><h3>工作参考</h3><p>{{ preview.work }}</p><a class="button" :href="detailUrl(preview.topic)">查看议题简报</a></template>
              <p v-else>本期暂无可展示数据。达到展示门槛后可查看议题证据和工作参考。</p>
              <a class="button secondary" :href="askUrl(preview ? '本院' + preview.topic + '议题有哪些数据和工作参考？' : topicFilter ? '本院' + topicFilter + '议题的数据覆盖和统计口径是什么？' : '本院本期可查看哪些议题？')">问教师 Agent</a>
            </aside>
          </div>
        </section>
        <section v-else-if="path === '/staff/topic'">
          <template v-if="selectedTopic">
            <div class="toolbar"><h2>{{ selectedTopic.topic }}</h2><span class="chip compact">{{ timeRange(activeReport) }}</span></div>
            <div class="two-columns wide-left">
              <div class="card"><h2>本周观察</h2><p>共 {{ selectedTopic.count }} 个事件。较上周变化：{{ formatChange(selectedTopic) }}。</p></div>
              <div class="card"><h2>统计范围</h2><p>{{ profile.department }} ／ 按事件计数</p><p>分母：本期纳入展示的 {{ activeReport.total }} 个事件。</p><p>未答量：{{ selectedTopic.unanswered ?? '依小样本规则隐藏' }}</p></div>
              <div class="card"><h2>来源及证据</h2><table v-if="selectedTopic.sources.length"><thead><tr><th>来源</th><th>事件数</th></tr></thead><tbody><tr v-for="source in selectedTopic.sources" :key="source.name"><td>{{ source.name }}</td><td>{{ source.count }}</td></tr></tbody></table><p v-else>来源明细依小样本规则隐藏。</p><a href="/staff/definitions">查看统计口径</a></div>
              <div class="card"><h2>工作参考</h2><p>{{ selectedTopic.work }}</p><a href="/staff/materials">查阅有效资料</a></div>
            </div>
            <div class="actions"><a class="button secondary" href="/staff/">返回议题看板</a><a class="button" :href="askUrl(selectedTopic.topic + '的统计口径是什么？')">用教师 Agent 查数据</a></div>
          </template>
          <p v-else role="status" class="card">该议题暂无可展示的数据。<a href="/staff/">返回议题看板</a></p>
        </section>
        <section v-else-if="path === '/staff/reports'">
          <div class="card"><div class="toolbar"><h2>最近四个统计周</h2><label class="sr-only" for="weekly-topic">趋势议题</label><select id="weekly-topic" v-model="topicFilter"><option value="">全部议题</option><option v-for="name in topicOptions" :key="name">{{ name }}</option></select></div>
            <Trend v-if="values.some(value => value !== null)" :labels="labels" :values="values" /><p v-else class="empty">暂无可展示的周趋势。</p>
          </div>
          <div class="two-columns wide-left">
            <div class="card"><h2>简报列表</h2><table><thead><tr><th>简报</th><th>统计窗口</th><th>公开议题</th></tr></thead><tbody>
              <tr v-for="(report, index) in insights.reports" :key="report.start" :class="{selected: index === period}"><td><button type="button" class="link-button" @click="period = index">{{ index === 0 ? '本周研判简报' : '历史研判简报' }}</button></td><td>{{ timeRange(report) }}</td><td>{{ report.topics.length }}</td></tr>
            </tbody></table></div>
            <div class="card"><h2>{{ period === 0 ? '本周工作参考' : '历史工作参考' }}</h2><p>{{ timeRange(activeReport) }}</p>
              <article v-for="topic in activeReport.topics" :key="topic.topic"><h3>{{ topic.topic }}</h3><p>数据依据：{{ topic.count }} 个事件。</p><p>{{ topic.work }}</p></article>
              <p v-if="!activeReport.topics.length">该统计窗口暂无达到展示门槛的议题。</p>
            </div>
          </div>
        </section>
        <section v-else-if="path === '/staff/definitions'" class="two-columns wide-left">
          <div class="card"><h2>来源清单与使用范围</h2><table><thead><tr><th>来源类型</th><th>数据用途</th><th>计数方式</th></tr></thead><tbody><tr v-for="row in insights.definitions" :key="row[0]"><td v-for="cell in row" :key="cell">{{ cell }}</td></tr></tbody></table></div>
          <div class="card"><h2>如何读统计数据</h2><p>按合格事件计数，分来源去重，事件数不等于人数。</p><p>对比使用同一星期范围及来源覆盖。单独展示门槛为 {{ insights.threshold }} 个事件。</p></div>
          <div class="card"><h2>当前会话访问范围</h2><p>{{ profile.department }} ／ {{ profile.position || '教师' }}</p><p>可查看本院聚合数据和符合本人岗位权限的现行资料。</p></div>
          <div class="card"><h2>口径维护</h2><p>来源和授权由归口部门登记。来源变化时暂停显示环比。</p></div>
        </section>
      </template>
    </main>
  </div>
</template>

<style scoped>
.staff-banner {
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
.scope-box { margin: auto 4px 0; padding: 13px 11px; border-radius: 10px; background: #f5f8fc; }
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
.dashboard-scope { min-height: 32px; margin-bottom: 11px; }
.dashboard-caption { margin-right: 5px; font-size: 1rem; color: #192f49; font-weight: 700; }
.dashboard-scope .chip { color: #3b5572; background: #e8eff8; white-space: normal; }
.dashboard-scope a { min-height: 33px; font-weight: 650; }
.staff-content .card { border-color: #dae4ef; border-radius: 13px; padding: clamp(15px, 1.6vw, 23px); }
.staff-content .card h2 { letter-spacing: .02em; color: #182f4a; }
.staff-content :deep(.ask-welcome) { border-style: solid; background: #f9fbff; }
.staff-content :deep(.ask-form) { border-radius: 12px; }
.staff-content .metrics { gap: 14px; }
.metrics .metric-card { display: grid; grid-template-columns: minmax(0, 1fr) auto; align-items: start; gap: 4px 10px; background: #fff; }
.metrics .metric-card > * { margin: 0; }
.metrics .metric-card strong { grid-column: 1 / -1; font-size: clamp(1.65rem, 3.25vw, 2.6rem); line-height: 1.15; }
.metrics .metric-card .ui-icon { color: #315f8d; width: 24px; height: 24px; padding: 3px; background: #edf4fc; border-radius: 5px; }
.staff-content .dashboard-grid { align-items: start; }
.staff-content .dashboard-feed :deep(.trend) { min-width: 0; overflow: hidden; }
.empty-trend { position: relative; display: grid; place-items: center; min-height: 154px; isolation: isolate; margin-top: 8px; padding: 16px; }
.empty-trend-plot {
  position: absolute; inset: 8px 8px 10px; z-index: -1; border-left: 1px solid #dae4ef; border-bottom: 1px solid #dae4ef;
  background-image: linear-gradient(to bottom, #e9eff6 1px, transparent 1px);
  background-size: 100% 25%;
}
.empty-trend-label { text-align: center; padding: 9px 13px; border: 1px solid #e0e9f3; border-radius: 8px; background: #f9fbfe; }
.empty-trend-label .ui-icon { color: #557b9d; margin-bottom: 3px; }
.empty-trend-label .empty { padding: 0; margin: 0; color: #4d657d; }
@media (min-width: 851px) {
  .staff-content .dashboard-grid { block-size: max(340px, calc(100dvh - 465px)); align-items: stretch; }
  .dashboard-feed { min-height: 0; overflow-y: auto; overscroll-behavior: contain; scrollbar-width: thin; scrollbar-gutter: stable; padding: 1px 5px 1px 1px; }
  .staff-content .dashboard-feed :deep(.trend) { height: clamp(174px, 25dvh, 260px); }
  .staff-content .dashboard-grid .topic-focus { height: 100%; min-height: 0; display: flex; flex-direction: column; overflow-y: auto; overscroll-behavior: contain; }
  .dashboard-grid .topic-focus .button { flex: none; }
  .dashboard-grid .topic-focus .button:last-child { margin-top: auto; }
  .dashboard-grid .topic-focus .button + .button:last-child { margin-top: 10px; }
}
@media (max-width: 850px) {
  .empty-trend { min-height: 150px; }
}
.staff-content .trend-panel { border-top: 1px solid #dae4ef; }
.staff-content .topic-focus {
  padding: clamp(18px, 2vw, 29px); border: 1px solid #234361;
  background: radial-gradient(ellipse at 100% 0%, #235578 0%, transparent 65%), #152e4c;
  color: #e5effb;
}
.staff-content .topic-focus h2 { color: #fff; font-size: 1.22rem; }
.topic-focus .eyebrow { color: #b3d8fa; }
.staff-content .topic-focus p:not(.eyebrow) { color: #d9e8f9; }
.topic-focus .button { display: flex; width: 100%; }
.topic-focus .button:not(.secondary) { background: #e7f2ff; color: #173b64; border-color: #e7f2ff; }
.topic-focus .button:not(.secondary):hover { background: #fff; }
.topic-focus .button.secondary { background: transparent; color: #f1f7ff; border-color: #90aec9; }
.topic-focus .button.secondary:hover { background: #ffffff15; }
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
  .staff-content .dashboard-scope { gap: 6px; }
  .dashboard-caption { width: 100%; }
  .dashboard-scope a { margin-left: 0; }
  .staff-content .metrics { gap: 8px; }
  .metrics .metric-card { padding: 11px; gap: 7px 4px; }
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
</style>
