<script setup lang="ts">
import { ref } from 'vue'

type Frequency = 'daily' | 'weekly' | 'off'
interface Plan { frequency: Frequency; weekday: number; clock: string }
const dialog = ref<HTMLDialogElement>()
const draft = ref<Plan>({ frequency: 'off', weekday: 1, clock: '08:00' })
const props = defineProps<{ maintenance?: boolean; save: (plan:Plan) => Promise<void> }>()
const saving = ref(false)
const error = ref('')
const days = ['周一','周二','周三','周四','周五','周六','周日']
function open(plan: Plan) {
  draft.value = { frequency: plan.frequency, weekday: plan.weekday, clock: plan.clock }
  error.value = ''
  dialog.value?.showModal()
}
async function submit() {
  if (saving.value) return
  saving.value = true
  error.value = ''
  try {
    await props.save({...draft.value})
    dialog.value?.close()
  } catch (e) { error.value = (e as Error).message }
  finally { saving.value = false }
}
defineExpose({ open })
</script>
<template>
  <dialog ref="dialog" class="schedule-dialog" aria-label="定时任务配置" @cancel="saving && $event.preventDefault()">
    <form @submit.prevent="submit">
      <h2>{{ maintenance ? '定时维护知识库' : '定时采集' }}</h2>
      <p v-if="maintenance">归档已失效资料，清理超过十年的时效性档案及残留索引。保留审核记录。</p>
      <label>执行频率
        <select v-model="draft.frequency" :disabled="saving">
          <option value="off">不定时执行</option>
          <option value="daily">每日</option>
          <option v-if="maintenance" value="weekly">每周</option>
        </select>
      </label>
      <label v-if="draft.frequency==='weekly'">执行日期
        <select v-model.number="draft.weekday" :disabled="saving">
          <option v-for="(day,i) in days" :value="i+1" :key="day">{{ day }}</option>
        </select>
      </label>
      <label v-if="draft.frequency!=='off'">执行时间（北京时间）
        <input v-model="draft.clock" type="time" required :disabled="saving" />
      </label>
      <p v-if="error" role="alert">{{ error }}</p>
      <footer>
        <button type="button" :disabled="saving" @click="dialog?.close()">取消</button>
        <button type="submit" class="primary" :disabled="saving">{{ saving ? '正在保存…' : '保存设置' }}</button>
      </footer>
    </form>
  </dialog>
</template>
<style scoped>
dialog.schedule-dialog{width:min(420px,calc(100vw - 32px));max-height:85dvh;box-sizing:border-box;border:1px solid #d9e3ef;
  border-radius:20px;box-shadow:0 24px 64px #122b5038;padding:24px;color:#1a324f;background:white}
dialog::backdrop{background:#0d213f66;backdrop-filter:blur(4px)}
form,label{display:grid;gap:8px;min-width:0}
form{gap:18px}
h2,p{margin:0}
h2{font-size:19px}
p,label{font-size:14px;line-height:1.6}
p{color:#52657c}
p[role=alert]{color:#ac322a}
footer{display:flex;justify-content:flex-end;gap:10px}
form :is(button,input,select){box-sizing:border-box;min-height:40px;padding:8px 14px;border-radius:10px;
  font:inherit;border:1px solid #cedbe9;color:inherit;background:#fff}
form :is(input,select){width:100%;min-width:0}
button{cursor:pointer}
form button.primary{color:white;background:#1857a7;border-color:#1857a7}
</style>
