<script setup lang="ts">
import { onMounted, onUnmounted, ref, shallowRef, type Component } from 'vue'
import { api, type Profile } from './api'

const profile = ref<Profile>()
const workspace = shallowRef<Component>()
const phase = ref<'identity' | 'workspace'>('identity')
const pending = ref<'switch' | 'logout'>()
const error = ref('')
const bootError = ref(false)
function revalidateRestoredPage(event: PageTransitionEvent) {
  if (event.persisted) window.location.reload()
}
onUnmounted(() => window.removeEventListener('pageshow', revalidateRestoredPage))
onMounted(async () => {
  window.addEventListener('pageshow', revalidateRestoredPage)
  try {
    const account = await api<Profile>('/api/me')
    const load = account.must_change || ['/profile','/password'].includes(location.pathname)
      ? () => import('./Profile.vue') : account.role === 'admin' ? () => import('./Admin.vue') : account.role === 'student' ? () => import('./Student.vue') : () => import('./Staff.vue')
    if (account.must_change || location.pathname === '/profile' || location.pathname === '/password')
      document.title = '智慧学工 · 个人信息'
    else if (account.role === 'admin') document.title = '智慧学工 · 管理端'
    profile.value = account
    phase.value = 'workspace'
    workspace.value = (await load()).default
  } catch {
    bootError.value = true
  }
})
function retry() {
  window.location.reload()
}
async function switchSpace(role: Profile['role']) {
  if (pending.value || role === profile.value?.role) return
  pending.value = 'switch'
  error.value = ''
  try {
    const {home} = await api<{home: string}>('/api/session/space', {
      method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({role}),
    })
    window.location.replace(home)
  } catch (failure) {
    error.value = (failure as Error).message
    pending.value = undefined
  }
}
async function logout() {
  if (pending.value) return
  pending.value = 'logout'
  error.value = ''
  try {
    await api('/api/logout', { method: 'POST' })
    window.location.replace('/login')
  } catch (failure) {
    error.value = (failure as Error).message
    pending.value = undefined
  }
}
</script>

<template>
  <div v-if="pending" class="portal-route-progress" role="status">
    <span class="visually-hidden">{{ pending === 'switch' ? '正在切换工作区' : '正在退出登录' }}</span>
    <span aria-hidden="true"></span>
  </div>
  <p v-if="error" role="alert" class="global-error">{{ error }}</p>
  <section v-if="!workspace" class="portal-boot" aria-label="智慧学工">
    <div class="portal-card">
      <div class="portal-emblem" aria-hidden="true"></div>
      <p class="portal-brand">智慧学工</p>
      <template v-if="bootError">
        <p class="portal-status" role="alert">暂时无法打开工作区</p>
        <p class="portal-note">请检查网络后重试。</p>
        <button class="button secondary portal-retry" type="button" @click="retry">重新加载</button>
      </template>
      <template v-else>
        <p class="portal-status" role="status">{{ phase === 'identity' ? '正在连接学工平台' : profile?.role === 'admin' ? '正在打开管理端' : profile?.role === 'teacher' ? '正在打开教师工作台' : '正在打开学生服务' }}</p>
        <div class="portal-track" aria-hidden="true"><span></span></div>
      </template>
    </div>
  </section>
  <Transition name="portal-reveal">
    <component v-if="workspace && profile" :is="workspace" :profile="profile" @logout="logout" @switch-space="switchSpace" />
  </Transition>
</template>

<style scoped>
.portal-boot {
  min-height: 100vh; min-height: 100dvh; display: grid; place-items: center;
  padding: 24px; color: var(--blue);
  background: radial-gradient(ellipse at 68% 20%, var(--border) 0%, transparent 56%), #f0f5fa;
}
.portal-card {
  width: min(100%, 356px); padding: 32px 24px 29px; text-align: center;
  border: 1px solid var(--border); border-radius: 20px; background: #fffffff2;
  box-shadow: 0 16px 48px #173c6520;
}
.portal-emblem {
  display: grid; place-items: center; width: 48px; height: 48px; margin: 0 auto 13px;
  border-radius: 13px; background: var(--blue); color: var(--surface);
  box-shadow: 0 7px 16px #234b7840;
}
.portal-emblem :deep(svg) { width: 25px; height: 25px; }
.portal-brand { font-size: 1.16rem; font-weight: 750; letter-spacing: .04em; }
.portal-status { margin-top: 5px; color: var(--muted); font-size: .87rem; }
.portal-note { font-size: .8rem; color: var(--muted); }
.portal-retry { margin-top: 14px; }
.portal-track, .portal-route-progress {
  overflow: hidden; background: var(--border);
}
.portal-track { width: min(100%, 148px); height: 4px; margin: 18px auto 0; border-radius: 99px; }
.portal-route-progress { position: fixed; inset: 0 0 auto; height: 3px; z-index: 1000; pointer-events: none; }
.portal-track > span, .portal-route-progress > span:last-child {
  display: block; height: 100%; width: 42%; border-radius: inherit;
  background: linear-gradient(90deg, var(--blue), var(--muted));
  animation: portal-progress 1.25s ease-in-out infinite;
}
@keyframes portal-progress { from { transform: translateX(-105%); } to { transform: translateX(345%); } }
.portal-reveal-enter-active { transition: opacity .17s ease-out; }
.portal-reveal-enter-from { opacity: 0; }
@media (prefers-reduced-motion: reduce) {
  .portal-track > span, .portal-route-progress > span:last-child { animation: none; margin-inline: auto; }
  .portal-reveal-enter-active { transition: none; }
  .portal-reveal-enter-from { opacity: 1; }
}
</style>
