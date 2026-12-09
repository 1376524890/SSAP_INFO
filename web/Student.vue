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
        <p class="eyebrow">学生服务</p>
        <h1>学工问答</h1>
        <p>问政策、办事流程、实习就业和学院活动</p>
      </div>
      <Ask student />
    </main>
  </div>
</template>
