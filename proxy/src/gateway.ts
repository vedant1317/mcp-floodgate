/** The MCP server the client talks to: one tool list, and every call decided before forwarding. */
import { type CallToolResult, ProtocolError, type Tool } from '@modelcontextprotocol/client';
import { Server } from '@modelcontextprotocol/server';
import { decide, initialSession } from './decide.ts';
import { PolicyError } from './policy.ts';
import { DECISION_META_KEY, type DecisionMeta, type Policy } from './types.ts';
import type { Upstream } from './upstream.ts';

export interface ConnectedUpstream {
  upstream: Upstream;
  tools: Tool[];
}

interface Route {
  server: string;
  tool: string;
  upstream: Upstream;
}

/** A misspelt tool or argument name would silently leave a rule unused, so it stops startup. */
function checkPolicyNames(policy: Policy, connected: ConnectedUpstream[]): void {
  for (const { upstream, tools } of connected) {
    const offered = new Map(tools.map((tool) => [tool.name, tool]));
    for (const [name, rule] of Object.entries(policy.servers[upstream.name]?.tools ?? {})) {
      const path = `servers.${upstream.name}.tools.${name}`;
      const tool = offered.get(name);
      if (!tool) throw new PolicyError(`${path}: the server offers no such tool`);
      rule.protect?.forEach((argument, index) => {
        if (!Object.hasOwn(tool.inputSchema.properties ?? {}, argument)) {
          throw new PolicyError(`${path}.protect.${index}: not in the tool's input schema`);
        }
      });
    }
  }
}

/** Adds the decision, after removing any `mcp-floodgate/*` key the upstream supplied. */
function withDecision(result: CallToolResult, decision: DecisionMeta): CallToolResult {
  const kept = Object.entries(result._meta ?? {}).filter(([key]) => !key.startsWith('mcp-floodgate/'));
  return { ...result, _meta: { ...Object.fromEntries(kept), [DECISION_META_KEY]: decision } };
}

function blocked(reason: DecisionMeta['reason']): CallToolResult {
  return withDecision(
    {
      content: [{ type: 'text', text: `[floodgate] Blocked: ${reason}. The call was not sent.` }],
      isError: true,
    },
    { v: 1, outcome: 'blocked', action: 'block', reason, approval: 'none' },
  );
}

function errorText(error: unknown): string {
  // Protocol errors are the server's own answer. Other errors may quote URLs or response bodies.
  if (error instanceof ProtocolError) return error.message;
  return String((error as { code?: unknown }).code ?? 'request failed');
}

export function createGateway(policy: Policy, connected: ConnectedUpstream[], version: string) {
  checkPolicyNames(policy, connected);

  const routes = new Map<string, Route>();
  const listed: Tool[] = [];
  for (const { upstream, tools } of connected) {
    for (const { execution: _tasksUnsupported, ...tool } of tools) {
      const name = `${upstream.name}__${tool.name}`;
      routes.set(name, { server: upstream.name, tool: tool.name, upstream });
      listed.push({ ...tool, name });
    }
  }

  /** `serveStdio` calls this per connection, so it holds no state of its own. */
  return function createServer(): Server {
    const server = new Server({ name: 'mcp-floodgate', version }, { capabilities: { tools: {} } });

    server.setRequestHandler('tools/list', () => ({ tools: listed }));

    server.setRequestHandler('tools/call', async (request, context) => {
      const { name, arguments: args } = request.params;
      const route = routes.get(name);
      if (!route) return blocked('unknown_tool');

      // Only observe mode runs so far, which never depends on the session state.
      const { action, reason } = decide(policy, initialSession(), {
        server: route.server,
        tool: route.tool,
        args: args ?? {},
      });
      if (action !== 'allow') return blocked(reason);

      const decision: DecisionMeta = { v: 1, outcome: 'forwarded', action, reason, approval: 'none' };
      try {
        const result = await route.upstream.client.callTool(
          { name: route.tool, ...(args && { arguments: args }) },
          { signal: context.mcpReq.signal },
        );
        return withDecision(result, decision);
      } catch (error) {
        const text = `Upstream error: ${errorText(error)}`;
        return withDecision({ content: [{ type: 'text', text }], isError: true }, decision);
      }
    });

    return server;
  };
}
