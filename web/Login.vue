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
        <img src="./folio.webp" class="folio" alt="">
      </section>

      <section class="access-panel" aria-labelledby="access-title">
        <div class="access-content">
          <h1 id="access-title">账号登录</h1>
          <p class="access-description">使用学号或工号进入你的工作区</p>

          <form class="access-form" @submit.prevent="submit" :aria-busy="busy">
            <label for="login-account">学号／工号</label>
            <input id="login-account" v-model.trim="login" name="username" placeholder="请输入学号或工号" autocomplete="username" required maxlength="128">
            <label for="login-password">密码</label>
            <div class="password-field">
              <input id="login-password" v-model="password" name="password" placeholder="请输入密码" :type="revealPassword ? 'text' : 'password'" autocomplete="current-password" required maxlength="256">
              <button type="button" class="reveal-button" :aria-label="revealPassword ? '隐藏密码' : '显示密码'" @click="revealPassword = !revealPassword"><svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6" aria-hidden="true"><path d="M2 12Q12-4 22 12Q12 28 2 12Z"/><circle cx="12" cy="12" r="3"/><path v-if="revealPassword" d="M3 3L21 21"/></svg></button>
            </div>
            <button type="submit" class="access-button" :disabled="busy">
              <span v-if="busy" class="access-spinner" aria-hidden="true"></span>
              {{ navigating ? '正在打开工作区…' : busy ? '登录中…' : '登录' }}<svg v-if="!busy" width="19" height="19" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" aria-hidden="true"><path d="M3 12H21M14 5L21 12L14 19"/></svg>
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

.sign-in {
 min-height:100svh; overflow:clip; position:relative; isolation:isolate; display:grid; align-items:center;
 background:radial-gradient(ellipse at 5% 105%,#fff9ef,transparent 42%),radial-gradient(ellipse at 94% 15%,#eef3ff,transparent 55%),linear-gradient(140deg,#b1d7f6,#d7edff 55%,#c5d8fc);
}
.brand { position:absolute; top:clamp(20px,5vh,58px); left:5vw; display:flex; gap:10px; align-items:center; font-weight:600; font-size:1.15rem; }
.sign-in-grid { width:min(84%,1420px); margin:110px auto 72px; display:grid; grid-template-columns:1fr minmax(370px,40%); align-items:center; }
.brand-panel { min-height:clamp(460px,65vh,700px); position:relative; }
.sign-in .brand-panel #brand-title { position:relative; font-size:clamp(2.2rem,4.5vw,5rem); font-weight:500; letter-spacing:-.035em; line-height:1.2; color:#101e35; }
.folio { position:absolute; width:clamp(440px,46vw,740px); left:11%; top:59%; transform:translateY(-42%); z-index:-1; filter:drop-shadow(8px 32px 24px #1d67bc30); }
.access-panel { padding:clamp(30px,3.6vw,70px); border:1px solid #ffffffce; border-radius:36px; background:linear-gradient(145deg,#ffffffda,#ffffff91); backdrop-filter:blur(28px) saturate(135%); box-shadow:0 32px 76px #426ca217,inset 0 1px white; }
.access-content { width: min(100%, 390px); min-width: 0; }
.access-content h1 { margin: 0 0 7px; color: var(--navy); font-size: clamp(28px, 4vw, 48px); letter-spacing: -.05em; font-weight: 580; }
.access-description { color: var(--muted); font-size: .89rem; }
.access-form { display: grid; grid-template-columns: minmax(0, 1fr); margin-top: 26px; }
.access-form label { margin-bottom: 8px; font-size: .875rem; color: var(--blue); font-weight: 600; }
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
.access-error { margin: 0; padding: 10px 12px; border: 1px solid #ead0ce; border-radius: 8px; background: #fff4f3; color: #94372e; font-size: .875rem; }

.sign-in .access-form :is(input,.access-button) { min-height:54px; }
.access-form input { border:1px solid #d1deee; background:#ffffffd9; border-radius:15px; padding-inline-start:16px; }
.access-form input:focus { outline:3px solid #1976de42; border-color:#0765ca; }
.access-form .reveal-button { display:grid; place-items:center; inset-block:5px; color:#44556e; }
.access-form .access-button { margin-top:28px; font-weight:500; }
.access-feedback {min-height:16px;}
.access-content { margin:auto; }
@media(max-width:820px) {
 .sign-in-grid { grid-template-columns:100%; width:min(92%,490px); margin:84px auto 24px; }
 .brand-panel { min-height:clamp(126px,21vh,194px); }
 .sign-in .brand-panel #brand-title { font-size:clamp(1.6rem,6vw,2rem); padding:18px 0 0 12px; }
 .folio { left:auto; right:0; width:48%; top:48%; }
 .access-panel { padding:28px 24px 16px; border-radius:26px; }
 .access-form { margin-top:19px; }
}
@media(prefers-reduced-transparency:reduce) { .access-panel { background:white; } }
</style>
