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
    <header class="brand">
      <span class="brand-mark"><Icon name="topics" /></span>
      <span>智汇学工</span>
    </header>
    <div class="sign-in-grid">
      <section class="brand-panel" aria-labelledby="brand-title">
        <p id="brand-title">校园服务与<br>教师工作台</p>
        <div class="brand-pattern" aria-hidden="true"></div>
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
  </div>
</template>

<style scoped>
.sign-in { width: min(100%, 1440px); margin-inline: auto; padding: 0 var(--gutter) var(--gutter); min-height: 100dvh; }
.brand { display: flex; align-items: center; gap: 9px; min-height: 76px; font-size: 1.02rem; font-weight: 700; }
.sign-in-grid { display: grid; grid-template-columns: minmax(0, 1.04fr) minmax(0, 1fr); min-height: min(690px, calc(100dvh - 120px)); }
.brand-panel {
  position: relative; isolation: isolate; display: flex; align-items: start; flex-direction: column; justify-content: space-between; gap: 28px;
  padding: clamp(24px, 5vw, 72px); border-radius: 24px; overflow: hidden; color: var(--paper); background: var(--navy);
}
.brand-panel p { color: inherit; font-size: clamp(2.5rem, 5vw, 5.5rem); line-height: 1.1; letter-spacing: -.055em; font-weight: 560; }
.brand-pattern {
  width: 100%; height: clamp(110px, 27vh, 250px);
  background: repeating-linear-gradient(90deg, transparent 0 7px, #e7f5c9bf 7px 8px, transparent 8px 13px),
    linear-gradient(133deg, #1b2418, #3e5027 51%, var(--accent) 100%);
  clip-path: polygon(0 82%, 10% 62%, 24% 68%, 42% 28%, 51% 32%, 68% 7%, 82% 16%, 100% 0, 100% 100%, 0 100%);
}
.access-panel { display: grid; place-items: center; padding: clamp(24px, 5vw, 70px); }
.access-content { width: min(100%, 390px); min-width: 0; }
.access-content h1 { margin: 0 0 7px; color: var(--navy); font-size: clamp(28px, 4vw, 48px); letter-spacing: -.05em; font-weight: 580; }
.access-description { color: var(--muted); font-size: .89rem; }
.access-form { display: grid; grid-template-columns: minmax(0, 1fr); margin-top: 26px; }
.access-form label { margin-bottom: 8px; font-size: 14px; color: var(--blue); font-weight: 600; }
.access-form input { width: 100%; min-height: 48px; border-color: var(--border); border-radius: 10px; font-size: 16px; }
.access-form input + label { margin-top: 16px; }
.password-field { position: relative; min-width: 0; }
.password-field input { padding-inline-end: 68px; }
.reveal-button { position: absolute; inset: 3px 3px 3px auto; min-width: 55px; border: 0; border-radius: 7px; background: transparent; color: var(--blue); font-size: 13px; font-weight: 650; }
.reveal-button:hover { background: #e9f0f7; }
.access-button { display: flex; align-items: center; justify-content: center; gap: 9px; width: 100%; min-height: 48px; margin-top: 20px; border: 1px solid var(--navy); border-radius: 28px; color: var(--paper); background: var(--navy); font-weight: 700; letter-spacing: .1em; }
.access-button:hover:not(:disabled) { background: var(--blue); }
.access-button:disabled { opacity: 1; background: #49574d; cursor: wait; }
.access-form :is(input, button):focus-visible { outline: 2px solid var(--blue); outline-offset: 2px; }
.access-spinner { width: 13px; height: 13px; border: 2px solid #ffffff66; border-top-color: white; border-radius: 50%; animation: access-spin .8s linear infinite; }
@keyframes access-spin { to { transform: rotate(360deg); } }
@media (prefers-reduced-motion: reduce) { .access-spinner { animation: none; } }
.access-feedback { min-height: 64px; padding-top: 10px; }
.visually-hidden { position:absolute; width:1px; height:1px; padding:0; overflow:hidden; clip-path:inset(50%); white-space:nowrap; }
.access-error { margin: 0; padding: 10px 12px; border: 1px solid #ead0ce; border-radius: 8px; background: #fff4f3; color: #94372e; font-size: 14px; }
@media (max-width: 760px) {
  .brand { min-height: 62px; }
  .sign-in-grid { grid-template-columns: minmax(0, 1fr); min-height: 0; }
  .brand-panel { padding: 20px; gap: 10px; }
  .brand-panel p { font-size: clamp(1.5rem, 6vw, 2.35rem); }
  .brand-pattern { height: 44px; }
  .access-panel { padding: 26px 8px 0; }
  .access-feedback { min-height: 30px; }
}
</style>
