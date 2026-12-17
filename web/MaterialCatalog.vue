<script setup lang="ts">
import {onMounted, ref} from 'vue'
import {api} from './api'

type RecordRow = {id:number; document:string; title:string; version:string; source:string; state:string; index:string;
  effective_on:string; expires_on?:string; data_version?:number; period?:string; ticket_id?:number}
const files = ref<Array<{id:string; filename:string; title:string; school:boolean; status:string}>>([])
const search = ref('')
const records = ref<RecordRow[]>([])
const error = ref('')
const busy = ref(false)
const states: Record<string,string> = {
  pending:'待生效', published:'已生效', superseded:'已替换', expired:'已过期', archived:'过期知识库，仅供参考', directory:'按需查询', withdrawn:'已撤回',
  ready:'索引就绪', retrying:'索引重试中',
}
async function load() {
  busy.value = true
  error.value = ''
  try {
    files.value = await api('/api/staff/files?search=' + encodeURIComponent(search.value.trim()))
    records.value = await api('/api/staff/material-catalog')
  }
  catch (failure) { error.value = (failure as Error).message }
  finally { busy.value = false }
}
onMounted(load)
</script>
<template>
  <section class="card catalog">
    <header><h2>共享原件</h2>
      <form @submit.prevent="load"><input v-model="search" type="search" placeholder="搜索文件名或标题" maxlength="120" />
        <button :disabled="busy">搜索</button></form>
    </header>
    <div class="catalog-table" v-if="files.length">
      <table><thead><tr><th>文件</th><th>可见范围</th><th>状态</th><th>操作</th></tr></thead>
        <tbody><tr v-for="file in files" :key="file.id">
          <td>{{ file.filename }}</td><td>{{ file.school ? '全校教师' : '授权学院' }}</td>
          <td>{{ file.status === 'pending' ? '待审核' : '已审核' }}</td>
          <td><a :href="'/api/staff/files/' + file.id" download>下载原件</a></td>
        </tr></tbody></table>
    </div>
    <p v-else-if="!busy && !error">暂无可查看的原件。</p>
    <header><h2>资料版本与索引</h2><button type="button" :disabled="busy" @click="load">刷新状态</button></header>
    <p v-if="busy" role="status">正在查询</p>
    <p v-if="error" role="alert">{{ error }}</p>
    <p v-if="!busy && !records.length && !error">暂无可查看的版本。</p>
    <div v-if="records.length" class="catalog-table">
      <table>
        <thead><tr><th>资料和版本</th><th>来源与期间</th><th>状态</th><th>关联</th></tr></thead>
        <tbody><tr v-for="row in records" :key="row.id">
          <td>{{ row.title }} · {{ row.document }} / {{ row.version }}</td>
          <td>{{ row.source }} · {{ row.period || row.effective_on }}<span v-if="row.expires_on"> 至 {{ row.expires_on }}</span><span v-else-if="row.state === 'archived'"> · 发布时间较早</span></td>
          <td>{{ states[row.state] || row.state }} · {{ row.index === 'pending' ? '等待索引' : states[row.index] }}</td>
          <td><a v-if="row.ticket_id" :href="'/staff/materials?view=review&ticket=' + row.ticket_id">审核工单</a>
            <a v-else-if="row.data_version && row.state !== 'withdrawn'" :href="'/api/staff/data/versions/' + row.data_version + '/reference'">数据版本</a>
          </td>
        </tr></tbody>
      </table>
    </div>
  </section>
</template>
<style scoped>
.catalog { padding: 16px; }
.catalog header { display:flex; justify-content:space-between; align-items:center; flex-wrap:wrap; gap:8px; }
.catalog-table { overflow-x:auto; }
.catalog table { width:100%; border-collapse:collapse; }
.catalog th,.catalog td { text-align:left; padding:8px; border-bottom:1px solid var(--border); }
</style>
