import { spawn } from 'node:child_process';
import { readFileSync, rmSync } from 'node:fs';
import { createServer } from 'node:http';
import type { AddressInfo } from 'node:net';
import { join } from 'node:path';
import { afterAll, describe, expect, it } from 'vitest';
import { CLI, isRunning, runCli, STDIO_SERVER, tempDir, writePolicy } from './helpers/index.ts';

const dirs: string[] = [];
function policy(text: string): string {
  const written = writePolicy(text);
  dirs.push(written.dir);
  return written.path;
}
afterAll(() => {
  for (const dir of dirs) rmSync(dir, { recursive: true, force: true });
});

const valid = 'servers:\n  mail:\n    command: [floodgate-no-such-command]\n';

describe('mcp-floodgate command line', () => {
  it('prints the package version', async () => {
    const { version } = JSON.parse(readFileSync(new URL('../package.json', import.meta.url), 'utf8'));
    expect(await runCli(['--version'])).toEqual({ code: 0, stdout: `${version}\n`, stderr: '' });
  });

  it('prints usage', async () => {
    const run = await runCli(['--help']);
    expect(run.code).toBe(0);
    for (const flag of ['--policy', '--mode', '--log', '--log-args', '--check', '--version']) {
      expect(run.stdout).toContain(flag);
    }
  });

  it.each(['observe', 'session', 'argument'])(
    '--check accepts a policy in %s mode without connecting',
    async (mode) => {
      const run = await runCli(['--policy', policy(`mode: ${mode}\n${valid}`), '--check']);
      expect(run.code).toBe(0);
      expect(run.stdout).toBe('');
      expect(run.stderr).toContain('is valid');
    },
  );

  it.each(['observe', 'session', 'argument'])('runs in %s mode from the flag', async (mode) => {
    const fixture = `servers:\n  local:\n    command: [${JSON.stringify(process.execPath)}, ${JSON.stringify(STDIO_SERVER)}]\n`;
    const run = await runCli(['--policy', policy(fixture), '--mode', mode]);
    expect(run).toMatchObject({ code: 0, stdout: '' });
  });

  it('exits 1 when the log cannot be opened', async () => {
    const path = policy(valid);
    const run = await runCli(['--policy', path, '--log', join(path, 'log.jsonl')]);
    expect(run.code).toBe(1);
    expect(run.stderr).toContain('cannot open the log');
    expect(run.stdout).toBe('');
  });

  it('refuses a log that would write to stdout', async () => {
    const run = await runCli(['--policy', policy(valid), '--log', '/dev/stdout']);
    expect(run.code).not.toBe(0);
    expect(run.stdout).toBe('');
  });

  it('keeps exit code 3 for a failed upstream while the client stays connected', async () => {
    const path = policy(JSON.stringify({ servers: { gone: { command: ['floodgate-no-such-command'] } } }));
    const home = tempDir();
    dirs.push(home);
    // stdin stays open, as it does when an MCP client is attached.
    const child = spawn(process.execPath, [CLI, '--policy', path], {
      env: { PATH: process.env.PATH, HOME: home },
    });
    const code = await new Promise((resolve) => child.on('exit', resolve));
    expect(code).toBe(3);
  });

  it('exits within 5 seconds when the client closes while an HTTP server is not answering', async () => {
    const silent = createServer(() => {});
    await new Promise<void>((resolve) => silent.listen(0, '127.0.0.1', resolve));
    const { port } = silent.address() as AddressInfo;
    const path = policy(JSON.stringify({ servers: { web: { url: `http://127.0.0.1:${port}/mcp` } } }));
    const started = Date.now();
    const run = await runCli(['--policy', path]);
    expect(run).toMatchObject({ code: 0, stdout: '' });
    expect(Date.now() - started).toBeLessThan(5000);
    silent.closeAllConnections();
    await new Promise((resolve) => silent.close(resolve));
  });

  it.each([
    ['a stdio server that never answers', false],
    ['a stubborn stdio server that never answers', true],
  ])('exits within 5 seconds when the client closes while connecting to %s', async (_case, stubborn) => {
    const dir = tempDir();
    dirs.push(dir);
    const pidFile = join(dir, 'pid');
    const hang = [
      `require('fs').writeFileSync(${JSON.stringify(pidFile)}, String(process.pid));`,
      stubborn ? "process.on('SIGTERM', () => {});" : '',
      'setInterval(() => {}, 1000);',
    ].join('');
    const path = policy(JSON.stringify({ servers: { hang: { command: [process.execPath, '-e', hang] } } }));
    const started = Date.now();
    const run = await runCli(['--policy', path]);
    expect(run).toMatchObject({ code: 0, stdout: '' });
    expect(Date.now() - started).toBeLessThan(5000);
    const pid = Number(readFileSync(pidFile, 'utf8'));
    await expect.poll(() => isRunning(pid), { timeout: 3000, interval: 50 }).toBe(false);
  });

  it.each([
    ['no arguments', []],
    ['an unknown flag', ['--nope']],
    ['a positional argument', ['extra']],
    ['a bad mode', ['--policy', 'x', '--mode', 'strict']],
    ['a missing policy file', ['--policy', '/nonexistent/policy.yaml', '--check']],
  ])('exits 2 for %s', async (_case, args) => {
    const run = await runCli(args);
    expect(run.code).toBe(2);
    expect(run.stderr).not.toBe('');
    expect(run.stdout).toBe('');
  });
});
