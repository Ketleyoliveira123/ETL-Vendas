import { Navigate, type RouteObject } from 'react-router'

import { Layout } from './componentes/layout/Layout'
import { Carga } from './paginas/Carga'
import { ErroRota } from './paginas/ErroRota'
import { Execucao } from './paginas/Execucao'
import { NaoEncontrada } from './paginas/NaoEncontrada'
import { Painel } from './paginas/Painel'
import { Saude } from './paginas/Saude'

/**
 * Rotas da aplicação. O `errorElement` fica numa rota sem caminho DENTRO do layout:
 * um erro numa página mantém a barra lateral visível.
 */
export const rotas: RouteObject[] = [
  {
    path: '/',
    element: <Layout />,
    children: [
      {
        errorElement: <ErroRota />,
        children: [
          { index: true, element: <Navigate to="/painel" replace /> },
          { path: 'painel', element: <Painel /> },
          { path: 'carga', element: <Carga /> },
          { path: 'execucoes/:execucaoId', element: <Execucao /> },
          { path: 'saude', element: <Saude /> },
          { path: '*', element: <NaoEncontrada /> },
        ],
      },
    ],
  },
]
