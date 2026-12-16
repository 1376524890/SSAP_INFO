<script setup lang="ts">
import { onBeforeUnmount, ref } from 'vue'
defineProps<{ stage: string }>()
const start = performance.now()
const seconds = ref(0)
const timer = window.setInterval(() => { seconds.value = Math.floor((performance.now() - start) / 1000) }, 1000)
onBeforeUnmount(() => window.clearInterval(timer))
</script>
<template>
  <div class="answer-stage">
    <i aria-hidden="true"></i>
    <span role="status" aria-live="polite">{{ stage }}</span>
    <time v-if="seconds">{{ seconds }} 秒</time>
  </div>
</template>
<style scoped>
.answer-stage { display:flex; gap:10px; align-items:center; color:var(--blue); width:fit-content;
  max-width:100%; font-size:.87rem; padding:10px 14px; border-radius:14px; background:var(--tint,#eef5fc); }
.answer-stage time { font-size:.76rem; color:var(--muted); font-variant-numeric:tabular-nums; white-space:nowrap; }
.answer-stage i { flex:none; width:13px; height:13px; border:2px solid #abc8ea; border-top-color:currentColor;
  border-right-color:currentColor; border-radius:50%; animation:turn .95s linear infinite; }
@keyframes turn { to { transform:rotate(1turn) } }
@media (prefers-reduced-motion:reduce) { .answer-stage i { animation:none; } }
</style>
