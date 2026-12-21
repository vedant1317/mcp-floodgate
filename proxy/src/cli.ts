#!/usr/bin/env node
/** Command line entry point (PLAN.md 5.3). stdout carries only the protocol. */
import { createHash, randomUUID } from 'node:crypto';
import { readFileSync } from 'node:fs';
import { createRequire } from 'node:module';
import { PassThrough } from 'node:stream';
import { parseArgs } from 'node:util';
import { type StdioServerHandle, StdioServerTransport, serveStdio } from '@modelcontextprotocol/server/stdio';
import { createGateway } from './gateway.ts';
import { type Log, openLog } from './log.ts';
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
const SHUTDOWN_DEADLINE_MS = 3000;
/** How long upstreams still connecting get once the client has gone, before they are abandoned. */
const CONNECT_GRACE_MS = 1500;
/** Room for what the client sends while upstreams connect, so that its closing is still noticed. */
const STDIN_BUFFER_BYTES = 64 * 1024 * 1024;

const { version } = createRequire(import.meta.url)('../package.json') as { version: string };

// The SDK may log through console, which must not reach the protocol stream.
console.log = console.info = console.debug = console.dir = console.table = console.error;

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

  return run(policy, flags.policy, flags.log, flags['log-args'] ?? false);
}

/** Connects every upstream, then serves until the client closes stdin or a signal arrives. */
async function run(
  policy: Policy,
  policyFile: string,
  logFile: string | undefined,
  logArgs: boolean,
): Promise<number> {
  const session = randomUUID();
  const policyHash = createHash('sha256').update(readFileSync(policyFile)).digest('hex');
  let log: Log;
  try {
    log = openLog(logFile, session, (code) => say(`cannot write to the log (${code})`));
  } catch (error) {
    say(`cannot open the log (${errorCode(error)})`);
    return EXIT_RUNTIME;
  }

  const upstreams: Upstream[] = Object.entries(policy.servers).map(([name, server]) =>
    createUpstream(name, server, version),
  );
  const closeUpstreams = () => Promise.allSettled(upstreams.map((upstream) => upstream.close()));
  // Whatever ends the process, no stdio server is left behind.
  process.on('exit', () => {
    for (const upstream of upstreams) upstream.kill();
  });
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

  // stdin is read from the start, or the client closing would go unnoticed until upstreams connect.
  const input = new PassThrough({ highWaterMark: STDIN_BUFFER_BYTES });
  let clientGone = false;
  let grace: NodeJS.Timeout | undefined;
  const onClientGone = () => {
    if (clientGone || stopping) return;
    clientGone = true;
    if (handle) void shutdown();
    else grace = setTimeout(shutdown, CONNECT_GRACE_MS);
  };
  process.stdin.once('end', onClientGone);
  process.stdin.once('close', onClientGone);
  process.stdin.once('error', onClientGone);
  process.stdin.pipe(input);

  const results = await Promise.allSettled(
    upstreams.map(async (upstream) => ({ upstream, tools: await upstream.connect() })),
  );
  if (stopping) return 0;
  clearTimeout(grace);
  const connected = [];
  for (const [index, result] of results.entries()) {
    if (result.status === 'fulfilled') {
      connected.push(result.value);
    } else {
      const name = upstreams[index]?.name;
      say(`upstream "${name}" failed to start or connect (${errorCode(result.reason)})`);
    }
  }
  // The listeners keep stdin open, which would stop the process from exiting.
  const fail = async (code: number) => {
    // From here closing stdin is our own doing, and must not replace the exit code.
    stopping = true;
    await closeUpstreams();
    process.stdin.destroy();
    return code;
  };
  if (connected.length !== upstreams.length) return fail(EXIT_UPSTREAM);

  let createServer: ReturnType<typeof createGateway>;
  try {
    createServer = createGateway(policy, connected, version, { log, logArgs });
  } catch (error) {
    if (!(error instanceof PolicyError)) throw error;
    say(`invalid policy ${policyFile}: ${error.message}`);
    return fail(EXIT_USAGE);
  }
  log.write('session_start', {
    version,
    mode: policy.mode,
    policy_sha256: policyHash,
    servers: Object.keys(policy.servers),
  });

  if (clientGone) {
    void shutdown();
    return 0;
  }
  handle = serveStdio(createServer, {
    transport: new StdioServerTransport(input, process.stdout),
    onerror: (error) => say(error.message),
  });
  return 0;
}

try {
  process.exitCode = await main();
} catch (error) {
  say(`failed: ${(error as Error).message}`);
  process.exit(EXIT_RUNTIME);
}
