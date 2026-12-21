import { execFile } from 'node:child_process';
import { mkdtempSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { fileURLToPath } from 'node:url';
import {
  Client,
  type ClientCapabilities,
  type ElicitRequest,
  type ElicitResult,
} from '@modelcontextprotocol/client';
import { StdioClientTransport } from '@modelcontextprotocol/client/stdio';

export const CLI = fileURLToPath(new URL('../../dist/cli.js', import.meta.url));
export const STDIO_SERVER = fileURLToPath(new URL('../fixtures/stdio-server.mjs', import.meta.url));

export function tempDir(): string {
  return mkdtempSync(join(tmpdir(), 'floodgate-test-'));
}

/** Writes a policy into its own temporary directory. Objects are written as JSON, which is valid YAML. */
export function writePolicy(policy: string | object): { dir: string; path: string } {
  const dir = tempDir();
  const path = join(dir, 'policy.yaml');
  writeFileSync(path, typeof policy === 'string' ? policy : JSON.stringify(policy));
  return { dir, path };
}

export interface StartProxyOptions {
  /** YAML text, or an object to write as YAML. */
  policy: string | object;
  mode?: 'observe' | 'session' | 'argument';
  /** Extra command line arguments for the proxy. */
  args?: string[];
  /** Which protocol era the client opens with. */
  era: 'legacy' | 'modern';
  /** When given, the client declares form elicitation and answers with this. */
  onElicit?: (request: ElicitRequest['params']) => ElicitResult | Promise<ElicitResult>;
  /** Extra environment variables for the proxy. */
  env?: Record<string, string>;
  /** Replaces the declared client capabilities. */
  capabilities?: ClientCapabilities;
  /** The client hands `input_required` results to the caller instead of answering them itself. */
  manual?: boolean;
  /** Receives everything the proxy and its stdio upstreams write to stderr. */
  onStderr?: (chunk: string) => void;
}

/** Starts the built proxy and returns a connected client. `client.close()` stops it. */
export async function startProxy(options: StartProxyOptions): Promise<Client> {
  const { dir, path } = writePolicy(options.policy);
  const transport = new StdioClientTransport({
    command: process.execPath,
    args: [CLI, '--policy', path, ...(options.mode ? ['--mode', options.mode] : []), ...(options.args ?? [])],
    env: { PATH: process.env.PATH ?? '', HOME: dir, ...options.env },
    stderr: 'pipe',
  });
  transport.stderr?.on('data', (chunk) => options.onStderr?.(String(chunk)));

  const client = new Client(
    { name: 'floodgate-test', version: '0.0.0' },
    {
      capabilities: options.capabilities ?? (options.onElicit ? { elicitation: { form: {} } } : {}),
      versionNegotiation: { mode: options.era === 'modern' ? 'auto' : 'legacy' },
      ...(options.manual && { inputRequired: { autoFulfill: false } }),
    },
  );
  const onElicit = options.onElicit;
  if (onElicit) client.setRequestHandler('elicitation/create', (request) => onElicit(request.params));

  try {
    await client.connect(transport);
  } catch (error) {
    rmSync(dir, { recursive: true, force: true });
    throw error;
  }
  const close = client.close.bind(client);
  client.close = async () => {
    await close();
    rmSync(dir, { recursive: true, force: true });
  };
  return client;
}

export interface CliRun {
  code: number | null;
  stdout: string;
  stderr: string;
}

/** Runs the built CLI to completion with stdin closed. */
export function runCli(args: string[], env: Record<string, string> = {}): Promise<CliRun> {
  const home = tempDir();
  return new Promise((resolve) => {
    const child = execFile(
      process.execPath,
      [CLI, ...args],
      { env: { PATH: process.env.PATH ?? '', HOME: home, ...env }, timeout: 15_000 },
      (_error, stdout, stderr) => {
        rmSync(home, { recursive: true, force: true });
        resolve({ code: child.exitCode, stdout, stderr });
      },
    );
    child.stdin?.end();
  });
}

export function textOf(result: { content?: unknown }): string {
  const [first] = (result.content ?? []) as { type: string; text: string }[];
  return first?.text ?? '';
}

export function isRunning(pid: number): boolean {
  try {
    process.kill(pid, 0);
    return true;
  } catch {
    return false;
  }
}
