<script setup lang="ts">
import { onBeforeUnmount, ref } from 'vue'

type State = {stage:'waiting'|'login'|'verify'|'ready'; image?:string; reason?:string}
const emit = defineEmits<{finished:[]}>()
const modal = ref<HTMLDialogElement>()
const state = ref<State>({stage:'waiting'})
const account = ref(''), password = ref(''), code = ref('')
const pending = ref(false), error = ref(''), status = ref('')
const limit = ref(false)
let job = 0
let dialog = ''
let points:number[][] = []

async function call(action:string, extra:Record<string,unknown> = {}) {
  const response = await fetch('/api/staff/oa', {method:'POST', headers:{'Content-Type':'application/json'},
    body:JSON.stringify({dialog,job,action,...extra}), keepalive:action==='close'})
  if (!response.ok) {
    const result = await response.json()
    throw Error(typeof result.detail === 'string' ? result.detail : '公告服务请求失败')
  }
  return response
}

async function update(action:string, extra:Record<string,unknown> = {}) {
  if (pending.value) return
  const current = dialog
  pending.value = true
  error.value = status.value = ''
  limit.value = false
  try {
    for (let i=0; i<12; i++) {
      const response = await (i ? call('poll') : call(action,extra))
      const next:State = await response.json()
      if (current !== dialog) return
      state.value = next
      if (next.stage === 'ready') {
        close(true)
        emit('finished')
        return
      }
      if (next.stage !== 'waiting') return
      status.value = next.reason || '正在等待学校页面…'
      await new Promise(resolve => setTimeout(resolve,1000))
      if (current !== dialog) return
    }
    error.value = (status.value || '学校页面未就绪') + '。请刷新状态或关闭后重新认证。'
    status.value = ''
  } catch (reason) {
    if (current === dialog) {
      const message = (reason as Error).message
      error.value = message
      limit.value = /登录尝试.*上限|登录次数/.test(message)
    }
  } finally {
    if (current === dialog) pending.value = false
  }
}

function open(id:number) {
  if (dialog) return
  job = id
  dialog = crypto.randomUUID()
  modal.value?.showModal()
  void update('open')
}

function close(ready=false) {
  if (!dialog) return
  if (!ready) void call('close').catch(() => { /* Server also expires disconnected windows. */ })
  dialog = account.value = password.value = code.value = error.value = status.value = ''
  limit.value = false

  points = []
  state.value = {stage:'waiting'}
  pending.value = false
  modal.value?.close()
}
onBeforeUnmount(() => close())
defineExpose({open})

function login(ignoreLimit = false) {
  void update('login',{account:account.value,password:password.value,override:ignoreLimit})
  password.value = ''
}
function verify() {
  void update('challenge',{code:code.value})
  code.value = ''
}
function point(event:PointerEvent) {
  const box = (event.currentTarget as HTMLImageElement).getBoundingClientRect()
  return [Math.max(0, Math.min(1099, Math.floor((event.clientX-box.left)*1100/box.width))),
    Math.max(0, Math.min(739, Math.floor((event.clientY-box.top)*740/box.height)))]
}
function begin(event:PointerEvent) {
  if (pending.value) return
  const target = event.currentTarget as HTMLImageElement
  target.setPointerCapture(event.pointerId)
  points = [point(event)]
}
function finish(event:PointerEvent) {
  if (!points.length) return
  void update('challenge',{points:[...points,point(event)]})
  points = []
}

</script>

<template>
  <Teleport to="body">
    <dialog ref="modal" aria-labelledby="oa-title" @cancel.prevent="close()">
      <header><strong id="oa-title">中央财经大学 · 统一身份认证</strong><button type="button" @click="close()">关闭</button></header>
      <form v-if="state.stage==='login'" @submit.prevent="login()">
        <p>由智绘学工服务器临时打开学校统一身份认证页面。学校密码仅用于本次登录，登录成功后原采集任务自动继续。认证窗口保留 15 分钟，登录会话长期保留，直到学校登录失效或需要重新认证。</p>
        <label>学号或工号<input v-model.trim="account" required autocomplete="off" maxlength="128"></label>
        <label>学校密码<input v-model="password" type="password" required autocomplete="off" maxlength="512"></label>
        <button class="primary" :disabled="pending">登录并继续采集</button>
        <button v-if="limit" type="button" :disabled="pending || !password" @click="login(true)">忽略限制，继续登录</button>
      </form>
      <template v-else-if="state.stage==='verify'">
        <p>请查看学校提示。可直接点击或拖动下方验证控件。需要输入验证码时，请先点击图中的验证码输入框。</p>
        <img :src="'data:image/png;base64,'+state.image" alt="学校认证页面" draggable="false"
          @pointerdown="begin" @pointermove="points.length && points.length < 99 && points.push(point($event))"
          @pointercancel="points=[]" @pointerup="finish">
        <form @submit.prevent="verify">
          <input v-model="code" aria-label="验证码" placeholder="验证码" maxlength="32" required autocomplete="one-time-code">
          <button :disabled="pending">提交验证码</button>
        </form>
        <button :disabled="pending" @click="state={stage:'login'}">重新输入账号密码</button>
      </template>

      <p v-if="pending" role="status">{{ status || '正在连接学校系统…' }}</p>
      <p v-if="error" role="alert">{{ status }} {{ error }}</p>
      <button v-if="!pending && state.stage!=='login'" @click="update('poll')">刷新状态</button>
    </dialog>
  </Teleport>
</template>

<style scoped>
dialog{width:min(850px,94vw);max-height:90vh;box-sizing:border-box;padding:24px;border:none;border-radius:16px;color:#20334c;background:white}
dialog::backdrop{background:#142a4659}
header{display:flex;gap:12px;align-items:center;justify-content:space-between}
form{max-width:420px;margin:16px auto;display:grid;gap:12px}
form input{display:block;width:100%;box-sizing:border-box;padding:10px;border:1px solid #b6c5d7;border-radius:8px}
dialog button{margin:5px;padding:9px 14px;border:0;border-radius:8px;color:#12569a;background:#edf4fb;cursor:pointer}
dialog .primary{background:#145ead;color:white}
dialog button:disabled{opacity:.55;cursor:default}
img{width:100%;touch-action:none;user-select:none}
[role=alert]{color:#a12a22}
</style>
