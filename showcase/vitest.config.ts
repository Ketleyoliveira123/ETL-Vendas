import { defineConfig, mergeConfig } from 'vitest/config'

import configuracaoVite from './vite.config.ts'

export default mergeConfig(
  configuracaoVite,
  defineConfig({
    test: {
      environment: 'jsdom',
      setupFiles: ['./src/testes/preparacao.ts'],
      include: ['src/**/*.test.{ts,tsx}'],
      restoreMocks: true,
      // só tokens.css é processado (o teste de contraste o lê com ?raw); o resto do CSS fica de fora
      css: { include: [/tokens\.css/] },
    },
  }),
)
