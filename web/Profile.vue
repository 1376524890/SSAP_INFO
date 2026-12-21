<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { api, type Profile } from './api'
import './admin.css'
const props = defineProps<{ profile: Profile }>()
defineEmits<{ logout: [] }>()
const info = ref<Record<string, string>>({})
const name = ref('')
const current = ref(''),
  password = ref(''),
  again = ref('')
const busy = ref(false),
  message = ref('')
const labels: Record<string, string> = {
  grade: '年级',
  major: '专业',
  class_name: '班级',
  work: '学生工作',
}
const roles = { student: '学生', teacher: '教师', admin: '行政管理' }
interface CampusLogin {
  configured: boolean; campus_account: string; has_password: boolean; enabled: boolean
  status: 'unconfigured'|'offline'|'logging_in'|'online'|'error'
  last_error: string; last_login_at: string | null; last_checked_at: string | null
  waiting_jobs: number; max_retries: number; retry_limit: number
  login_attempts_used: number; login_attempt_limit: number; login_attempt_window_minutes: number
}
const campus = ref<CampusLogin>()
const campusAccount = ref('')
const campusPassword = ref('')
const campusEnabled = ref(true)
const campusBusy = ref(false)
const campusNote = ref('')
const campusError = ref('')
let campusInitialized = false
const campusStatusText = computed(() => {
  const value = campus.value
  if (!value || !value.configured) return '未配置校园账号'
  if (value.status === 'online') return '已登录'
  if (value.status === 'logging_in') return '自动登录中（掉线后最多重试 ' + value.retry_limit + ' 次）'
  if (value.status === 'error') return '自动登录未成功'
  return value.enabled ? '未登录 · 采集需要时自动登录' : '未登录 · 自动登录已关闭'
})
const campusStamp = (value?: string | null) =>
  value ? new Date(value).toLocaleString('zh-CN', { timeZone: 'Asia/Shanghai', hour12: false }) : ''
async function loadCampus(initial = false) {
  try {
    const result = await api<CampusLogin>('/api/staff/campus-login')
    campus.value = result
    if (initial && !campusInitialized) {
      campusInitialized = true
      campusAccount.value = result.campus_account || ''
      campusEnabled.value = result.configured ? result.enabled : true
    }
  } catch {
    // 校园账号是可选设置，读取失败不影响个人信息维护。
  }
}
async function saveCampus() {
  campusBusy.value = true; campusNote.value = ''; campusError.value = ''
  try {
    const result = await api<CampusLogin>('/api/staff/campus-login', {
      method: 'PUT', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ account: campusAccount.value.trim(), password: campusPassword.value, enabled: campusEnabled.value }),
    })
    campus.value = result; campusInitialized = true
    campusPassword.value = ''
    campusNote.value = result.enabled
      ? '已保存校园账号，采集任务需要学校认证时会自动登录。'
      : '已保存校园账号，自动登录已关闭。'
  } catch (reason) {
    campusError.value = (reason as Error).message
  } finally { campusBusy.value = false }
}
async function checkCampus() {
  campusBusy.value = true; campusNote.value = ''; campusError.value = ''
  try {
    campus.value = await api<CampusLogin>('/api/staff/campus-login/check', { method: 'POST' })
    campusNote.value = '已检测登录状态。'
  } catch (reason) {
    campusError.value = (reason as Error).message
  } finally { campusBusy.value = false }
}
async function clearCampus() {
  if (!window.confirm('清除已保存的校园账号和学校密码？已经登录的学校会话也会结束。')) return
  campusBusy.value = true; campusNote.value = ''; campusError.value = ''
  try {
    campus.value = await api<CampusLogin>('/api/staff/campus-login', { method: 'DELETE' })
    campusPassword.value = ''
    campusNote.value = '已清除校园账号。'
  } catch (reason) {
    campusError.value = (reason as Error).message
  } finally { campusBusy.value = false }
}
onMounted(async () => {
  if (props.profile.must_change) return
  if (props.profile.role !== 'student') void loadCampus(true)
  try {
    const result = await api<{ info: Record<string, string>; name: string }>('/api/profile')
    info.value = result.info
    name.value = result.name
  } catch (e) {
    message.value = (e as Error).message
  }
})
async function save(change: boolean) {
  if (change && password.value !== again.value) {
    message.value = '两次输入的密码不一致'
    return
  }
  busy.value = true
  try {
    await api(change ? '/api/password' : '/api/profile', {
      method: change ? 'POST' : 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(
        change
          ? { current: current.value, password: password.value }
          : { phone: info.value.phone, email: info.value.email },
      ),
    })
    if (change) location.replace('/login')
    else message.value = '联系方式已保存'
  } catch (e) {
    message.value = (e as Error).message
  } finally {
    busy.value = false
  }
}
</script>
<template>
  <main class="management personal" :class="{ 'admin-personal': profile.role === 'admin' }">
    <header>
      <a v-if="!profile.must_change" :href="profile.home">返回工作区</a><strong :class="{ 'admin-brand': profile.role === 'admin' }">
        <img v-if="profile.role === 'admin'" src="./folio.webp" width="42" height="42" alt="" />智绘学工</strong
      ><button @click="$emit('logout')">退出登录</button>
    </header>
    <h1>{{ profile.must_change ? '首次登录，请设置新密码' : '个人信息' }}</h1>
    <p>
      {{ name }} · {{ roles[profile.role] }} · {{ profile.login }} · {{ profile.department }}
      {{ profile.position }}
    </p>
    <form v-if="!profile.must_change" class="sheet" @submit.prevent="save(false)">
      <template v-for="(title, key) in labels" :key="key"
        ><p v-if="info[key]">{{ title }}　{{ info[key] }}</p></template
      >
      <label>联系电话<input v-model="info.phone" maxlength="32" /></label>
      <label>电子邮箱<input type="email" v-model="info.email" maxlength="128" /></label>
      <button class="primary" :disabled="busy">保存联系方式</button>
    </form>
    <form v-if="!profile.must_change && profile.role !== 'student'" class="sheet campus-account" @submit.prevent="saveCampus">
      <h2>OA 账号管理</h2>
      <p class="campus-hint">校园账号用于本账号的学校 OA 采集任务登录。密码加密保存、不回显；学校要求输入验证码时请在任务页手动完成认证。同一时间只允许一个学校账号登录，每个学校账号 15 分钟内最多尝试登录 3 次（自动与手动合计）。</p>
      <div class="campus-status" :data-state="campus?.status || 'unconfigured'">
        <strong>{{ campusStatusText }}</strong>
        <span v-if="campus?.configured && campus.campus_account">账号 {{ campus.campus_account }}</span>
        <small v-if="campus?.last_checked_at">最近检测 {{ campusStamp(campus.last_checked_at) }}</small>
        <small v-if="campus?.configured">近 {{ campus.login_attempt_window_minutes }} 分钟登录尝试 {{ campus.login_attempts_used }} / {{ campus.login_attempt_limit }} 次</small>
        <small v-if="campus?.configured && campus.waiting_jobs">等待认证任务 {{ campus.waiting_jobs }} 个</small>
      </div>
      <p v-if="campus?.last_error" class="campus-hint campus-error">{{ campus.last_error }}</p>
      <div class="campus-fields">
        <label>学号或工号<input v-model.trim="campusAccount" autocomplete="off" maxlength="128" :disabled="campusBusy" placeholder="学校统一身份认证账号" /></label>
        <label>学校密码<input v-model="campusPassword" type="password" autocomplete="new-password" maxlength="512" :disabled="campusBusy" :placeholder="campus?.has_password ? '已保存，留空则保持不变' : '学校统一身份认证密码'" /></label>
      </div>
      <label class="campus-toggle"><input v-model="campusEnabled" type="checkbox" :disabled="campusBusy" />启用自动登录（采集任务需要学校认证时自动登录，掉线后重试 3 次）</label>
      <div class="campus-actions">
        <button class="primary" :disabled="campusBusy">{{ campusBusy ? '处理中…' : '保存校园账号' }}</button>
        <button type="button" :disabled="campusBusy || !campus?.configured" @click="checkCampus">检测登录状态</button>
        <button type="button" :disabled="campusBusy || !campus?.configured" @click="clearCampus">清除</button>
      </div>
      <p v-if="campusNote" role="status">{{ campusNote }}</p>
      <p v-if="campusError" role="alert" class="campus-error">{{ campusError }}</p>
    </form>
    <form class="sheet" @submit.prevent="save(true)">
      <h2>修改密码</h2>
      <p>新密码需要 8 至 256 个字符，并包含字母、数字和特殊字符。修改后所有设备需要重新登录。</p>
      <label
        >当前密码<input v-model="current" required type="password" autocomplete="current-password"
      /></label>
      <label
        >新密码<input
          v-model="password"
          required
          type="password"
          minlength="8"
          maxlength="256"
          autocomplete="new-password"
      /></label>
      <label
        >确认新密码<input v-model="again" required type="password" autocomplete="new-password"
      /></label>
      <button class="primary" :disabled="busy">修改并重新登录</button>
    </form>
    <p role="status">{{ message }}</p>
  </main>
</template>
<style scoped>
.campus-account {
  display: grid;
  gap: 12px;
}
.campus-account p {
  margin: 0;
}
.campus-hint {
  color: #596a7e;
  font-size: 0.85rem;
  line-height: 1.6;
}
.campus-status {
  display: flex;
  flex-wrap: wrap;
  align-items: baseline;
  gap: 6px 12px;
  font-size: 0.85rem;
}
.campus-status strong {
  color: #215fb3;
}
.campus-status[data-state="online"] strong {
  color: #147259;
}
.campus-status[data-state="error"] strong {
  color: #a43626;
}
.campus-status small,
.campus-status span {
  color: #596a7e;
}
.campus-fields {
  display: grid;
  gap: 10px;
}
@media (min-width: 640px) {
  .campus-fields {
    grid-template-columns: 1fr 1fr;
  }
}
.campus-toggle {
  display: flex;
  align-items: center;
  gap: 8px;
}
.campus-actions {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
}
.campus-error {
  color: #a43626;
}
</style>
