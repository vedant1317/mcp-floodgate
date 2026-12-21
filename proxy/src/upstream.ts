/** Connections to the MCP servers behind the proxy. */
import { Client, StreamableHTTPClientTransport, type Tool } from '@modelcontextprotocol/client';
import { getDefaultEnvironment, StdioClientTransport } from '@modelcontextprotocol/client/stdio';
import type { ServerPolicy } from './types.ts';

/** How long a stdio server has to exit after its stdin closes before it is killed. */
const KILL_AFTER_MS = 1500;

export interface Upstream {
  readonly name: string;
  readonly client: Client;
  /** Starts or reaches the server and returns its tools. */
  connect(): Promise<Tool[]>;
  close(): Promise<void>;
  /** Kills a stdio server that is still running. Synchronous, for use while exiting. */
  kill(): void;
}

export function createUpstream(name: string, server: ServerPolicy, version: string): Upstream {
  const { transport: config } = server;
  const transport =
    config.kind === 'stdio'
      ? new StdioClientTransport({
          command: config.command,
          args: config.args,
          env: { ...getDefaultEnvironment(), ...config.env },
          cwd: config.cwd,
        })
      : new StreamableHTTPClientTransport(new URL(config.url), {
          requestInit: { headers: config.headers },
        });
  const client = new Client({ name: 'mcp-floodgate', version });
  let exited = false;
  client.onclose = () => {
    exited = true;
  };
  // Remembered here because the transport forgets the process as soon as closing starts.
  let pid: number | null = null;
  const currentPid = () => {
    if (transport instanceof StdioClientTransport) pid = transport.pid ?? pid;
    return pid;
  };
  const kill = () => {
    const running = currentPid();
    if (running === null || exited) return;
    try {
      process.kill(running, 'SIGKILL');
    } catch {
      // Already gone.
    }
  };

  return {
    name,
    client,
    async connect() {
      await client.connect(transport);
      return (await client.listTools()).tools;
    },
    kill,
    async close() {
      currentPid();
      const timer = setTimeout(kill, KILL_AFTER_MS);
      try {
        await client.close();
      } finally {
        clearTimeout(timer);
      }
    },
  };
}
