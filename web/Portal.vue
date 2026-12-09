<script setup lang="ts">
import { defineAsyncComponent, onMounted, onUnmounted, ref } from 'vue'
import { api, type Profile } from './api'
const Student = defineAsyncComponent(() => import('./Student.vue'))
const Staff = defineAsyncComponent(() => import('./Staff.vue'))

const profile = ref<Profile>()
const error = ref('')
function revalidateRestoredPage(event: PageTransitionEvent) {
  if (event.persisted) window.location.reload()
}
onUnmounted(() => window.removeEventListener('pageshow', revalidateRestoredPage))
onMounted(async () => {
  window.addEventListener('pageshow', revalidateRestoredPage)
  try {
    profile.value = await api<Profile>('/api/me')
  } catch (failure) {
    error.value = (failure as Error).message
  }
})
async function switchSpace(role: Profile['role']) {
  if (role === profile.value?.role) return
  error.value = ''
  try {
    const {home} = await api<{home: string}>('/api/session/space', {
      method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({role}),
    })
    window.location.replace(home)
  } catch (failure) {
    error.value = (failure as Error).message
  }
}
async function logout() {
  try {
    await api('/api/logout', { method: 'POST' })
    window.location.replace('/login')
  } catch (failure) {
    error.value = (failure as Error).message
  }
}
</script>

<template>
  <p v-if="error" role="alert" class="global-error">{{ error }}</p>
  <template v-if="profile">
    <Student v-if="profile.role === 'student'" :profile="profile" @logout="logout" @switch-space="switchSpace" />
    <Staff v-else :profile="profile" @logout="logout" @switch-space="switchSpace" />
  </template>
  <p v-else-if="!error" class="global-error" role="status">正在加载学工服务</p>
</template>
