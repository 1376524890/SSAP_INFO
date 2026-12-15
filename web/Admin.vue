<script setup lang="ts">
import { computed, defineAsyncComponent, nextTick, onMounted, ref } from 'vue'
import { api, type Profile } from './api'
import Icon from './Icon.vue'
import './admin.css'
const TaskQueue = defineAsyncComponent(() => import('./TaskQueue.vue'))
const MaterialSubmit = defineAsyncComponent(() => import('./MaterialSubmit.vue'))
const MaterialReview = defineAsyncComponent(() => import('./MaterialReview.vue'))
const AnalysisOptions = defineAsyncComponent(() => import('./AnalysisOptions.vue'))
defineProps<{ profile: Profile }>()
defineEmits<{ logout: [] }>()
const pages: Record<string, string> = {
  dashboard: '数据看板',
  upload: '资料上传',
  review: '资料审核',
  materials: '数据维护',
  tasks: '任务管理',
  ai: 'AI 管理',
  accounts: '账号管理',
}
const requested = new URLSearchParams(location.search).get('view') || ''
const view = Object.hasOwn(pages, requested) ? requested : 'dashboard'
const roles: Record<string, string> = { student: '学生', teacher: '教师', admin: '行政管理' }
const state: Record<string, string> = {
  pending: '待发布',
  published: '已发布',
  withdrawn: '已撤回',
  superseded: '历史版本',
}
const counts: Record<string, string> = {
  published: '已发布资料',
  pending: '待审核资料',
  daily: '每日采集',
  users: '启用账号',
}
interface Group {
  label: string
  n: number
}
interface ActivityDay { day: string; student: number; teacher: number }
const stats = ref<{ activity: ActivityDay[]; recalls: Group[] } & Record<string, unknown>>()
const activityMax = computed(() => Math.max(1, ...(stats.value?.activity ?? []).flatMap(d => [d.student, d.teacher])))
const recallTotal = computed(() => (stats.value?.recalls ?? []).reduce((total, row) => total + row.n, 0))
const sidebarCollapsed = ref(localStorage.getItem('ssap.adminNavCollapsed') === '1')
const pageIcons: Record<string, string> = {
  dashboard: 'trend', upload: 'upload', review: 'tasks', materials: 'guide',
  tasks: 'calendar', ai: 'ask', accounts: 'people',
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
const changeViewport = ref<HTMLElement>()
const changeTime = new Intl.DateTimeFormat('zh-CN', {
  timeZone: 'Asia/Shanghai', month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit',
  year: 'numeric', hourCycle: 'h23',
})
async function loadChanges(append = false) {
  if (changeBusy.value) return
  changeBusy.value = true
  changeError.value = ''
  const filters = new URLSearchParams({ offset: String(append ? changeData.value.items.length : 0) })
  for (const [key, value] of Object.entries(appliedFilter.value)) if (value.trim()) filters.set(key, value.trim())
  try {
    const data = await api<MaterialChanges>('/api/admin/material-changes?' + filters)
    changeData.value = { ...data, items: append ? [...changeData.value.items, ...data.items] : data.items }
    if (!append && changeViewport.value) changeViewport.value.scrollTop = 0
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
  phone: '',
  email: '',
  insights: false,
  review: null as boolean | null,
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
  expires_on: string
}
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
type ImportPreview = { count: number; rows: Pick<Person, 'name' | 'login' | 'role' | 'department'>[] }
const importPreview = ref<ImportPreview>()
function addAccount() {
  if (addMenu.value) addMenu.value.open = false
  edit()
}
async function openImport(department: string) {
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
async function transferAccounts(preview: boolean) {
  if (!importFile.value || importBusy.value) return
  if (!preview && !importPreview.value) return
  importBusy.value = true
  importError.value = ''
  if (preview) importPreview.value = undefined
  const data = new FormData()
  data.append('file', importFile.value)
  const filters = new URLSearchParams({ preview: String(preview), default_department: importDepartment.value })
  try {
    const result = await api<ImportPreview>(base + 'import?' + filters, { method: 'POST', body: data })
    if (preview) {
      importPreview.value = result
    } else {
      importDialog.value?.close()
      void run(async () => {
        offset.value = 0
        await load()
        message.value = '已导入 ' + result.count + ' 个账号'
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
const selected = ref<Material>(),
  access = ref({ department: '', position: '', roles: [] as string[] })
const fields: Record<string, string> = {
  grade: '年级',
  major: '专业',
  class_name: '班级',
  work: '学生工作',
  phone: '电话',
  email: '邮箱',
}
const q = ref(view === 'materials' ? new URLSearchParams(location.search).get('q') || '' : ''),
  offset = ref(0),
  busy = ref(false),
  message = ref(''),
  failed = ref(false)
const provider = ref('DeepSeek'),
  secret = ref(''),
  model = ref(''),
  inputRate = ref(0),
  outputRate = ref(0)
interface AiData {
  presets: Record<string, [string, string]>
  settings: {
    provider: string
    model: string
    connected: boolean | null
    checked_at: string
    input_rate: number
    output_rate: number
  }[]
  usage: {
    provider: string
    model: string
    calls: number
    prompt: number
    completion: number
    cost: number
    currency: string
  }[]
}
const ai = ref<AiData>()
function choose() {
  const old = ai.value?.settings.find((s) => s.provider === provider.value)
  model.value = old?.model || ai.value?.presets[provider.value][1] || ''
  secret.value = ''
  inputRate.value = Number(old?.input_rate || 0)
  outputRate.value = Number(old?.output_rate || 0)
}
const base = '/api/admin/'
async function load() {
  const path = base + view + '?q=' + encodeURIComponent(q.value) + '&offset=' + offset.value
  if (view === 'dashboard') stats.value = await api(path)
  if (view === 'materials') materials.value = await api(path)
  if (view === 'accounts') {
    const params = new URLSearchParams({ q: q.value, offset: String(offset.value), ...accountFilters.value,
      sort: accountSort.value, direction: accountDirection.value })
    const [rows, departments] = await Promise.all([
      api<Person[]>(base + 'accounts?' + params),
      api<string[]>(base + 'account-departments'),
    ])
    people.value = rows
    accountDepartments.value = departments
  }
  if (view === 'ai') {
    ai.value = await api(path)
    choose()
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
  void run(load)
}
function send(path: string, body: unknown = {}, method = 'POST') {
  return api<{ temporary?: string; message?: string }>(base + path, {
    method,
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  })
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
    })
  editing.value = row?.id
  editor.value = true
}
function resetPrivileges() {
  form.value.insights = false
  form.value.review = null
  form.value.position = ''
}
function versions(row: Material) {
  q.value = row.document
  search()
}
function save() {
  if (form.value.role === 'admin' && !confirm('该账号将获得全校管理权限，确认创建？')) return
  void run(async () => {
    const id = editing.value
    const result = await send(id ? 'accounts/' + id : 'accounts', form.value, id ? 'PUT' : 'POST')
    editor.value = false
    message.value = result.temporary ? '请立即保存一次性初始密码 ' + result.temporary : '账号已保存'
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
function maintain(row: Material) {
  selected.value = row
  access.value = { department: row.department, position: row.position, roles: [...row.audience_roles] }
}
function material(row: Material, remove = false) {
  if (remove && !confirm('确认撤回 ' + row.title + ' · ' + row.version + '？审核记录保留。')) return
  void run(async () => {
    await send('materials/' + row.id, access.value, remove ? 'DELETE' : 'PUT')
    selected.value = undefined
    message.value = remove ? '已撤回' : '权限已更新'
    await load()
  })
}
function modelAction(action: string, which = provider.value) {
  void run(async () => {
    const result =
      action === 'save'
        ? await send(
            'ai',
            {
              provider: which,
              secret: secret.value,
              model: model.value,
              input_rate: inputRate.value,
              output_rate: outputRate.value,
            },
            'PUT',
          )
        : await send('ai/' + which + '/' + action)
    message.value = result.message || '配置已保存'
    await load()
  })
}
onMounted(() => {
  void run(load)
  if (view === 'dashboard') void loadChanges()
})
</script>
<template>
  <div class="management console">
    <header>
      <a class="brand" href="/admin/">智慧学工　<span>管理端</span></a
      ><a href="/profile">{{ profile.login }} · 个人信息</a
      ><button @click="$emit('logout')">退出登录</button>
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
          <small v-if="key === 'dashboard'">数据管理</small
          ><small v-if="key === 'tasks'">系统管理</small>
          <a :href="'?view=' + key" :aria-current="view === key ? 'page' : undefined" :title="title" :aria-label="title">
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
            </div>
          </div>
          <div class="charts">
            <section class="sheet activity-card">
              <div class="chart-heading"><div><h2>问答活跃度</h2><p>近 7 天 · 每日有问答记录的去重账号</p></div>
              <div class="chart-legend"><span>学生</span><span>教师</span></div></div>
              <div class="activity-chart">
                <div class="activity-day" v-for="d in stats.activity" :key="d.day">
                  <div class="activity-columns" role="group" :aria-label="d.day + '，学生 ' + d.student + ' 人，教师 ' + d.teacher + ' 人'">
                    <div v-for="role in (['student', 'teacher'] as const)" :key="role" class="activity-column"
                      :class="role" :style="{ '--height': 100 * d[role] / activityMax + '%' }"
                      :title="roles[role] + ' ' + d[role] + ' 人'">
                      <b>{{ d[role] }}</b><i aria-hidden="true"></i>
                    </div>
                  </div>
                  <span>{{ d.day.slice(5).replace('-', '/') }}</span>
                </div>
              </div>
            </section>
            <section class="sheet recall-card">
              <div class="chart-heading"><div><h2>资料召回次数</h2><p>近 7 天 · 同一轮同一版本去重</p></div><strong>{{ recallTotal }}</strong></div>
              <p v-if="!stats.recalls.length" class="chart-empty">近 7 天暂无成功召回记录</p>
              <div class="recall-list" v-else>
                <div class="bar" v-for="g in stats.recalls" :key="g.label">
                  <span>{{ g.label }}</span><span class="bar-track"><i :style="{ width: (100 * g.n) / stats.recalls[0].n + '%' }"></i></span><b>{{ g.n }}</b>
                </div>
              </div>
            </section>
          </div>
          <section class="sheet changes-card" aria-labelledby="changes-title">
            <div class="chart-heading"><div><h2 id="changes-title">最新资料变动</h2><p>按记录时间从新到旧排列 · 北京时间</p></div>
              <a href="?view=materials">查看数据维护</a>
            </div>
            <form class="changes-filter" aria-label="筛选最新资料变动" @submit.prevent="applyChanges()">
              <label>分类标签<select v-model="changeFilter.category">
                <option value="">全部标签</option><option v-for="c in changeData.categories" :key="c">{{ c }}</option>
              </select></label>
              <label>内容搜索<input type="search" maxlength="120" placeholder="搜索标题、正文或关键词" v-model="changeFilter.q" /></label>
              <label>开始日期<input type="date" v-model="changeFilter.start" :max="changeFilter.end || undefined" /></label>
              <label>结束日期<input type="date" v-model="changeFilter.end" :min="changeFilter.start || undefined" /></label>
              <button class="primary" :disabled="changeBusy">筛选</button>
              <button type="button" :disabled="changeBusy" @click="applyChanges(true)">重置</button>
            </form>
            <p v-if="changeError" class="feedback failed" role="alert">{{ changeError }}</p>
            <div class="changes-viewport" ref="changeViewport" tabindex="0" aria-label="滚动查看最新资料变动">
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
          <section class="sheet upload-table"><AnalysisOptions upload-only /></section>
        </template>
        <MaterialReview v-if="view === 'review'" />
        <TaskQueue v-if="view === 'tasks'" />
        <form v-if="view === 'materials'" class="line" @submit.prevent="search()">
          <input type="search" v-model="q" placeholder="搜索标题、版本、上传人" />
          <button :disabled="busy">搜索</button><a href="?view=upload">上传版本</a>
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
                <p>自动识别姓名和学号或工号。检查列表后再确认写入。</p>
              </div>
              <button type="button" aria-label="关闭导入预览" :disabled="importBusy" @click="importDialog?.close()">关闭</button>
            </div>
            <div class="fields import-fields">
              <label>选择 Excel 文件<input type="file" accept=".xlsx" :disabled="importBusy" @change="chooseImport" /></label>
              <label>默认学院（表中未填写时使用）<input v-model.trim="importDepartment" maxlength="100"
                :disabled="importBusy" @input="importPreview = undefined" /></label>
            </div>
            <p v-if="importError" class="feedback failed" role="alert">{{ importError }}</p>
            <p v-if="importBusy" role="status">正在处理表格…</p>
            <template v-if="importPreview">
              <p>识别到 {{ importPreview.count }} 个账号，尚未写入。</p>
              <div class="scroll import-preview-scroll" tabindex="0" aria-label="滚动查看导入预览">
                <table><thead><tr><th>姓名</th><th>学号 / 工号</th><th>身份</th><th>学院</th></tr></thead>
                  <tbody><tr v-for="row in importPreview.rows" :key="row.login">
                    <td>{{ row.name }}</td><td>{{ row.login }}</td><td>{{ roles[row.role] }}</td><td>{{ row.department }}</td>
                  </tr></tbody>
                </table>
              </div>
            </template>
            <div class="line import-actions">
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
              ><label>学院<input v-model.trim="form.department" required /></label>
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
            <button class="primary" :disabled="busy">保存账号</button>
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
                      ><button @click="account(row, row.active ? 'disable' : 'enable')">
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
          <form class="sheet" v-if="selected" @submit.prevent="material(selected)">
            <h2>{{ selected.title }} · {{ selected.version }}</h2>
            <div class="fields">
              <label>学院（留空表示全校）<input v-model.trim="access.department" /></label
              ><label>岗位<input v-model.trim="access.position" /></label>
              <label><input type="checkbox" v-model="access.roles" value="student" />学生</label
              ><label><input type="checkbox" v-model="access.roles" value="teacher" />教师</label>
            </div>
            <button class="primary" :disabled="busy || !access.roles.length">保存权限</button>
            <button type="button" @click="selected = undefined">取消</button>
          </form>
          <div class="sheet scroll">
            <table>
              <thead>
                <tr>
                  <th>资料 / 版本</th>
                  <th>上传人</th>
                  <th>可见范围</th>
                  <th>状态</th>
                  <th>管理</th>
                </tr>
              </thead>
              <tbody>
                <tr v-for="row in materials" :key="row.id">
                  <td>
                    {{ row.title }}<br /><small
                      >{{ row.category }} · {{ row.version }} · {{ row.effective_on }} 至
                      {{ row.expires_on || '长期' }}</small
                    >
                  </td>
                  <td>{{ roles[row.role] || '未记录' }} {{ row.login }}</td>
                  <td>
                    {{ row.department || '全校' }} {{ row.position }}
                    {{ row.audience_roles.map((r) => roles[r]).join('、') }}
                  </td>
                  <td>{{ state[row.state] }}</td>
                  <td>
                    <button
                      @click="versions(row)"
                    >
                      版本</button
                    ><button v-if="row.state === 'published' && !row.table_id" @click="maintain(row)">
                      权限</button
                    ><button v-if="row.state !== 'withdrawn'" @click="material(row, true)">撤回</button>
                  </td>
                </tr>
              </tbody>
            </table>
            <p v-if="!materials.length">暂无匹配资料</p>
          </div>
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
        <template v-if="view === 'ai' && ai">
          <form class="sheet" @submit.prevent="modelAction('save')">
            <h2>管理端模型</h2>
            <p>用于连接测试和看板分析。问答继续使用 Dify 已发布的工作流。</p>
            <div class="fields">
              <label
                >服务商<select v-model="provider" @change="choose">
                  <option v-for="(_, k) in ai.presets" :key="k">{{ k }}</option>
                </select></label
              >
              <label>API 地址<input readonly :value="ai.presets[provider][0]" /></label>
              <label>模型名称<input v-model.trim="model" required /></label>
              <label
                >API Key<input
                  type="password"
                  autocomplete="new-password"
                  v-model.trim="secret"
                  placeholder="留空保留已保存的密钥"
              /></label>
              <label
                >输入单价（元 / 百万 Token）<input
                  type="number"
                  min="0"
                  step="any"
                  v-model.number="inputRate"
                  required
              /></label>
              <label
                >输出单价（元 / 百万 Token）<input
                  type="number"
                  min="0"
                  step="any"
                  v-model.number="outputRate"
                  required
              /></label>
            </div>
            <button class="primary" :disabled="busy">保存配置</button>
          </form>
          <section class="sheet">
            <h2>服务连接</h2>
            <p>测试连接会调用模型。分析看板仅发送汇总数字和分类名称。</p>
            <div class="line" v-for="s in ai.settings" :key="s.provider">
              {{ s.provider }} · {{ s.model }} ·
              {{ s.connected === null ? '未测试' : s.connected ? '连接成功' : '连接失败' }}
              {{ s.checked_at ? new Date(s.checked_at).toLocaleString() : '' }}
              <button :disabled="busy" @click="modelAction('check', s.provider)">测试连接</button>
              <button
                v-if="s.provider === 'DeepSeek'"
                :disabled="busy"
                @click="modelAction('balance', s.provider)"
              >
                查询余额
              </button>
              <button :disabled="busy" @click="modelAction('report', s.provider)">分析看板</button>
            </div>
          </section>
          <section class="sheet scroll">
            <h2>累计用量与费用</h2>
            <p>管理端按调用时录入的单价计算。Dify 问答按返回的用量和费用统计。</p>
            <table>
              <thead>
                <tr>
                  <th>服务 / 模型</th>
                  <th>调用次数</th>
                  <th>输入 Token</th>
                  <th>输出 Token</th>
                  <th>费用</th>
                </tr>
              </thead>
              <tbody>
                <tr v-for="u in ai.usage" :key="u.provider + u.model + u.currency">
                  <td>{{ u.provider }} · {{ roles[u.model] || u.model }}</td>
                  <td>{{ u.calls }}</td>
                  <td>{{ u.prompt ?? '未知' }}</td>
                  <td>{{ u.completion ?? '未知' }}</td>
                  <td>{{ u.cost ?? '未知' }} {{ u.currency }}</td>
                </tr>
              </tbody>
            </table>
            <p v-if="!ai.usage.length">暂无调用记录</p>
          </section>
        </template>
      </main>
    </div>
  </div>
</template>
