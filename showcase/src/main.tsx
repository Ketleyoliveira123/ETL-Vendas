import '@fontsource-variable/inter/index.css'
import './estilo/global.css'

import { StrictMode } from 'react'
import { createRoot } from 'react-dom/client'

import { App } from './App.tsx'
import { ProvedorIdioma } from './idioma/ProvedorIdioma.tsx'

const raiz = document.getElementById('raiz')
if (!raiz) throw new Error('elemento #raiz não encontrado em index.html')

createRoot(raiz).render(
  <StrictMode>
    <ProvedorIdioma>
      <App />
    </ProvedorIdioma>
  </StrictMode>,
)
