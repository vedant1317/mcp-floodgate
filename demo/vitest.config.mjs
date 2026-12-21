import { defineConfig } from 'vitest/config';

export default defineConfig({
  // Each test starts a proxy and two servers.
  test: { testTimeout: 20_000 },
});
