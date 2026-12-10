<script setup lang="ts">
import { nextTick, ref } from 'vue'
import Icon from './Icon.vue'
import ConversationHistory from './ConversationHistory.vue'
import AnswerText from './TeacherAnswerText.vue'
import { api, dateTime, params, UPLOAD_FILE_BYTES, UPLOAD_FILE_MIB, type Answer, type Citation } from './api'

const outcomeLabel = (answer: Answer) => {
  const labels = {clarify: '需要补充', partial: '部分已确认', conflict: '口径待核',
    no_evidence: '暂无适用依据', unavailable: '服务暂不可用'}
  if (answer.status && answer.status !== 'answered') return labels[answer.status]
  return answer.mode === 'evidence' ? '已审核依据' : '问答结果'
}

const props = defineProps<{ student: boolean; collectStatistics?: boolean }>()
const draft = ref((params.get('q') ?? '').slice(0, 600))
const context = ref<{document: string; title: string}>()
const composer = ref<HTMLInputElement>()
const attachmentPicker = ref<HTMLInputElement>()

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
const busy = ref(false)
const error = ref('')
const history = ref<HTMLElement>()
type Turn = {question: string; answer: Answer}
const turns = ref<Turn[]>([])
const historyPanel = ref<InstanceType<typeof ConversationHistory>>()
const conversation = ref('')
const pendingQuestion = ref('')
type Attachment = {file: File; state: 'reading' | 'ready' | 'failed'; text?: string; kind?: 'document' | 'ocr'; truncated?: boolean; error?: string}
const attachments = ref<Attachment[]>([])
const attachmentTypes = '.png,.jpg,.jpeg,.webp,.txt,.md,.csv,.json,.pdf,.docx,.xlsx,.pptx'

async function readAttachment(file: File) {
  const item = attachments.value.find(attachment => attachment.file === file)
  if (!item) return
  item.state = 'reading'
  try {
    const parsed = await api<{text: string; kind: 'document' | 'ocr'; truncated: boolean}>('/api/student/attachments/read', {
      method: 'POST', headers: {'Content-Type': 'application/octet-stream', 'X-Attachment-Name': encodeURIComponent(file.name)},
      body: file,
    })
    Object.assign(item, parsed, {state: 'ready', error: undefined})
  } catch (failure) {
    item.state = 'failed'
    item.error = (failure as Error).message
  }
}

function chooseAttachments(event: Event) {
  const picker = event.target as HTMLInputElement
  error.value = ''
  for (const file of Array.from(picker.files ?? [])) {
    if (!file.size || file.size > UPLOAD_FILE_BYTES) { error.value = `单份文件须大于 0 且不超过 ${UPLOAD_FILE_MIB} MiB。`; continue }
    if (!attachmentTypes.split(',').some(ext => file.name.toLowerCase().endsWith(ext))) {
      error.value = '附件格式不受支持。'
      continue
    }
    if (attachments.value.some(item => item.file.name === file.name && item.file.size === file.size &&
          item.file.lastModified === file.lastModified)) continue
    if (attachments.value.length === 3) { error.value = '每次最多添加三份附件。'; break }
    attachments.value.push({file, state: 'reading'})
    void readAttachment(file)
  }
  picker.value = ''
}


function resetConversation() {
  turns.value = []
  attachments.value = []
  draft.value = ''
  clearContext()
}

async function restoreConversation(saved: Turn[]) {
  turns.value = saved
  await nextTick()
  if (history.value) history.value.scrollTop = history.value.scrollHeight
}

async function send() {
  const submittedDraft = draft.value
  const text = submittedDraft.trim()
  if (busy.value || historyPanel.value?.historyBusy || text.length < 2 ||
      attachments.value.some(item => item.state !== 'ready')) return
  busy.value = true
  pendingQuestion.value = text
  draft.value = ''
  error.value = ''
  void nextTick(() => { if (history.value) history.value.scrollTop = history.value.scrollHeight })
  try {
    const answer = await api<Answer>('/api/questions', {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({
        text, save_history: props.student, conversation_id: conversation.value || undefined,
        document: props.student ? context.value?.document : params.get('document') ?? '',
        attachments: attachments.value.map(item => ({name: item.file.name, text: item.text, kind: item.kind})),
        event_id: props.student && !attachments.value.length && props.collectStatistics ? crypto.randomUUID() : undefined,
      }),
    })
    turns.value.push({question: text, answer})
    attachments.value = []
    if (answer.conversation_id) {
      conversation.value = answer.conversation_id
      // History refresh failure should not turn a successfully stored answer into a retry.
      void historyPanel.value?.refreshHistory()
    }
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
  <ConversationHistory ref="historyPanel" v-model="conversation" :busy="busy" panel-id="student-history-panel"
    class="ask-layout" @reset="resetConversation" @restore="restoreConversation" @failure="error = $event">
    <div class="ask-card" :class="{'ask-mobile': student}">
      <div v-if="student" class="conversation-bar">
        <div><h1>学工问答</h1><p>政策 · 办事 · 实习就业 · 学院活动</p></div>
      </div>
    <div v-if="!turns.length && !pendingQuestion" class="card ask-welcome">
      <span class="shortcut-icon"><Icon name="ask" /></span>
      <h2>{{ student ? '今天想办什么？' : '查询本院议题和授权工作资料' }}</h2>
      <div class="chips">
        <button type="button" class="chip" v-for="example in (student
          ? ['实习证明需要准备哪些材料？', '就业协议与实习协议有什么区别？', '学院活动怎么报名？']
          : ['本院近期有哪些实习就业议题？', '议题事件数是怎么算出来的？'])"
          :key="example" @click="suggest(example)">{{ example }}</button>
      </div>
    </div>
    <p v-if="student && pendingQuestion" class="sr-only" role="status">正在查找相关资料</p>
    <div ref="history" class="turns" aria-live="polite" :aria-busy="busy">
      <article v-for="(turn, index) in turns" :key="index" class="turn">
        <p class="question">{{ turn.question }}</p>
        <div class="card answer-card" :class="{ notice: ['unanswered', 'unavailable'].includes(turn.answer.mode) || turn.answer.status === 'conflict' }">
          <h2>{{ outcomeLabel(turn.answer) }}</h2>
          <AnswerText v-if="student" :text="turn.answer.answer" />
          <p v-else class="preserve">{{ turn.answer.answer }}</p>
          <p v-if="turn.answer.attachment_names?.length">本轮附件 {{ turn.answer.attachment_names.join('、') }}</p>
          <section v-for="(conflict, index) in turn.answer.conflicts" :key="index" class="answer-conflict">
            <h3>{{ conflict.field }}</h3>
            <ul>
              <li v-for="option in conflict.options" :key="option.title">
                <strong>{{ option.title }}</strong>（{{ option.publisher }}）：{{ option.items.join('、') }}
              </li>
            </ul>
          </section>
          <p v-if="turn.answer.pending_fields?.length && turn.answer.status !== 'conflict'" class="muted">
            待核：{{ turn.answer.pending_fields.join('、') }}
          </p>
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
      <article v-if="student && pendingQuestion" class="turn pending-turn">
        <p class="question">{{ pendingQuestion }}</p>
        <p class="answer-progress" aria-hidden="true"><span aria-hidden="true"></span>正在查找相关资料…</p>
      </article>
    </div>
    <form @submit.prevent="send" class="ask-form">
      <p v-if="error" role="alert" class="notice ask-error">{{ error }}</p>
      <div v-if="context" class="ask-guide-context">
        <span>正在追问：{{ context.title }}</span>
        <button type="button" class="link-button" :disabled="busy" @click="clearContext">换个问题</button>
      </div>
      <ul v-if="attachments.length" class="student-attachments" aria-label="本轮附件">
        <li v-for="(item, index) in attachments" :key="item.file.name + index">
          <strong>{{ item.file.name }}</strong>
          <span role="status">{{ item.state === 'reading' ? '处理附件中' :
            item.state === 'ready' ? (item.kind === 'ocr' ? '已识别图片文字' : '已读取文件') : item.error }}</span>
          <span v-if="item.truncated">已截取可处理范围内的内容</span>
          <button v-if="item.state === 'failed'" type="button" class="link-button" @click="readAttachment(item.file)">重试</button>
          <button type="button" class="link-button" :disabled="busy" @click="attachments.splice(index, 1)">移除</button>
        </li>
      </ul>
      <p v-if="attachments.length" class="muted">附件摘录随本轮问题发送给问答 Agent，本轮内容只在当前页面显示。</p>
      <label class="sr-only" for="question">输入问题</label>
      <div class="input-row">
        <input v-if="student" ref="attachmentPicker" type="file" hidden multiple :accept="attachmentTypes" @change="chooseAttachments">
        <button v-if="student" type="button" class="button secondary" aria-label="添加附件" :disabled="busy"
          @click="attachmentPicker?.click()">＋</button>
        <input id="question" ref="composer" v-model="draft" maxlength="600" minlength="2" placeholder="输入问题" required>
        <button class="button" :disabled="busy || historyPanel?.historyBusy || attachments.some(item => item.state !== 'ready')">{{ busy ? '查询中' : '发送' }}</button>
      </div>
    </form>
    </div>
  </ConversationHistory>
</template>

<style scoped>
.student-attachments { margin: 0; padding: 4px 0; list-style: none; }
.student-attachments li { display: flex; gap: 8px; flex-wrap: wrap; overflow-wrap: anywhere; }
.ask-mobile { min-width: 0; }
.ask-mobile .ask-welcome { border: 0; padding: clamp(16px, 3vw, 32px); background: transparent; gap: 8px; }
.ask-mobile .ask-welcome h2 { color: #173b60; font-size: clamp(1.22rem, 3vw, 1.7rem); }
.ask-mobile .ask-welcome .chips { gap: 7px; margin-top: 4px; }
.ask-mobile .ask-welcome .chip { color: #254d77; background: #fff; border: 1px solid #ceddf0; border-radius: 8px; }
.ask-mobile .ask-welcome .chip:hover { background: #e9f2fb; }

.ask-mobile { width: min(100%, 1050px); margin-inline: auto; padding: clamp(16px, 2.3vw, 32px); overflow: visible; }
.conversation-bar { display: flex; gap: 12px; align-items: center; flex-wrap: wrap; padding-bottom: 10px; border-bottom: 1px solid #d8e4f0; color: #143555; }
.conversation-bar h1 { margin: 0; font-size: clamp(1.12rem, 2vw, 1.5rem); }
.conversation-bar p { color: #506a84; font-size: .82rem; margin: 2px 0 0; }
.ask-mobile .answer-card { border-radius: 12px; border-left-width: 2px; padding: clamp(12px, 2vw, 20px); }
.ask-mobile .answer-card > h2 { color: #234a72; font-size: .9rem; }
.answer-progress { display: flex; align-items: center; gap: 8px; padding: 10px 12px; color: #476580; background: #edf4fb; border-radius: 9px; font-size: .84rem; }
.answer-progress span { width: 8px; height: 8px; border-radius: 50%; background: #3e7bab; box-shadow: 0 0 0 3px #d2e3f4; }
.ask-mobile .ask-form { border-color: #c5d8ec; padding: 9px; }
.ask-mobile .input-row input { border-color: #d1dfed; min-width: 0; }
.ask-mobile .input-row .button { min-width: 66px; background: #1c4c80; }
.ask-mobile .input-row .button:hover:not(:disabled) { background: #153c65; }
</style>
