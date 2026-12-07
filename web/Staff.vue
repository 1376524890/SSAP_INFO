<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import Ask from './Ask.vue'
import Trend from './Trend.vue'
import Icon from './Icon.vue'
import { api, params, route, type Insights, type Material, type Profile, type Topic } from './api'

const props = defineProps<{profile: Profile}>()
defineEmits<{logout: []; switchSpace: [role: Profile['role']]}>()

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
    <span v-if="profile.department" class="staff-banner-scope">{{ profile.department }}<span v-if="profile.position"> · {{ profile.position }}</span></span>
    <button v-if="profile.available_roles?.includes('student')" type="button" class="button secondary" @click="$emit('switchSpace', 'student')">切换为学生</button>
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
      <div class="page-heading"><p class="eyebrow">教师工作台 / {{ page?.title || '议题详情' }}</p>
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
        <section v-if="path === '/staff/'">
          <div class="toolbar dashboard-scope"><span class="chip compact">统计范围 · {{ profile.department }}</span><span class="chip compact">{{ timeRange(activeReport) }}</span><a href="/staff/reports">周报与趋势 <Icon name="arrow" /></a></div>
          <div class="metrics">
            <div class="card"><span>纳入展示的事件</span><strong>{{ activeReport.total }}</strong></div>
            <div class="card"><span>达到门槛的议题</span><strong>{{ activeReport.topics.length }}</strong></div>

          </div>
          <div class="two-columns wide-left">
            <div class="column">
              <div class="card trend-panel"><div class="toolbar"><h2>议题趋势</h2><label class="sr-only" for="dashboard-topic">选择图表议题</label><select id="dashboard-topic" v-model="topicFilter"><option value="">全部议题</option><option v-for="name in topicOptions" :key="name">{{ name }}</option></select></div>
                <Trend v-if="values.some(value => value !== null)" :labels="labels" :values="values" /><p v-else class="empty">暂无达到展示门槛的趋势数据。</p>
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
