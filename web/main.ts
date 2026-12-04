import {createApp, ref, onMounted} from 'vue/dist/vue.esm-bundler.js'
import './style.css'

async function request(path: string, options?: RequestInit) {
  const response = await fetch('/api/' + path, options)
  if (response.status === 401) location.replace('/login')
  if (!response.ok) throw new Error('请求失败，状态码 ' + response.status)
  return response.json()
}
createApp({
  setup() {
    const staff = location.pathname.startsWith('/staff')
    const material = ref([]), summary = ref(null), category = ref('入口'), note = ref('')
    const status = ref(''), busy = ref(false)
    async function refresh() {
      status.value = ''
      try {
        if (staff) summary.value = await request('summary')
        else material.value = await request('material')
      } catch (error) { status.value = String(error) }
    }
    async function submit() {
      busy.value = true
      try {
        await request('feedback', {method:'POST',headers:{'Content-Type':'application/json'},
          body:JSON.stringify({category:category.value,note:note.value.trim()})})
        note.value = ''
        status.value = '反馈已保存'
      } catch (error) { status.value = String(error) }
      finally { busy.value = false }
    }
    async function logout() {
      try {
        await request('logout', {method:'POST'})
        location.replace('/login')
      } catch (error) { status.value = String(error) }
    }
    onMounted(refresh)
    return {logout, staff, material, summary, category, note, status, busy, refresh, submit}
  },
  template: `<header>智汇学工 <button @click="logout">退出登录</button></header><section v-if="staff"><h1>体验反馈</h1><button @click="refresh">刷新统计</button><div v-if="summary"><h2>反馈总数 <output>{{summary.total}}</output></h2><p v-if="!summary.total">尚未收到反馈</p><p v-for="(count, name) in summary.categories" :key="name">{{name}} · {{count}}</p></div></section>
  <section v-else><h1>学生服务体验</h1><details v-for="item in material" :key="item.title"><summary>{{item.title}}</summary><p>{{item.description}}</p></details><h2>提交体验反馈</h2><form @submit.prevent="submit"><label>反馈类别<select v-model="category"><option>入口</option><option>内容</option><option>其他</option></select></label><label>遇到的问题<textarea v-model="note" required maxlength="500"></textarea></label><button :disabled="busy || !note.trim()">提交反馈</button></form></section><p role="status">{{status}}</p>`
}).mount('#app')
