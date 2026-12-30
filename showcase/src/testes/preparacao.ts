import '@testing-library/jest-dom/vitest'

import { cleanup } from '@testing-library/react'
import { afterEach } from 'vitest'

afterEach(() => cleanup())

// o jsdom não tem WebGL: sem este stub, cada getContext imprime "Not implemented" no console.
// Os testes que precisam de WebGL substituem o stub.
HTMLCanvasElement.prototype.getContext = (() => null) as typeof HTMLCanvasElement.prototype.getContext
