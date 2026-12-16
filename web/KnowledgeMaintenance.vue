<script setup lang="ts">
import {onMounted, onBeforeUnmount, ref} from 'vue'
import {api} from './api'
import ScheduleDialog from './ScheduleDialog.vue'

interface Plan { frequency:'daily'|'weekly'|'off'; weekday:number; clock:string }
interface Settings extends Plan { next_run:string|null; active:number|null; configured:boolean }
const url = '/api/admin/maintenance'
const emit = defineEmits<{ refreshed:[] }>()
const plan = ref<Settings>()
const schedule = ref<InstanceType<typeof ScheduleDialog>>()
const runDialog = ref<HTMLDialogElement>()
const operation = ref('both')
const busy = ref(false)
const error = ref('')
const jobError = ref('')
const headers = {'Content-Type':'application/json'}
const stamp = (value:string) => new Date(value).toLocaleString('zh-CN',{timeZone:'Asia/Shanghai',hour12:false})
let timer:number
async function load() {
  try {
    const current = await api<Settings>(url)
    if (plan.value?.active && !current.active) emit('refreshed')
    plan.value = current
    error.value = ''
  } catch(e) { error.value=(e as Error).message }
}
async function save(item:Plan) {
  plan.value = await api<Settings>(url+'/schedule',{method:'PUT',headers,body:JSON.stringify(item)})
}
async function start() {
  if (busy.value) return
  busy.value = true
  try {
    const job = await api<{id:number}>(url,{method:'POST',headers,body:JSON.stringify({operation:operation.value})})
    if (plan.value) plan.value.active = job.id
    runDialog.value?.close()
  } catch(e) { jobError.value=(e as Error).message }
  finally { busy.value=false }
}
onMounted(() => {
  void load()
  timer = window.setInterval(()=>{ if (plan.value?.active && !document.hidden) void load() },5000)
})
onBeforeUnmount(()=>clearInterval(timer))
</script>
<template>
  <section class="sheet maintenance" aria-label="知识库维护">
    <div>
      <h2>知识库维护</h2>
      <span v-if="error" role="alert">{{ error }}</span>
      <span v-else-if="!plan">正在读取维护计划…</span>
      <span v-else-if="!plan.configured">Dify 维护工作流尚未配置</span>
      <span v-else-if="plan.active" role="status">维护任务 #{{ plan.active }} 正在处理</span>
      <span v-else-if="plan.next_run">{{ plan.frequency==='daily'?'每日':'每周' }}维护 · 下次 {{ stamp(plan.next_run) }}（北京时间）</span>
      <span v-else>未启用定时维护</span>
    </div>
    <div class="controls">
      <a href="?view=tasks&kind=maintenance">维护记录</a>
      <button type="button" :disabled="!plan" @click="plan && schedule?.open(plan)">定时任务配置</button>
      <button type="button" class="primary" :disabled="!plan?.configured || !!plan.active || busy"
        @click="jobError='';runDialog?.showModal()">立即维护</button>
    </div>
    <ScheduleDialog ref="schedule" maintenance :save="save" />
    <dialog class="sheet run-dialog" ref="runDialog" aria-label="立即维护知识库" @cancel="busy && $event.preventDefault()">
      <form @submit.prevent="start">
        <h2>立即维护知识库</h2>
        <label>维护范围<select v-model="operation" :disabled="busy">
          <option value="both">归档与清理</option><option value="archive">仅归档</option><option value="cleanup">仅清理</option>
        </select></label>
        <p v-if="operation!=='cleanup'">归档已失效资料和发布超过五年、没有明确期限的时效性资料。</p>
        <p v-if="operation!=='archive'">移除超过十年的失效档案和残留索引，保留审核记录。</p>
        <p v-if="jobError" role="alert">{{ jobError }}</p>
        <div class="controls">
          <button type="button" :disabled="busy" @click="runDialog?.close()">取消</button>
          <button class="primary" :disabled="busy">{{ busy?'正在提交…':'确认执行' }}</button>
        </div>
      </form>
    </dialog>
  </section>
</template>
<style scoped>
.maintenance,.controls{display:flex;align-items:center;gap:12px;flex-wrap:wrap}
.maintenance{justify-content:space-between;margin-bottom:14px}
.controls{justify-content:flex-end;gap:8px}
h2{font-size:17px;margin:0 0 6px}
span,p,a{font-size:14px;color:#516780;line-height:1.6}
a{color:#164c94;padding:8px}
.run-dialog{width:min(440px,calc(100vw - 32px));margin:auto;max-height:85dvh;overflow:auto}
.run-dialog::backdrop{background:#0d213f66}
form{display:grid;gap:16px}
p{margin:0}
[role=alert]{color:#ac322a}
</style>
