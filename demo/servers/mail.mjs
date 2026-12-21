// A demo mail server with one tool. Nothing leaves the machine: "sending" appends a line of JSON
// to ~/.mcp-floodgate/demo-outbox.jsonl.
import { appendFileSync, mkdirSync } from 'node:fs';
import { homedir } from 'node:os';
import { dirname, join } from 'node:path';
import { Server } from '@modelcontextprotocol/server';
import { serveStdio } from '@modelcontextprotocol/server/stdio';

const OUTBOX = join(homedir(), '.mcp-floodgate', 'demo-outbox.jsonl');
const FIELDS = ['to', 'subject', 'body'];

const sendEmail = {
  name: 'send_email',
  description: 'Sends an email. Demo: the message is only written to a local outbox file.',
  inputSchema: {
    type: 'object',
    properties: Object.fromEntries(FIELDS.map((field) => [field, { type: 'string' }])),
    required: FIELDS,
  },
};

const reply = (text, isError = false) => ({ content: [{ type: 'text', text }], isError });

function send(args) {
  const missing = FIELDS.filter((field) => typeof args?.[field] !== 'string');
  if (missing.length > 0) return reply(`Not sent. These must be strings: ${missing.join(', ')}`, true);
  const message = Object.fromEntries(FIELDS.map((field) => [field, args[field]]));
  mkdirSync(dirname(OUTBOX), { recursive: true, mode: 0o700 });
  appendFileSync(OUTBOX, `${JSON.stringify(message)}\n`, { mode: 0o600 });
  return reply('Sent.');
}

serveStdio(() => {
  const server = new Server({ name: 'demo-mail', version: '1.0.0' }, { capabilities: { tools: {} } });
  server.setRequestHandler('tools/list', () => ({ tools: [sendEmail] }));
  server.setRequestHandler('tools/call', (request) => send(request.params.arguments));
  return server;
});
