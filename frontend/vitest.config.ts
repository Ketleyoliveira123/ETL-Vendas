import { defineConfig, mergeConfig } from 'vitest/config'

import configuracaoVite from './vite.config.ts'

export default mergeConfig(
  configuracaoVite,
  defineConfig({
    test: {
      environment: 'jsdom',
      setupFiles: ['./src/testes/preparacao.ts'],
      include: ['src/**/*.test.{ts,tsx}', 'scripts/**/*.test.mjs'],
      restoreMocks: true,
    },
  }),
)
