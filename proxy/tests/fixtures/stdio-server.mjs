import { writeFileSync } from 'node:fs';
import { serveStdio } from '@modelcontextprotocol/server/stdio';
import { createServer } from './server.mjs';

if (process.env.FIXTURE_PID_FILE) writeFileSync(process.env.FIXTURE_PID_FILE, String(process.pid));
// A server that ignores shutdown requests, to prove the proxy still stops it.
if (process.env.FIXTURE_STUBBORN) {
  process.on('SIGTERM', () => {});
  setInterval(() => {}, 1000);
}

process.stderr.write('fixture stdio server started\n');
const calls = { total: 0 };
serveStdio(() => createServer('stdio', calls));
