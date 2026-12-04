import {createApp, ref} from 'vue/dist/vue.esm-bundler.js'
import './style.css'

createApp({
  setup() {
    const login = ref(''), password = ref(''), error = ref(''), busy = ref(false)
    async function submit() {
      busy.value = true
      error.value = ''
      try {
        const response = await fetch('/api/login', {method:'POST',headers:{'Content-Type':'application/json'},
          body:JSON.stringify({login:login.value,password:password.value})})
        if (!response.ok) {
          error.value = response.status === 401 ? '账号或密码错误，或账号已停用' : '登录失败，请重试'
          return
        }
        location.replace((await response.json()).home)
      } catch { error.value = '暂时无法连接服务，请重试' }
      finally { busy.value = false }
    }
    return {login,password,error,busy,submit}
  },
  template: `<header>智汇学工</header><section><h1>账号登录</h1><form @submit.prevent="submit">
    <label>学号／工号<input v-model.trim="login" autocomplete="username" required maxlength="128"></label>
    <label>密码<input v-model="password" type="password" autocomplete="current-password" required maxlength="256"></label>
    <button :disabled="busy">登录</button></form><p role="alert">{{error}}</p></section>`
}).mount('#app')
