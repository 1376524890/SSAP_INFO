<script setup lang="ts">
import { ref } from 'vue'

const login = ref('')
const password = ref('')
const error = ref('')
const busy = ref(false)
async function submit() {
  busy.value = true
  error.value = ''
  try {
    const response = await fetch('/api/login', {
      method: 'POST', headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({login: login.value, password: password.value}),
    })
    if (!response.ok) {
      error.value = response.status === 401 ? '账号或密码错误，或账号已停用' : '登录失败，请重试'
      return
    }
    location.replace((await response.json()).home)
  } catch {
    error.value = '暂时无法连接服务，请重试'
  } finally {
    busy.value = false
  }
}
</script>

<template>
  <div class="login-shell">
    <header class="student-hero"><h1>智汇学工</h1><p>使用学号或工号登录</p></header>
    <section class="card">
      <h2>账号登录</h2>
      <form @submit.prevent="submit">
        <label>学号／工号<input v-model.trim="login" autocomplete="username" required maxlength="128"></label>
        <label>密码<input v-model="password" type="password" autocomplete="current-password" required maxlength="256"></label>
        <button class="button" :disabled="busy">登录</button>
      </form>
      <p v-if="error" role="alert" class="notice">{{error}}</p>
    </section>
  </div>
</template>
