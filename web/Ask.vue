<script setup lang="ts">
import { nextTick, onBeforeUnmount, onMounted, ref } from 'vue'
import Icon from './Icon.vue'
import AnswerText from './TeacherAnswerText.vue'
import { api, dateTime, params, type Answer, type Citation } from './api'

const outcomeLabel = (answer: Answer) => {
  const labels = {clarify: '需要补充', partial: '部分已确认', conflict: '口径待核',
    no_evidence: '暂无适用依据', unavailable: '服务暂不可用'}
  if (answer.status && answer.status !== 'answered') return labels[answer.status]
  return answer.mode === 'evidence' ? '已审核依据' : '问答结果'
}

const props = defineProps<{ student: boolean }>()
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
const consent = ref(false)
const busy = ref(false)
const error = ref('')
const history = ref<HTMLElement>()
type Turn = {question: string; answer: Answer}
const turns = ref<Turn[]>([])
const conversations = ref<{id: string; updated_at: string}[]>([])
const conversation = ref('')
const historyBusy = ref(false)
const listBusy = ref(false)
const listError = ref('')
const historyMenu = ref<HTMLDetailsElement>()
const pendingQuestion = ref('')

function closeHistory(focus = false) {
  if (!historyMenu.value?.open) return
  historyMenu.value.open = false
  if (focus) historyMenu.value.querySelector('summary')?.focus()
}
function dismissHistory(event: PointerEvent) {
  if (event.target instanceof Node && !historyMenu.value?.contains(event.target)) closeHistory()
}
function historyEscape(event: KeyboardEvent) {
  if (event.key !== 'Escape' || !historyMenu.value?.open) return
  event.stopPropagation()
  closeHistory(true)
}

async function refreshHistory() {
  if (listBusy.value) return
  listBusy.value = true
  listError.value = ''
  try { conversations.value = await api<typeof conversations.value>('/api/conversations') }
  catch (failure) { listError.value = (failure as Error).message }
  finally { listBusy.value = false }
}
onMounted(() => {
  if (!props.student) return
  document.addEventListener('pointerdown', dismissHistory)
  document.addEventListener('keydown', historyEscape)
  void refreshHistory()
})
onBeforeUnmount(() => {
  document.removeEventListener('pointerdown', dismissHistory)
  document.removeEventListener('keydown', historyEscape)
})

function resetConversation() {
  closeHistory()
  conversation.value = ''
  turns.value = []
  draft.value = ''
  clearContext()
}

async function openConversation(id: string) {
  if (!id || busy.value || historyBusy.value) return
  closeHistory(true)
  historyBusy.value = true
  error.value = ''
  try {
    const selected = await api<{id: string; turns: Turn[]}>('/api/conversations/' + id)
    resetConversation()
    conversation.value = selected.id
    turns.value = selected.turns
    await nextTick()
    if (history.value) history.value.scrollTop = history.value.scrollHeight
  } catch (failure) {
    error.value = (failure as Error).message
  } finally { historyBusy.value = false }
}

async function deleteConversation() {
  if (!conversation.value || !window.confirm('删除这段对话？')) return
  historyBusy.value = true
  try {
    await api('/api/conversations/' + conversation.value, {method: 'DELETE'})
    resetConversation()
    await refreshHistory()
  } catch (failure) {
    error.value = (failure as Error).message
  } finally { historyBusy.value = false }
}

async function send() {
  const submittedDraft = draft.value
  const text = submittedDraft.trim()
  if (busy.value || historyBusy.value || text.length < 2) return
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
        event_id: props.student && consent.value ? crypto.randomUUID() : undefined,
      }),
    })
    turns.value.push({question: text, answer})
    if (answer.conversation_id) {
      conversation.value = answer.conversation_id
      // History refresh failure should not turn a successfully stored answer into a retry.
      void refreshHistory()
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
  <div class="ask-card" :class="{'ask-mobile': student}">
    <div v-if="student" class="student-history">
      <div class="history-actions">
        <button type="button" class="button secondary quiet-button" :disabled="busy || historyBusy" @click="resetConversation"><span aria-hidden="true">＋</span> 新对话</button>
        <details ref="historyMenu" class="history-menu">
          <summary class="quiet-button" aria-controls="student-history-panel">历史对话 <span aria-hidden="true" class="disclosure-caret">⌄</span></summary>
          <div class="history-panel" id="student-history-panel">
            <header><strong>最近对话</strong><span v-if="conversations.length">{{ conversations.length }} 条</span></header>
            <p v-if="listBusy" role="status">正在加载历史…</p>
            <p v-else-if="listError" role="alert">{{ listError }} <button type="button" class="link-button" @click="refreshHistory">重试</button></p>
            <p v-else-if="!conversations.length">还没有历史对话。</p>
            <ul v-else aria-label="最近对话">
              <li v-for="(item, index) in conversations" :key="item.id">
                <button type="button" :data-conversation-id="item.id" :aria-current="conversation === item.id ? 'true' : undefined"
                  :disabled="busy || historyBusy" @click="openConversation(item.id)">
                  <strong>对话 {{ index + 1 }}</strong><span>{{ dateTime(item.updated_at) }}</span>
                </button>
              </li>
            </ul>
          </div>
        </details>
      </div>
      <p v-if="historyBusy" class="history-status" role="status">正在加载对话…</p>
      <button v-else-if="conversation" type="button" class="link-button remove-conversation" :disabled="busy" @click="deleteConversation">删除对话</button>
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
      <label class="sr-only" for="question">输入问题</label>
      <div class="input-row">
        <input id="question" ref="composer" v-model="draft" maxlength="600" minlength="2" placeholder="输入问题" required>
        <button class="button" :disabled="busy || historyBusy">{{ busy ? '查询中' : '发送' }}</button>
      </div>
      <label v-if="student" class="consent"><input v-model="consent" type="checkbox">自愿纳入匿名主题统计，仅记录主题及是否有答复</label>
    </form>
  </div>
</template>

<style scoped>
.ask-mobile { min-width: 0; }
.ask-mobile .ask-welcome { border: 0; padding: clamp(16px, 3vw, 32px); background: transparent; gap: 8px; }
.ask-mobile .ask-welcome h2 { color: #173b60; font-size: clamp(1.22rem, 3vw, 1.7rem); }
.ask-mobile .ask-welcome .chips { gap: 7px; margin-top: 4px; }
.ask-mobile .ask-welcome .chip { color: #254d77; background: #fff; border: 1px solid #ceddf0; border-radius: 8px; }
.ask-mobile .ask-welcome .chip:hover { background: #e9f2fb; }
.student-history { justify-content: space-between; position: relative; z-index: 2; }
.history-actions { display: flex; gap: 8px; align-items: center; }
.quiet-button { display: inline-flex; align-items: center; gap: 6px; min-height: 38px; padding: 5px 12px; border: 1px solid #cedceb; border-radius: 8px; color: #214c76; background: #fff; font-weight: 650; font-size: .83rem; }
.quiet-button:hover, .quiet-button:focus-visible { background: #e7f1fb; }
.history-menu { position: relative; }
.history-menu summary { cursor: pointer; list-style: none; }
.history-menu summary::-webkit-details-marker { display: none; }
.history-menu[open] .disclosure-caret { transform: rotate(180deg); }
.history-panel { position: absolute; top: calc(100% + 7px); left: 0; width: min(320px, calc(100vw - 152px)); min-width: 168px; z-index: 3; border: 1px solid #d2deeb; border-radius: 12px; background: #fff; padding: 8px; box-shadow: 0 12px 28px #193e6224; }
.history-panel header { display: flex; justify-content: space-between; align-items: center; gap: 6px; padding: 6px 7px 8px; color: #1d3f64; font-size: .85rem; }
.history-panel header span, .history-panel li span, .history-status, .history-panel p { color: #516984; font-size: .78rem; }
.history-panel p { margin: 0; padding: 6px 7px; }
.history-panel ul { margin: 0; padding: 0; list-style: none; max-height: min(42dvh, 300px); overflow: auto; overscroll-behavior: contain; }
.history-panel li button { width: 100%; padding: 7px 8px; display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 3px 8px; text-align: left; border: 0; border-radius: 7px; color: #234366; background: transparent; font-size: .82rem; }
.history-panel li button:hover, .history-panel li button[aria-current] { background: #e9f2fb; }
.remove-conversation { font-size: .8rem; }
.ask-mobile .answer-card { border-radius: 12px; border-left-width: 2px; padding: clamp(12px, 2vw, 20px); }
.ask-mobile .answer-card > h2 { color: #234a72; font-size: .9rem; }
.answer-progress { display: flex; align-items: center; gap: 8px; padding: 10px 12px; color: #476580; background: #edf4fb; border-radius: 9px; font-size: .84rem; }
.answer-progress span { width: 8px; height: 8px; border-radius: 50%; background: #3e7bab; box-shadow: 0 0 0 3px #d2e3f4; }
.ask-mobile .ask-form { border-color: #c5d8ec; padding: 9px; }
.ask-mobile .input-row input { border-color: #d1dfed; min-width: 0; }
.ask-mobile .input-row .button { min-width: 66px; background: #1c4c80; }
.ask-mobile .input-row .button:hover:not(:disabled) { background: #153c65; }
</style>
