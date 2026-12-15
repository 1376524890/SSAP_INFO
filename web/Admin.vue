<script setup lang="ts">
import { computed, defineAsyncComponent, onMounted, ref } from 'vue'
import { api, type Profile } from './api'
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
const stats = ref<{ roles: Group[]; categories: Group[] } & Record<string, unknown>>()
const colors = ['#235aa4', '#21a28c', '#ecac4f']
const ring = computed(() => {
  const groups = stats.value?.roles || []
  let start = 0
  const total = groups.reduce((n, g) => n + g.n, 0)
  return (
    'conic-gradient(' +
    groups
      .map((g, i) => {
        const end = start + (360 * g.n) / total
        const part = colors[i] + ' ' + start + 'deg ' + end + 'deg'
        start = end
        return part
      })
      .join(',') +
    ')'
  )
})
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
const q = ref(''),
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
  if (view === 'accounts') people.value = await api(path)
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
function upload(e: Event) {
  const input = e.target as HTMLInputElement
  const file = input.files?.[0]
  if (!file) return
  const data = new FormData()
  data.append('file', file)
  input.value = ''
  void run(async () => {
    const result = await api<{ count: number }>(base + 'import', { method: 'POST', body: data })
    message.value = '已导入 ' + result.count + ' 个账号'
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
onMounted(() => run(load))
</script>
<template>
  <div class="management console">
    <header>
      <a class="brand" href="/admin/">智慧学工　<span>管理端</span></a
      ><a href="/profile">{{ profile.login }} · 个人信息</a
      ><button @click="$emit('logout')">退出登录</button>
    </header>
    <div class="layout">
      <nav aria-label="管理端">
        <template v-for="(title, key) in pages" :key="key">
          <small v-if="key === 'dashboard'">数据管理</small
          ><small v-if="key === 'tasks'">系统管理</small>
          <a :href="'?view=' + key" :aria-current="view === key ? 'page' : undefined">{{ title }}</a>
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
            <section class="sheet">
              <h2>已发布资料分类</h2>
              <p v-if="!stats.categories.length">暂无已发布资料</p>
              <div class="bar" v-for="g in stats.categories" :key="g.label">
                {{ g.label }}<i :style="{ width: (100 * g.n) / stats.categories[0].n + '%' }"></i
                ><b>{{ g.n }}</b>
              </div>
            </section>
            <section class="sheet">
              <h2>账号身份分布</h2>
              <div class="ring" :style="{ background: ring }">
                <b>{{ stats.users }}</b>
              </div>
              <p v-for="(g, i) in stats.roles" :key="g.label">
                <span :style="{ color: colors[i] }">●</span>　{{ roles[g.label] }}　{{ g.n }}
              </p>
            </section>
          </div>
        </template>
        <template v-if="view === 'upload'">
          <p>
            上传身份　{{ roles[profile.role] }} · {{ profile.login }}　业务表格归属
            {{ profile.department }}
          </p>
          <MaterialSubmit />
          <div class="sheet"><AnalysisOptions upload-only /></div>
        </template>
        <MaterialReview v-if="view === 'review'" />
        <TaskQueue v-if="view === 'tasks'" />
        <template v-if="view === 'accounts' || view === 'materials'">
          <form class="line" @submit.prevent="search()">
            <input
              type="search"
              v-model="q"
              :placeholder="view === 'accounts' ? '搜索账号、姓名、学院' : '搜索标题、版本、上传人'"
            /><button :disabled="busy">搜索</button>
            <button v-if="view === 'accounts'" type="button" class="primary" @click="edit()">
              新增账号
            </button>
            <a v-else href="?view=upload">上传版本</a>
          </form>
        </template>
        <template v-if="view === 'accounts'">
          <details class="sheet">
            <summary>Excel 批量导入</summary>
            <p>
              第一张工作表填写学号或工号（文本格式）、姓名、学院。可以补充岗位、年级、专业、班级、学生工作、电话、邮箱。每次最多
              1000 人。重复账号会终止整批导入。
            </p>
            <input type="file" :disabled="busy" accept=".xlsx" @change="upload" />
          </details>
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
                  <th>姓名 / 账号</th>
                  <th>身份</th>
                  <th>学院 / 岗位</th>
                  <th>状态</th>
                  <th>管理</th>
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
