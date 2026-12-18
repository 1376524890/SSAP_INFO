<script setup lang="ts">
import { computed, nextTick, onDeactivated, onActivated, ref} from 'vue'
import {askWithProgress, type AnalysisQuery, type Answer, type Profile} from './api'
import {isAtLatest, showLatest} from './conversation-scroll'
import Icon from './Icon.vue'
import ChatFiles from './ChatFiles.vue'
import ConversationHistory from './ConversationHistory.vue'
import AnalysisOptions from './AnalysisOptions.vue'
import AnalysisResult from './AnalysisResult.vue'
import AnswerText from './AnswerText.vue'
import AnswerProgress from './AnswerProgress.vue'
const stage = ref('正在提交问题')

defineProps<{profile: Profile}>()
type Turn = {question: string; answer?: Answer}
const examples = [
  ['看本院议题', '本院近期有哪些实习就业议题？'],
  ['理解统计口径', '议题事件数是怎么算出来的？'],
  ['核对工作资料', '实习证明的适用范围和办理渠道是什么？'],
]
const params = new URLSearchParams(location.search)
const draft = ref(params.get('q') ?? '')
const questionLength = computed(() => Array.from(draft.value.trim()).length)
const tooLong = computed(() => questionLength.value > 4000)
const documentKey = params.get('document') ?? ''
const useDocument = ref(Boolean(documentKey))
const input = ref<HTMLInputElement>()
const files = ref<InstanceType<typeof ChatFiles>>()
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
onActivated(() => {
  document.addEventListener('pointerdown', dismissScope)
  // A deliberately reopened material link should attach it again, even on a cached page.
  const url = new URL(location.href)
  if (documentKey && !useDocument.value && url.searchParams.get('document') === documentKey) {
    useDocument.value = true
    if (!draft.value) draft.value = url.searchParams.get('q') ?? ''
  }
})
onDeactivated(() => document.removeEventListener('pointerdown', dismissScope))
const turns = ref<Turn[]>([])
const conversation = ref('')
const analysis = ref<AnalysisQuery>()
const mappingOpen = ref(false)
async function mapAttachment(file:{id:string;filename:string}) {
  mappingOpen.value = true
  await nextTick()
  analysisPanel.value?.useAttachment(file)
}
const analysisPanel = ref<InstanceType<typeof AnalysisOptions>>()
const historyPanel = ref<InstanceType<typeof ConversationHistory>>()
const pending = ref('')
const submitError = ref('')
function suggest(question: string) { draft.value = question; input.value?.focus() }

function removeDocument() {
  useDocument.value = false
  const url = new URL(location.href)
  if (url.pathname !== '/staff/ask' || !documentKey || url.searchParams.get('document') !== documentKey) return
  url.searchParams.delete('document')
  url.searchParams.delete('q') // Remove the route's prefill; the current editable draft stays in memory.
  history.replaceState(history.state, '', url)
}

function resetConversation() {
  turns.value = []
  files.value?.clear()
  draft.value = ''
  removeDocument()
  submitError.value = ''
}

function restoreConversation(saved: {question: string; answer: Answer}[]) {
  removeDocument()
  turns.value = saved
  void showLatest(() => timeline.value, '.teacher-turn:last-child')
}

async function send() {
  const question = draft.value.trim()
  if (questionLength.value < 2 || tooLong.value || analysisPanel.value?.valid === false || historyPanel.value?.historyBusy || pending.value || files.value?.blocked) return
  closeScope()
  stage.value = '正在提交问题'
  pending.value = question
  draft.value = ''
  submitError.value = ''
  await showLatest(() => timeline.value, '.teacher-turn:last-child')
  try {
    const answer = await askWithProgress(message => { stage.value = message }, {
      method: 'POST', headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({text: question, document: useDocument.value ? documentKey : '',
        save_history: true, conversation_id: conversation.value || undefined, analysis: analysis.value,
        attachment_ids: files.value?.ids ?? []}),
    })
    const followLatest = isAtLatest(timeline.value)
    turns.value.push({question, answer})
    pending.value = ''
    if (followLatest) void showLatest(() => timeline.value, '.teacher-turn:last-child')
    if (answer.conversation_id) {
      conversation.value = answer.conversation_id
      void historyPanel.value?.refreshHistory()
    }
  } catch (failure) {
    if (!draft.value) draft.value = question
    submitError.value = (failure as Error).message
  } finally {
    pending.value = ''
  }
}

const headings: Record<Answer['mode'], string> = {
  generated: '教师助手答复', evidence: '已审核依据', statistics: '本院数据答复',
  unanswered: '暂未找到依据', unavailable: '服务暂不可用',
}
const outcomeTitles: Partial<Record<NonNullable<Answer['status']>, string>> = {
  clarify: '需要补充', partial: '部分已确认', conflict: '口径待核',
  no_evidence: '暂未找到依据', unavailable: '服务暂不可用',
}
function answerTitle(answer: Answer) { return (answer.status && outcomeTitles[answer.status]) || headings[answer.mode] }
</script>

<template>
  <ConversationHistory ref="historyPanel" v-model="conversation" :busy="Boolean(pending)" panel-id="teacher-history-panel" class="teacher-chat-layout"
    @reset="resetConversation" @restore="restoreConversation" @failure="submitError = $event">
  <section class="teacher-chat card" aria-label="教师工作助手">
    <header class="chat-top">
      <div class="chat-identity"><strong>{{ profile.department || '当前岗位' }}</strong></div>
      <details ref="scopeMenu" class="chat-scope" @keydown.esc.stop="closeScope(true)">
        <summary aria-controls="teacher-chat-scope">当前可查范围 <span aria-hidden="true">⌄</span></summary>
        <div id="teacher-chat-scope" class="scope-panel">
          <strong>按账号与岗位授权</strong>
          <ul><li>{{ profile.insights ? profile.department + '聚合数据与数据口径' : '研判数据待授权' }}</li>
          <li>当前岗位可见的有效政策、工作材料和公开通知</li></ul>
        </div>
      </details>
    </header>

    <div ref="timeline" class="teacher-timeline" role="region" aria-label="对话消息" tabindex="0">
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
            <header v-if="turn.answer.portrait" class="portrait-heading">
              <h2>{{ turn.answer.portrait.name }} · 成长画像</h2>
              <span>{{ turn.answer.portrait.context }}</span>
            </header>
            <h2 v-else>{{ answerTitle(turn.answer) }}</h2>
            <AnswerText :text="turn.answer.answer" />
            <section v-if="turn.answer.portrait?.evidence.length" class="portrait-timeline" aria-label="成长记录与来源">
              <h3>成长记录与来源</h3>
              <details v-for="group in turn.answer.portrait.evidence" :key="group.id">
                <summary>〔{{ group.id }}〕{{ group.term }} · {{ group.category }}（{{ group.rows.length }} 条）</summary>
                <ul>
                  <li v-for="row in group.rows" :key="row.item">
                    <strong>{{ row.item }}</strong> · {{ row.value }}<template v-if="row.payment"> · {{ row.payment }}</template>
                    <small>{{ row.source }} · 批次 {{ row.batch }}</small>
                  </li>
                </ul>
              </details>
            </section>
            <AnalysisResult v-if="turn.answer.analysis" :result="turn.answer.analysis" :answer="turn.answer.answer" />
            <p v-if="turn.answer.pending_fields?.length" class="answer-to-verify">待核：{{ turn.answer.pending_fields.join('、') }}</p>
            <details v-if="turn.answer.sources.length" class="teacher-sources" open><summary>依据与出处 · {{ turn.answer.sources.length }} 项</summary>
              <ol><li v-for="source in turn.answer.sources" :key="source.title + source.version">
                <strong>{{ source.title }}</strong><span>{{ source.publisher }} · {{ source.version }}<template v-if="source.effective_on"> · {{ source.effective_on }}生效</template> · {{ source.audience }}</span>
                <p v-if="source.excerpt">{{ source.excerpt }}</p>
                <a :href="source.citation_url || source.original_url" :target="source.original_url.startsWith('/') ? undefined : '_blank'" rel="noopener noreferrer">{{ (source.original_url.startsWith('/staff/reports') || source.original_url.startsWith('/api/staff/data/')) ? '查看统计口径' : '查看原文' }}</a>
              </li></ol>
            </details>
          </div>
          <p v-if="turn.answer?.attachment_names?.length">会话材料 {{ turn.answer.attachment_names.join('、') }}</p>
        </article>
        <article v-if="pending" class="teacher-turn"><p class="teacher-question">{{ pending }}</p><AnswerProgress :stage="stage" /></article>
      </div>
    </div>

    <form class="teacher-composer" @submit.prevent="send">
      <div class="composer-tools">
        <AnalysisOptions v-if="mappingOpen && profile.insights" @imported="mappingOpen = false; analysis = undefined; files?.refresh()" ref="analysisPanel" v-model="analysis" />
        <p v-if="tooLong" class="composer-error" role="alert">已输入 {{ questionLength }} 个字符，最多 4000 个。请精简后发送，原文已保留。</p>
        <p v-if="submitError" class="composer-error" role="alert">{{ submitError }} 可保留问题后重试。</p>
        <div v-if="useDocument" class="document-context">已带入工作资料 <button type="button" :disabled="Boolean(pending)" @click="removeDocument">移除</button></div>
        <ChatFiles ref="files" v-model="conversation" teacher :disabled="Boolean(pending)"
          @table="mapAttachment" />
      </div>
      <div class="teacher-input-row chat-composer">
        <button type="button" class="attach" aria-label="添加附件" :disabled="Boolean(pending)" @click="files?.open()">+</button>
        <label class="sr-only" for="teacher-question">输入问题</label>
        <input id="teacher-question" ref="input" v-model="draft" minlength="2" placeholder="输入问题" required>
        <button class="button send" :disabled="Boolean(pending) || tooLong || analysisPanel?.valid === false || historyPanel?.historyBusy || files?.blocked">{{ pending ? '查询中' : '发送' }}</button>
      </div>
    </form>
  </section>
  </ConversationHistory>
</template>

<style scoped>
.teacher-chat { display: flex; flex-direction: column; flex: 1 1 auto; min-height: 360px; padding: 0 !important; overflow: hidden; background: #fff; }
.teacher-chat > * + * { margin-top: 0; }
.chat-top { display: flex; align-items: center; gap: 10px; flex: none; padding: 11px clamp(12px, 2.4vw, 29px); border-bottom: 1px solid var(--surface); }
.chat-top strong { font-size: .9rem; }
.chat-top p, .chat-scope { color: var(--muted); font-size: .75rem; }
.chat-scope { position: relative; margin-left: auto; }
.chat-scope summary { cursor: pointer; padding: 7px 8px; background: #f0f6fd; border-radius: 6px; }
.chat-identity { min-width: 0; }
.chat-scope summary { display: flex; align-items: center; gap: 6px; list-style: none; min-height: 34px; }
.chat-scope summary::-webkit-details-marker { display: none; }
.chat-scope[open] summary span { transform: rotate(180deg); }
.scope-panel { position: absolute; right: 0; top: calc(100% + 6px); z-index: 2; width: min(265px, calc(100vw - 60px)); padding: 11px; border: 1px solid var(--border); background: #fff; border-radius: 8px; box-shadow: 0 6px 20px #18355320; }
.scope-panel strong { color: var(--blue); }
.scope-panel ul { margin: 5px 0 0; padding-inline-start: 1.2em; }
.scope-panel li + li { margin-top: 3px; }
.teacher-timeline { flex: 1; min-height: 0; overflow-y: auto; overscroll-behavior: contain; padding: clamp(13px, 2.25vw, 31px); background: var(--paper); }
.teacher-timeline:has(.chat-start) { display: grid; align-content: safe center; background: var(--surface); }
.chat-start { width: 100%; max-width: 900px; margin-inline: auto; padding: 4px 0; }
.chat-start h2 { font-size: clamp(1.8rem, 4vw, 3rem); font-weight: 560; letter-spacing:0; margin: 5px 0; line-height: 1.2; }
.chat-start p { color: var(--muted); font-size: .84rem; }
.example-list { display: grid; grid-template-columns: repeat(auto-fit, minmax(min(175px, 100%), 1fr)); margin-top: 16px; gap: 8px; }
.example-list button { position: relative; text-align: start; background: var(--paper); color: var(--navy); border: 1px solid var(--border); border-radius: 14px; min-height: 66px; padding: 7px 26px 7px 10px; }
.example-list button:hover { background: var(--surface); border-color: var(--muted); }
.example-list strong, .example-list span { display: block; font-size: .78rem; }
.example-list span { margin-top: 3px; color: var(--muted); }
.example-list .ui-icon { position: absolute; right: 8px; top: 12px; width: 14px; }
.messages { max-width: 900px; margin-inline: auto; }
.teacher-turn + .teacher-turn { margin-top: 22px; padding-top: 18px; border-top: 1px solid #e7eef5; }
.teacher-question { margin: 0 0 9px auto; width: fit-content; max-width: 92%; padding: 8px 12px; background: var(--surface); border-radius: 9px 9px 2px 9px; color: var(--blue); overflow-wrap: anywhere; }
.teacher-answer, .file-results { padding: 11px 14px; border: 1px solid var(--surface); border-radius: 9px; background: #fff; }
.teacher-answer.warning { border-left: 3px solid #a77a22; }
.teacher-answer h2, .file-results h2 { font-size: .86rem; margin-bottom: 7px; color: var(--blue); }
.teacher-sources, .file-results { margin-top: 10px; font-size: .82rem; }
.teacher-sources summary, .file-results summary { color: var(--blue); cursor: pointer; font-weight: 650; overflow-wrap: anywhere; }
.teacher-sources ol { padding-inline-start: 1.3em; }
.teacher-sources li + li, .file-results details + details { margin-top: 9px; }
.teacher-sources li span { display: block; color: var(--muted); overflow-wrap: anywhere; }
.teacher-sources li p, .file-results details p { white-space: pre-wrap; overflow-wrap: anywhere; }
.waiting { width: fit-content; max-width: 100%; padding: 7px 10px; border-radius: 6px; background: var(--surface); font-size: .82rem; color: var(--blue); }
.answer-to-verify { margin: 8px 0 0; padding: 6px 8px; background: #fcf3e4; border-radius: 6px; color: #795419; font-size: .82rem; }
.teacher-composer { flex: none; padding: 11px clamp(12px, 2.4vw, 29px); border-top: 1px solid var(--surface); background: var(--paper); }
.teacher-input-row { display: grid; grid-template-columns: 42px minmax(0, 1fr) auto; gap: 6px; align-items: center;
  padding: 6px; border-radius: 28px; }
.teacher-input-row input { min-width: 0; width: 100%; color: inherit; background: transparent; border-color: transparent; }
.attach { min-height: 40px; padding: 0; border: 1px solid transparent; border-radius: 50%; font-size: 1.35rem; }
.composer-foot { display: flex; flex-wrap: wrap; align-items: start; justify-content: space-between; gap: 0 8px; }
.attachment-help { margin-top: 5px; font-size: .71rem; color: var(--muted); }
.attachment-help summary { cursor: pointer; }
.attachment-help p { margin: 4px 0 0; color: var(--muted); text-align: end; }
.file-state { overflow-wrap: anywhere; }
.file-state[data-state="ready"] { color: #176251; }
.file-state[data-state="failed"] { color: #952c22; }
@media (max-width: 450px) { .composer-foot { justify-content: flex-start; } .attachment-help p { text-align: start; } }
.composer-hint { margin-top: 5px; font-size: .71rem; color: var(--muted); }
.composer-files { display: flex; flex-wrap: wrap; gap: 5px; max-height: 140px; overflow: auto; list-style: none; padding: 0; margin: 0 0 7px; }
.composer-files li, .document-context { display: flex; flex-wrap: wrap; gap: 5px; align-items: center; max-width: 100%; padding: 3px 6px; background: var(--surface); border: 1px solid var(--border); border-radius: 6px; color: var(--blue); font-size: .75rem; }
.file-name { font-weight: 650; overflow-wrap: anywhere; }
.composer-files button, .document-context button { background: #fff; color: var(--blue); border: 1px solid var(--border); padding: 3px 5px; border-radius: 5px; }
.document-context { width: fit-content; margin-bottom: 6px; }
.composer-error { margin-bottom: 6px; font-size: .82rem; color: #952c22; overflow-wrap: anywhere; }
/* Large forms can scroll without consuming the message area or hiding the input. */
@media (min-width: 851px) and (min-height: 620px) {
  .teacher-chat { min-height: 0; }
  .composer-tools { max-height: min(30dvh, 320px); overflow: auto; overscroll-behavior-y: contain; }
}
@media (max-width: 850px), (max-height: 619px) {
  .teacher-timeline { max-height: min(53dvh, 520px); }
  .composer-tools { max-height: min(31dvh, 250px); overflow: auto; overscroll-behavior-y: contain; }
}

.portrait-heading { display:flex; align-items:baseline; flex-wrap:wrap; gap:4px 14px; margin-bottom:12px }
.teacher-answer .portrait-heading h2 { margin:0; font-size:1.08rem }
.portrait-heading span,.portrait-timeline small { color:var(--muted); font-size:.8rem }
.portrait-timeline { margin-top:18px; border-top:1px solid var(--border); padding-top:12px; overflow-wrap:anywhere }
.portrait-timeline h3 { margin:0 0 8px; font-size:.9rem }
.portrait-timeline details { margin:6px 0; padding:8px; background:var(--surface); border-radius:8px; font-size:.86rem }
.portrait-timeline summary { cursor:pointer; color:var(--blue); font-weight:600 }
.portrait-timeline ul { padding-left:22px; max-height:18rem; overflow:auto }
.portrait-timeline small { display:block; margin:3px 0 9px }
</style>
