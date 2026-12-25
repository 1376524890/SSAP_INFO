<script setup lang="ts">
import { computed, defineAsyncComponent, nextTick, onMounted, ref } from 'vue'
import { api, type Profile } from './api'
import Icon from './Icon.vue'
import FilePicker from './FilePicker.vue'
import './admin.css'
const AdminAi = defineAsyncComponent(() => import('./AdminAi.vue'))
const KnowledgeMaintenance = defineAsyncComponent(() => import('./KnowledgeMaintenance.vue'))
const TaskQueue = defineAsyncComponent(() => import('./TaskQueue.vue'))
const MaterialSubmit = defineAsyncComponent(() => import('./MaterialSubmit.vue'))
const MaterialReview = defineAsyncComponent(() => import('./MaterialReview.vue'))
const AdminCharts = defineAsyncComponent(() => import('./AdminCharts.vue'))
const RecordIntake = defineAsyncComponent(() => import('./RecordIntake.vue'))
const Unplaced = defineAsyncComponent(() => import('./Unplaced.vue'))
const props = defineProps<{ profile: Profile }>()
const personal = ref<{ name: string; info?: { email?: string; phone?: string } }>()
const nickname = computed(() => personal.value?.name?.trim() || props.profile.login)
defineEmits<{ logout: [] }>()
const pages: Record<string, string> = {
  dashboard: '数据看板',
  upload: '资料上传',
  review: '资料审核',
  materials: '数据维护',
  records: '档案入库',
  unplaced: '待归置',
  tasks: '任务管理',
  ai: 'AI 管理',
  accounts: '账号管理',
}
const requested = new URLSearchParams(location.search).get('view') || ''
const view = Object.hasOwn(pages, requested) ? requested : 'dashboard'
const roles: Record<string, string> = { student: '学生', teacher: '教师', admin: '行政管理' }
const state: Record<string, string> = {
  pending: '待发布',
  archived: '过期知识库',
  published: '已发布',
  withdrawn: '已撤回',
  superseded: '历史版本',
}
const counts: Record<string, string> = {
  published: '已发布资料',
  pending: '待审核资料',
  collected_today: '今日采集',
  users: '启用账号',
}
interface Group {
  label: string
  n: number
}
interface UpdateDay { day: string; n: number }
const stats = ref<{ daily_updates: UpdateDay[]; categories: Group[] } & Record<string, unknown>>()
const sidebarCollapsed = ref(localStorage.getItem('ssap.adminNavCollapsed') === '1')
const pageIcons: Record<string, string> = {
  dashboard: 'trend', upload: 'upload', review: 'tasks', materials: 'guide', records: 'career',
  tasks: 'calendar', ai: 'ask', accounts: 'people', unplaced: 'guide',
}
function toggleSidebar() {
  sidebarCollapsed.value = !sidebarCollapsed.value
  localStorage.setItem('ssap.adminNavCollapsed', sidebarCollapsed.value ? '1' : '0')
}
interface MaterialChange {
  event_id: string
  happened_at: string
  action: string
  title: string
  document: string
  version: string
  category: string
}
interface MaterialChanges { items: MaterialChange[]; categories: string[]; has_more: boolean }
const actions: Record<string, string> = {
  'material-submit': '提交资料', 'import-files': '导入资料', 'publish-request': '提交发布',
  publish: '发布版本', 'material-access': '调整权限', 'admin-withdraw': '撤回版本',
  'table-upload': '导入数据表格',
}
const changeFilter = ref({ category: '', q: '', start: '', end: '' })
const appliedFilter = ref({ ...changeFilter.value })
const changeData = ref<MaterialChanges>({ items: [], categories: [], has_more: false })
const changeBusy = ref(false), changeError = ref('')
const changeTime = new Intl.DateTimeFormat('zh-CN', {
  timeZone: 'Asia/Shanghai', month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit',
  year: 'numeric', hourCycle: 'h23',
})
const fullHistory = ref(false)
let changeOffset = 0
async function loadChanges(append = false) {
  if (changeBusy.value) return
  changeBusy.value = true
  changeError.value = ''
  const filters = new URLSearchParams({ offset: String(append ? changeOffset : 0), latest_only: String(!fullHistory.value) })
  for (const [key, value] of Object.entries(appliedFilter.value)) if (value.trim()) filters.set(key, value.trim())
  try {
    const data = await api<MaterialChanges>('/api/admin/material-changes?' + filters)
    changeOffset = (append ? changeOffset : 0) + data.items.length
    const items = append ? [...changeData.value.items, ...data.items] : data.items
    const versions = new Map<string, MaterialChange>()
    for (const entry of items) {
      const key = fullHistory.value ? entry.event_id : JSON.stringify([entry.document, entry.version])
      if (!versions.has(key)) versions.set(key, entry)
    }
    changeData.value = { ...data, items: [...versions.values()] }
  } catch (error) {
    changeError.value = (error as Error).message
  } finally {
    changeBusy.value = false
  }
}
function applyChanges(reset = false) {
  if (changeBusy.value) return
  if (reset) changeFilter.value = { category: '', q: '', start: '', end: '' }
  appliedFilter.value = { ...changeFilter.value }
  void loadChanges()
}
const blank = () => ({
  login: '',
  name: '',
  role: 'student',
  department: '',
  position: '',
  grade: '',
  major: '',
  class_name: '',
  work: '',
  is_committee: '',
  committee: '',
  staff_title: '',
  profile_grants: [] as { department: string; class_name: string; fields: string[] }[],
  phone: '',
  email: '',
  insights: false,
  review: null as boolean | null,
  list_records: false,
})
type Person = ReturnType<typeof blank> & {
  id: number
  active: boolean
  must_change: boolean
  info: Record<string, string>
  grants: string[]
  created_at: string | null
}
interface Material {
  id: number
  title: string
  version: string
  document: string
  login: string
  role: string
  category: string
  state: string
  department: string
  position: string
  audience_roles: string[]
  table_id?: number
  effective_on: string
  expires_on: string | null
  event_time?: string | null
  admin_tags: string[]
}
interface MaterialDetail extends Material {
  body: string; original_url: string; source_name: string; publisher: string; keywords: string[]
  editable: boolean; versions: Pick<Material, 'id' | 'version' | 'state' | 'effective_on' | 'expires_on' | 'event_time'>[]
}
const materialColumns = { title: '资料 / 版本', uploader: '上传人', scope: '可见范围',
  state: '状态', effective_on: '有效期' } as const
type MaterialSort = keyof typeof materialColumns
const materialFilters = ref({ category: '', tag: '', state: '', scope: '', validity: '' })
const materialOptions = ref({ categories: [] as string[], tags: [] as string[] })
const materialSort = ref<MaterialSort>()
const materialDirection = ref<'asc' | 'desc'>('desc')
const materialDialog = ref<HTMLDialogElement>()
const materialError = ref('')
const materialLoading = ref(false)
const materialMode = ref(false)
function sortMaterials(column: MaterialSort) {
  if (busy.value) return
  materialDirection.value = materialSort.value === column && materialDirection.value === 'asc' ? 'desc' : 'asc'
  materialSort.value = column
  search()
}
const sourceLink = computed(() => {
  const url = selected.value?.original_url || ''
  return /^https?:\/\//i.test(url) || url.startsWith('/api/materials/originals/') ? url : ''
})
const people = ref<Person[]>([]),
  materials = ref<Material[]>([])
const accountFilters = ref({ role: '', department: '', status: '' })
const accountDepartments = ref<string[]>([])
const accountColumns = {
  name: '姓名 / 账号', role: '身份', department: '学院 / 岗位', status: '状态', created_at: '创建时间',
} as const
type AccountSort = keyof typeof accountColumns
const accountSort = ref<AccountSort>('created_at')
const accountDirection = ref<'asc' | 'desc'>('desc')
function sortAccounts(column: AccountSort) {
  if (busy.value) return
  accountDirection.value = accountSort.value === column && accountDirection.value === 'asc' ? 'desc' : 'asc'
  accountSort.value = column
  search()
}
const addMenu = ref<HTMLDetailsElement>()
const importDialog = ref<HTMLDialogElement>()
const importFile = ref<File>()
const importDepartment = ref('')
const importBusy = ref(false)
const importError = ref('')
const recordMode = ref(false)
const profileFields = {
  credits: '学分', courses: '选课', grades: '成绩', awards: '获奖', discipline: '处分', competitions: '竞赛',
  research: '科研', student_work: '学生工作', practice: '实习实践', hardship: '困难认定', funding: '资助申请与审核',
  disbursement: '实际发放', contact: '联系方式', activities: '活动安排',
}
type ImportPreview = { count: number; columns: string[]; confirmation: string; mapping?: Record<string,string>
  sheet?: string; unread?: string[]
  rows: (Pick<Person, 'name' | 'login' | 'role' | 'department'> & {action:string;changes:string[]})[] }
const importPreview = ref<ImportPreview>()
function addAccount() {
  if (addMenu.value) addMenu.value.open = false
  edit()
}
async function openImport(department: string, records = false) {
  recordMode.value = records
  if (addMenu.value) addMenu.value.open = false
  importDepartment.value = department
  importFile.value = undefined
  importPreview.value = undefined
  importError.value = ''
  await nextTick()
  const dialog = importDialog.value
  const input = dialog?.querySelector<HTMLInputElement>('input[type=file]')
  if (input) input.value = ''
  if (dialog && !dialog.open) dialog.showModal()
}
async function transferAccounts(preview: boolean, recognize = false) {
  if (!importFile.value || importBusy.value) return
  if (!preview && !importPreview.value) return
  importBusy.value = true
  importError.value = ''
  if (preview) importPreview.value = undefined
  const data = new FormData()
  data.append('file', importFile.value)
  const filters = new URLSearchParams({ preview: String(preview), default_department: importDepartment.value })
  try {
    if (recognize) filters.set('recognize', 'true')
    if (!preview && importPreview.value) {
      filters.set('confirmation', importPreview.value.confirmation)
      if (importPreview.value.mapping) filters.set('mapping', JSON.stringify(importPreview.value.mapping))
    }
    const result = await api<ImportPreview>(base + (recordMode.value ? 'records?' : 'import?') + filters, { method: 'POST', body: data })
    if (preview) {
      importPreview.value = result
    } else {
      importDialog.value?.close()
      void run(async () => {
        offset.value = 0
        await load()
        message.value = '已导入 ' + result.count + (recordMode.value ? ' 条成长记录' : ' 个账号')
      })
    }
  } catch (e) {
    importError.value = (e as Error).message
  } finally {
    importBusy.value = false
  }
}
function chooseImport(e: Event) {
  importFile.value = (e.target as HTMLInputElement).files?.[0]
  importPreview.value = undefined
  importError.value = ''
  if (importFile.value) void transferAccounts(true)
}
const form = ref(blank()),
  editing = ref<number>(),
  editor = ref(false)
const selected = ref<MaterialDetail>(), access = ref({
  department: '', position: '', roles: [] as string[], effective_on: '', expires_on: '', tags: '',
})
const fields: Record<string, string> = {
  grade: '年级',
  major: '专业',
  class_name: '班级',
  work: '学生工作',
  is_committee: '是否班委',
  committee: '班委职务',
  phone: '电话',
  email: '邮箱',
}
const q = ref(view === 'materials' ? new URLSearchParams(location.search).get('q') || '' : ''),
  offset = ref(0),
  busy = ref(false),
  message = ref(''),
  failed = ref(false)
const base = '/api/admin/'
async function load(refreshOptions = true) {
  const path = base + view + '?q=' + encodeURIComponent(q.value) + '&offset=' + offset.value
  if (view === 'dashboard') stats.value = await api(path)
  if (view === 'materials') {
    const params = new URLSearchParams({ q: q.value, offset: String(offset.value), ...materialFilters.value,
      direction: materialDirection.value })
    if (materialSort.value) params.set('sort', materialSort.value)
    const [rows, options] = await Promise.all([
      api<Material[]>(base + 'materials?' + params),
      refreshOptions ? api<typeof materialOptions.value>(base + 'material-filters') : materialOptions.value,
    ])
    materials.value = rows
    materialOptions.value = options
  }
  if (view === 'accounts') {
    const params = new URLSearchParams({ q: q.value, offset: String(offset.value), ...accountFilters.value,
      sort: accountSort.value, direction: accountDirection.value })
    const [rows, departments] = await Promise.all([
      api<Person[]>(base + 'accounts?' + params),
      refreshOptions ? api<string[]>(base + 'account-departments') : accountDepartments.value,
    ])
    people.value = rows
    accountDepartments.value = departments
  }
}
async function run(action: () => Promise<void>) {
  if (busy.value) return
  busy.value = true
  message.value = ''
  failed.value = false
  try {
    await action()
  } catch (e) {
    failed.value = true
    message.value = (e as Error).message
  } finally {
    busy.value = false
  }
}
function search(n = 0) {
  offset.value = n
  void run(() => load(false))
}
function send(path: string, body: unknown = {}, method = 'POST') {
  return api<{ temporary?: string; message?: string; existing?: boolean; appended?: string[]; kept?: string[]; note?: string }>(base + path, {
    method,
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  })
}
function existingMessage(result: { appended?: string[]; kept?: string[]; note?: string }) {
  const appended = result.appended || [],
    kept = result.kept || []
  return (
    (appended.length ? '该账号已存在，未重复建立；已补充：' + appended.join('、') : '该账号已存在，信息已齐全，未重复建立') +
    (kept.length ? '；已有值保留：' + kept.join('、') + '（如需修改请编辑该账号）' : '') +
    (result.note ? '；' + result.note : '')
  )
}
function edit(row?: Person) {
  form.value = blank()
  if (row)
    Object.assign(form.value, row.info, {
      login: row.login,
      name: row.name,
      role: row.role,
      department: row.department || '',
      position: row.position || '',
      insights: !!row.insights,
      list_records: !!row.list_records,
      profile_grants: row.profile_grants.map(g => ({ department: g.department || '', class_name: g.class_name, fields: [...g.fields] })),
    })
  editing.value = row?.id
  editor.value = true
}
function resetPrivileges() {
  form.value.insights = false
  form.value.profile_grants = []
  form.value.review = null
  form.value.position = ''
  form.value.list_records = false
}
function save() {
  if (form.value.role === 'admin' && !confirm('该账号将获得全校管理权限，确认创建？')) return
  void run(async () => {
    const id = editing.value
    const result = await send(id ? 'accounts/' + id : 'accounts', form.value, id ? 'PUT' : 'POST')
    editor.value = false
    message.value = result.temporary
      ? '请立即保存一次性初始密码 ' + result.temporary
      : result.existing
        ? existingMessage(result)
        : '账号已保存'
    await load()
  })
}
function account(row: Person, action: string) {
  if (
    !confirm(
      '确认' +
        ({ reset: '重置密码', disable: '停用账号', enable: '启用账号' } as Record<string, string>)[
          action
        ] +
        ' ' +
        row.login +
        '？',
    )
  )
    return
  void run(async () => {
    const result = await send('accounts/' + row.id + '/' + action)
    message.value = result.temporary ? '一次性初始密码 ' + result.temporary : '操作已完成'
    await load()
  })
}
async function openMaterial(id: number, editing = false) {
  if (materialLoading.value || busy.value) return
  materialLoading.value = true
  materialError.value = ''
  materialMode.value = false
  await nextTick()
  if (!materialDialog.value?.open) materialDialog.value?.showModal()
  try {
    const row = await api<MaterialDetail>(base + 'materials/' + id)
    selected.value = row
    access.value = {
      department: row.department, position: row.position, roles: [...row.audience_roles],
      effective_on: row.effective_on, expires_on: row.expires_on || '', tags: row.admin_tags.join('、'),
    }
    materialMode.value = editing && row.editable
  } catch (e) {
    materialError.value = (e as Error).message
  } finally {
    materialLoading.value = false
  }
}
async function saveMaterial() {
  const row = selected.value
  if (!row?.editable || materialLoading.value || busy.value) return
  materialLoading.value = true
  materialError.value = ''
  try {
    const { tags, expires_on, ...values } = access.value
    await send('materials/' + row.id + '/settings', {
      ...values, expires_on: expires_on || null, admin_tags: tags.split(/[,，、\n]+/),
    }, 'PUT')
    materialDialog.value?.close()
    selected.value = undefined
    void run(async () => {
      await load()
      message.value = '资料设置已保存'
    })
  } catch (e) {
    materialError.value = (e as Error).message
  } finally {
    materialLoading.value = false
  }
}
function withdrawMaterial(row: Material) {
  if (!confirm('确认撤回 ' + row.title + ' · ' + row.version + '？审核记录保留。')) return
  void run(async () => {
    await send('materials/' + row.id, {}, 'DELETE')
    message.value = '已撤回'
    await load()
  })
}
onMounted(() => {
  void run(load)
  void api<typeof personal.value>('/api/profile').then(info => { personal.value = info }).catch(() => {})
  if (view === 'dashboard') void loadChanges()
})
</script>
<template>
  <div class="management console">
    <header class="admin-topbar">
      <a class="brand admin-brand" href="/admin/" aria-label="智绘学工管理端">
        <img src="./folio.webp" width="42" height="42" alt="" />
        <strong>智绘学工</strong><span class="admin-brand-badge">管理端</span>
      </a>
      <button type="button" class="profile-trigger" popovertarget="admin-profile-popover"
        :aria-label="nickname + '，打开账号菜单'">
        <span class="profile-avatar">{{ nickname.slice(0,1).toUpperCase() }}</span>
        <span class="profile-trigger-name">{{ nickname }}</span>
        <span class="profile-caret" aria-hidden="true">▾</span>
      </button>
      <div class="admin-profile-popover" id="admin-profile-popover" popover="auto" aria-label="管理员账号信息">
        <div class="profile-identity">
          <span class="profile-avatar">{{ nickname.slice(0,1).toUpperCase() }}</span>
          <div><strong>{{ nickname }}</strong><small>{{ roles[profile.role] }}</small></div>
        </div>
        <dl>
          <dt>账号</dt><dd>{{ profile.login }}</dd>
          <dt>所属学院</dt><dd>{{ profile.department || '未设置' }}</dd>
          <dt>岗位</dt><dd>{{ profile.position || '未设置' }}</dd>
          <template v-if="personal?.info?.email"><dt>邮箱</dt><dd>{{ personal.info.email }}</dd></template>
          <template v-if="personal?.info?.phone"><dt>电话</dt><dd>{{ personal.info.phone }}</dd></template>
        </dl>
        <a href="/profile"><Icon name="people" />个人中心</a>
        <button type="button" class="state-danger" @click="$emit('logout')">退出登录</button>
      </div>
    </header>
    <div class="layout" :class="{ 'nav-collapsed': sidebarCollapsed }">
      <nav id="management-navigation" aria-label="管理端">
        <div class="nav-control">
          <button type="button" class="nav-toggle" :aria-expanded="!sidebarCollapsed"
            aria-controls="management-navigation"
            :aria-label="sidebarCollapsed ? '展开侧边栏' : '收起侧边栏'"
            :title="sidebarCollapsed ? '展开侧边栏' : '收起侧边栏'" @click="toggleSidebar">
            <Icon :name="sidebarCollapsed ? 'arrow' : 'collapse'" />
          </button>
        </div>
        <template v-for="(title, key) in pages" :key="key">
          <small v-if="key === 'dashboard'" class="nav-data-label">数据管理</small
          ><small v-if="key === 'tasks'" class="nav-system-label">系统管理</small>
          <a :href="'?view=' + key" :class="['tasks','ai','accounts'].includes(key) ? 'nav-system' : 'nav-data'" :aria-current="view === key ? 'page' : undefined" :title="title" :aria-label="title">
            <Icon :name="pageIcons[key]" /><span>{{ title }}</span>
          </a>
        </template>
      </nav>
      <main>
        <h1>{{ pages[view] }}</h1>
        <p v-if="busy" role="status">正在处理…</p>
        <p v-if="message" class="feedback" :class="{ failed }" role="status">{{ message }}</p>
        <template v-if="view === 'dashboard' && stats">
          <div class="metrics">
            <div class="sheet" v-for="(label, k) in counts" :key="k">
              <span>{{ label }}</span
              ><b>{{ stats[k] }}</b>
              <small v-if="k === 'collected_today'">北京时间 · 首次入库并可检索</small>
            </div>
          </div>
          <AdminCharts class="charts" :updates="stats.daily_updates" :categories="stats.categories" />
          <section class="sheet changes-card" aria-labelledby="changes-title">
            <div class="chart-heading"><div><h2 id="changes-title">最新资料变动</h2><p>{{ fullHistory ? '按时间显示全部操作' : '每个版本显示最近一次变动' }} · 北京时间</p></div>
              <div class="changes-heading-actions">
                <button type="button" :disabled="changeBusy" :aria-pressed="fullHistory"
                  @click="fullHistory = !fullHistory; loadChanges()">{{ fullHistory ? '按版本合并' : '显示全部操作' }}</button>
                <a href="?view=materials">查看数据维护</a>
              </div>
            </div>
            <form class="changes-filter" aria-label="筛选最新资料变动" @submit.prevent="applyChanges()">
              <label>分类标签<select v-model="changeFilter.category">
                <option value="">全部标签</option><option v-for="c in changeData.categories" :key="c">{{ c }}</option>
              </select></label>
              <label>内容搜索<input type="search" maxlength="120" placeholder="搜索标题、正文或关键词" v-model="changeFilter.q" /></label>
              <label>开始日期<input type="date" v-model="changeFilter.start" :max="changeFilter.end || undefined" /></label>
              <label>结束日期<input type="date" v-model="changeFilter.end" :min="changeFilter.start || undefined" /></label>
              <div class="changes-filter-actions">
                <button class="primary" :disabled="changeBusy">筛选</button>
                <button type="button" :disabled="changeBusy" @click="applyChanges(true)">重置</button>
              </div>
            </form>
            <p v-if="changeError" class="feedback failed" role="alert">{{ changeError }}</p>
            <div class="changes-viewport">
              <ul v-if="changeData.items.length" class="change-list">
                <li v-for="row in changeData.items" :key="row.event_id">
                  <div class="change-description">
                    <a :href="'?view=materials&q=' + encodeURIComponent(row.document)">{{ row.title }}</a>
                    <small>{{ row.version }}</small>
                  </div>
                  <span class="change-tag">{{ row.category }}</span>
                  <span class="change-action">{{ actions[row.action] || row.action }}</span>
                  <time :datetime="row.happened_at">{{ changeTime.format(new Date(row.happened_at)) }}</time>
                </li>
              </ul>
              <p class="chart-empty" v-else-if="!changeBusy && !changeError">没有符合条件的资料变动</p>
              <button type="button" class="changes-more" v-if="changeData.has_more" :disabled="changeBusy" @click="loadChanges(true)">加载更多</button>
              <p v-if="changeBusy" role="status">正在加载资料变动…</p>
            </div>
          </section>
        </template>
        <template v-if="view === 'upload'">
          <p>
            上传身份　{{ roles[profile.role] }} · {{ profile.login }}　数据表格归属
            {{ profile.department }}
          </p>
          <MaterialSubmit />
        </template>
        <Unplaced v-if="view === 'unplaced'" />
        <MaterialReview v-if="view === 'review'" />
        <KnowledgeMaintenance v-if="view === 'materials'" @refreshed="load()" />
        <RecordIntake v-if="view === 'records'" />
        <TaskQueue v-if="view === 'tasks'" />
        <form v-if="view === 'materials'" class="line account-toolbar material-toolbar" aria-label="搜索和筛选资料" @submit.prevent="search()">
          <input type="search" v-model="q" maxlength="120" aria-label="搜索资料" placeholder="标题、版本、标签或上传人" />
          <select v-model="materialFilters.category" aria-label="按类别筛选" :disabled="busy" @change="search()">
            <option value="">全部类别</option><option v-for="c in materialOptions.categories" :key="c">{{ c }}</option>
          </select>
          <select v-model="materialFilters.tag" aria-label="按标签筛选" :disabled="busy" @change="search()">
            <option value="">全部标签</option><option v-for="tag in materialOptions.tags" :key="tag">{{ tag }}</option>
          </select>
          <select v-model="materialFilters.state" aria-label="按资料状态筛选" :disabled="busy" @change="search()">
            <option value="">全部状态</option><option v-for="(label,key) in state" :key="key" :value="key">{{ label }}</option>
          </select>
          <select v-model="materialFilters.scope" aria-label="按可见范围筛选" :disabled="busy" @change="search()">
            <option value="">全部范围</option><option value="campus">全校</option>
            <option value="department">院系</option><option value="position">岗位</option>
          </select>
          <select v-model="materialFilters.validity" aria-label="按有效期筛选" :disabled="busy" @change="search()">
            <option value="">全部有效期</option><option value="current">日期范围内</option>
            <option value="future">未生效</option><option value="expired">已过期</option>
          </select>
          <button :disabled="busy">搜索</button><a class="upload-version-link" href="?view=upload">上传版本</a>
        </form>
        <template v-if="view === 'accounts'">
          <form class="line account-toolbar" aria-label="搜索和筛选账号" @submit.prevent="search()">
            <input type="search" v-model="q" maxlength="120" aria-label="搜索账号"
              placeholder="搜索账号、姓名、学院" />
            <select v-model="accountFilters.role" aria-label="按身份筛选" @change="search()">
              <option value="">全部身份</option>
              <option v-for="(label, key) in roles" :key="key" :value="key">{{ label }}</option>
            </select>
            <select v-model="accountFilters.department" aria-label="按学院筛选" @change="search()">
              <option value="">全部学院</option>
              <option v-for="name in accountDepartments" :key="name">{{ name }}</option>
            </select>
            <select v-model="accountFilters.status" aria-label="按状态筛选" @change="search()">
              <option value="">全部状态</option><option value="active">正常</option>
              <option value="pending">待修改密码</option><option value="disabled">已停用</option>
            </select>
            <button :disabled="busy">搜索</button>
            <button type="button" @click="openImport(profile.department,true)">导入成长记录</button>
            <a class="account-records-link" href="?view=records">档案入库</a>
            <a class="account-records-link" href="?view=unplaced">待归置</a>
            <details class="account-add" ref="addMenu">
              <summary>添加账号 <span aria-hidden="true">▾</span></summary>
              <div class="account-add-options">
                <button type="button" @click="addAccount">单个添加</button>
                <button type="button" @click="openImport(profile.department)">Excel 批量导入</button>
              </div>
            </details>
          </form>
          <dialog class="account-import sheet" ref="importDialog" aria-labelledby="account-import-title"
            @cancel="importBusy && $event.preventDefault()">
            <div class="chart-heading">
              <div><h2 id="account-import-title">Excel 导入预览</h2>
                <p v-if="recordMode">表头为学号、学期、类别、项目、结果。学号使用文本，学期如 2026-1。类别支持学分、选课、成绩、获奖、处分。学分按课程分别填写，禁止同时填写合计。</p>
                <p v-else>自动识别姓名和学号或工号。每批最多 5,000 条、128 列，文件不超过 20 MiB。已有账号按学号或工号去重，不重复建立，只更新有变化的字段；同一文件里同一学号的多行合并。空白字段保留原值，重导保留密码及授权。</p>
              </div>
              <button type="button" aria-label="关闭导入预览" :disabled="importBusy" @click="importDialog?.close()">关闭</button>
            </div>
            <div class="fields import-fields">
              <label>Excel 文件<FilePicker label="选择 Excel 文件" accept=".xlsx"
                :name="importFile?.name" :disabled="importBusy" @change="chooseImport" /></label>
              <label v-if="!recordMode">默认学院（表中未填写时使用）<input v-model.trim="importDepartment" maxlength="100"
                :disabled="importBusy" @input="importPreview = undefined" /></label>
            </div>
            <p v-if="importError" class="feedback failed" role="alert">{{ importError }}</p>
            <p v-if="importBusy" role="status">正在处理表格…</p>
            <template v-if="importPreview">
              <p>识别到 {{ importPreview.count }} 条记录，尚未写入。<span v-if="importPreview.count > importPreview.rows.length">下方展示前 {{ importPreview.rows.length }} 条，确认后导入全部。</span><span v-if="importPreview.sheet">读取的是工作表「{{ importPreview.sheet }}」。</span><span v-if="importPreview.unread?.length" class="import-unread">未读取：{{ importPreview.unread.join('、') }}——账号只从第一个工作表导入，记录类工作表请到「档案入库」上传。</span></p>
              <p>{{ importPreview.columns.join(' · ') }}</p>
              <div class="scroll import-preview-scroll" tabindex="0" aria-label="滚动查看导入预览">
                <table><thead><tr><th>姓名</th><th>学号 / 工号</th><th>身份</th><th>学院</th><th>处理</th><th>变更内容</th></tr></thead>
                  <tbody><tr v-for="(row,index) in importPreview.rows" :key="index">
                    <td>{{ row.name }}</td><td>{{ row.login }}</td><td>{{ roles[row.role] }}</td><td>{{ row.department }}</td><td>{{ row.action }}</td><td>{{ row.changes.join("，") }}</td>
                  </tr></tbody>
                </table>
              </div>
            </template>
            <div class="line import-actions">
              <button v-if="recordMode" type="button" :disabled="!importFile || importBusy" @click="transferAccounts(true,true)">信息 Agent 识别表头</button>
              <button type="button" :disabled="!importFile || importBusy" @click="transferAccounts(true)">重新预览</button>
              <button type="button" class="primary" :disabled="!importPreview || importBusy" @click="transferAccounts(false)">确认导入</button>
            </div>
          </dialog>
          <form class="sheet" v-if="editor" @submit.prevent="save">
            <h2>{{ editing ? '编辑账号' : '新增账号' }}</h2>
            <div class="fields">
              <label
                >身份<select
                  v-model="form.role"
                  :disabled="!!editing"
                  @change="resetPrivileges"
                >
                  <option v-for="(r, k) in roles" :value="k" :key="k">{{ r }}</option>
                </select></label
              >
              <label
                >{{ form.role === 'student' ? '学号' : '工号'
                }}<input v-model.trim="form.login" required :disabled="!!editing"
              /></label>
              <label>姓名<input v-model.trim="form.name" required /></label
              ><label>学院<input v-model.trim="form.department" @input="form.profile_grants = []" required /></label>
              <label v-if="form.role !== 'student'">岗位<input v-model.trim="form.position" /></label>
              <template v-for="(title, key) in fields" :key="key"
                ><label v-if="form.role === 'student' || ['phone', 'email'].includes(key)"
                  >{{ title }}<input v-model="form[key as keyof typeof form]" /></label
              ></template>
              <label v-if="form.role === 'teacher'"
                ><input type="checkbox" v-model="form.insights" />授权学院研判</label
              >
              <label v-if="form.role === 'teacher'"
                >资料审核范围<select v-model="form.review">
                  <option :value="null">保持原授权（新账号无权限）</option>
                  <option :value="true">替换为所属学院</option>
                  <option :value="false">清除审核授权</option>
                </select></label
              >
            </div>
            <fieldset v-if="form.role === 'teacher'">
              <legend>额外授权 · 本学院的学生档案默认可查，这里为其他学院授权</legend>
              <label>岗位说明（不授予权限）<input v-model.trim="form.staff_title" maxlength="80" /></label>
              <p class="submit-hint">教师默认可查本学院全部学生的成长记录、活动安排与名单；其他学院须在这里按学院（可再限定班级）和字段授权。</p>
              <div v-for="(grant,index) in form.profile_grants" :key="index" class="line">
                <input aria-label="学院" placeholder="其他学院" v-model.trim="grant.department" required maxlength="100" />
                <input aria-label="班级（留空为整个学院）" placeholder="班级（留空为整个学院）" v-model.trim="grant.class_name" maxlength="80" />
                <label v-for="(label, field) in profileFields" :key="field">
                  <input type="checkbox" v-model="grant.fields" :value="field" />{{ label }}
                </label>
                <button type="button" @click="form.profile_grants.splice(index,1)">移除授权</button>
              </div>
              <button type="button" @click="form.profile_grants.push({department:'',class_name:'',fields:[]})">添加其他学院授权</button>
            </fieldset>
            <button class="primary" :disabled="busy || form.profile_grants.some(g => !g.fields.length)">保存账号</button>
            <button type="button" @click="editor = false">取消</button>
          </form>
          <div class="sheet scroll">
            <table>
              <thead>
                <tr>
                  <th v-for="(label, column) in accountColumns" :key="column" scope="col"
                    :aria-sort="accountSort === column ? (accountDirection === 'asc' ? 'ascending' : 'descending') : 'none'">
                    <button type="button" class="account-sort" @click="sortAccounts(column)">
                      {{ label }} <span aria-hidden="true">{{ accountSort === column ? (accountDirection === 'asc' ? '↑' : '↓') : '↕' }}</span>
                    </button>
                  </th>
                  <th scope="col">管理</th>
                </tr>
              </thead>
              <tbody>
                <tr v-for="row in people" :key="row.id">
                  <td>{{ row.name }} {{ row.login }}</td>
                  <td>{{ roles[row.role] }}</td>
                  <td>
                    {{ row.department }} {{ row.position
                    }}<small v-if="row.role === 'teacher' && row.grants.length"
                      ><br />审核范围
                      {{ row.grants.map((g) => (g === ' / ' ? '全校' : g)).join('、') }}</small
                    >
                  </td>
                  <td>{{ !row.active ? '已停用' : row.must_change ? '待修改密码' : '正常' }}</td>
                  <td><time v-if="row.created_at" :datetime="row.created_at">{{ changeTime.format(new Date(row.created_at)) }}</time><span v-else class="muted">未记录</span></td>
                  <td>
                    <button v-if="row.role !== 'admin'" @click="edit(row)">编辑</button>
                    <template v-if="row.login !== profile.login"
                      ><button @click="account(row, 'reset')">重置密码</button
                      ><button :class="row.active ? 'state-danger' : 'state-enable'" @click="account(row, row.active ? 'disable' : 'enable')">
                        {{ row.active ? '停用' : '启用' }}
                      </button></template
                    >
                  </td>
                </tr>
              </tbody>
            </table>
            <p v-if="!people.length">暂无匹配账号</p>
          </div>
        </template>
        <template v-if="view === 'materials'">
          <div class="sheet scroll material-list">
            <table>
              <thead><tr>
                <th v-for="(label,column) in materialColumns" :key="column" scope="col"
                  :aria-sort="materialSort === column ? (materialDirection === 'asc' ? 'ascending' : 'descending') : 'none'">
                  <button type="button" class="account-sort" @click="sortMaterials(column)">
                    {{ label }} <span aria-hidden="true">{{ materialSort === column ? (materialDirection === 'asc' ? '↑' : '↓') : '↕' }}</span>
                  </button>
                </th><th scope="col">管理</th>
              </tr></thead>
              <tbody><tr v-for="row in materials" :key="row.id">
                <td><button type="button" class="material-title" @click="openMaterial(row.id)">{{ row.title }}</button>
                  <small>{{ row.category }} · {{ row.version }}</small>
                  <div class="material-tags" v-if="row.admin_tags.length">
                    <span v-for="tag in row.admin_tags" :key="tag">{{ tag }}</span>
                  </div>
                </td>
                <td>{{ roles[row.role] || '未记录' }} {{ row.login }}</td>
                <td>{{ row.department || '全校' }} {{ row.position }}
                  <small>{{ row.audience_roles.map(r => roles[r] || r).join('、') }}</small></td>
                <td>{{ state[row.state] }}</td>
                <td>{{ row.effective_on === '0001-01-01' ? '长期有效' : row.effective_on }}<small v-if="row.expires_on">至 {{ row.expires_on }} {{ row.event_time }}</small><small v-else-if="row.state === 'archived'">发布时间较早，仅供参考</small></td>
                <td><button type="button" @click="openMaterial(row.id, true)">{{ ['published', 'archived'].includes(row.state) && !row.table_id && row.category !== '校园热点' ? '编辑' : '详情' }}</button>
                  <button v-if="row.state !== 'withdrawn'" type="button" class="state-danger" @click="withdrawMaterial(row)">撤回</button>
                </td>
              </tr></tbody>
            </table>
            <p v-if="!materials.length">暂无匹配资料</p>
          </div>
          <dialog class="sheet material-dialog" ref="materialDialog" aria-labelledby="material-dialog-title"
            @cancel="materialLoading && $event.preventDefault()">
            <div class="chart-heading">
              <div><span class="material-eyebrow">数据维护 / 资料详情</span><h2 id="material-dialog-title">{{ selected?.title || '资料详情' }}</h2></div>
              <button type="button" :disabled="materialLoading" @click="materialDialog?.close()">关闭</button>
            </div>
            <p v-if="materialLoading" role="status">正在处理资料…</p>
            <p v-if="materialError" class="feedback failed" role="alert">{{ materialError }}</p>
            <template v-if="selected && !materialLoading">
              <dl class="material-detail-meta">
                <div><dt>来源 / 发布单位</dt><dd>{{ selected.source_name }} · {{ selected.publisher }}</dd></div>
                <div><dt>资料编号</dt><dd>{{ selected.document }}</dd></div>
                <div><dt>当前查看</dt><dd>{{ selected.version }} · {{ state[selected.state] }}</dd></div>
                <div><dt>分类 / 原文</dt><dd>{{ selected.category }} <a v-if="sourceLink" :href="sourceLink" target="_blank" rel="noopener">查看原文 ↗</a></dd></div>
              </dl>
              <form v-if="materialMode && selected.editable" @submit.prevent="saveMaterial" class="material-edit">
                <h3>版本设置</h3>
                <div class="fields">
                  <label>生效日期<input type="date" v-model="access.effective_on" required /></label>
                  <label>失效日期（留空长期有效）<input type="date" v-model="access.expires_on" :min="access.effective_on" /></label>
                  <label>可见学院（留空全校）<input maxlength="100" v-model.trim="access.department" /></label>
                  <label>岗位<input v-model.trim="access.position" maxlength="100" /></label>
                  <label>管理标签（顿号或逗号分隔）<input v-model.trim="access.tags" placeholder="例：迎新、办理入口" /></label>
                  <fieldset class="material-audience"><legend>可见身份</legend>
                    <label><input type="checkbox" v-model="access.roles" value="student" />学生</label>
                    <label><input type="checkbox" v-model="access.roles" value="teacher" />教师</label>
                  </fieldset>
                </div>
                <div class="line material-save"><button class="primary" :disabled="!access.roles.length">保存设置</button>
                  <button type="button" @click="openMaterial(selected.id)">取消编辑</button>
                </div>
              </form>
              <section v-else class="material-settings-summary">
                <h3>有效期与权限</h3>
                <p>{{ selected.effective_on }} 至 {{ selected.expires_on || (selected.state === 'archived' ? '发布时间较早，仅供参考' : '长期') }} {{ selected.event_time }} · {{ selected.department || '全校' }}
                  {{ selected.position }} · {{ selected.audience_roles.map(r => roles[r] || r).join('、') }}</p>
                <p>管理标签：{{ selected.admin_tags.join('、') || '暂无' }}</p>
                <button v-if="selected.editable" type="button" @click="materialMode = true">编辑设置</button>
                <p v-else>此版本仅供查看，业务数据和历史记录保留原流程。</p>
              </section>
              <details class="material-extra"><summary>查看正文</summary><pre>{{ selected.body }}</pre></details>
              <details class="material-extra" open><summary>版本记录（{{ selected.versions.length }}）</summary>
                <ul class="material-history"><li v-for="v in selected.versions" :key="v.id">
                  <button type="button" :aria-current="v.id === selected.id ? 'true' : undefined" @click="openMaterial(v.id)">
                    {{ v.version }} · {{ state[v.state] }} <small>{{ v.effective_on }} 至 {{ v.expires_on || (v.state === 'archived' ? '发布时间较早，仅供参考' : '长期') }} {{ v.event_time }}</small>
                  </button>
                </li></ul>
              </details>
            </template>
          </dialog>
        </template>
        <div class="line" v-if="view === 'accounts' || view === 'materials'">
          <button :disabled="!offset || busy" @click="search(offset - 50)">上一页</button>第
          {{ offset / 50 + 1 }} 页<button
            :disabled="busy || (view === 'accounts' ? people : materials).length < 50"
            @click="search(offset + 50)"
          >
            下一页
          </button>
        </div>
        <AdminAi v-if="view === 'ai'" />
      </main>
    </div>
  </div>
</template>
<style scoped>
.account-toolbar a.account-records-link { padding: 8px 12px; color: #164c94; white-space: nowrap; }
form.sheet label.record-list-flag { display: flex; align-items: center; gap: 6px; margin: 0 0 10px; cursor: pointer; }
form.sheet label.record-list-flag input { margin: 0; }
</style>
