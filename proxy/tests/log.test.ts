import { spawn } from 'node:child_process';
import { createHash } from 'node:crypto';
import { existsSync, readdirSync, readFileSync, rmSync, statSync } from 'node:fs';
import { join } from 'node:path';
import type { ElicitResult } from '@modelcontextprotocol/client';
import { afterAll, describe, expect, it } from 'vitest';
import { z } from 'zod';
import { CLI, STDIO_SERVER, startProxy, tempDir, writePolicy } from './helpers/index.ts';

const dirs: string[] = [];
const temp = () => {
  const dir = tempDir();
  dirs.push(dir);
  return dir;
};
afterAll(() => {
  for (const dir of dirs) rmSync(dir, { recursive: true, force: true });
});

const policy = {
  servers: {
    s: {
      command: [process.execPath, STDIO_SERVER],
      tools: {
        rich: { labels: ['untrusted'] },
        echo: { labels: ['risky'] },
        fail: { action: 'block' },
      },
    },
  },
};

const common = { v: z.literal(1), ts: z.iso.datetime(), session: z.uuid(), seq: z.int().nonnegative() };
const label = z.enum(['untrusted', 'risky']);
const lineSchema = z.discriminatedUnion('event', [
  z.strictObject({
    ...common,
    event: z.literal('session_start'),
    version: z.string(),
    mode: z.enum(['observe', 'session', 'argument']),
    policy_sha256: z.string().regex(/^[0-9a-f]{64}$/),
    servers: z.array(z.string()),
  }),
  z.strictObject({
    ...common,
    event: z.literal('approval_requested'),
    call_id: z.uuid(),
    server: z.string(),
    tool: z.string(),
    reason: z.string(),
  }),
  z.strictObject({
    ...common,
    event: z.literal('call'),
    call_id: z.uuid(),
    server: z.string(),
    tool: z.string(),
    labels: z.array(label),
    arg_names: z.array(z.string()),
    args: z.record(z.string(), z.unknown()).optional(),
    action: z.enum(['allow', 'ask', 'block']),
    reason: z.string(),
    matched_args: z.array(z.string()),
    approval: z.enum(['none', 'approved', 'declined', 'cancelled', 'unsupported', 'invalid']),
    outcome: z.enum(['forwarded', 'blocked']),
    is_error: z.boolean(),
    untrusted_before: z.boolean(),
    untrusted_after: z.boolean(),
    upstream_ms: z.number().nullable(),
  }),
]);

const secret = 'sk-argument-value-do-not-log';

async function session(era: 'legacy' | 'modern', extra: string[]) {
  const file = join(temp(), 'nested', 'log.jsonl');
  const answers: ElicitResult[] = [{ action: 'accept', content: { approve: true } }, { action: 'decline' }];
  const client = await startProxy({
    policy,
    era,
    args: ['--log', file, ...extra],
    onElicit: () => answers.shift() ?? { action: 'cancel' },
  });
  await client.callTool({ name: 's__rich' });
  await client.callTool({ name: 's__echo', arguments: { text: secret } });
  await client.callTool({ name: 's__echo', arguments: { text: secret } });
  await client.callTool({ name: 's__fail', arguments: { text: secret } });
  await client.callTool({ name: 'nope', arguments: { text: secret } });
  await client.close();
  const text = readFileSync(file, 'utf8');
  const all = text
    .trimEnd()
    .split('\n')
    .map((line) => lineSchema.parse(JSON.parse(line)));
  // A client probing for the protocol era may start the proxy twice; the first process only starts.
  const lines = all.filter((line) => line.session === all.at(-1)?.session);
  return { file, text, lines };
}

describe.each(['legacy', 'modern'] as const)('decision log with a %s client', (era) => {
  it('records each call once, without argument values', async () => {
    const { file, text, lines } = await session(era, []);
    expect(statSync(file).mode & 0o777).toBe(0o600);
    expect(text).not.toContain(secret);
    expect(lines.map((line) => line.event)).toEqual([
      'session_start',
      'call',
      'approval_requested',
      'call',
      'approval_requested',
      'call',
      'call',
      'call',
    ]);
    expect(lines.map((line) => line.seq)).toEqual([0, 1, 2, 3, 4, 5, 6, 7]);
    expect(lines[0]).toMatchObject({ mode: 'session', servers: ['s'] });
    const [, read, asked, approved, , declined, blocked, unknown] = lines as Record<string, unknown>[];
    expect(read).toMatchObject({
      tool: 'rich',
      untrusted_before: false,
      untrusted_after: true,
      reason: 'not_risky',
    });
    expect(asked?.call_id).toBe(approved?.call_id);
    expect(approved).toMatchObject({
      arg_names: ['text'],
      approval: 'approved',
      outcome: 'forwarded',
      is_error: false,
    });
    expect(approved?.upstream_ms).toBeGreaterThanOrEqual(0);
    expect(declined).toMatchObject({
      approval: 'declined',
      outcome: 'blocked',
      is_error: true,
      upstream_ms: null,
    });
    expect(blocked).toMatchObject({ tool: 'fail', reason: 'action_block', outcome: 'blocked' });
    expect(unknown).toMatchObject({ server: '', tool: 'nope', reason: 'unknown_tool' });
  });

  it('records argument values with --log-args', async () => {
    const { lines } = await session(era, ['--log-args']);
    expect(lines[3]).toMatchObject({ args: { text: secret } });
  });
});

/** Runs the proxy on raw pipes and returns everything it wrote. */
function raw(
  args: string[],
  home: string,
  messages: object[],
): Promise<{ stdout: string; code: number | null }> {
  return new Promise((resolve) => {
    const child = spawn(process.execPath, [CLI, ...args], { env: { PATH: process.env.PATH, HOME: home } });
    let stdout = '';
    child.stdout.on('data', (chunk) => {
      stdout += chunk;
      // Every request has been answered: the client leaves.
      if (stdout.split('\n').length > messages.filter((message) => 'id' in message).length) child.stdin.end();
    });
    child.on('exit', (code) => resolve({ stdout, code }));
    for (const message of messages) child.stdin.write(`${JSON.stringify(message)}\n`);
  });
}

describe('stdout and the default log', () => {
  it('writes only protocol messages to stdout and logs under the home directory', async () => {
    const home = temp();
    const { path, dir } = writePolicy(policy);
    dirs.push(dir);
    const { stdout, code } = await raw(['--policy', path], home, [
      {
        jsonrpc: '2.0',
        id: 1,
        method: 'initialize',
        params: {
          protocolVersion: '2025-06-18',
          capabilities: {},
          clientInfo: { name: 'raw', version: '0' },
        },
      },
      { jsonrpc: '2.0', method: 'notifications/initialized' },
      { jsonrpc: '2.0', id: 2, method: 'tools/call', params: { name: 's__explode' } },
    ]);
    expect(code).toBe(0);
    const messages = stdout
      .trimEnd()
      .split('\n')
      .map((line) => JSON.parse(line));
    expect(messages.map((message) => message.jsonrpc)).toEqual(['2.0', '2.0']);
    const logs = join(home, '.mcp-floodgate', 'logs');
    const [name = ''] = readdirSync(logs);
    expect(statSync(join(logs, name)).mode & 0o777).toBe(0o600);
    const [start] = readFileSync(join(logs, name), 'utf8').split('\n');
    expect(JSON.parse(start ?? '')).toMatchObject({
      session: name.replace('.jsonl', ''),
      policy_sha256: createHash('sha256').update(readFileSync(path)).digest('hex'),
    });
  });

  it('writes no log for --check', async () => {
    const home = temp();
    const { path, dir } = writePolicy(policy);
    dirs.push(dir);
    await raw(['--policy', path, '--check'], home, []);
    expect(existsSync(join(home, '.mcp-floodgate'))).toBe(false);
  });
});
