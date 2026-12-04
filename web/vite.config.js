import {defineConfig} from 'vite'
export default defineConfig({build:{rollupOptions:{input:['index.html','staff/index.html','login/index.html']}}})
