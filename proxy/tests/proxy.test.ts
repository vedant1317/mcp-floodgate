import { readFileSync, realpathSync, rmSync } from 'node:fs';
import { join } from 'node:path';
import type { Client } from '@modelcontextprotocol/client';
import { afterAll, beforeAll, describe, expect, it } from 'vitest';
import { type HttpUpstream, startHttpUpstream } from './helpers/http-upstream.ts';
import { runCli, STDIO_SERVER, startProxy, tempDir, writePolicy } from './helpers/index.ts';

const KEY = 'mcp-floodgate/decision';
const forwarded = { v: 1, outcome: 'forwarded', action: 'allow', reason: 'observe_mode', approval: 'none' };

let http: HttpUpstream;
beforeAll(async () => {
  http = await startHttpUpstream();
});
afterAll(async () => {
  await http.close();
});

const stdio = (extra: object = {}) => ({ command: [process.execPath, STDIO_SERVER], ...extra });

function policy() {
  return {
    servers: {
      local: stdio({
        env: { FIXTURE_TOKEN: '${PROXY_TOKEN}' },
        tools: { fail: { action: 'block' }, spoof: { action: 'allow' } },
      }),
      remote: { url: '${REMOTE_URL}', headers: { Authorization: 'Bearer ${PROXY_TOKEN}' } },
    },
  };
}

function textOf(result: { content: unknown }): string {
  const [first] = result.content as { type: string; text: string }[];
  return first?.text ?? '';
}

describe.each(['legacy', 'modern'] as const)('proxy with a %s client', (era) => {
  let client: Client;
  let stderr = '';
  beforeAll(async () => {
    client = await startProxy({
      policy: policy(),
      mode: 'observe',
      era,
      env: { PROXY_TOKEN: 'test-token', REMOTE_URL: http.url },
      onStderr: (chunk) => {
        stderr += chunk;
      },
    });
  });
  afterAll(async () => {
    await client.close();
  });

  it('negotiates the requested era', () => {
    expect(client.getProtocolEra()).toBe(era);
  });

  it('advertises only the tools capability', () => {
    expect(Object.keys(client.getServerCapabilities() ?? {})).toEqual(['tools']);
  });

  it('lists the tools of both upstreams as <server>__<tool>', async () => {
    const { tools } = await client.listTools();
    const names = tools.map((tool) => tool.name);
    expect(names).toContain('local__echo');
    expect(names).toContain('remote__echo');
    expect(names).toHaveLength(10);
    const echo = tools.find((tool) => tool.name === 'remote__echo');
    expect(echo?.description).toBe('Returns its arguments');
    expect(echo?.inputSchema.properties).toHaveProperty('text');
  });

  it('forwards a call to the stdio upstream, with env and the policy directory as cwd', async () => {
    const result = await client.callTool({ name: 'local__echo', arguments: { text: 'hello' } });
    const seen = JSON.parse(textOf(result));
    expect(seen).toMatchObject({ label: 'stdio', args: { text: 'hello' }, token: 'test-token' });
    expect(seen.cwd).not.toBe(realpathSync(process.cwd()));
    expect(seen.cwd).toContain('floodgate-test-');
    expect(result._meta?.[KEY]).toEqual(forwarded);
    expect(stderr).toContain('fixture stdio server started');
  });

  it('forwards a call to the HTTP upstream with the configured headers', async () => {
    const result = await client.callTool({ name: 'remote__echo', arguments: { text: 'hi' } });
    expect(JSON.parse(textOf(result))).toMatchObject({ label: 'http', args: { text: 'hi' } });
    expect(result._meta?.[KEY]).toEqual(forwarded);
    expect(http.headers.at(-1)?.authorization).toBe('Bearer test-token');
  });

  it('keeps error results and marks them forwarded', async () => {
    const result = await client.callTool({ name: 'remote__fail' });
    expect(result.isError).toBe(true);
    expect(textOf(result)).toBe('it failed');
    expect(result._meta?.[KEY]).toEqual(forwarded);
  });

  it('turns an upstream protocol error into a forwarded error result', async () => {
    const result = await client.callTool({ name: 'local__explode' });
    expect(result.isError).toBe(true);
    expect(textOf(result)).toContain('upstream exploded');
    expect(result._meta?.[KEY]).toEqual(forwarded);
  });

  it('removes mcp-floodgate keys an upstream puts in _meta and keeps the rest', async () => {
    const result = await client.callTool({ name: 'local__spoof' });
    expect(result._meta?.[KEY]).toEqual({ ...forwarded, reason: 'action_allow' });
    expect(result._meta).not.toHaveProperty('mcp-floodgate/other');
    expect(result._meta?.['example.com/kept']).toBe(1);
  });

  it('blocks an action: block tool without calling the server', async () => {
    const before = textOf(await client.callTool({ name: 'local__count' }));
    const result = await client.callTool({ name: 'local__fail' });
    expect(result.isError).toBe(true);
    expect(textOf(result)).toBe('[floodgate] Blocked: action_block. The call was not sent.');
    expect(result._meta?.[KEY]).toEqual({
      v: 1,
      outcome: 'blocked',
      action: 'block',
      reason: 'action_block',
      approval: 'none',
    });
    expect(textOf(await client.callTool({ name: 'local__count' }))).toBe(before);
  });

  it.each(['local__nope', 'nope__echo', 'echo', 'local__toString'])(
    'blocks the unknown tool %s',
    async (name) => {
      const result = await client.callTool({ name });
      expect(result.isError).toBe(true);
      expect(result._meta?.[KEY]).toMatchObject({ outcome: 'blocked', reason: 'unknown_tool' });
    },
  );
});

describe('proxy lifecycle', () => {
  it('stops a stubborn stdio upstream and exits within 5 seconds of the client closing', async () => {
    const dir = tempDir();
    const pidFile = join(dir, 'pid');
    const client = await startProxy({
      policy: { servers: { local: stdio({ env: { FIXTURE_STUBBORN: '1', FIXTURE_PID_FILE: pidFile } }) } },
      mode: 'observe',
      era: 'legacy',
    });
    const upstream = Number(readFileSync(pidFile, 'utf8'));
    const started = Date.now();
    await client.close();
    await expect.poll(() => isRunning(upstream), { timeout: 6000, interval: 50 }).toBe(false);
    expect(Date.now() - started).toBeLessThan(5000);
    rmSync(dir, { recursive: true, force: true });
  });

  it('exits 0 with a silent stdout when stdin closes', async () => {
    const { dir, path } = writePolicy({ servers: { local: stdio() } });
    const run = await runCli(['--policy', path, '--mode', 'observe']);
    expect(run).toMatchObject({ code: 0, stdout: '' });
    rmSync(dir, { recursive: true, force: true });
  });

  it.each([
    ['a command that does not exist', { command: ['floodgate-no-such-command'] }],
    ['a server that exits at once', { command: [process.execPath, '-e', 'process.exit(1)'] }],
    ['an HTTP server that is not listening', { url: 'http://127.0.0.1:1/mcp' }],
  ])('exits 3 for %s', async (_case, broken) => {
    const { dir, path } = writePolicy({ servers: { good: stdio(), broken } });
    const run = await runCli(['--policy', path, '--mode', 'observe']);
    expect(run.code).toBe(3);
    expect(run.stderr).toContain('upstream "broken" failed to start or connect');
    expect(run.stdout).toBe('');
    rmSync(dir, { recursive: true, force: true });
  });

  it.each([
    ['a tool the server does not offer', { delte: { action: 'block' } }, 'servers.local.tools.delte'],
    [
      'a protect name missing from the input schema',
      { echo: { protect: ['text', 'recipient'] } },
      'servers.local.tools.echo.protect.1',
    ],
  ])('exits 2 for %s', async (_case, tools, path) => {
    const written = writePolicy({ servers: { local: stdio({ tools }) } });
    const run = await runCli(['--policy', written.path, '--mode', 'observe']);
    expect(run.code).toBe(2);
    expect(run.stderr).toContain(path);
    expect(run.stdout).toBe('');
    rmSync(written.dir, { recursive: true, force: true });
  });
});

function isRunning(pid: number): boolean {
  try {
    process.kill(pid, 0);
    return true;
  } catch {
    return false;
  }
}
