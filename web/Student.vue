<script setup lang="ts">
import { onBeforeUnmount, onMounted, ref } from 'vue'
import Ask from './Ask.vue'
import type { Profile } from './api'

defineProps<{profile: Profile}>()
defineEmits<{logout: []; switchSpace: [role: Profile['role']]}>()
const collectStatistics = ref(false)
const account = ref<HTMLDetailsElement>()
function dismissAccount(event: PointerEvent) {
  if (event.target instanceof Node && account.value && !account.value.contains(event.target)) account.value.open = false
}
function closeAccount(event: KeyboardEvent) {
  if (event.key !== 'Escape' || !account.value?.open) return
  event.stopPropagation()
  account.value.open = false
  account.value.querySelector('summary')?.focus()
}
onMounted(() => document.addEventListener('pointerdown', dismissAccount))
onBeforeUnmount(() => document.removeEventListener('pointerdown', dismissAccount))
</script>

<template>
  <div class="student-shell student-conversation">
    <header class="student-top">
      <span class="brand-mark" aria-hidden="true"></span>
      <strong>智慧学工</strong>
      <details ref="account" class="student-account" @keydown="closeAccount">
        <summary aria-label="账号设置" aria-controls="student-account-panel">
          <span class="account-avatar" aria-hidden="true">{{ profile.login.slice(0, 1).toUpperCase() }}</span>
          <span class="account-login">{{ profile.login }}</span>
          <span aria-hidden="true">⌄</span>
        </summary>
        <section id="student-account-panel" class="account-panel" aria-labelledby="student-account-heading">
          <h2 id="student-account-heading">学生账号信息</h2>
          <dl><dt>账号</dt><dd>{{ profile.login }}</dd><dt>身份</dt><dd>学生</dd>
            <template v-if="profile.department"><dt>院系</dt><dd>{{ profile.department }}</dd></template>
          </dl>
          <div class="account-privacy">
            <label><input v-model="collectStatistics" type="checkbox" aria-describedby="student-statistics-help">自愿纳入匿名主题统计</label>
            <p id="student-statistics-help">仅记录主题及是否有答复。默认关闭，仅在本次打开的页面生效。</p>
          </div>
          <button v-if="profile.available_roles?.includes('teacher')" type="button" class="link-button" @click="$emit('switchSpace', 'teacher')">切换为教师</button>
          <a class="link-button" href="/profile">个人信息</a>
          <button type="button" class="link-button" @click="$emit('logout')">退出登录</button>
        </section>
      </details>
    </header>
    <main class="student-content">
      <Ask student :collect-statistics="collectStatistics" />
    </main>
  </div>
</template>

<style scoped>
.student-conversation { max-width: none; background: var(--paper); }
.student-conversation .student-content { display: flex; flex-direction: column; width: 100%; max-width: none; padding: 0; min-height: 0; }
.student-top { position: sticky; top: 0; z-index: 10; flex: none; min-height: 72px; padding-inline: var(--gutter); background: var(--paper); }
.student-account { margin-left: auto; position: relative; min-width: 0; }
.student-account summary { min-height: 40px; padding: 3px 9px; display: flex; align-items: center; gap: 7px; list-style: none; cursor: pointer; border: 1px solid var(--border); border-radius: 24px; color: var(--navy); background: var(--paper); }
.student-account summary::-webkit-details-marker { display: none; }
.student-account summary:hover { background: var(--surface); }
.account-avatar { width: 25px; height: 25px; display: grid; place-content: center; border-radius: 50%; background: var(--accent); color: var(--navy); font-weight: 750; }
.account-login { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; max-width: min(200px, 44vw); font-size: .83rem; }
.account-panel { position: absolute; top: calc(100% + 8px); right: 0; width: min(294px, calc(100vw - 36px)); border: 1px solid var(--border); background: #fff; border-radius: 12px; padding: 14px; box-shadow: 0 12px 32px #18375424; color: var(--blue); }
.account-panel h2 { font-size: 1rem; margin: 0 0 9px; }
.account-panel dl { display: grid; grid-template-columns: auto minmax(0, 1fr); gap: 4px 12px; font-size: .83rem; margin: 0 0 11px; }
.account-panel dt, .account-privacy p { color: var(--muted); }
.account-panel dd { margin: 0; overflow-wrap: anywhere; }
.account-privacy { padding: 11px 0; border-block: 1px solid var(--surface); font-size: .82rem; }
.account-privacy label { display: flex; align-items: flex-start; gap: 6px; cursor: pointer; }
.account-privacy input { flex: none; margin-top: 3px; }
.account-privacy p { font-size: .76rem; margin: 4px 0 0; }
.student-top .account-panel .link-button { display: block; padding-inline: 0; margin: 0; min-height: 36px; }
</style>
