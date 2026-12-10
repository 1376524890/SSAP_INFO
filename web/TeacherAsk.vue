<script setup lang="ts">
import {computed, nextTick, onBeforeUnmount, onMounted, ref} from 'vue'
import {api, params, UPLOAD_FILE_BYTES, UPLOAD_FILE_MIB, type AnalysisQuery, type Answer, type Profile} from './api'
import Icon from './Icon.vue'
import ConversationHistory from './ConversationHistory.vue'
import AnalysisOptions from './AnalysisOptions.vue'
import AnalysisResult from './AnalysisResult.vue'
import TeacherAnswerText from './TeacherAnswerText.vue'

defineProps<{profile: Profile}>()
type Attachment = {id: number; file: File; state: 'reading' | 'ready' | 'failed'; text?: string; error?: string}
type Excerpt = {name: string; text: string; matched: boolean}
type Turn = {question: string; answer?: Answer; excerpts: Excerpt[]}
const examples = [
  ['看本院议题', '本院近期有哪些实习就业议题？'],
  ['理解统计口径', '议题事件数是怎么算出来的？'],
  ['核对工作资料', '实习证明的适用范围和办理渠道是什么？'],
]
const draft = ref((params.get('q') ?? '').slice(0, 600))
const documentKey = params.get('document') ?? ''
const useDocument = ref(Boolean(documentKey))
const input = ref<HTMLInputElement>()
const picker = ref<HTMLInputElement>()
const timeline = ref<HTMLElement>()
const scopeMenu = ref<HTMLDetailsElement>()
function closeScope(restore = false) {
  if (!scopeMenu.value?.open) return
  scopeMenu.value.open = false
  if (restore) scopeMenu.value.querySelector('summary')?.focus()
}
function dismissScope(event: PointerEvent) {
  if (event.target instanceof Node && !scopeMenu.value?.contains(event.target)) closeScope()
}
onMounted(() => document.addEventListener('pointerdown', dismissScope))
onBeforeUnmount(() => document.removeEventListener('pointerdown', dismissScope))
const files = ref<Attachment[]>([])
const turns = ref<Turn[]>([])
const conversation = ref('')
const analysis = ref<AnalysisQuery>()
const analysisPanel = ref<InstanceType<typeof AnalysisOptions>>()
const historyPanel = ref<InstanceType<typeof ConversationHistory>>()
const pending = ref('')
const submitError = ref('')
const selectError = ref('')
const fileTypes = '.txt,.md,.csv,.json,.docx'
const loadingFiles = computed(() => files.value.some(file => file.state === 'reading'))
let serial = 0

function suggest(question: string) { draft.value = question; input.value?.focus() }

async function readFile(id: number) {
  const item = files.value.find(file => file.id === id)
  if (!item) return
  item.state = 'reading'
  item.error = undefined
  try {
    const result = await api<{text: string}>('/api/staff/attachments/read', {
      method: 'POST', headers: {
        'Content-Type': 'application/octet-stream', 'X-Attachment-Name': encodeURIComponent(item.file.name),
      }, body: item.file,
    })
    item.text = result.text
    item.state = 'ready'
  } catch (failure) {
    item.error = (failure as Error).message
    item.state = 'failed'
  }
}

function pick(event: Event) {
  const target = event.target as HTMLInputElement
  const chosen = Array.from(target.files ?? [])
  target.value = ''
  selectError.value = ''
  const failures: string[] = []
  for (const file of chosen) {
    if (!/\.(txt|md|csv|json|docx)$/i.test(file.name)) failures.push(file.name + '：文件类型不支持。')
    else if (!file.size || file.size > UPLOAD_FILE_BYTES) failures.push(`${file.name}：文件须大于 0 且不超过 ${UPLOAD_FILE_MIB} MiB。`)
    else if (files.value.some(old => old.file.name === file.name && old.file.size === file.size && old.file.lastModified === file.lastModified)) continue
    else if (files.value.length >= 3) { failures.push('每次最多附 3 份文件。'); break }
    else {
      const id = ++serial
      files.value.push({id, file, state: 'reading'})
      void readFile(id)
    }
  }
  selectError.value = failures.join(' ')
}

function remove(id: number) {
  files.value = files.value.filter(file => file.id !== id)
  selectError.value = ''
}

function excerpt(item: Attachment, question: string): Excerpt {
  const normalized = question.normalize('NFKC').toLowerCase()
  const terms = new Set(normalized.match(/[a-z0-9]{2,}/g) ?? [])
  for (const word of normalized.match(/[\p{Script=Han}]{2,}/gu) ?? []) {
    for (let index = 0; index < word.length - 1; index++) terms.add(word.slice(index, index + 2))
  }
  const parts = (item.text ?? '').split(/\r?\n+/).map(part => part.trim()).filter(Boolean)
  const segments = parts.flatMap(part => part.match(/[\s\S]{1,350}/gu) ?? [])
  const ranked = segments.map((text, index) => {
    const content = text.normalize('NFKC').toLowerCase()
    return {text, index, score: [...terms].filter(term => content.includes(term)).length}
  }).sort((a, b) => b.score - a.score || a.index - b.index)
  const matching = ranked.filter(part => part.score > 0).slice(0, 3)
  return {name: item.file.name, matched: matching.length > 0,
    text: matching.length ? matching.sort((a,b) => a.index - b.index).map(part => part.text).join('\n\n')
      : (item.text ?? '').slice(0, 350)}
}

async function scrollLatest() {
  await nextTick()
  if (timeline.value) timeline.value.scrollTop = timeline.value.scrollHeight
}

function resetConversation() {
  turns.value = []
  files.value = []
  draft.value = ''
  useDocument.value = false
  submitError.value = ''
  selectError.value = ''
}

function restoreConversation(saved: {question: string; answer: Answer}[]) {
  turns.value = saved.map(turn => ({...turn, excerpts: []}))
  void scrollLatest()
}

async function send() {
  const question = draft.value.trim()
  if (question.length < 2 || analysisPanel.value?.valid === false || historyPanel.value?.historyBusy || pending.value || loadingFiles.value || files.value.some(file => file.state === 'failed')) return
  const submitted = files.value.filter(file => file.state === 'ready')
  closeScope()
  pending.value = question
  draft.value = ''
  submitError.value = ''
  void scrollLatest()
  try {
    const answer = await api<Answer>('/api/questions', {
      method: 'POST', headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({text: question, document: useDocument.value ? documentKey : '',
        save_history: true, conversation_id: conversation.value || undefined, analysis: analysis.value}),
    })
    turns.value.push({question, answer, excerpts: submitted.map(file => excerpt(file, question))})
    files.value = []
    if (answer.conversation_id) {
      conversation.value = answer.conversation_id
      void historyPanel.value?.refreshHistory()
    }
  } catch (failure) {
    if (!draft.value) draft.value = question
    submitError.value = (failure as Error).message
  } finally {
    pending.value = ''
    void scrollLatest()
  }
}

const headings: Record<Answer['mode'], string> = {
  generated: '教师 Agent 答复', evidence: '已审核依据', statistics: '本院数据答复',
  unanswered: '暂未找到依据', unavailable: '服务暂不可用',
}
const outcomeTitles: Partial<Record<NonNullable<Answer['status']>, string>> = {
  clarify: '需要补充', partial: '部分已确认', conflict: '口径待核',
  no_evidence: '暂未找到依据', unavailable: '服务暂不可用',
}
function answerTitle(answer: Answer) { return (answer.status && outcomeTitles[answer.status]) || headings[answer.mode] }
</script>

<template>
  <ConversationHistory ref="historyPanel" v-model="conversation" :busy="Boolean(pending)" panel-id="teacher-history-panel"
    @reset="resetConversation" @restore="restoreConversation" @failure="submitError = $event">
  <section class="teacher-chat card" aria-label="教师工作助手">
    <header class="chat-top">
      <span class="chat-mark"><Icon name="ask" /></span>
      <div class="chat-identity"><strong>工作会话</strong><p>{{ profile.department || '当前岗位' }}</p></div>
      <details ref="scopeMenu" class="chat-scope" @keydown.esc.stop="closeScope(true)">
        <summary aria-controls="teacher-chat-scope">当前可查范围 <span aria-hidden="true">⌄</span></summary>
        <div id="teacher-chat-scope" class="scope-panel">
          <strong>按账号与岗位授权</strong>
          <ul><li>{{ profile.insights ? profile.department + '聚合数据与数据口径' : '研判数据待授权' }}</li>
          <li>当前岗位可见的有效政策、工作材料和公开通知</li></ul>
        </div>
      </details>
    </header>

    <div ref="timeline" class="teacher-timeline">
      <div v-if="!turns.length && !pending" class="chat-start">
        <h2>今天想核查什么？</h2>
        <p>从本院议题、统计口径或工作资料入手。答复中的出处可以直接打开。</p>
        <div class="example-list">
          <button v-for="[label, question] in examples" :key="label" type="button" @click="suggest(question)"><strong>{{ label }}</strong><span>{{ question }}</span><Icon name="arrow"/></button>
        </div>
      </div>
      <div v-else class="messages" aria-live="polite">
        <article v-for="(turn, index) in turns" :key="index" class="teacher-turn">
          <p class="teacher-question">{{ turn.question }}</p>
          <div v-if="turn.answer" class="teacher-answer" :class="{warning: ['unavailable','unanswered'].includes(turn.answer.mode) || turn.answer.status === 'conflict'}">
            <h2>{{ answerTitle(turn.answer) }}</h2>
            <TeacherAnswerText :text="turn.answer.answer" />
            <AnalysisResult v-if="turn.answer.analysis" :result="turn.answer.analysis" :answer="turn.answer.answer" />
            <p v-if="turn.answer.pending_fields?.length" class="answer-to-verify">待核：{{ turn.answer.pending_fields.join('、') }}</p>
            <details v-if="turn.answer.sources.length" class="teacher-sources" open><summary>依据与出处 · {{ turn.answer.sources.length }} 项</summary>
              <ol><li v-for="source in turn.answer.sources" :key="source.title + source.version">
                <strong>{{ source.title }}</strong><span>{{ source.publisher }} · {{ source.version }} · {{ source.audience }}</span>
                <p v-if="source.excerpt">{{ source.excerpt }}</p>
                <a :href="source.citation_url || source.original_url" :target="source.original_url.startsWith('/') ? undefined : '_blank'" rel="noopener noreferrer">{{ (source.original_url.startsWith('/staff/reports') || source.original_url.startsWith('/api/staff/data/')) ? '查看统计口径' : '查看原文' }}</a>
              </li></ol>
            </details>
          </div>
          <div v-if="turn.excerpts.length" class="file-results">
            <h2>附件摘录</h2>
            <details v-for="(file, index) in turn.excerpts" :key="index" open>
              <summary>{{ file.name }} · {{ file.matched ? '相关片段' : '未找到相关词，显示开头' }}</summary>
              <p>{{ file.text }}</p>
            </details>
          </div>
        </article>
        <article v-if="pending" class="teacher-turn"><p class="teacher-question">{{ pending }}</p><p class="waiting" role="status">正在查找可用依据…</p></article>
      </div>
    </div>

    <form class="teacher-composer" @submit.prevent="send">
      <AnalysisOptions v-if="profile.insights" ref="analysisPanel" v-model="analysis" />
      <p v-if="submitError" class="composer-error" role="alert">{{ submitError }} 可保留问题后重试。</p>
      <p v-if="selectError" class="composer-error" role="alert">{{ selectError }}</p>
      <div v-if="useDocument" class="document-context">已带入工作资料 <button type="button" :disabled="Boolean(pending)" @click="useDocument = false">移除</button></div>
      <ul v-if="files.length" class="composer-files" aria-label="对话附件">
        <li v-for="file in files" :key="file.id">
          <span class="file-name">{{ file.file.name }}</span>
          <span role="status" class="file-state" :data-state="file.state">{{ file.state === 'reading' ? '读取中' : file.state === 'ready' ? '已读取' : file.error }}</span>
          <button v-if="file.state === 'failed'" type="button" :disabled="Boolean(pending)" @click="readFile(file.id)">重试</button>
          <button type="button" :aria-label="'移除附件 ' + file.file.name" :disabled="Boolean(pending)" @click="remove(file.id)">×</button>
        </li>
      </ul>
      <div class="teacher-input-row">
        <input ref="picker" type="file" hidden multiple :accept="fileTypes" aria-label="选择对话附件" @change="pick">
        <button type="button" class="attach" aria-label="添加附件" title="添加附件" :disabled="Boolean(pending)" @click="picker?.click()">+</button>
        <label class="sr-only" for="teacher-question">输入问题</label>
        <input id="teacher-question" ref="input" v-model="draft" maxlength="600" minlength="2" placeholder="输入问题" required>
        <button class="button send" :disabled="Boolean(pending) || analysisPanel?.valid === false || historyPanel?.historyBusy || loadingFiles || files.some(file => file.state === 'failed')">{{ pending ? '查询中' : '发送' }}</button>
      </div>
      <div class="composer-foot">
        <p class="composer-hint">附件仅用于当前会话摘录，不发给模型。</p>
        <details class="attachment-help"><summary>附件规格</summary><p>TXT、MD、CSV、JSON、DOCX。每份不超过 {{ UPLOAD_FILE_MIB }} MiB，每次最多 3 份；不入知识库。</p></details>
      </div>
    </form>
  </section>
  </ConversationHistory>
</template>

<style scoped>
.teacher-chat { display: flex; flex-direction: column; min-height: 530px; padding: 0 !important; overflow: hidden; border-top: 3px solid #316ba3 !important; background: #fff; }
.teacher-chat > * + * { margin-top: 0; }
.chat-top { display: flex; align-items: center; gap: 10px; flex: none; padding: 11px clamp(12px, 2.4vw, 29px); border-bottom: 1px solid #e3ebf4; }
.chat-mark { display: grid; place-items: center; width: 33px; height: 33px; border-radius: 8px; color: #295c91; background: #eaf3fe; flex: none; }
.chat-mark .ui-icon { width: 18px; height: 18px; }
.chat-top strong { font-size: .9rem; }
.chat-top p, .chat-scope { color: #47657f; font-size: .75rem; }
.chat-scope { position: relative; margin-left: auto; }
.chat-scope summary { cursor: pointer; padding: 7px 8px; background: #f0f6fd; border-radius: 6px; }
.chat-identity { min-width: 0; }
.chat-scope summary { display: flex; align-items: center; gap: 6px; list-style: none; min-height: 34px; }
.chat-scope summary::-webkit-details-marker { display: none; }
.chat-scope[open] summary span { transform: rotate(180deg); }
.scope-panel { position: absolute; right: 0; top: calc(100% + 6px); z-index: 2; width: min(265px, calc(100vw - 60px)); padding: 11px; border: 1px solid #d8e4f1; background: #fff; border-radius: 8px; box-shadow: 0 6px 20px #18355320; }
.scope-panel strong { color: #21446b; }
.scope-panel ul { margin: 5px 0 0; padding-inline-start: 1.2em; }
.scope-panel li + li { margin-top: 3px; }
.teacher-timeline { flex: 1; min-height: 0; overflow-y: auto; overscroll-behavior: contain; padding: clamp(13px, 2.25vw, 31px); background: linear-gradient(155deg,#f1f6fc,#fff 50%); }
.chat-start { max-width: 900px; margin-inline: auto; padding: clamp(12px, 4vh, 42px) 0; }
.chat-start h2 { font-size: clamp(1.1rem, 2vw, 1.65rem); margin: 5px 0; line-height: 1.25; }
.chat-start p { color: #49627d; font-size: .84rem; }
.example-list { display: grid; grid-template-columns: repeat(auto-fit, minmax(min(190px, 100%), 1fr)); margin-top: 16px; gap: 8px; }
.example-list button { position: relative; text-align: start; background: #f4f8fd; color: #1f4164; border: 1px solid #dde8f4; border-radius: 8px; min-height: 58px; padding: 7px 26px 7px 10px; }
.example-list button:hover { background: #eaf3fe; border-color: #a9c8e9; }
.example-list strong, .example-list span { display: block; font-size: .78rem; }
.example-list span { margin-top: 3px; color: #49627d; }
.example-list .ui-icon { position: absolute; right: 8px; top: 12px; width: 14px; }
.messages { max-width: 900px; margin-inline: auto; }
.teacher-turn + .teacher-turn { margin-top: 22px; padding-top: 18px; border-top: 1px solid #e7eef5; }
.teacher-question { margin: 0 0 9px auto; width: fit-content; max-width: 92%; padding: 8px 12px; background: #eaf2fb; border-radius: 9px 9px 2px 9px; color: #1a436b; overflow-wrap: anywhere; }
.teacher-answer, .file-results { padding: 11px 14px; border: 1px solid #dfe9f4; border-radius: 9px; background: #fff; }
.teacher-answer.warning { border-left: 3px solid #a77a22; }
.teacher-answer h2, .file-results h2 { font-size: .86rem; margin-bottom: 7px; color: #254a6d; }
.teacher-sources, .file-results { margin-top: 10px; font-size: .82rem; }
.teacher-sources summary, .file-results summary { color: #294d72; cursor: pointer; font-weight: 650; overflow-wrap: anywhere; }
.teacher-sources ol { padding-inline-start: 1.3em; }
.teacher-sources li + li, .file-results details + details { margin-top: 9px; }
.teacher-sources li span { display: block; color: #536d88; overflow-wrap: anywhere; }
.teacher-sources li p, .file-results details p { white-space: pre-wrap; overflow-wrap: anywhere; }
.waiting { width: fit-content; max-width: 100%; padding: 7px 10px; border-radius: 6px; background: #eaf3fc; font-size: .82rem; color: #315a84; }
.answer-to-verify { margin: 8px 0 0; padding: 6px 8px; background: #fcf3e4; border-radius: 6px; color: #795419; font-size: .82rem; }
.teacher-composer { flex: none; padding: 11px clamp(12px, 2.4vw, 29px); border-top: 1px solid #dfe9f4; background: #f6f9fd; }
.teacher-input-row { display: grid; grid-template-columns: 42px minmax(0, 1fr) auto; gap: 7px; align-items: center; }
.teacher-input-row input { min-width: 0; width: 100%; }
.attach { min-height: 40px; padding: 0; border: 1px solid #bacfe6; border-radius: 7px; color: #25537c; background: #fff; font-size: 1.35rem; }
.attach:hover:not(:disabled) { background: #eaf3fe; }
.teacher-input-row .send { min-width: 66px; }
.composer-foot { display: flex; flex-wrap: wrap; align-items: start; justify-content: space-between; gap: 0 8px; }
.attachment-help { margin-top: 5px; font-size: .71rem; color: #385b7e; }
.attachment-help summary { cursor: pointer; }
.attachment-help p { margin: 4px 0 0; color: #496481; text-align: end; }
.file-state { overflow-wrap: anywhere; }
.file-state[data-state="ready"] { color: #176251; }
.file-state[data-state="failed"] { color: #952c22; }
@media (max-width: 450px) { .composer-foot { justify-content: flex-start; } .attachment-help p { text-align: start; } }
.composer-hint { margin-top: 5px; font-size: .71rem; color: #486582; }
.composer-files { display: flex; flex-wrap: wrap; gap: 5px; max-height: 140px; overflow: auto; list-style: none; padding: 0; margin: 0 0 7px; }
.composer-files li, .document-context { display: flex; flex-wrap: wrap; gap: 5px; align-items: center; max-width: 100%; padding: 3px 6px; background: #eef4fc; border: 1px solid #d5e2f0; border-radius: 6px; color: #305577; font-size: .75rem; }
.file-name { font-weight: 650; overflow-wrap: anywhere; }
.composer-files button, .document-context button { background: #fff; color: #20486d; border: 1px solid #d5e2f0; padding: 3px 5px; border-radius: 5px; }
.document-context { width: fit-content; margin-bottom: 6px; }
.composer-error { margin-bottom: 6px; font-size: .82rem; color: #952c22; overflow-wrap: anywhere; }
@media (max-width: 850px) { .teacher-timeline { max-height: max(300px, 53dvh); } }
@media (max-width: 450px) { .teacher-chat { min-height: min(530px, 73dvh); } }
</style>
