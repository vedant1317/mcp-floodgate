import { readFileSync, rmSync } from 'node:fs';
import { afterAll, describe, expect, it } from 'vitest';
import { runCli, writePolicy } from './helpers/index.ts';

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

  it.each([
    ['session from the default', valid, []],
    ['session from the file', `mode: session\n${valid}`, []],
    ['argument from the file', `mode: argument\n${valid}`, []],
    ['session from the flag', `mode: observe\n${valid}`, ['--mode', 'session']],
    ['argument from the flag', `mode: observe\n${valid}`, ['--mode', 'argument']],
  ])('refuses to run with %s', async (_case, text, flags) => {
    const run = await runCli(['--policy', policy(text), ...flags]);
    expect(run.code).toBe(2);
    expect(run.stderr).toContain('not implemented');
    expect(run.stdout).toBe('');
  });

  it('says that no log is written yet when one is asked for', async () => {
    const run = await runCli(['--policy', policy(`mode: observe\n${valid}`), '--log', 'x', '--log-args']);
    expect(run.stderr).toContain('decision log is not implemented');
    expect(run.stdout).toBe('');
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
