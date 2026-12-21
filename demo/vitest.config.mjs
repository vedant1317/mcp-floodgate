import { defineConfig } from 'vitest/config';

export default defineConfig({
  test: {
    // The demo has no tests until its own task adds them under demo/tests/.
    passWithNoTests: true,
  },
});
