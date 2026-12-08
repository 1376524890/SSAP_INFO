<script setup lang="ts">
import { nextTick, onBeforeUnmount, ref } from 'vue'
import Icon from './Icon.vue'
import StudentAnswerText from './StudentAnswerText.vue'
import { api, dateTime, params, type Answer, type Citation } from './api'

const props = defineProps<{ student: boolean; collectStatistics?: boolean }>()
const draft = ref((params.get('q') ?? '').slice(0, 600))
const context = ref<{document: string; title: string}>()
const composer = ref<HTMLInputElement>()

function suggest(text: string) {
  draft.value = text
  composer.value?.focus()
}

function follow(source: Citation) {
  if (!source.document) return
  context.value = {document: source.document, title: source.title}
  composer.value?.focus()
}

function clearContext() {
  context.value = undefined
  error.value = ''
  composer.value?.focus()
}
const pendingQuestion = ref('')
const attemptedQuestion = ref('')
const filePicker = ref<HTMLInputElement>()
type SelectedFile = { file: File; preview: string }
const selectedFiles = ref<SelectedFile[]>([])
const attachmentIssue = ref('')
const fileTypes = /\.(png|jpe?g|webp|pdf|docx|xlsx|pptx|txt|md|csv)$/i
const previewTypes = /^(image\/(png|jpeg|webp))$/
function chooseFiles(event: Event) {
  const input = event.target as HTMLInputElement
  attachmentIssue.value = ''
  const rejected = []
  for (const file of Array.from(input.files ?? [])) {
    if (!fileTypes.test(file.name) || file.size === 0 || file.size > 10 * 1024 * 1024 || selectedFiles.value.length >= 3) {
      rejected.push(file.name)
      continue
    }
    if (selectedFiles.value.some(item => item.file.name === file.name && item.file.size === file.size && item.file.lastModified === file.lastModified)) continue
    selectedFiles.value.push({file,preview:previewTypes.test(file.type) ? URL.createObjectURL(file) : ''})
  }
  if (rejected.length) attachmentIssue.value = '部分文件未添加：最多 3 个，每个不超过 10 MB，仅支持所列格式。'
  input.value = ''
}
function removeFile(index: number) {
  const item = selectedFiles.value[index]
  if (item?.preview) URL.revokeObjectURL(item.preview)
  selectedFiles.value.splice(index, 1)
}
onBeforeUnmount(() => selectedFiles.value.forEach(item => { if (item.preview) URL.revokeObjectURL(item.preview) }))
function studentState(answer: Answer) {
  const status = (answer as Answer & {status?: string}).status
  if (status === 'clarify') return '需要补充'
  if (status === 'partial') return '部分已确认'
  if (status === 'conflict') return '口径待核'
  if (status === 'no_evidence' || answer.mode === 'unanswered') return '暂无适用依据'
  if (status === 'unavailable' || answer.mode === 'unavailable') return '服务暂不可用'
  if (answer.mode === 'evidence') return '已审核依据'
  return answer.sources.length ? '问答结果' : '答复'
}
const busy = ref(false)
const error = ref('')
const history = ref<HTMLElement>()
const turns = ref<{question: string; answer: Answer}[]>([])

async function send() {
  const submittedDraft = draft.value
  const text = submittedDraft.trim()
  if (busy.value || text.length < 2) return
  if (props.student && selectedFiles.value.length) return
  attemptedQuestion.value = text
  pendingQuestion.value = text
  busy.value = true
  draft.value = ''
  error.value = ''
  try {
    const answer = await api<Answer>('/api/questions', {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({
        text, document: props.student ? context.value?.document : params.get('document') ?? '',
        event_id: props.student && props.collectStatistics ? crypto.randomUUID() : undefined,
      }),
    })
    turns.value.push({question: text, answer})
    await nextTick()
    if (props.student && history.value?.lastElementChild) {
      const box = history.value.getBoundingClientRect()
      const latest = history.value.lastElementChild.getBoundingClientRect()
      history.value.scrollTop += latest.top - box.top
    }
  } catch (failure) {
    // Restore a failed question only if the user has not started the next one.
    if (!draft.value) draft.value = submittedDraft
    error.value = (failure as Error).message
  } finally {
    pendingQuestion.value = ''
    busy.value = false
  }
}
</script>

<template>
  <div class="ask-card" :class="{'ask-mobile': student}">
    <div v-if="!turns.length" class="card ask-welcome">
      <span class="shortcut-icon"><Icon name="ask" /></span>
      <h2>{{ student ? '今天想办什么？' : '查询本院议题和授权工作资料' }}</h2>
      <div class="chips">
        <button type="button" class="chip" v-for="example in (student
          ? ['实习证明需要准备哪些材料？', '就业协议与实习协议有什么区别？', '学院活动怎么报名？']
          : ['本院近期有哪些实习就业议题？', '议题事件数是怎么算出来的？'])"
          :key="example" @click="suggest(example)">{{ example }}</button>
      </div>
    </div>
    <div ref="history" class="turns" aria-live="polite" :aria-busy="busy">
      <article v-for="(turn, index) in turns" :key="index" class="turn">
        <p class="question">{{ turn.question }}</p>
        <div class="card answer-card" :class="{ notice: ['unanswered', 'unavailable'].includes(turn.answer.mode) }">
          <h2 :class="{ 'answer-status': student }">{{ student ? studentState(turn.answer) : (turn.answer.mode === 'evidence' ? '已审核依据' : '问答结果') }}</h2>
          <StudentAnswerText v-if="student" :text="turn.answer.answer" /><p v-else class="preserve">{{ turn.answer.answer }}</p>
          <p v-if="turn.answer.sources.length" class="source-heading">依据与出处 <span>{{ turn.answer.sources.length }} 项</span></p>
          <ol v-if="turn.answer.sources.length" class="citations">
            <li v-for="source in turn.answer.sources" :key="source.title + source.version">
              <strong>{{ source.title }}</strong>
              <div class="muted">{{ source.publisher }} ／ {{ source.version }}<span v-if="source.effective_on"> ／ {{ source.effective_on }}生效</span></div>
              <p class="muted">适用范围：{{ source.audience }}</p>
              <template v-if="student && source.activity">
                <p v-if="source.activity.activity_at" class="muted">时间：{{ dateTime(source.activity.activity_at) }}<span v-if="source.activity.activity_end_at"> 至 {{ dateTime(source.activity.activity_end_at) }}</span></p>
                <p v-if="source.activity.location" class="muted">地点：{{ source.activity.location }}</p>
              </template>
              <details v-if="student && source.service_fields?.length" class="inline-guide">
                <summary>办理要点</summary>
                <div class="guide-checklist">
                  <section v-for="field in source.service_fields" :key="field.label">
                    <h3>{{ field.label }}</h3>
                    <component v-if="field.items.length" :is="field.label === '办理步骤' ? 'ol' : 'ul'">
                      <li v-for="(item, index) in field.items" :key="index">{{ item }}</li>
                    </component>
                    <p v-else class="muted">现行指引未说明，请向负责部门核实。</p>
                  </section>
                </div>
              </details>
              <p v-if="source.excerpt && (!student || !source.service_fields?.length)" class="preserve">{{ source.excerpt }}</p>
              <div class="actions">
                <a class="source-link" :href="source.citation_url || source.original_url" :target="source.original_url.startsWith('/') ? undefined : '_blank'" rel="noopener noreferrer">{{ source.original_url === '/staff/definitions' ? '查看数据口径' : '查看原文' }}</a>
                <button v-if="student && source.service_guide && source.document" type="button" class="source-link follow-link" :disabled="busy" @click="follow(source)">继续问这件事</button>
                <a v-if="source.official_entry_url" class="source-link official-link" :href="source.official_entry_url" target="_blank" rel="noopener noreferrer">{{ student && source.activity ? '官方活动入口' : '官方办理入口' }} ↗</a>
              </div>
            </li>
          </ol>
          <a v-if="student && turn.answer.official_entry_url && ['unanswered', 'unavailable'].includes(turn.answer.mode)" class="source-link official-link" :href="turn.answer.official_entry_url" target="_blank" rel="noopener noreferrer">前往官方渠道核实 ↗</a>
        </div>
      </article>
    </div>
    <div v-if="student && busy" class="pending-message" role="status">
      <strong>正在查找可用依据</strong><span v-if="pendingQuestion">{{ pendingQuestion }}</span>
    </div>
    <form @submit.prevent="send" class="ask-form">
      <p v-if="error" role="alert" class="notice ask-error">{{ error }}</p>
      <button v-if="student && error && !busy && draft.trim() === attemptedQuestion" type="button" class="source-link follow-link" @click="send">重试上一问</button>
      <div v-if="context" class="ask-guide-context">
        <span>正在追问：{{ context.title }}</span>
        <button type="button" class="link-button" :disabled="busy" @click="clearContext">换个问题</button>
      </div>
      <div v-if="student && selectedFiles.length" class="attachment-tray">
        <ul aria-label="本地附件预览">
          <li v-for="(item, index) in selectedFiles" :key="item.file.name + item.file.lastModified">
            <img v-if="item.preview" :src="item.preview" alt=""><Icon v-else name="guide" />
            <span :title="item.file.name">{{ item.file.name }}</span>
            <button type="button" :aria-label="'移除 ' + item.file.name" @click="removeFile(index)">×</button>
          </li>
        </ul>
        <p role="status">当前只能预览。问答服务暂不接收附件，移除后可发送文字。</p>
      </div>
      <p v-if="student && attachmentIssue" role="alert" class="attachment-issue">{{ attachmentIssue }}</p>
      <label class="sr-only" for="question">输入问题</label>
      <div class="input-row">
        <template v-if="student">
          <input type="file" ref="filePicker" hidden multiple accept=".png,.jpg,.jpeg,.webp,.pdf,.docx,.xlsx,.pptx,.txt,.md,.csv" @change="chooseFiles">
          <button type="button" class="attach-button" aria-label="选择图片或文件" title="选择图片或文件" :disabled="busy" @click="filePicker?.click()">+</button>
        </template>
        <input id="question" ref="composer" v-model="draft" maxlength="600" minlength="2" placeholder="输入问题" required>
        <button class="button" :disabled="busy || (student && selectedFiles.length > 0)">{{ busy ? '查询中' : '发送' }}</button>
      </div>
    </form>
  </div>
</template>

<style scoped>
.answer-status { color: #274d74; font-size: .83rem; display: inline-flex; align-items: center; gap: 6px; background: #edf4fc; padding: 4px 8px; border-radius: 6px; }
.answer-status::before { content: ""; width: 6px; height: 6px; border-radius: 50%; background: currentColor; }
.notice .answer-status { color: #70491a; background: #f9ebd4; }
.pending-message { flex: none; border: 1px solid #d7e6f5; background: #f4f9ff; border-radius: 9px; padding: 9px 12px; display: grid; gap: 3px; color: #2b537a; font-size: .82rem; }
.pending-message span { overflow: hidden; white-space: nowrap; text-overflow: ellipsis; }
.attach-button { flex: 0 0 43px; border: 1px solid #c5d8ec; border-radius: 9px; background: #edf4fc; color: #205380; font-size: 1.45rem; line-height: 1; }
.attach-button:hover:not(:disabled) { background: #daeafa; }
.attachment-tray { padding-bottom: 8px; }
.attachment-tray ul { display: flex; flex-wrap: wrap; gap: 6px; margin: 0 0 5px; padding: 0; list-style: none; }
.attachment-tray li { display: flex; align-items: center; gap: 6px; min-width: 0; max-width: 100%; padding: 4px 6px; border: 1px solid #dce6f2; border-radius: 7px; font-size: .78rem; }
.attachment-tray li span { overflow: hidden; white-space: nowrap; text-overflow: ellipsis; }
.attachment-tray img { width: 25px; height: 25px; object-fit: cover; border-radius: 3px; }
.attachment-tray li button { border: 0; background: transparent; color: #2e5277; font-size: 1.15rem; padding-inline: 5px; }
.attachment-tray p, .attachment-issue { color: #475f78; font-size: .74rem; }
.attachment-issue { padding: 5px; color: #8b392c; }
</style>
