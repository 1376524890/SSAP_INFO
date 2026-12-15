<script setup lang="ts">
import { onMounted, ref } from 'vue'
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
onMounted(async () => {
  if (props.profile.must_change) return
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
        <img v-if="profile.role === 'admin'" src="./folio.webp" width="42" height="42" alt="" />智慧学工</strong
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
    <form class="sheet" @submit.prevent="save(true)">
      <h2>修改密码</h2>
      <p>新密码需要 12 至 256 个字符。修改后所有设备需要重新登录。</p>
      <label
        >当前密码<input v-model="current" required type="password" autocomplete="current-password"
      /></label>
      <label
        >新密码<input
          v-model="password"
          required
          type="password"
          minlength="12"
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
