import { defineConfig } from '@hey-api/openapi-ts'

export default defineConfig({
  input: '../shared/openapi.json',
  output: {
    path: 'app/types/generated',
  },
  plugins: ['@hey-api/typescript'],
})
