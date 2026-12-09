<script setup lang="ts">
import Ask from './Ask.vue'
import Icon from './Icon.vue'
import type { Profile } from './api'

defineProps<{profile: Profile}>()
defineEmits<{logout: []; switchSpace: [role: Profile['role']]}>()
</script>

<template>
  <div class="student-shell student-conversation">
    <header class="student-top">
      <span class="brand-mark" aria-hidden="true"><Icon name="topics" /></span>
      <strong>智汇学工</strong>
      <span v-if="profile.department" class="chip compact">{{ profile.department }}</span>
    <button v-if="profile.available_roles?.includes('teacher')" type="button" class="button secondary" @click="$emit('switchSpace', 'teacher')">切换为教师</button>
      <button type="button" class="link-button" @click="$emit('logout')">退出登录</button>
    </header>
    <main class="student-content">
      <div class="student-hero compact-hero">
        <h1>学工问答</h1>
        <p>政策 · 办事 · 实习就业 · 学院活动</p>
      </div>
      <Ask student />
    </main>
  </div>
</template>

<style scoped>
.student-conversation { background: radial-gradient(ellipse at 80% 4%, #e3edf8aa, transparent 48%), #f4f7fb; }
.student-hero { padding: 10px 0 12px; border-radius: 0; border-bottom: 1px solid #d8e4f0; background: none; color: #143555; }
.student-hero::before { content: none; }
.student-hero h1 { font-size: clamp(1.12rem, 3vw, 1.42rem); }
.student-hero p { color: #506a84; font-size: .83rem; margin-top: 2px; }
.student-content > .ask-mobile { margin-top: 10px; overflow: visible; }
.student-content > .ask-mobile :deep(.turns) { min-width: 0; }
@media (min-height: 500px) {
  .student-conversation :deep(.ask-mobile .turns) { min-height: 0; }
}
</style>
