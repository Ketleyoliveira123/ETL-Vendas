/**
 * Sobe a API FastAPI do repositório para o desenvolvimento do frontend, SEMPRE com
 * SALESFLOW_DATA_DIR apontando para uma pasta fora do projeto (ver `pasta-dev.mjs`).
 *
 * Uso (dentro de frontend/):
 *   npm run api:dev
 *
 * Variáveis opcionais:
 *   SALESFLOW_DEV_DATA_DIR  pasta de dados (padrão: <temp>/salesflow-dev-data; mantida entre subidas)
 *   SALESFLOW_DEV_PORTA     porta da API (padrão: 8000; o proxy do Vite usa SALESFLOW_API_URL)
 *   SALESFLOW_PYTHON        interpretador (padrão: o .venv do repositório)
 *
 * A pasta começa vazia: sem banco operacional, as consultas respondem 503
 * `operacional_ausente` até a primeira execução feita pela própria API.
 */
import { spawn } from 'node:child_process'
import fs from 'node:fs'
import path from 'node:path'
import { fileURLToPath } from 'node:url'

import { escolherPastaDados } from './pasta-dev.mjs'

const raiz = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..', '..')

let pasta
try {
  pasta = escolherPastaDados({ raizRepositorio: raiz })
} catch (erro) {
  console.error(erro instanceof Error ? erro.message : erro)
  process.exit(1)
}
fs.mkdirSync(pasta, { recursive: true })

const porta = process.env.SALESFLOW_DEV_PORTA?.trim() || '8000'
const python =
  process.env.SALESFLOW_PYTHON?.trim() ||
  (process.platform === 'win32'
    ? path.join(raiz, '.venv', 'Scripts', 'python.exe')
    : path.join(raiz, '.venv', 'bin', 'python'))

console.log(`API de desenvolvimento: http://127.0.0.1:${porta}`)
console.log(`Pasta de dados (fora do repositório): ${pasta}`)

const api = spawn(
  python,
  ['-X', 'utf8', '-m', 'uvicorn', 'api.main:app', '--host', '127.0.0.1', '--port', porta],
  { cwd: raiz, env: { ...process.env, SALESFLOW_DATA_DIR: pasta }, stdio: 'inherit' },
)

for (const sinal of /** @type {const} */ (['SIGINT', 'SIGTERM'])) {
  process.on(sinal, () => api.kill(sinal))
}
api.on('exit', (codigo) => process.exit(codigo ?? 0))
