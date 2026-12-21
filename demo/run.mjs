// `npm run demo`: the attack with and without approvals. No API key and no network.
import { existsSync } from 'node:fs';
import { main } from './demo.mjs';
import { CLI } from './scenario.mjs';

if (existsSync(CLI)) {
  process.exitCode = await main();
} else {
  console.error('The proxy is not built. Run `npm run demo`, or `npm run build` first.');
  process.exitCode = 1;
}
