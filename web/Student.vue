<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import Ask from './Ask.vue'
import Guide from './Guide.vue'
import Icon from './Icon.vue'
import { api, dateTime, params, route, type Profile, type Services } from './api'

defineProps<{profile: Profile}>()
defineEmits<{logout: []}>()

const path = location.pathname
const items = [
  {path: '/', label: '首页', title: '学工服务', icon: 'home'},
  {path: '/ask', label: '问答', title: '政策问答', icon: 'ask'},
  {path: '/activities', label: '活动', title: '学院活动', icon: 'calendar'},
  {path: '/services', label: '办事指引', title: '办事指引', icon: 'guide'},
]
const title = items.find(item => item.path === path)?.title
const shortcuts = [
  {title: '政策问答', detail: '向 AI 咨询政策', icon: 'ask', href: '/ask'},
  {title: '就业指导', detail: '实习与签约', icon: 'career', href: route('/services', {topic: '就业'})},
  {title: '学院活动', detail: '宣讲与通知', icon: 'calendar', href: '/activities'},
  {title: '服务目录', detail: '查部门与入口', icon: 'guide', href: '/services'},
]
const questions = ['校外实习证明在哪里申请？', '就业协议与实习协议有什么区别？', '如何查询学院活动和报名入口？']
const services = ref<Services>()
const tag = ref('')
const upcoming = ref(false)
const guideKey = (path === '/services' ? params.get('id') : path === '/ask' ? params.get('document') : '') || ''
const currentGuide = computed(() => services.value?.guides.find(item => item.document === guideKey))
const failure = ref('')
const query = ref(params.get('topic') ?? '')
const selected = computed(() => services.value?.activities.find(item => item.document === params.get('id')))
const official = computed(() => params.get('view') === 'official' && selected.value)
const categories = computed(() => [...new Set(services.value?.activities.flatMap(item => item.keywords) ?? [])].sort())
const activityList = computed(() => (services.value?.activities ?? [])
  .filter(item => !tag.value || item.keywords.includes(tag.value))
  .filter(item => !upcoming.value || new Date(item.activity_end_at ?? item.activity_at ?? "").getTime() >= Date.now())
  .sort((a, b) => new Date(a.activity_at ?? '').getTime() - new Date(b.activity_at ?? '').getTime()))
const guides = computed(() => (services.value?.guides ?? [])
  .filter(item => [item.title, item.publisher, ...item.keywords].some(value => value.includes(query.value.trim()))))

onMounted(async () => {
  if (path !== '/activities' && path !== '/services' && !(path === '/ask' && guideKey)) return
  try {
    services.value = await api<Services>(guideKey ? route('/api/student/services', {document: guideKey}) : '/api/student/services')
  } catch (error) {
    failure.value = (error as Error).message
  }
})
</script>

<template>
  <div class="student-shell" :class="{'student-conversation': path === '/ask'}">
    <header class="student-top">
      <a v-if="path !== '/'" :href="selected ? '/activities' : '/'" aria-label="返回">‹</a>
      <span v-if="path === '/'" class="brand-mark" aria-hidden="true"><Icon name="topics" /></span>
      <strong>{{ path === '/' ? '智汇学工' : title }}</strong>
      <span v-if="profile.department" class="chip compact">{{ profile.department }}</span>
      <button type="button" class="link-button" @click="$emit('logout')">退出登录</button>
    </header>
    <nav class="student-nav" aria-label="学生服务导航">
      <a v-for="item in items" :key="item.path" :href="item.path" :aria-current="path === item.path ? 'page' : undefined"><Icon :name="item.icon" />{{ item.label }}</a>
    </nav>
    <main class="student-content" :class="{'student-home': path === '/'}">
      <p v-if="failure" role="alert" class="notice">{{ failure }}</p>
      <template v-if="path === '/'">
        <div class="student-hero student-welcome">
          <p class="eyebrow">学生服务中心</p><h1>今天想办什么？</h1><p>查政策、找入口、看学院活动。</p>
          <a class="question-entry" href="/ask"><Icon name="ask" /><span>向 AI 提问，例如实习证明在哪里办？</span><Icon name="arrow" /></a>
        </div>
        <div class="shortcut-grid">
          <a v-for="item in shortcuts" :key="item.title" class="card shortcut" :href="item.href"><span class="shortcut-icon"><Icon :name="item.icon" /></span><strong>{{ item.title }}</strong><span>{{ item.detail }}</span></a>
        </div>
        <section class="student-faq" aria-label="常见问题">
          <div class="section-label"><h2>常见问题</h2><span>快捷提问</span></div>
          <div class="question-list">
            <a v-for="question in questions" :key="question" class="card" :href="route('/ask', {q: question})">{{ question }}<span>›</span></a>
          </div>
        </section>
        <p class="notice blue">政策以正式文件为准。具体办理请使用学校官方渠道。</p>
      </template>
      <template v-else-if="path === '/ask'">
        <div class="student-hero compact-hero"><p class="eyebrow">学生服务 · 政策咨询</p><h1>政策问答</h1><p>查看现行依据、适用范围和官方入口</p></div>
        <Ask v-if="!guideKey || currentGuide?.category === '办事指引'" student :guide="currentGuide" />
        <p v-else-if="!services && !failure" role="status">正在核对事项版本</p>
        <div v-else class="card" role="status">该事项当前不可查看。<a href="/ask">返回通用问答</a></div>
      </template>
      <template v-else-if="path === '/activities'">
        <div class="student-hero">
          <h1>{{ official ? '前往学院活动页' : selected?.title || '学院活动' }}</h1>
          <p>{{ official ? '通过学校官方渠道查看最新状态' : '就业指导、专题说明与学院活动' }}</p>
        </div>
        <p v-if="!services && !failure" role="status">正在加载活动</p>
        <template v-else-if="official && selected">
          <div class="card"><h2>{{ selected.publisher }}</h2><p>{{ selected.title }}</p><p>请在官方页面核对日期、参加条件和报名方式。</p></div>
          <a class="button full" :href="selected.official_url || selected.original_url" target="_blank" rel="noopener noreferrer">打开官方活动页 ↗</a>
          <a class="button secondary full" :href="route('/activities', {id: selected.document})">返回活动详情</a>
        </template>
        <template v-else-if="selected">
          <div class="card"><h2>活动安排</h2><p>时间：{{ dateTime(selected.activity_at) }}<span v-if="selected.activity_end_at"> 至 {{ dateTime(selected.activity_end_at) }}</span></p><p>地点：{{ selected.location }}</p><p>对象：{{ selected.audience }}</p></div>
          <div class="card"><h2>主要内容</h2><p class="preserve">{{ selected.body }}</p></div>
          <div class="card"><h2>活动来源</h2><p>{{ selected.publisher }} ／ {{ selected.source }}</p></div>
          <a class="button full" :href="route('/activities', {id: selected.document, view: 'official'})">查看官方活动入口</a>
        </template>
        <p v-else-if="services && params.has('id')" class="card" role="status">该活动暂不可查看。<a href="/activities">返回活动列表</a></p>
        <template v-else-if="services">
          <div class="chips">
            <label class="sr-only" for="activity-category">活动分类</label>
            <select id="activity-category" v-model="tag"><option value="">全部分类</option><option v-for="category in categories" :key="category">{{ category }}</option></select>
            <label class="consent"><input v-model="upcoming" type="checkbox">即将举行</label>
          </div>
          <a v-for="item in activityList" :key="item.document" class="card activity" :href="route('/activities', {id: item.document})">
            <strong>{{ item.title }}</strong><p class="muted">{{ dateTime(item.activity_at) }} ／ {{ item.location }}</p>
            <span v-for="keyword in item.keywords" :key="keyword" class="chip compact">{{ keyword }}</span>
          </a>
          <p v-if="!activityList.length" role="status" class="card">暂无符合条件的已发布活动。</p>
        </template>
      </template>
      <template v-else-if="path === '/services'">
        <div class="student-hero"><h1>办事指引</h1><p>查找负责部门、适用对象与官方办理入口</p></div>
        <template v-if="guideKey">
          <p v-if="!services && !failure" role="status">正在加载事项</p>
          <Guide v-else-if="currentGuide" :guide="currentGuide" />
          <div v-else-if="!failure" class="card" role="status">该事项当前不可查看。<a href="/services">返回办事指引</a></div>
        </template>
        <template v-else>
          <label class="sr-only" for="search-guide">筛选办事指引</label>
          <input id="search-guide" v-model="query" placeholder="筛选事项或部门">
          <article v-for="item in guides" :key="item.document" class="card">
            <h2>{{ item.title }}</h2><p class="muted">负责部门：{{ item.publisher }} ／ {{ item.audience }}</p>
            <a class="button secondary" :href="route('/services', {id: item.document})">查看办理详情 <span class="sr-only">：{{ item.title }}</span></a>
          </article>
          <p v-if="services && !guides.length" class="card" role="status">暂无符合条件的已发布办事指引。</p>
        </template>
      </template>
    </main>
  </div>
</template>
