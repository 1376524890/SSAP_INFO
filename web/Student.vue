<script setup lang="ts">
import { onBeforeUnmount, onMounted, ref } from 'vue'
import Ask from './Ask.vue'
import Icon from './Icon.vue'
import type { Profile } from './api'

defineProps<{profile: Profile}>()
defineEmits<{logout: []}>()
const consent = ref(false)
const account = ref<HTMLDetailsElement>()
function closeAccount(restoreFocus = false) {
  if (!account.value?.open) return
  account.value.open = false
  if (restoreFocus) account.value.querySelector('summary')?.focus()
}
function dismissAccount(event: PointerEvent) {
  if (event.target instanceof Node && !account.value?.contains(event.target)) closeAccount()
}
onMounted(() => document.addEventListener('pointerdown', dismissAccount))
onBeforeUnmount(() => document.removeEventListener('pointerdown', dismissAccount))
</script>

<template>
  <div class="student-shell student-conversation">
    <header class="student-top">
      <span class="brand-mark" aria-hidden="true"><Icon name="topics" /></span>
      <strong>智汇学工</strong>
      <span class="student-top-label">学生服务</span>
      <details ref="account" class="student-account" @keydown.esc.stop="closeAccount(true)">
        <summary aria-label="账号设置" :title="profile.login">
          <span class="account-avatar" aria-hidden="true">{{ profile.login.slice(0, 1).toUpperCase() }}</span>
          <span class="account-name">{{ profile.login }}</span><span aria-hidden="true" class="account-chevron">⌄</span>
        </summary>
        <section class="account-panel" aria-label="账号信息">
          <strong>账号信息</strong>
          <dl><dt>用户名</dt><dd>{{ profile.login }}</dd><dt>身份</dt><dd>学生</dd><dt>院系</dt><dd>{{ profile.department || '未设置' }}</dd></dl>
          <h2>账号设置</h2>
          <label><input v-model="consent" type="checkbox"> 本页匿名主题统计</label>
          <p>自愿开启，仅记录提问主题及是否得到回答。</p>
        </section>
      </details>
      <button type="button" class="link-button account-logout" @click="$emit('logout')">退出登录</button>
    </header>
    <main class="student-content">
      <div class="student-hero compact-hero">
        <p class="eyebrow"><span aria-hidden="true"></span>校园智能助手</p>
        <h1>学工问答</h1>
        <p>问政策、办事流程、实习就业和学院活动</p>
      </div>
      <Ask student :collect-statistics="consent" />
    </main>
  </div>
</template>

<style scoped>
.student-shell {
  --navy: #132841; --blue: #20568f; --muted: #48617a; --border: #d7e3ef;
  --surface: #f3f7fc; --tint: #e8f1fb;
  width: 100%; max-width: none; background: #f0f5fb; box-shadow: none;
}
/* Keep the texture behind the desktop gutters; the conversation itself stays white. */
@media (min-width: 1080px) {
  .student-shell {
    background-color: #eef4fa;
    background-image:
      repeating-radial-gradient(ellipse at -9% 67%, transparent 0 40px, #628fb326 41px 42px, transparent 43px 65px),
      repeating-radial-gradient(ellipse at 108% 32%, transparent 0 39px, #628fb322 40px 41px, transparent 42px 65px),
      radial-gradient(circle, #7598b93b .8px, transparent 1.15px),
      linear-gradient(118deg, #e6eff8, #f2f6fb 48%, #e6eff8);
    background-size: 100% 100%, 100% 100%, 20px 20px, 100% 100%;
  }
}
.student-top {
  flex: none; min-height: 64px; padding-inline: clamp(16px, 3.2vw, 48px);
  gap: 12px; background: #12243b; color: #f2f7ff; border-color: #294662;
}
.student-top .brand-mark { border: 1px solid #739cc480; color: #dcefff; background: #203c5c; }
.student-top strong { white-space: nowrap; letter-spacing: .04em; }
.student-top-label { border-left: 1px solid #63819e; padding-left: 12px; color: #c8d9ed; font-size: .82rem; }
.student-top .chip { margin-left: auto; color: #e2effc; background: #274362; }
.student-top .link-button { margin-left: 0; color: #e2effc; white-space: nowrap; }
.student-top-label + .link-button { margin-left: auto; }
.student-top .link-button:hover { color: white; }
.student-content {
  width: 100%; max-width: 1040px; margin-inline: auto;
  padding: clamp(14px, 2.6vw, 36px) clamp(14px, 3vw, 38px) max(14px, env(safe-area-inset-bottom));
}
.student-content > * + * { margin-top: 13px; }
.student-hero {
  isolation: isolate; border: 1px solid #ccdff0; border-radius: 16px; color: #132841;
  padding: 10px 17px; background: linear-gradient(103deg, #fff 23%, #e5f0fb);
}
.student-hero::before {
  z-index: -1; inset: 0 0 0 32%; opacity: .75;
  background: repeating-radial-gradient(ellipse at 100% 125%, transparent 0 26px, #6498c748 27px 28px, transparent 29px 48px);
  mask-image: linear-gradient(90deg, transparent, #000);
}
.student-hero .eyebrow { display: flex; align-items: center; gap: 8px; margin: 0 0 2px; font-size: .65rem; color: #375b80; }
.student-hero .eyebrow span { width: 16px; height: 2px; background: #4782b8; }
.student-hero h1 { font-size: clamp(1.12rem, 2.4vw, 1.6rem); letter-spacing: .015em; }
.student-hero p:last-child { color: #475f7b; margin-top: 2px; font-size: .78rem; }
.student-content :deep(.ask-mobile) {
  gap: 11px; padding: clamp(8px, 1.4vw, 16px);
  border: 1px solid #d7e4f1; border-radius: 16px; background: #fff; overflow-x: hidden;
}
.student-content :deep(.ask-welcome) {
  display: grid; align-content: start; gap: 10px; padding: clamp(15px, 2.2vw, 26px);
  background: #fff; border: 0; border-radius: 12px;
}
.student-content :deep(.ask-welcome > *) { margin: 0; }
.student-content :deep(.ask-welcome h2) { font-size: clamp(1.05rem, 2.1vw, 1.35rem); }
.student-content :deep(.ask-welcome .shortcut-icon) { width: 34px; height: 34px; border-radius: 9px; background: #e9f2fc; }
.student-content :deep(.ask-welcome .chips) { display: grid; width: 100%; grid-template-columns: repeat(3, minmax(0,1fr)); gap: 9px; }
.student-content :deep(.ask-welcome .chip) {
  display: flex; gap: 7px; align-items: center; justify-content: space-between; min-height: 47px;
  padding: 8px 11px; border: 1px solid #dbe7f3; border-radius: 9px; background: #f5f9fe; color: #274c73;
}
.student-content :deep(.ask-welcome .chip::after) { content: ""; flex: none; width: 6px; height: 6px; margin-inline: 2px; border-top: 1.5px solid; border-right: 1.5px solid; transform: rotate(45deg); }
.student-content :deep(.ask-welcome .chip:hover) { background: #e8f1fc; }
.student-content :deep(.turns) { flex: 1 1 auto; min-width: 0; padding: 3px 3px 7px; }
.student-content :deep(.question) { padding: 10px 14px; max-width: min(90%, 42rem); color: #eef7ff; background: #1c4d7f; overflow-wrap: anywhere; margin-bottom: 9px; }
.student-content :deep(.answer-card) { min-width: 0; padding: clamp(14px, 2.2vw, 23px); border: 1px solid #d8e4f0; border-left: 3px solid #5e8bb9; border-radius: 13px; }
.student-content :deep(.answer-card.notice) { border-left-color: #b88a51; }
.student-content :deep(.answer-card > .preserve) { line-height: 1.75; }
.student-content :deep(.answer-card .source-heading) { margin-top: 17px; font-weight: 750; color: #2e506f; }
.student-content :deep(.citations) { display: grid; gap: 8px; border-top: 0; padding: 0; list-style: none; }
.student-content :deep(.citations > li) { margin: 0; min-width: 0; padding: 10px 12px; border: 1px solid #dce6f2; border-radius: 9px; background: #f7faff; overflow-wrap: anywhere; }
.student-content :deep(.citations .source-link) { min-height: 36px; }
.student-content :deep(.ask-form) {
  padding: 10px 11px 8px; background: #fff; border: 1px solid #bdd2e6; border-radius: 14px;
  box-shadow: 0 6px 20px #142e4c12;
}
.student-content :deep(.ask-form .input-row input) { width: 0; background: #f7fafd; border-color: #d5e2ef; font-size: 16px; min-height: 46px; }
.student-content :deep(.ask-form .input-row .button) { padding-inline: 20px; min-height: 46px; background: #1d5289; white-space: nowrap; }
.student-content :deep(.ask-form .input-row .button:hover:not(:disabled)) { background: #173f6b; }
.student-content :deep(.ask-form .consent) { margin-top: 7px; color: #485e73; line-height: 1.5; }
@media (min-width: 621px) and (min-height: 660px) {
  .student-content :deep(.ask-welcome) { width: min(100%, 810px); margin: auto; }
  .student-content :deep(.ask-mobile:has(.ask-welcome) .ask-form) { margin-top: 0; }
}
.student-content :deep(.student-history) { padding: 6px 9px; background: #fff; border: 1px solid #dbe6f1; border-radius: 10px; }
@media (max-width: 620px) {
  .student-top { min-height: 57px; gap: 8px; }
  .student-top-label { display: none; }
  .student-top .brand-mark { height: 31px; width: 31px; }
  .student-top .chip { min-width: 0; overflow-wrap: anywhere; }
  .student-top .button { padding-inline: 6px; white-space: nowrap; font-size: .75rem; }
  .student-top .link-button { font-size: .8rem; }
  .student-content :deep(.ask-welcome .chips) { grid-template-columns: minmax(0, 1fr); gap: 6px; }
  .student-content :deep(.ask-welcome .chip) { min-height: 39px; }
}
@media (max-height: 650px) {
  .student-hero { padding: 8px 12px; }
  .student-hero .eyebrow { margin-bottom: 3px; font-size: .66rem; }
  .student-content { padding-top: 10px; }
  .student-content :deep(.ask-welcome) { padding: 11px 12px; gap: 6px; }
  .student-content :deep(.ask-welcome .shortcut-icon) { display: none; }
}
@media (max-height: 499px) {
  .student-conversation { min-height: 100dvh; }
  .student-content { display: flex; flex-direction: column; }
  .student-content :deep(.ask-mobile) { flex: 1; }
}

.student-account { margin-left: auto; position: relative; z-index: 3; }
.student-account summary { display: flex; align-items: center; gap: 7px; border-radius: 8px; min-height: 39px; padding: 4px 7px; color: #eaf4ff; cursor: pointer; list-style: none; }
.student-account summary::-webkit-details-marker { display: none; }
.student-account[open] summary, .student-account summary:hover { background: #254363; }
.account-name { max-width: 12ch; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; font-size: .84rem; }
.account-avatar { display: grid; place-items: center; width: 29px; height: 29px; border-radius: 50%; background: #cfe4fa; color: #1c3b5d; font-weight: 750; font-size: .78rem; flex: none; }
.account-panel { position: absolute; top: calc(100% + 7px); right: 0; width: min(263px, calc(100vw - 24px)); padding: 14px 16px; color: #18334f; background: #fff; border: 1px solid #d4e3f1; border-radius: 12px; box-shadow: 0 10px 35px #10243e30; }
.account-panel dl { grid-template-columns: 4em minmax(0,1fr); font-size: .8rem; overflow-wrap: anywhere; margin: 12px 0; }
.account-panel h2 { padding-top: 10px; border-top: 1px solid #e1eaf3; margin-bottom: 8px; font-size: .9rem; }
.account-panel label { display: flex; align-items: center; gap: 6px; font-size: .8rem; }
.account-panel p { margin-top: 5px; color: #50677e; font-size: .73rem; }
@media (max-width: 420px) {
  .student-top { padding-inline: 10px; gap: 6px; }
  .student-top .account-name { max-width: 7ch; }
  .student-top .account-chevron { display: none; }
  .student-account summary { padding-inline: 4px; }
  .student-account .account-panel { right: -55px; }
}
@media (max-width: 359px) { .student-top .account-avatar { display: none; } }
</style>
