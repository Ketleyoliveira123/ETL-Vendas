import react from '@vitejs/plugin-react'
import { defineConfig } from 'vite'

/**
 * Proxy de desenvolvimento: o navegador fala só com o Vite, que repassa `/api` para o
 * FastAPI local. Assim a API não precisa de CORS e nada muda no backend.
 *
 * O alvo vem de SALESFLOW_API_URL (padrão: a instância de `npm run api:dev`).
 * O prazo de 180 s cobre a pré-validação síncrona, que pode levar ~1 min com o upload
 * máximo (a documentação da API pede pelo menos 120 s em qualquer proxy).
 */
const ALVO_API = process.env.SALESFLOW_API_URL ?? 'http://127.0.0.1:8000'
const PRAZO_PROXY_MS = 180_000

const proxy = {
  '/api': {
    target: ALVO_API,
    changeOrigin: false,
    timeout: PRAZO_PROXY_MS,
    proxyTimeout: PRAZO_PROXY_MS,
  },
}

export default defineConfig({
  plugins: [react()],
  server: { host: '127.0.0.1', port: 5173, strictPort: true, proxy },
  preview: { host: '127.0.0.1', port: 4173, strictPort: true, proxy },
})
