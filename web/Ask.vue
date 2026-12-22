<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { isAtLatest, showLatest } from './conversation-scroll'
import ChatFiles from './ChatFiles.vue'
import ConversationHistory from './ConversationHistory.vue'
import AnswerText from './AnswerText.vue'
import PortraitCharts from './PortraitCharts.vue'
import AnswerProgress from './AnswerProgress.vue'
import { askWithProgress, dateTime, params, suggestions, type Answer, type Citation, type Suggestion } from './api'

const stage = ref('正在提交问题')
const outcomeLabel = (answer: Answer) => {
  const labels = {clarify: '需要补充', partial: '部分已确认', conflict: '口径待核',
    no_evidence: '暂无适用依据', unavailable: '服务暂不可用'}
  if (answer.status && answer.status !== 'answered') return labels[answer.status]
  return answer.mode === 'evidence' ? '已审核依据' : '问答结果'
}

const props = defineProps<{ student: boolean; collectStatistics?: boolean }>()
const draft = ref(params.get('q') ?? '')
const questionLength = computed(() => Array.from(draft.value.trim()).length)
const tooLong = computed(() => questionLength.value > 4000)
const context = ref<{document: string; title: string}>()
const composer = ref<HTMLInputElement>()
const attachments = ref<InstanceType<typeof ChatFiles>>()
// The welcome chips follow the campus wall: what the 热点选题 Agent wrote for this role from the
// newest snapshot, each with the topic it came from. Until the first set exists (a fresh instance,
// the wall not yet collected) the page's own examples stand in.
const examples: Suggestion[] = [
  {question: '我的成长画像', topic: ''},
  {question: '画出我的成绩趋势图', topic: ''},
  {question: '实习证明需要准备哪些材料？', topic: ''},
  {question: '就业协议与实习协议有什么区别？', topic: ''},
  {question: '学院活动怎么报名？', topic: ''},
]
const fallback: Suggestion[] = [
  {question: '本院近期有哪些实习就业议题？', topic: ''},
  {question: '议题事件数是怎么算出来的？', topic: ''},
]
const chips = ref<Suggestion[]>(props.student ? examples : fallback)
onMounted(async () => {
  try {
    const live = await suggestions()
    if (live.length) chips.value = live
  } catch {
    // The page keeps its own examples; the questions are an entry point, not a requirement.
  }
})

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
function resetConversation() {
  turns.value = []
  attachments.value?.clear()
  draft.value = ''
  clearContext()
}

async function restoreConversation(saved: Turn[]) {
  turns.value = saved
  await showLatest(() => history.value, '.turn:last-child')
}

async function send() {
  const submittedDraft = draft.value
  const text = submittedDraft.trim()
  if (busy.value || historyPanel.value?.historyBusy || questionLength.value < 2 || tooLong.value ||
      attachments.value?.blocked) return
  busy.value = true
  pendingQuestion.value = text
  stage.value = '正在提交问题'
  draft.value = ''
  error.value = ''
  await showLatest(() => history.value, '.pending-turn')
  try {
    const answer = await askWithProgress(message => { stage.value = message }, {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({
        text, save_history: props.student, conversation_id: conversation.value || undefined,
        document: props.student ? context.value?.document : params.get('document') ?? '',
        attachment_ids: attachments.value?.ids ?? [],
        event_id: props.student && !attachments.value?.ids.length && props.collectStatistics ? crypto.randomUUID() : undefined,
      }),
    })
    const followLatest = isAtLatest(history.value)
    turns.value.push({question: text, answer})
    pendingQuestion.value = ''
    if (followLatest) void showLatest(() => history.value, '.turn:last-child')
    if (answer.conversation_id) {
      conversation.value = answer.conversation_id
      // History refresh failure should not turn a successfully stored answer into a retry.
      void historyPanel.value?.refreshHistory()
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
  <ConversationHistory ref="historyPanel" v-model="conversation" :busy="busy || Boolean(attachments?.uploading)" panel-id="student-history-panel"
    class="ask-layout" @reset="resetConversation" @restore="restoreConversation" @failure="error = $event">
    <div class="ask-card" :class="{'ask-mobile': student}">
      <div v-if="student" class="conversation-bar">
        <h1 :class="{'sr-only': !turns.length && !pendingQuestion}">学工问答</h1>
      </div>
    <div ref="history" class="turns" :class="{'welcome-state': !turns.length && !pendingQuestion}"
      role="region" aria-label="对话消息" tabindex="0" aria-live="polite" :aria-busy="busy">
      <div v-if="!turns.length && !pendingQuestion" class="card ask-welcome">
        <p v-if="student" class="chat-caption">学生服务</p>
        <h2>{{ student ? '今天想办什么？' : '查询本院议题和授权工作资料' }}</h2>
        <p v-if="student">查政策、办事流程、实习就业或学院活动。<span v-if="chips[0]?.topic"> 校园墙正在议论的事，点一下就能问。</span></p>
        <div class="chips">
          <button type="button" class="chip" v-for="item in chips" :key="item.question" @click="suggest(item.question)">
            {{ item.question }}<small v-if="item.topic" class="chip-topic">{{ item.topic }}</small>
          </button>
        </div>
      </div>
      <article v-for="(turn, index) in turns" :key="index" class="turn">
        <p class="question">{{ turn.question }}</p>
        <div class="card answer-card" :class="{ notice: ['unanswered', 'unavailable'].includes(turn.answer.mode) || turn.answer.status === 'conflict' }">
          <h2>{{ turn.answer.portrait ? '我的成长记录' : outcomeLabel(turn.answer) }}</h2>
          <PortraitCharts v-if="turn.answer.portrait?.evidence.length" :groups="turn.answer.portrait.evidence"
            :links="turn.answer.portrait.links" :issues="turn.answer.portrait.issues" />
          <AnswerText :text="turn.answer.answer" />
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
      <article v-if="pendingQuestion" class="turn pending-turn">
        <p class="question">{{ pendingQuestion }}</p>
        <AnswerProgress :stage="stage" />
      </article>
    </div>
    <form @submit.prevent="send" class="ask-form">
      <p v-if="error" role="alert" class="notice ask-error">{{ error }}</p>
      <div v-if="context" class="ask-guide-context">
        <span>正在追问：{{ context.title }}</span>
        <button type="button" class="link-button" :disabled="busy" @click="clearContext">换个问题</button>
      </div>
      <ChatFiles v-if="student" ref="attachments" v-model="conversation" :disabled="busy || historyPanel?.historyBusy" />
      <p v-if="tooLong" role="alert" class="notice ask-error">已输入 {{ questionLength }} 个字符，最多 4000 个。请精简后发送，原文已保留。</p>
      <label class="sr-only" for="question">输入问题</label>
      <div class="input-row chat-composer">
        <button v-if="student" type="button" class="button secondary attach" aria-label="添加附件" :disabled="busy"
          @click="attachments?.open()">＋</button>
        <input id="question" ref="composer" v-model="draft" minlength="2" placeholder="输入问题" required>
        <button class="button" :disabled="busy || tooLong || historyPanel?.historyBusy || attachments?.blocked">{{ busy ? '查询中' : '发送' }}</button>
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
.ask-mobile .ask-welcome { justify-items: center; text-align: center; }
.ask-mobile .ask-welcome .chips { justify-content: center; }
.ask-mobile .ask-welcome h2 { color: var(--navy); font-size: clamp(2.1rem, 6vw, 4.75rem); letter-spacing:0; font-weight: 560; line-height: 1.12; }
.ask-mobile .ask-welcome .chat-caption { color: var(--blue); font-size: .78rem; background: var(--insight); border-radius: 18px; padding: 3px 10px; }
.ask-mobile .ask-welcome p { color: var(--muted); font-size: .9rem; }
.ask-mobile .ask-welcome .chips { gap: 7px; margin-top: 4px; }
.ask-mobile .ask-welcome .chip { color: var(--blue); background: var(--surface); border: 1px solid transparent; border-radius: 7px; }
.ask-mobile .ask-welcome .chip:hover { background: var(--surface); }
.chip-topic { margin-left: 7px; padding: 1px 6px; border-radius: 9px; background: #e8f0fb; color: var(--muted); font-size: .68rem; }

.ask-mobile { width: min(100%, 1050px); margin-inline: auto; padding: clamp(16px, 2.3vw, 32px); overflow: visible; }
.ask-mobile .turns { flex: 1 1 auto; min-height: 0; }
.ask-mobile .welcome-state { display: grid; align-content: safe center; }
.ask-mobile .welcome-state .ask-welcome { padding: clamp(10px, 2vw, 22px) 2px; }
.ask-mobile .conversation-bar { flex: none; }
@media (max-height: 499px) { .ask-mobile .welcome-state { min-height: 150px; } }
.conversation-bar { display: flex; gap: 12px; align-items: center; flex-wrap: wrap; padding-bottom: 10px; border-bottom: 1px solid var(--border); color: var(--blue); }
.conversation-bar:has(.sr-only) { padding: 0; border: 0; }
.conversation-bar h1 { margin: 0; font-size: clamp(1.12rem, 2vw, 1.5rem); }
.ask-mobile .answer-card { border-radius: 12px; border-left-width: 2px; padding: clamp(12px, 2vw, 20px); }
.ask-mobile .answer-card > h2 { color: var(--blue); font-size: .9rem; }
.answer-progress { display: flex; align-items: center; gap: 8px; padding: 10px 12px; color: var(--muted); background: #edf4fb; border-radius: 9px; font-size: .84rem; }
.answer-progress span { width: 8px; height: 8px; border-radius: 50%; background: var(--muted); box-shadow: 0 0 0 3px var(--border); }
.ask-mobile .ask-form { border-color: var(--border); padding: 6px; border-radius: 34px; background: var(--surface); box-shadow: var(--panel-shadow); }
.ask-mobile .ask-form:focus-within { border-color: var(--muted); }
@media (min-width: 851px) and (min-height: 650px) {
  .ask-mobile:has(.welcome-state) .conversation-bar { margin-bottom: auto; }
  .ask-mobile .welcome-state { flex: 0 1 auto; }
  .ask-mobile:has(.welcome-state) .ask-form { margin-block: 16px auto; }
}
.ask-mobile .input-row {
  gap: 6px; padding: 6px; border-radius: 28px;
}
.ask-mobile .input-row input { min-width: 0; color: inherit; background: transparent; border-color: transparent; }
.ask-mobile .input-row .attach { width: 40px; min-width: 40px; padding: 0; font-size: 1.2rem; }
</style>
