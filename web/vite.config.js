import { defineConfig } from 'vite'
import vue from '@vitejs/plugin-vue'

export default defineConfig({
  plugins: [vue()],
  build: { rollupOptions: { input: ['index.html', 'staff/index.html', 'login/index.html'] } },
})
