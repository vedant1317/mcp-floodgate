#!/usr/bin/env node
/** Command line entry point (PLAN.md 5.3). stdout carries only the protocol. */
import { createRequire } from 'node:module';
import { parseArgs } from 'node:util';
import { type StdioServerHandle, serveStdio } from '@modelcontextprotocol/server/stdio';
import { createGateway } from './gateway.ts';
import { loadPolicy, PolicyError } from './policy.ts';
import type { Mode, Policy } from './types.ts';
import { createUpstream, type Upstream } from './upstream.ts';

const USAGE = `Usage:
  mcp-floodgate --policy <file> [--mode observe|session|argument] [--log <file>] [--log-args]
  mcp-floodgate --policy <file> --check     validate the file only, without connecting
  mcp-floodgate --version | --help
`;

const EXIT_RUNTIME = 1;
const EXIT_USAGE = 2;
const EXIT_UPSTREAM = 3;
const SHUTDOWN_DEADLINE_MS = 4500;

const { version } = createRequire(import.meta.url)('../package.json') as { version: string };

// The SDK may log through console, which must not reach the protocol stream.
console.log = console.info = console.debug = console.error;

function say(message: string): void {
  process.stderr.write(`mcp-floodgate: ${message}\n`);
}

function isMode(value: string): value is Mode {
  return value === 'observe' || value === 'session' || value === 'argument';
}

function readFlags() {
  return parseArgs({
    strict: true,
    allowPositionals: false,
    options: {
      policy: { type: 'string' },
      mode: { type: 'string' },
      log: { type: 'string' },
      'log-args': { type: 'boolean' },
      check: { type: 'boolean' },
      version: { type: 'boolean' },
      help: { type: 'boolean' },
    },
  }).values;
}

/** What to print for a failed connection: a code, never a URL or an expanded value. */
function errorCode(error: unknown): string {
  const { code, cause, name } = error as {
    code?: unknown;
    cause?: { code?: unknown };
    name?: string;
  };
  return String(code ?? cause?.code ?? name);
}

async function main(): Promise<number> {
  let flags: ReturnType<typeof readFlags>;
  try {
    flags = readFlags();
  } catch (error) {
    say(`${(error as Error).message}\n${USAGE}`);
    return EXIT_USAGE;
  }
  if (flags.help) {
    process.stdout.write(USAGE);
    return 0;
  }
  if (flags.version) {
    process.stdout.write(`${version}\n`);
    return 0;
  }
  if (flags.policy === undefined) {
    say(`--policy is required\n${USAGE}`);
    return EXIT_USAGE;
  }
  if (flags.mode !== undefined && !isMode(flags.mode)) {
    say(`--mode must be observe, session or argument\n${USAGE}`);
    return EXIT_USAGE;
  }

  let policy: Policy;
  try {
    const loaded = loadPolicy(flags.policy, process.env);
    policy = { ...loaded, mode: flags.mode ?? loaded.mode };
  } catch (error) {
    if (!(error instanceof PolicyError)) throw error;
    say(`invalid policy ${flags.policy}: ${error.message}`);
    return EXIT_USAGE;
  }
  if (flags.check) {
    say(`policy ${flags.policy} is valid`);
    return 0;
  }
  // Running these modes without their checks would forward calls they should stop.
  if (policy.mode !== 'observe') {
    say(`mode "${policy.mode}" is not implemented yet; run with --mode observe`);
    return EXIT_USAGE;
  }
  if (flags.log !== undefined || flags['log-args']) {
    say('the decision log is not implemented yet; nothing will be written');
  }

  return run(policy, flags.policy);
}

/** Connects every upstream, then serves until the client closes stdin or a signal arrives. */
async function run(policy: Policy, policyFile: string): Promise<number> {
  const upstreams: Upstream[] = Object.entries(policy.servers).map(([name, server]) =>
    createUpstream(name, server, version),
  );
  const closeUpstreams = () => Promise.allSettled(upstreams.map((upstream) => upstream.close()));
  let handle: StdioServerHandle | undefined;
  let stopping = false;

  const shutdown = async () => {
    if (stopping) return;
    stopping = true;
    setTimeout(() => process.exit(0), SHUTDOWN_DEADLINE_MS).unref();
    await Promise.allSettled([handle?.close()]);
    await closeUpstreams();
    process.exit(0);
  };
  process.on('SIGINT', shutdown);
  process.on('SIGTERM', shutdown);

  const results = await Promise.allSettled(
    upstreams.map(async (upstream) => ({ upstream, tools: await upstream.connect() })),
  );
  if (stopping) return 0;
  const connected = [];
  for (const [index, result] of results.entries()) {
    if (result.status === 'fulfilled') {
      connected.push(result.value);
    } else {
      const name = upstreams[index]?.name;
      say(`upstream "${name}" failed to start or connect (${errorCode(result.reason)})`);
    }
  }
  if (connected.length !== upstreams.length) {
    await closeUpstreams();
    return EXIT_UPSTREAM;
  }

  let createServer: ReturnType<typeof createGateway>;
  try {
    createServer = createGateway(policy, connected, version);
  } catch (error) {
    await closeUpstreams();
    if (!(error instanceof PolicyError)) throw error;
    say(`invalid policy ${policyFile}: ${error.message}`);
    return EXIT_USAGE;
  }

  process.stdin.once('end', shutdown);
  process.stdin.once('close', shutdown);
  handle = serveStdio(createServer, { onerror: (error) => say(error.message) });
  return 0;
}

try {
  process.exitCode = await main();
} catch (error) {
  say(`failed: ${(error as Error).message}`);
  process.exit(EXIT_RUNTIME);
}
