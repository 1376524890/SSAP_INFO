<script setup lang="ts">
import {computed, ref, watch} from 'vue'
import {api} from './api'

type Stored = {id: string; filename: string; kind: string; can_archive: boolean; ticket_id?: string; archive_status?: string; data_version?: number}
type Draft = {file: File; archive: boolean}
const conversation = defineModel<string>({required:true})
const props = defineProps<{teacher?: boolean; disabled?: boolean}>()
const emit = defineEmits<{table: [attachment: {id:string; filename:string}]}>()
const picker = ref<HTMLInputElement>()
const files = ref<Stored[]>([])
const queued = ref<Draft[]>([])
const error = ref('')
const busy = ref(false)
const uploadLabel = ref('')
const status = ref<Record<string,string>>({})
const types = '.png,.jpg,.jpeg,.webp,.txt,.md,.csv,.json,.pdf,.docx,.xlsx,.pptx'
const labels: Record<string,string> = {pending:'归档审核中', approved:'已审核，等待索引',
  published:'已发布', data_imported:'已结构化入库', withdrawn:'已撤回', superseded:'已替换', needs_edit:'退回修改', rejected:'退回'}
const ids = computed(() => files.value.map(item => item.id))
const reading = ref(false)
let revision = 0
const blocked = computed(() => busy.value || reading.value || queued.value.length > 0)
const tableFile = (item: Stored) => /\.(csv|xlsx)$/i.test(item.filename)

async function refresh() {
  const request = ++revision
  const key = conversation.value
  reading.value = Boolean(key)
  if (!key) { files.value = []; return }
  try {
    const data = await api<Stored[]>('/api/conversations/' + key + '/attachments')
    if (request === revision && conversation.value === key) files.value = data
  } catch (failure) {
    if (request === revision && conversation.value === key) error.value = (failure as Error).message
  } finally { if (request === revision) reading.value = false }
}
watch(conversation, () => { void refresh() }, {immediate:true})

function choose(event: Event) {
  error.value = ''
  const target = event.target as HTMLInputElement
  for (const file of Array.from(target.files ?? [])) {
    if (queued.value.length + files.value.length >= 3) { error.value = '每个对话最多三份有效附件'; break }
    if (file.size < 1 || file.size > 100 * 1024 * 1024) {
      error.value = '每份附件须大于零且不超过 100 MiB'
      continue
    }
    queued.value.push({file, archive:false})
  }
  target.value = ''
}

async function archive(item: Stored) {
  if (tableFile(item)) { emit('table', item); return }
  status.value[item.id] = '正在提交审核'
  try {
    const receipt = await api<{ticket_id:string}>('/api/conversations/attachments/' + item.id + '/archive', {method:'POST'})
    status.value[item.id] = '归档审核中 · 工单 ' + receipt.ticket_id
  } catch (failure) { status.value[item.id] = '归档失败 · ' + (failure as Error).message }
  finally { await refresh() }
}

async function upload(item: Draft) {
  error.value = ''
  busy.value = true
  uploadLabel.value = item.file.name + ' · 上传并提取中'
  const multipart = new FormData()
  multipart.set('file', item.file)
  if (conversation.value) multipart.set('conversation_id', conversation.value)
  multipart.set('purpose', item.archive ? 'archive' : 'session')
  try {
    const uploaded = await api<Stored & {conversation_id:string}>('/api/conversations/attachments', {method:'POST',body:multipart})
    conversation.value = uploaded.conversation_id
    queued.value = queued.value.filter(entry => entry !== item)
    await refresh()
    if (item.archive) await archive(uploaded)
  } catch (failure) { error.value = (failure as Error).message }
  finally { busy.value = false; uploadLabel.value = '' }
}

async function remove(item: Stored) {
  try {
    await api('/api/conversations/attachments/' + item.id, {method:'DELETE'})
    await refresh()
  } catch (failure) { error.value = (failure as Error).message }
}
function clear() { queued.value = []; files.value = []; error.value = ''; status.value = {} }
defineExpose({open: () => picker.value?.click(), clear, ids, blocked, refresh, uploading: busy})
</script>

<template>
  <input ref="picker" hidden multiple type="file" :accept="types" @change="choose">
  <div v-if="queued.length || files.length || error" class="chat-files">
    <ul v-if="queued.length" aria-label="待上传附件">
      <li v-for="(item, index) in queued" :key="index">
        <span>{{ item.file.name }}</span>
        <select v-if="teacher" v-model="item.archive" aria-label="附件用途" :disabled="busy || disabled">
          <option :value="false">仅此对话使用</option><option :value="true">提交归档</option>
        </select>
        <button type="button" :disabled="busy || disabled" @click="upload(item)">上传并提取</button>
        <button type="button" :disabled="busy || disabled" @click="queued.splice(index,1)">移除</button>
      </li>
    </ul>
    <p v-if="uploadLabel" role="status">{{ uploadLabel }}</p>
    <p v-if="error" role="alert">{{ error }}</p>
    <ul v-if="files.length" aria-label="对话附件">
      <li v-for="item in files" :key="item.id">
        <span>{{ item.filename }}</span>
        <span role="status">{{ item.archive_status ? labels[item.archive_status] || item.archive_status :
          status[item.id] || (item.kind === 'ocr' ? 'OCR 摘录可用于问答' : '可用于问答') }}</span>
        <a v-if="item.ticket_id" :href="'/staff/materials?view=review&ticket=' + item.ticket_id">工单 {{ item.ticket_id }}</a>
        <a v-if="item.data_version && item.archive_status === 'data_imported'" :href="'/api/staff/data/versions/' + item.data_version + '/reference'">数据版本 {{ item.data_version }}</a>
        <button v-if="item.can_archive && !item.ticket_id && !item.data_version" type="button" :disabled="busy || disabled || status[item.id] === '正在提交审核'"
          @click="archive(item)">{{ tableFile(item) ? '确认表格映射' : '重试归档' }}</button>
        <button type="button" :disabled="busy || disabled" @click="remove(item)">移除</button>
      </li>
    </ul>
    <button v-if="files.length" class="link-button" type="button" @click="refresh">刷新附件状态</button>
    <small>每份最多 100 MiB，对话材料保留 24 小时。待审材料可用于当前对话，审核发布后才成为正式资料。</small>
  </div>
</template>

<style scoped>
.chat-files ul { list-style: none; margin: 4px 0; padding: 0; }
.chat-files li { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; margin: 4px 0; overflow-wrap: anywhere; }
</style>
