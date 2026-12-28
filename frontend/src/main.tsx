import { StrictMode } from 'react'
import { createRoot } from 'react-dom/client'
import { createBrowserRouter, RouterProvider } from 'react-router'

import './estilo/global.css'
import { rotas } from './rotas'

const raiz = document.getElementById('raiz')
if (!raiz) throw new Error('elemento #raiz ausente no index.html')

createRoot(raiz).render(
  <StrictMode>
    <RouterProvider router={createBrowserRouter(rotas)} />
  </StrictMode>,
)
