<script setup lang="ts">
import { ref } from 'vue'
import Icon from './Icon.vue'

const login = ref('')
const password = ref('')
const error = ref('')
const busy = ref(false)
const navigating = ref(false)
const revealPassword = ref(false)
async function submit() {
  if (busy.value) return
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
    const { home } = await response.json()
    navigating.value = true
    location.replace(home)
  } catch {
    navigating.value = false
    error.value = '暂时无法连接服务，请重试'
  } finally {
    if (!navigating.value) busy.value = false
  }
}
</script>

<template>
  <div class="sign-in">
    <section class="brand-panel" aria-labelledby="brand-title">
      <div class="brand">
        <span class="brand-mark"><Icon name="topics" /></span>
        <span id="brand-title">智汇学工</span>
      </div>
      <div class="brand-story">
        <p class="brand-headline">校园服务与<br>教师工作台</p>
        <p class="brand-description">查政策、问办事，查看本院议题与工作资料。</p>
      </div>
    </section>

    <section class="access-panel" aria-labelledby="access-title">
      <div class="access-content">
        <h1 id="access-title">账号登录</h1>
        <p class="access-description">学生使用学号，教师使用工号。</p>

        <form class="access-form" @submit.prevent="submit" :aria-busy="busy">
          <label for="login-account">学号／工号</label>
          <input id="login-account" v-model.trim="login" name="username" placeholder="请输入学号或工号" autocomplete="username" required maxlength="128">
          <label for="login-password">密码</label>
          <div class="password-field">
            <input id="login-password" v-model="password" name="password" placeholder="请输入密码" :type="revealPassword ? 'text' : 'password'" autocomplete="current-password" required maxlength="256">
            <button type="button" class="reveal-button" :aria-label="revealPassword ? '隐藏密码' : '显示密码'" @click="revealPassword = !revealPassword">{{ revealPassword ? '隐藏' : '显示' }}</button>
          </div>
          <button type="submit" class="access-button" :disabled="busy">
            <span v-if="busy" class="access-spinner" aria-hidden="true"></span>
            {{ navigating ? '正在打开工作区…' : busy ? '登录中…' : '登录' }}
          </button>
        </form>
        <div class="access-feedback">
          <p v-if="error" role="alert" class="access-error">{{ error }}</p>
          <p v-else-if="busy" role="status" class="visually-hidden">{{ navigating ? '正在打开工作区' : '正在验证账号' }}</p>
        </div>
      </div>
    </section>
  </div>
</template>

<style scoped>
.sign-in {
  display: grid; grid-template-columns: minmax(0, .9fr) minmax(0, 1.1fr);
  min-height: 100dvh; background: var(--paper);
}
.brand-panel {
  display: grid; grid-template-rows: auto 1fr; padding: clamp(28px, 5vw, 80px);
  color: var(--navy); border-right: 1px solid var(--border); background-color: var(--surface);
  background-image: radial-gradient(#7e99b829 1px, transparent 1px);
  background-size: 24px 24px;
}
.brand { display: flex; align-items: center; gap: 11px; font-size: 1.03rem; font-weight: 750; }
.brand-story { align-self: center; padding-block: 25px 80px; }
.brand-headline { font-size: clamp(32px, 4.25vw, 64px); line-height: 1.17; letter-spacing: -.035em; font-weight: 700; }
.brand-description { margin-top: 17px; color: var(--muted); font-size: .96rem; }
.access-panel { display: grid; align-items: center; justify-items: center; padding: clamp(30px, 6vw, 84px); }
.access-content { width: min(100%, 390px); min-width: 0; }
.access-content h1 { margin: 0 0 7px; color: var(--navy); font-size: clamp(28px, 3vw, 42px); letter-spacing: -.03em; }
.access-description { color: var(--muted); font-size: .89rem; }
.access-form { display: grid; grid-template-columns: minmax(0, 1fr); margin-top: 26px; }
.access-form label { margin-bottom: 8px; font-size: 14px; color: #1e354e; font-weight: 600; }
.access-form input { width: 100%; min-height: 48px; border-color: #cbd8e6; border-radius: 10px; font-size: 16px; }
.access-form input + label { margin-top: 16px; }
.password-field { position: relative; min-width: 0; }
.password-field input { padding-inline-end: 68px; }
.reveal-button { position: absolute; inset: 3px 3px 3px auto; min-width: 55px; border: 0; border-radius: 7px; background: transparent; color: #345f87; font-size: 13px; font-weight: 650; }
.reveal-button:hover { background: #e9f0f7; }
.access-button { display: flex; align-items: center; justify-content: center; gap: 9px; width: 100%; min-height: 48px; margin-top: 20px; border: 1px solid var(--navy); border-radius: 10px; color: var(--paper); background: var(--navy); font-weight: 700; letter-spacing: .1em; }
.access-button:hover:not(:disabled) { background: var(--blue); }
.access-button:disabled { opacity: 1; background: #49574d; cursor: wait; }
.access-form :is(input, button):focus-visible { outline: 2px solid #237597; outline-offset: 2px; }
.access-spinner { width: 13px; height: 13px; border: 2px solid #ffffff66; border-top-color: white; border-radius: 50%; animation: access-spin .8s linear infinite; }
@keyframes access-spin { to { transform: rotate(360deg); } }
@media (prefers-reduced-motion: reduce) { .access-spinner { animation: none; } }
.access-feedback { min-height: 64px; padding-top: 10px; }
.visually-hidden { position:absolute; width:1px; height:1px; padding:0; overflow:hidden; clip-path:inset(50%); white-space:nowrap; }
.access-error { margin: 0; padding: 10px 12px; border: 1px solid #ead0ce; border-radius: 8px; background: #fff4f3; color: #94372e; font-size: 14px; }
@media (max-width: 760px) {
  .sign-in { grid-template-columns: minmax(0, 1fr); grid-template-rows: auto 1fr; }
  .brand-panel { grid-template-rows: auto; padding: 20px 24px; border-right: 0; border-bottom: 1px solid var(--border); }
  .brand-story { display: none; }
  .access-panel { align-items: start; padding: clamp(28px, 6vh, 54px) 24px 60px; }
}
@media (max-height: 500px) {
  .access-panel { padding-top: 28px; padding-bottom: 28px; }
}
</style>
