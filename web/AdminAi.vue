<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { api } from './api'
import Icon from './Icon.vue'

type Setting = { provider: string; model: string; connected: boolean | null; checked_at: string | null;
  input_rate: number; output_rate: number }
type Aggregate = { provider: string; model: string; calls: number; prompt: number | null; completion: number | null;
  cost: number | null; currency: string | null }
type Usage = { model_options: string[]; daily: {day:string;calls:number;tokens:number;incomplete:number}[]; providers: Aggregate[] }
type Diagnostic = { provider:string; model:string; kind:'models'|'test'; ok:boolean;
  message:string; duration_ms:number; models?:string[] }
const panel = ref<'settings' | 'usage'>('settings')
const settings = ref<{ settings: Setting[]; presets: Record<string,[string,string]> }>()
const provider = ref('DeepSeek'), model = ref(''), secret = ref(''), input = ref(0), output = ref(0)
const activity = ref<Usage>(), days = ref('7'), usageModel = ref('')
const busy = ref(false), usageBusy = ref(false), usageError = ref(''), message = ref(''), error = ref(false)
const models = ref<string[]>([]), diagnostic = ref<Diagnostic>()
const current = computed(() => settings.value?.settings.find(s => s.provider === provider.value))
const endpoint = computed(() => settings.value?.presets[provider.value]?.[0] || '')
const usageCount = computed(() => (activity.value?.daily || []).reduce((a,b) => a + b.calls, 0))
const usageTokens = computed(() => (activity.value?.daily || []).reduce((a,b) => a + Number(b.tokens), 0))
const usageIncomplete = computed(() => (activity.value?.daily || []).reduce((a,b) => a + b.incomplete, 0))
const max = computed(() => Math.max(1,...(activity.value?.daily || []).map(row => Number(row.tokens))))
const numbers = new Intl.NumberFormat('zh-CN')
let usageSeq = 0
function choose() {
  model.value = current.value?.model || settings.value?.presets[provider.value]?.[1] || ''
  input.value = Number(current.value?.input_rate || 0)
  output.value = Number(current.value?.output_rate || 0)
  secret.value = ''
  models.value = []
  diagnostic.value = undefined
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
async function action(name: 'save' | 'models' | 'test' | 'balance' | 'report', which = provider.value) {
  if (busy.value) return
  busy.value = true
  error.value = false
  message.value = ''
  const values = { provider: which, model: model.value, secret: secret.value,
    input_rate: input.value, output_rate: output.value }
  const headers = { 'Content-Type':'application/json' }
  try {
    if (name === 'save') {
      const r = await api<{saved:boolean}>('/api/admin/ai', {method:'PUT', headers, body:JSON.stringify(values)})
      if (r.saved) {
        secret.value = ''
        message.value = '模型配置已保存'
        await loadSettings()
      }
    } else if (name === 'test' || name === 'models') {
      diagnostic.value = undefined
      const r = await api<Diagnostic>('/api/admin/ai/' + encodeURIComponent(which) + '/inspect?kind=' + name,
        {method:'POST', headers, body:JSON.stringify(values)})
      if (name === 'models') models.value = r.models || []
      diagnostic.value = r
    } else {
      const r = await api<{message:string}>('/api/admin/ai/' + encodeURIComponent(which) + '/' + name,
        {method:'POST', headers, body:'{}'})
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
})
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
      <div class="ai-layout">
        <form class="sheet ai-settings-card" @submit.prevent="action('save')">
          <div class="chart-heading"><div><h2>模型与连接</h2><p>OpenAI 兼容服务商</p></div>
            <span class="ai-badge" :class="{ configured: current }">{{ current ? '已配置' : '未配置' }}</span>
          </div>
          <div class="fields ai-fields">
            <label>服务商<select v-model="provider" :disabled="busy" @change="choose">
              <option v-for="(_,key) in settings.presets" :key="key">{{ key }}</option>
            </select></label>
            <label>API 地址<input :value="endpoint" readonly /></label>
            <label>模型名称<input v-model.trim="model" list="ssap-provider-models" maxlength="120" required :disabled="busy" />
              <datalist id="ssap-provider-models"><option v-for="id in models" :key="id" :value="id" /></datalist>
            </label>
            <label>API Key<input type="password" autocomplete="new-password" v-model.trim="secret"
              :placeholder="current ? '留空使用已保存密钥' : '填写服务商密钥'" :disabled="busy" /></label>
            <label>输入单价（元 / 百万 Token）<input type="number" min="0" step="any" v-model.number="input" required :disabled="busy" /></label>
            <label>输出单价（元 / 百万 Token）<input type="number" min="0" step="any" v-model.number="output" required :disabled="busy" /></label>
          </div>
          <p class="hint">读取模型列表和测试使用当前表单。连通性测试会产生实际调用，不会自动保存配置。</p>
          <div class="line ai-actions">
            <button type="button" :disabled="busy || !model || (!current && !secret)" @click="action('models')">读取模型列表</button>
            <button type="button" :disabled="busy || !model || (!current && !secret)" @click="action('test')">运行连通性测试</button>
            <button class="primary" :disabled="busy">保存配置</button>
          </div>
          <div v-if="diagnostic" class="ai-diagnostic" :class="{ failed: !diagnostic.ok }" role="status">
            <strong>{{ diagnostic.kind === 'test' ? '生成测试' : '模型发现' }} · {{ diagnostic.ok ? '通过' : '未通过' }}</strong>
            <p>{{ diagnostic.provider }} · {{ diagnostic.model }} · {{ diagnostic.duration_ms }} ms</p>
            <p>{{ diagnostic.message }}<span v-if="models.length && diagnostic.kind === 'models'">（{{ models.length }} 个）</span></p>
          </div>
        </form>
        <aside class="sheet ai-service-card">
          <h2>已配置服务</h2>
          <p v-if="!settings.settings.length" class="hint">保存模型后，可在这里查看连接记录和执行管理操作。</p>
          <div v-for="s in settings.settings" :key="s.provider" class="ai-service">
            <strong>{{ s.provider }}</strong><span class="ai-badge">{{ s.connected === null ? '连接未记录' : s.connected ? '已连通' : '连接失败' }}</span>
            <p>{{ s.model }}</p>
            <div class="line"><button v-if="s.provider === 'DeepSeek'" :disabled="busy" @click="action('balance',s.provider)">查询余额</button>
              <button :disabled="busy" @click="action('report',s.provider)">分析看板</button></div>
          </div>
          <p class="hint">余额仅支持 DeepSeek，由服务商实际返回；它与平台 Token 统计不同。</p>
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
          <div v-else class="ai-daily" :style="{'--days':activity.daily.length}">
            <div v-for="d in activity.daily" :key="d.day" :title="d.day + ' · ' + d.tokens + ' Token · ' + d.calls + ' 次记录'">
              <i :style="{height: 100 * d.tokens / max + '%'}"></i><small v-if="activity.daily.length<=7">{{ d.day.slice(5) }}</small>
            </div>
          </div>
        </section>
        <section class="sheet scroll"><h2>按模型统计</h2><table><thead><tr><th>服务 / 模型</th><th>记录数</th><th>输入 Token</th><th>输出 Token</th><th>已知费用</th></tr></thead>
          <tbody><tr v-for="u in activity.providers" :key="u.provider+u.model+u.currency">
            <td>{{ u.provider }} · {{ ({ student:'学生问答', teacher:'教师问答' } as Record<string,string>)[u.model] || u.model }}</td>
            <td>{{ u.calls }}</td><td>{{ u.prompt ?? '未上报' }}</td><td>{{ u.completion ?? '未上报' }}</td>
            <td>{{ u.cost ?? '未知' }} {{ u.currency }}</td>
          </tr></tbody></table><p v-if="!activity.providers.length" class="hint">暂无模型统计</p>
        </section>
      </template>
    </template>
  </section>
</template>
