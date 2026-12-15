<script setup lang="ts">
import { ref, useId } from 'vue'
defineProps<{ title: string; submitLabel: string; rows: { label:string; value: string }[] }>()
defineEmits<{ confirm: [] }>()
const modal = ref<HTMLDialogElement>(), titleId = useId()
function show() { if (!modal.value?.open) modal.value?.showModal() }
function close() { modal.value?.close() }
defineExpose({show,close})
</script>
<template>
  <dialog class="ssap-upload-confirm" ref="modal" :aria-labelledby="titleId">
    <h2 :id="titleId">{{ title }}</h2>
    <p>确认无误后再提交，返回可继续修改。</p>
    <dl><template v-for="row in rows" :key="row.label"><dt>{{ row.label }}</dt><dd>{{ row.value }}</dd></template></dl>
    <slot />
    <footer><button type="button" @click="close">返回修改</button>
      <button type="button" class="confirm" @click="close(); $emit('confirm')">{{ submitLabel }}</button></footer>
  </dialog>
</template>
<style scoped>
.ssap-upload-confirm { margin:auto; width:min(620px,calc(100vw - 28px)); max-height:87dvh; overflow:auto; box-sizing:border-box;
  padding:20px; border:1px solid #d8e4ef; border-radius:14px; color:#142d49; background:#fff; }
.ssap-upload-confirm::backdrop { background:#122c4770; }
h2 { margin:0; font-size:21px; } p { margin:5px 0 12px; color:#506a86; font-size:14px; }
dl { display:grid; grid-template-columns:minmax(68px,auto) 1fr; gap:6px 12px; border-radius:9px; background:#f2f7fd; padding:12px; }
dt { font-weight:640; } dd { margin:0; overflow-wrap:anywhere; }
footer { display:flex; gap:8px; justify-content:flex-end; margin-top:16px; }
footer button { font:inherit; padding:7px 12px; background:#fff; color:#163e68; border:1px solid #cbd9e9; border-radius:8px; cursor:pointer; }
footer .confirm { color:white; background:#205ba4; border-color:#205ba4; }
</style>
