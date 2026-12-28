import react from '@vitejs/plugin-react'
import { defineConfig } from 'vite'

/**
 * Showcase do SalesFlow: página estática, sem API e sem proxy.
 * Portas próprias (5174 e 4175) para nunca disputar a 5173 do frontend operacional.
 */
export default defineConfig({
  plugins: [react()],
  server: { host: '127.0.0.1', port: 5174, strictPort: true },
  preview: { host: '127.0.0.1', port: 4175, strictPort: true },
})
