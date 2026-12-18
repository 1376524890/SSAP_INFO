<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref, watch } from 'vue'
import { api } from './api'
import Icon from './Icon.vue'
import UsageChart from './UsageChart.vue'

const CUSTOM = '自定义'
type Setting = { provider: string; model: string; connected: boolean | null; checked_at: string | null;
  input_rate: number; output_rate: number; api_url?: string | null;
  peak_input_rate?: number | string | null; peak_output_rate?: number | string | null; peak_start?: string | null; peak_end?: string | null }
type Aggregate = { provider: string; model: string; calls: number; prompt: number | null; completion: number | null;
  cost_cny: number | null; converted: boolean; cost_unconverted: boolean }
type Day = { day: string; calls: number; tokens: number; incomplete: number; prompt?: number | null; completion?: number | null }
type Spender = { account_id: number; login: string; name: string | null; role: string; app: string | null; calls: number;
  prompt: number | null; completion: number | null; cost_cny: number | null; converted: boolean; cost_unconverted: boolean }
type Usage = { model_options: string[]; daily: Day[]; providers: Aggregate[]; users: Spender[]; fx_date?: string }
const APP_NAMES: Record<string, string> = { student_chat: '学生问答', teacher_chat: '教师问答' }
const ROLE_NAMES: Record<string, string> = { student: '学生', teacher: '教师', admin: '管理' }
type Diagnostic = { provider: string; model: string; kind: 'models' | 'test'; ok: boolean;
  message: string; duration_ms: number; models?: string[]; api_url?: string }
const panel = ref<'settings' | 'usage'>('settings')
const settings = ref<{ settings: Setting[]; presets: Record<string, [string, string]>; addresses: Record<string, string> }>()
const address = ref(''), provider = ref(''), model = ref(''), secret = ref(''), input = ref(0), output = ref(0)
const peakInput = ref<number | null>(null), peakOutput = ref<number | null>(null), peakStart = ref(''), peakEnd = ref('')
const tiered = ref(false)
const activity = ref<Usage>(), days = ref('7'), usageModel = ref('')
const busy = ref(false), usageBusy = ref(false), usageError = ref(''), message = ref(''), error = ref(false)
const models = ref<string[]>([]), diagnostic = ref<Diagnostic>()
const current = computed(() => settings.value?.settings.find(s => s.provider === provider.value))
const custom = computed(() => provider.value === CUSTOM)
type Quote = { input: string; output: string; cached?: string }
type Snapshot = { provider: string; models: string[]; models_state: string; price_state: string; balance_state: string;
  account_balance_state?: string; prices: Record<string, Record<string, Quote>>; balances: { label: string; cny: string }[];
  price_source?: string; fx?: { date: string; rate: string; source: string }; key_unlimited?: boolean; fetched_at: string; api_url?: string }
const snapshot = ref<Snapshot>(), fetching = ref(false), syncError = ref('')
const quotes = computed(() => snapshot.value?.prices[model.value] || {})
const labels: Record<string, string> = { peak: '高峰', offpeak: '空闲', standard: '标准' }
const fmt = new Intl.NumberFormat('zh-CN', { style: 'currency', currency: 'CNY', maximumFractionDigits: 8 })
function yuan(x: number | string) { return fmt.format(Number(x)) }
const refreshedAt = computed(() => snapshot.value?.fetched_at
  ? new Date(snapshot.value.fetched_at).toLocaleString('zh-CN', { timeZone: 'Asia/Shanghai', hour12: false }) : '')
const TIME = /^([01]\d|2[0-3]):[0-5]\d$/

// Resolve a typed address to a preset provider, or to 自定义 for any other well-formed http(s) root.
// Mirrors the server: only a lookalike of an official host is refused; an official host with a port or an
// alternate path is a legitimate custom endpoint.
const officialHosts = computed(() => Object.keys(settings.value?.addresses || {}).map(u => new URL(u).hostname.toLowerCase()))
const officialDomains = computed(() => [...new Set(officialHosts.value.map(h => h.split('.').slice(1).join('.')))])
const parsed = computed(() => {
  const clean = address.value.trim().replace(/\/+$/, '')
  const m = /^(https?:\/\/)([^/?#]+)([^?#]*)$/.exec(clean)
  if (!m) return { ok: false as const, clean, reason: clean ? '地址须为不含参数的 http(s) 地址' : '' }
  const key = m[1] + m[2].toLowerCase() + m[3]
  const host = m[2].toLowerCase().split(':')[0]
  return { ok: true as const, clean, key, host, named: settings.value?.addresses?.[key] || '' }
})
const refusal = computed(() => {
  const p = parsed.value
  if (!p.ok || p.named) return ''
  // An official host must be https (a plaintext URL would send the key in the clear); an official host with
  // a port or on an odd path is still that vendor's own box; only a lookalike of it is refused.
  if (officialHosts.value.includes(p.host)) return address.value.trim().toLowerCase().startsWith('http://') ? '官方服务商地址须使用 https' : ''
  if (officialDomains.value.some(d => d && p.host.includes(d))) return '该地址疑似仿冒官方服务商域名，请核对后改用预设'
  return ''
})
const resolved = computed(() => parsed.value.ok ? (parsed.value.named || (refusal.value ? '' : CUSTOM)) : '')
const ready = computed(() => !!resolved.value && !refusal.value && !!model.value.trim()
  && (bool(secret.value) || bool(current.value)))
function bool(v: unknown) { return !!v }
const peakValid = computed(() => {
  if (!tiered.value) return true
  return !!peakStart.value && !!peakEnd.value && TIME.test(peakStart.value) && TIME.test(peakEnd.value)
    && peakStart.value !== peakEnd.value && peakInput.value != null && peakOutput.value != null
})
let refreshTimer: number | undefined, poll: number | undefined, syncSeq = 0
function discoverLater() {
  window.clearTimeout(refreshTimer)
  if (ready.value) refreshTimer = window.setTimeout(() => void refresh(), 500)
}
function changeAddress() {
  ++syncSeq
  fetching.value = false
  const next = resolved.value
  if (next !== provider.value) secret.value = ''
  provider.value = next
  model.value = current.value?.model || settings.value?.presets[provider.value]?.[1] || ''
  input.value = Number(current.value?.input_rate || 0)
  output.value = Number(current.value?.output_rate || 0)
  peakInput.value = num(current.value?.peak_input_rate)
  peakOutput.value = num(current.value?.peak_output_rate)
  peakStart.value = current.value?.peak_start || ''
  peakEnd.value = current.value?.peak_end || ''
  tiered.value = !!(peakStart.value && peakEnd.value)
  diagnostic.value = undefined
  snapshot.value = undefined
  models.value = []
  syncError.value = ''
  discoverLater()
}
function num(v: unknown) { return v == null || v === '' ? null : Number(v) }
async function refresh(quiet = false) {
  if (busy.value || fetching.value || !ready.value) return
  const seq = ++syncSeq
  fetching.value = true
  if (!quiet) syncError.value = ''
  try {
    const data = await api<Snapshot>('/api/admin/ai/discover', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ api_url: address.value, secret: secret.value })
    })
    if (seq !== syncSeq) return
    snapshot.value = data
    models.value = data.models
    if (!current.value && (!model.value || !data.models.includes(model.value)) && data.models_state === 'ok') {
      const preferred = settings.value?.presets[provider.value]?.[1] || ''
      model.value = data.models.includes('openrouter/auto') ? 'openrouter/auto'
        : data.models.length === 1 ? data.models[0] : data.models.includes(preferred) ? preferred : ''
    }
  } catch (e) {
    if (seq === syncSeq) syncError.value = (e as Error).message
  } finally {
    if (seq === syncSeq) fetching.value = false
  }
}
const usageCount = computed(() => (activity.value?.daily || []).reduce((a, b) => a + b.calls, 0))
const usageTokens = computed(() => (activity.value?.daily || []).reduce((a, b) => a + Number(b.tokens), 0))
const usageIncomplete = computed(() => (activity.value?.daily || []).reduce((a, b) => a + b.incomplete, 0))
const numbers = new Intl.NumberFormat('zh-CN')
function money(u: { cost_cny: number | null; converted: boolean; cost_unconverted: boolean }) {
  return u.cost_cny == null ? (u.cost_unconverted ? '未能折算' : '未知') : yuan(u.cost_cny) + (u.converted ? '（折算）' : '')
}
let usageSeq = 0
function choosePreset(event: Event) {
  const name = (event.target as HTMLSelectElement).value
  const url = settings.value?.presets[name]?.[0]
  if (name === CUSTOM) {
    // Keep whatever the admin typed; an empty address just waits for input.
    if (provider.value !== CUSTOM) { address.value = current.value?.api_url || address.value }
    return
  }
  if (url && url !== address.value) address.value = url
}
function choose() {
  const saved = settings.value?.settings.find(s => s.provider === CUSTOM)
  address.value = settings.value?.presets[provider.value]?.[0] || saved?.api_url || settings.value?.presets.DeepSeek?.[0] || ''
  secret.value = ''
  changeAddress()
}
async function loadSettings(reset = false) {
  settings.value = await api('/api/admin/ai')
  if (reset) choose()
}
async function loadUsage() {
  const seq = ++usageSeq
  usageBusy.value = true
  usageError.value = ''
  const params = new URLSearchParams({ days: days.value, model: usageModel.value })
  try {
    const data = await api<Usage>('/api/admin/ai/usage?' + params)
    if (seq === usageSeq) activity.value = data
  } catch (e) {
    if (seq === usageSeq) usageError.value = (e as Error).message
  } finally {
    if (seq === usageSeq) usageBusy.value = false
  }
}
function showUsage() {
  panel.value = 'usage'
  void loadUsage()
}
function values(which = provider.value) {
  return { provider: which, model: model.value, secret: secret.value,
    input_rate: Number(input.value || 0), output_rate: Number(output.value || 0),
    api_url: custom.value ? parsed.value.ok ? parsed.value.clean : address.value.trim() : '',
    peak_input_rate: tiered.value && peakInput.value != null ? peakInput.value : null,
    peak_output_rate: tiered.value && peakOutput.value != null ? peakOutput.value : null,
    peak_start: tiered.value && peakStart.value ? peakStart.value : null,
    peak_end: tiered.value && peakEnd.value ? peakEnd.value : null }
}
async function action(name: 'save' | 'models' | 'test' | 'balance' | 'report', which = provider.value) {
  if (busy.value) return
  busy.value = true
  error.value = false
  message.value = ''
  const payload = values(which)
  const headers = { 'Content-Type': 'application/json' }
  try {
    if (name === 'save') {
      const r = await api<{ saved: boolean }>('/api/admin/ai', { method: 'PUT', headers, body: JSON.stringify(payload) })
      if (r.saved) {
        secret.value = ''
        message.value = '模型配置已保存'
        await loadSettings()
        discoverLater()
      }
    } else if (name === 'test' || name === 'models') {
      diagnostic.value = undefined
      const r = await api<Diagnostic>('/api/admin/ai/' + encodeURIComponent(which) + '/inspect?kind=' + name,
        { method: 'POST', headers, body: JSON.stringify(payload) })
      if (name === 'models') models.value = r.models || []
      diagnostic.value = r
    } else {
      const r = await api<{ message: string }>('/api/admin/ai/' + encodeURIComponent(which) + '/' + name,
        { method: 'POST', headers, body: '{}' })
      message.value = r.message
    }
  } catch (e) {
    error.value = true
    message.value = (e as Error).message
  } finally {
    busy.value = false
  }
}
onMounted(async () => {
  busy.value = true
  try { await loadSettings(true) } catch (e) { error.value = true; message.value = (e as Error).message }
  finally { busy.value = false }
  poll = window.setInterval(() => {
    if (panel.value === 'settings' && !document.hidden && !secret.value && current.value) void refresh(true)
  }, 60_000)
})
watch(address, changeAddress)
watch(secret, (value, old) => {
  if (value) { ++syncSeq; fetching.value = false; snapshot.value = undefined; syncError.value = ''; diagnostic.value = undefined; models.value = [] }
  if (value || old) discoverLater()
})
watch(panel, value => { if (value === 'settings') void refresh(true) })
onUnmounted(() => { ++syncSeq; window.clearInterval(poll); window.clearTimeout(refreshTimer) })
</script>
<template>
  <section class="admin-ai" aria-label="AI 管理工作区">
    <div class="ai-top">
      <div><p class="material-eyebrow">AI / 模型服务</p><p>配置管理端模型、测试连接并查看已记录用量。师生问答仍使用 Dify 已发布的工作流。</p></div>
      <nav class="ai-switch" aria-label="AI 管理视图">
        <button type="button" :aria-pressed="panel === 'settings'" @click="panel = 'settings'">模型与连接</button>
        <button type="button" :aria-pressed="panel === 'usage'" @click="showUsage">Token 用量</button>
      </nav>
    </div>
    <p v-if="message" class="feedback" :class="{failed:error}" :role="error ? 'alert' : 'status'">{{ message }}</p>
    <p v-if="!settings && busy" role="status">读取配置中…</p>
    <template v-if="panel==='settings' && settings">
      <div class="ai-layout ai-provider-layout">
        <form class="sheet ai-settings-card" @submit.prevent="action('save')">
          <div class="chart-heading"><div><p class="material-eyebrow">连接设置</p><h2>接入模型服务</h2></div>
            <span class="ai-badge" :class="{ configured: current }">{{ current ? '已配置' : '未配置' }}</span>
          </div>
          <div class="ai-model-block ai-provider-choice">
            <label>服务商预设<select :value="provider || (custom ? CUSTOM : '')" :disabled="busy" @change="choosePreset">
              <option value="" disabled>{{ address ? '自定义地址' : '选择服务商' }}</option>
              <option v-for="(_,name) in settings.presets" :key="name" :value="name">{{ name }}</option>
              <option v-if="!('自定义' in settings.presets)" value="自定义">自定义</option>
            </select></label>
          </div>
          <div class="fields ai-fields ai-credentials">
            <label>API 地址<input v-model.trim="address" list="ssap-provider-addresses" type="url" required
                maxlength="320" :disabled="busy" placeholder="官方预设地址，或任意 OpenAI 兼容地址" />
              <datalist id="ssap-provider-addresses"><option v-for="(p,key) in settings.presets" :key="key" :value="p[0]">{{ key }}</option></datalist>
            </label>
            <label>API Key<input type="password" autocomplete="new-password" v-model.trim="secret"
                :placeholder="current ? '留空使用已保存密钥' : '填写服务商密钥'" :disabled="busy" /></label>
          </div>
          <p v-if="address && refusal" class="hint ai-refusal" role="alert">{{ refusal }}</p>
          <p v-else-if="address && !provider" class="hint">请输入完整的 http(s) API 地址，不含查询参数和凭据。</p>
          <p v-else-if="custom" class="hint">自定义 OpenAI 兼容服务 · 自动读取模型列表，连通性测试会发起一次最小生成；单价需手填，余额请到服务商控制台查看。</p>
          <p v-else class="hint">{{ provider }} · 填好后自动读取模型和计费信息，不发起生成请求。</p>
          <div class="ai-model-block">
            <label>使用的模型<input v-model.trim="model" list="ssap-provider-models" maxlength="120"
                placeholder="从列表选择，或填入模型 ID" required :disabled="busy" />
              <datalist id="ssap-provider-models"><option v-for="id in models" :key="id" :value="id"></option></datalist>
            </label>
            <p class="hint" role="status">{{ fetching ? '正在同步…' : snapshot?.models_state === 'ok' ? models.length + ' 个模型可选' : '服务商未返回模型时，可手填模型 ID' }}</p>
          </div>
          <details class="ai-manual">
            <summary>单价设置 · 支持分时段计费</summary>
            <div class="fields ai-credentials">
              <label>标准 输入（元 / 百万 Token）<input type="number" min="0" max="1000000" step="any" v-model.number="input" :disabled="busy" /></label>
              <label>标准 输出（元 / 百万 Token）<input type="number" min="0" max="1000000" step="any" v-model.number="output" :disabled="busy" /></label>
            </div>
            <label class="ai-tier-toggle"><input type="checkbox" v-model="tiered" :disabled="busy" />按北京时间区分高峰时段</label>
            <div v-if="tiered" class="fields ai-credentials ai-tier">
              <label>高峰 输入（元 / 百万 Token）<input type="number" min="0" max="1000000" step="any" v-model.number="peakInput" :disabled="busy" /></label>
              <label>高峰 输出（元 / 百万 Token）<input type="number" min="0" max="1000000" step="any" v-model.number="peakOutput" :disabled="busy" /></label>
              <label>高峰开始（北京时间）<input type="time" v-model="peakStart" :disabled="busy" /></label>
              <label>高峰结束（北京时间）<input type="time" v-model="peakEnd" :disabled="busy" /></label>
            </div>
            <p v-if="tiered && !peakValid" class="hint ai-refusal" role="alert">请填写高峰起止时间（可跨零点）和两项高峰单价；起止不能相同。</p>
            <p class="hint">留空或为 0 时费用记为未知。高峰时段内按高峰单价，其余时间按标准单价；官方价目表可读时以官方为准。</p>
          </details>
          <div class="line ai-actions">
            <button type="button" :disabled="busy || !ready || !peakValid" @click="action('test')">运行连通性测试</button>
            <button class="primary" :disabled="busy || !ready || !peakValid">保存配置</button>
          </div>
          <div v-if="diagnostic" class="ai-diagnostic" :class="{ failed: !diagnostic.ok }" role="status">
            <strong>生成测试 · {{ diagnostic.ok ? '通过' : '未通过' }}</strong>
            <p>{{ diagnostic.provider }} · {{ diagnostic.model }} · {{ diagnostic.duration_ms }} ms</p>
            <p>{{ diagnostic.message }}</p>
          </div>
        </form>
        <aside class="sheet ai-service-card">
          <div class="chart-heading"><div><p class="material-eyebrow">计费概览 · CNY</p><h2>单价与余量</h2></div>
            <button type="button" :disabled="busy || fetching || !ready" @click="refresh()">{{ fetching ? '同步中…' : '立即刷新' }}</button>
          </div>
          <p v-if="syncError" class="feedback failed" role="alert">{{ syncError }}</p>
          <p v-if="!snapshot" class="hint">连接后自动查询。余量按服务商实际返回显示。</p>
          <template v-else>
            <dl v-if="snapshot.balances.length" class="ai-balance">
              <div v-for="row in snapshot.balances" :key="row.label"><dt>{{ row.label }}</dt><dd>{{ yuan(row.cny) }}</dd></div>
            </dl>
            <p v-if="snapshot.balance_state === 'unsupported'" class="hint">未接入此服务商的余额接口，请以服务商控制台为准。</p>
            <p v-else-if="snapshot.balance_state !== 'ok'" class="hint">余额未能获取（{{ snapshot.balance_state }}），未按 0 元处理。</p>
            <p v-if="snapshot.account_balance_state && snapshot.account_balance_state !== 'ok'" class="hint">当前 Key 无法读取账户余额，请以服务商控制台为准。</p>
            <p v-if="snapshot.key_unlimited" class="hint">当前 Key 未设置额度上限。</p>
            <div class="ai-price">
              <h3>模型单价 <small>元 / 百万 Token</small></h3><p class="hint" v-if="model">{{ model }}</p>
              <table v-if="Object.keys(quotes).length"><thead><tr><th>时段</th><th>输入</th><th>缓存命中</th><th>输出</th></tr></thead>
                <tbody><tr v-for="(row,tier) in quotes" :key="tier"><th>{{ labels[tier] || tier }}</th>
                  <td>{{ yuan(row.input) }}</td><td>{{ row.cached === undefined ? '—' : yuan(row.cached) }}</td><td>{{ yuan(row.output) }}</td></tr></tbody>
              </table>
              <p v-else class="hint">{{ !model ? '选择模型后显示单价' : snapshot.price_state === 'unsupported' ? '未接入此服务商的公开价目表' : '未取得所选模型的官方单价' }}</p>
            </div>
            <p v-if="snapshot.fx" class="hint">美元金额按 {{ snapshot.fx.date }} 的参考汇率折算（{{ snapshot.fx.source }}）。</p>
            <p class="hint">获取于 {{ refreshedAt }}（北京时间） <a v-if="snapshot.price_source" :href="snapshot.price_source" target="_blank" rel="noopener noreferrer">官方价格来源 ↗</a></p>
          </template>
          <details v-if="settings.settings.length" class="ai-manual">
            <summary>已配置服务 · {{ settings.settings.length }}</summary>
            <div v-for="s in settings.settings" :key="s.provider" class="ai-service">
              <strong>{{ s.provider }}</strong><span class="ai-badge">{{ s.connected === null ? '连接未记录' : s.connected ? '已连通' : '连接失败' }}</span>
              <p>{{ s.model }}</p><div class="line"><button type="button" :disabled="busy" @click="address=s.provider === CUSTOM ? (s.api_url || '') : settings.presets[s.provider][0]; secret=''; changeAddress()">查看计费</button>
                <button type="button" :disabled="busy" @click="action('report',s.provider)">分析看板</button></div>
            </div>
          </details>
        </aside>
      </div>
    </template>
    <template v-if="panel==='usage'">
      <div class="line ai-usage-filters">
        <select v-model="days" aria-label="统计时间范围" @change="loadUsage"><option value="7">最近 7 天</option><option value="30">最近 30 天</option><option value="90">最近 90 天</option></select>
        <select v-model="usageModel" aria-label="用量模型筛选" @change="loadUsage"><option value="">全部模型</option><option v-for="id in activity?.model_options" :key="id">{{ id }}</option></select>
        <button :disabled="usageBusy" @click="loadUsage">{{ usageBusy ? '刷新中…' : '刷新数据' }}</button>
      </div>
      <p v-if="usageError" class="feedback failed" role="alert">{{ usageError }}</p>
      <template v-if="activity">
        <div class="metrics ai-metrics">
          <div class="sheet">已记录请求<b>{{ numbers.format(usageCount) }}</b></div>
          <div class="sheet">已上报 Token<b>{{ numbers.format(usageTokens) }}</b></div>
          <div class="sheet">未完整上报的已记录请求<b>{{ numbers.format(usageIncomplete) }}</b></div>
        </div>
        <section class="sheet ai-usage-chart"><h2>每日 Token 用量</h2><p class="hint">按北京时间统计，仅展示已上报的数据。</p>
          <p v-if="!usageCount">当前范围暂无调用记录</p>
          <UsageChart v-else :daily="activity.daily" />
        </section>
        <section class="sheet scroll"><h2>按模型统计</h2><p v-if="activity.fx_date" class="hint">美元历史费用按 {{ activity.fx_date }} 参考汇率折算，非原结算额。</p><table><thead><tr><th>服务 / 模型</th><th>记录数</th><th>输入 Token</th><th>输出 Token</th><th>已知费用</th></tr></thead>
          <tbody><tr v-for="(u,i) in activity.providers" :key="u.provider+u.model+i">
            <td>{{ u.provider }} · {{ ({ student:'学生问答', teacher:'教师问答' } as Record<string,string>)[u.model] || u.model }}</td>
            <td>{{ u.calls }}</td><td>{{ u.prompt ?? '未上报' }}</td><td>{{ u.completion ?? '未上报' }}</td>
            <td>{{ money(u) }}</td>
          </tr></tbody></table><p v-if="!activity.providers.length" class="hint">暂无模型统计</p>
        </section>
        <section class="sheet scroll"><h2>按用户统计</h2><p class="hint">每一轮问答记在提问的账号下，按输入加输出 Token 排序；管理员做的模型测试不记到人，2026-12-18 之前的记录没有账号。</p>
          <table><thead><tr><th>用户</th><th>身份</th><th>应用</th><th>轮次</th><th>输入 Token</th><th>输出 Token</th><th>合计</th><th>已知费用</th></tr></thead>
          <tbody><tr v-for="u in activity.users" :key="u.account_id + (u.app || '')">
            <td>{{ u.name || u.login }} <small v-if="u.name">{{ u.login }}</small></td>
            <td>{{ ROLE_NAMES[u.role] || u.role }}</td>
            <td>{{ APP_NAMES[u.app || ''] || u.app || '—' }}</td>
            <td>{{ u.calls }}</td><td>{{ u.prompt ?? '未上报' }}</td><td>{{ u.completion ?? '未上报' }}</td>
            <td>{{ (u.prompt ?? 0) + (u.completion ?? 0) }}</td>
            <td>{{ money(u) }}</td>
          </tr></tbody></table><p v-if="!activity.users.length" class="hint">暂无按用户的记录</p>
        </section>
      </template>
    </template>
  </section>
</template>
