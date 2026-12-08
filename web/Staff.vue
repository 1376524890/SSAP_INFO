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
      <div class="page-heading" :class="{ 'dashboard-heading': path === '/staff/' }"><p class="eyebrow">教师工作台 / 工作空间</p>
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
          <dl class="dashboard-summary" aria-label="本周统计概览">
            <div class="summary-window"><dt>统计窗口</dt><dd>{{ timeRange(activeReport) }}</dd></div>
            <div><dt>统计范围</dt><dd>{{ profile.department }}</dd></div>
            <div><dt>纳入展示的事件</dt><dd>{{ activeReport.total }}<span> 个</span></dd></div>
            <div><dt>达到门槛的议题</dt><dd>{{ activeReport.topics.length }}<span> 项</span></dd></div>
            <div class="summary-link"><dt class="sr-only">相关页面</dt><dd><a href="/staff/reports">周报与趋势 <Icon name="arrow" /></a></dd></div>
          </dl>
          <div class="two-columns wide-left dashboard-grid">
            <div class="column dashboard-feed" tabindex="0" role="region" aria-label="议题趋势与重点议题">
              <div class="card trend-panel"><div class="toolbar"><div><h2>议题趋势</h2><p class="trend-subtitle">最近四个统计周 · 按事件数</p></div><label class="sr-only" for="dashboard-topic">选择图表议题</label><select id="dashboard-topic" v-model="topicFilter"><option value="">全部议题</option><option v-for="name in topicOptions" :key="name">{{ name }}</option></select></div>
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
            <aside class="card topic-focus">
              <div class="focus-head"><span class="eyebrow">议题观察</span><Icon name="topics" /></div>
              <h2>{{ preview?.topic || topicFilter || '本期暂无可展示议题' }}</h2>
              <template v-if="preview">
                <dl class="focus-facts">
                  <div><dt>本周事件</dt><dd>{{ preview.count }} 个</dd></div>
                  <div><dt>较上周</dt><dd>{{ formatChange(preview) }}</dd></div>
                  <div><dt>未答量</dt><dd>{{ preview.unanswered ?? '依小样本规则隐藏' }}</dd></div>
                </dl>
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
                <a v-else class="focus-action" href="/staff/definitions">查看统计口径 <Icon name="arrow" /></a>
                <a class="focus-action" :href="askUrl(preview ? '本院' + preview.topic + '议题有哪些数据和工作参考？' : topicFilter ? '本院' + topicFilter + '议题的数据覆盖和统计口径是什么？' : '本院本期可查看哪些议题？')">问教师 Agent <Icon name="arrow" /></a>
              </div>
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
  .staff-content .dashboard-grid { block-size: max(340px, calc(100dvh - 350px)); align-items: stretch; }
  .dashboard-feed { min-height: 0; overflow-y: auto; overscroll-behavior: contain; scrollbar-width: thin; scrollbar-gutter: stable; padding: 1px 5px 1px 1px; }
  .staff-content .dashboard-feed :deep(.trend) { height: clamp(160px, 22dvh, 230px); }
  .staff-content .dashboard-grid .topic-focus { height: 100%; min-height: 0; display: flex; flex-direction: column; overflow-y: auto; overscroll-behavior: contain; }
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
