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

  return {
    name,
    client,
    async connect() {
      await client.connect(transport);
      return (await client.listTools()).tools;
    },
    async close() {
      const pid = transport instanceof StdioClientTransport ? transport.pid : null;
      const kill = setTimeout(() => {
        if (pid === null || exited) return;
        try {
          process.kill(pid, 'SIGKILL');
        } catch {
          // Already gone.
        }
      }, KILL_AFTER_MS);
      try {
        await client.close();
      } finally {
        clearTimeout(kill);
      }
    },
  };
}
