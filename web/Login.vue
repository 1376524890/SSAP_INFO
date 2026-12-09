<script setup lang="ts">
import { ref } from 'vue'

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
      <header class="brand">
        <svg class="brand-icon" width="36" height="36" viewBox="0 0 36 36" fill="none" aria-hidden="true">
          <rect x=".5" y=".5" width="35" height="35" rx="10" stroke="currentColor" opacity=".45" />
          <path d="M8 15 18 9l10 6-10 6L8 15Zm4 3v6l6 3 6-3v-6M28 15v8" stroke="currentColor" stroke-width="1.4" stroke-linecap="round" stroke-linejoin="round" />
        </svg>
        <span id="brand-title">智汇学工</span>
      </header>

      <div class="brand-story">
        <p class="eyebrow"><span aria-hidden="true"></span>校园学工平台</p>
        <p class="brand-headline">让学工服务<br>更近一步</p>
        <p class="brand-description">政策问答、办事指引与教师工作台。</p>
      </div>

      <svg class="brand-art" viewBox="0 0 680 360" fill="none" aria-hidden="true">
        <defs>
          <linearGradient id="login-art-gradient" x1="7" y1="52" x2="621" y2="327" gradientUnits="userSpaceOnUse">
            <stop stop-color="#7ddaff" stop-opacity=".25" />
            <stop offset=".65" stop-color="#b2ecff" />
            <stop offset="1" stop-color="#8aa0ff" stop-opacity=".38" />
          </linearGradient>
        </defs>
        <g stroke="url(#login-art-gradient)">
          <path opacity=".24" d="M0 84h680M0 158h680M0 232h680M0 306h680M116 0v360M225 0v360M334 0v360M443 0v360M552 0v360M661 0v360" />
          <path opacity=".42" d="M24 234c96 0 128-87 220-87s112 114 205 114 128-104 230-104M24 258c96 0 128-87 220-87s112 114 205 114 128-104 230-104M24 210c96 0 128-87 220-87s112 114 205 114 128-104 230-104M24 282c96 0 128-87 220-87s112 114 205 114 128-104 230-104" />
          <path stroke-width="1.8" d="M24 306c96 0 128-158 220-158s112 89 205 89 128-79 230-79" />
          <circle cx="244" cy="148" r="14" opacity=".42" />
          <circle cx="449" cy="237" r="14" opacity=".42" />
        </g>
        <g fill="#ccf3ff"><circle cx="244" cy="148" r="4" /><circle cx="449" cy="237" r="4" /></g>
      </svg>
    </section>

    <section class="access-panel" aria-labelledby="access-title">
      <div class="access-content">
        <p class="access-kicker">统一身份入口</p>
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
      <p class="access-footer">校园学工服务 <span aria-hidden="true">·</span> 统一入口</p>
    </section>
  </div>
</template>

<style scoped>
.sign-in { display: grid; grid-template-columns: minmax(0, .97fr) minmax(360px, 1.03fr); min-height: 100vh; min-height: 100dvh; background: #f5f7fa; }
.brand-panel { position: relative; isolation: isolate; overflow: hidden; display: grid; grid-template-rows: auto 1fr; padding: clamp(32px, 5vw, 84px); color: #f3f8ff; background: radial-gradient(ellipse at 85% 88%, #215787 0%, transparent 59%), linear-gradient(145deg, #101f36, #132d50 76%); }
.brand { display: flex; align-items: center; gap: 12px; font-size: 18px; font-weight: 700; letter-spacing: .05em; }
.brand-icon { color: #d5efff; flex: none; }
.brand-story { align-self: center; padding: 36px 0 clamp(120px, 24vh, 248px); }
.eyebrow { display: flex; align-items: center; gap: 9px; margin-bottom: 18px; font-size: 13px; letter-spacing: .18em; color: #bcd9f1; }
.eyebrow span { height: 2px; width: 23px; background: #94d8f5; }
.brand-headline { font-size: clamp(38px, 4.15vw, 66px); line-height: 1.12; letter-spacing: .025em; font-weight: 700; }
.brand-description { margin-top: 22px; color: #c3d8ee; font-size: clamp(14px, 1.2vw, 17px); }
.brand-art { position: absolute; z-index: -1; inset: auto -2% 0 auto; width: min(105%, 1000px); opacity: .42; pointer-events: none; }
.access-panel { position: relative; display: grid; align-items: center; justify-items: center; padding: 64px clamp(26px, 6vw, 104px) 100px; }
.access-content { width: min(100%, 398px); min-width: 0; }
.access-kicker { font-size: 13px; font-weight: 650; letter-spacing: .12em; color: #365c85; }
.access-content h1 { margin: 10px 0 7px; color: #132842; font-size: clamp(32px, 3.1vw, 46px); letter-spacing: .01em; }
.access-description, .access-footer { color: #506477; font-size: 14px; }
.access-form { display: grid; grid-template-columns: minmax(0, 1fr); margin-top: 26px; }
.access-form label { margin-bottom: 8px; font-size: 14px; color: #1e354e; font-weight: 600; }
.access-form input { width: 100%; min-height: 48px; border-color: #cbd8e6; border-radius: 10px; font-size: 16px; }
.access-form input + label { margin-top: 16px; }
.password-field { position: relative; min-width: 0; }
.password-field input { padding-inline-end: 68px; }
.reveal-button { position: absolute; inset: 3px 3px 3px auto; min-width: 55px; border: 0; border-radius: 7px; background: transparent; color: #345f87; font-size: 13px; font-weight: 650; }
.reveal-button:hover { background: #e9f0f7; }
.access-button { display: flex; align-items: center; justify-content: center; gap: 9px; width: 100%; min-height: 48px; margin-top: 20px; border: 1px solid #1b4e8a; border-radius: 10px; color: #fff; background: #1b4e8a; font-weight: 700; letter-spacing: .1em; }
.access-button:hover:not(:disabled) { background: #143d6e; }
.access-button:disabled { opacity: 1; background: #365b7d; cursor: wait; }
.access-form :is(input, button):focus-visible { outline: 2px solid #237597; outline-offset: 2px; }
.access-spinner { width: 13px; height: 13px; border: 2px solid #ffffff66; border-top-color: white; border-radius: 50%; animation: access-spin .8s linear infinite; }
@keyframes access-spin { to { transform: rotate(360deg); } }
@media (prefers-reduced-motion: reduce) { .access-spinner { animation: none; } }
.access-feedback { min-height: 64px; padding-top: 10px; }
.visually-hidden { position:absolute; width:1px; height:1px; padding:0; overflow:hidden; clip-path:inset(50%); white-space:nowrap; }
.access-error { margin: 0; padding: 10px 12px; border: 1px solid #ead0ce; border-radius: 8px; background: #fff4f3; color: #94372e; font-size: 14px; }
.access-footer { position: absolute; bottom: 26px; padding: 0 16px; text-align: center; font-size: 12px; }
.access-footer span { margin: 0 4px; }
@media (max-width: 760px) {
  .sign-in { grid-template-columns: minmax(0, 1fr); grid-template-rows: auto 1fr; }
  .brand-panel { grid-template-rows: auto; padding: 22px 24px; }
  .brand-story { display: none; }
  .brand-art { width: 72%; inset: auto -3% -50% auto; opacity: .44; }
  .access-panel { align-items: start; padding: clamp(28px, 6vh, 54px) 24px 60px; }
}
@media (max-height: 500px) {
  .access-panel { padding-top: 28px; padding-bottom: 28px; }
  .access-footer { position: static; margin-top: 24px; }
}
</style>
