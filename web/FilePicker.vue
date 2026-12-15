<script setup lang="ts">
import Icon from './Icon.vue'
defineProps<{ multiple?: boolean; name?: string; accept?: string; label: string; disabled?: boolean }>()
defineEmits<{ change: [event: Event] }>()
</script>
<template>
  <span class="ssap-file-picker">
    <input type="file" :multiple="multiple" :aria-label="label" :accept="accept" :disabled="disabled" @change="$emit('change',$event)" />
    <span class="file-picker-action"><Icon name="upload" />{{ multiple ? '添加文件' : name ? '更换文件' : '选择文件' }}</span>
    <span class="file-picker-name" :title="name">{{ name || '未选择文件' }}</span>
  </span>
</template>
<style scoped>
.ssap-file-picker { display:flex; align-items:center; position:relative; gap:8px; box-sizing:border-box;
  padding:4px; min-height:42px; border:1px solid #cdd9e8; border-radius:9px; background:#f7faff; cursor:pointer; }
.ssap-file-picker:focus-within { outline:2px solid #397ac0; outline-offset:2px; }
.ssap-file-picker input { position:absolute; inset:0; opacity:0; width:100%; height:100%; margin:0; cursor:pointer; }
.ssap-file-picker:has(input:disabled) { opacity:.55; cursor:default; }
.file-picker-action { display:flex; flex:none; align-items:center; gap:5px; padding:5px 9px; border-radius:6px;
  background:#e3effc; color:#184e8d; font-size:13px; font-weight:650; white-space:nowrap; }
.file-picker-action svg { width:15px; height:15px; }
.file-picker-name { color:#435c76; font-size:13px; overflow:hidden; text-overflow:ellipsis; white-space:nowrap; }
</style>
