/** The MCP server the client talks to: one tool list, and every call decided before forwarding. */
import { randomUUID } from 'node:crypto';
import { type CallToolResult, ProtocolError, type Tool } from '@modelcontextprotocol/client';
import { CLIENT_CAPABILITIES_META_KEY, inputRequired, Server } from '@modelcontextprotocol/server';
import {
  type Answer,
  APPROVAL_KEY,
  APPROVAL_SCHEMA,
  APPROVAL_TTL_MS,
  ApprovalStore,
  approvalMessage,
  canAsk,
  fingerprint,
  readAnswer,
} from './approval.ts';
import { decide, initialSession, recordUntrusted, resolveTool } from './decide.ts';
import type { Log } from './log.ts';
import { PolicyError } from './policy.ts';
import { DECISION_META_KEY, type Decision, type DecisionMeta, type Policy } from './types.ts';
import type { Upstream } from './upstream.ts';

export interface ConnectedUpstream {
  upstream: Upstream;
  tools: Tool[];
}

export interface GatewayOptions {
  log?: Log;
  /** Put argument values in the log. */
  logArgs?: boolean;
}

interface Route {
  server: string;
  tool: string;
  upstream: Upstream;
}

/** One call from the client, as the log sees it. */
interface Call {
  id: string;
  name: string;
  server: string;
  tool: string;
  args: Readonly<Record<string, unknown>>;
}

interface Pending {
  callId: string;
  fingerprint: string;
  decision: Decision;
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

/** An upstream result must not be able to turn into a request for input from the client. */
function asFinalResult(result: CallToolResult): CallToolResult {
  const {
    resultType: _type,
    inputRequests: _requests,
    requestState: _state,
    ...rest
  } = result as CallToolResult & Record<string, unknown>;
  return rest as CallToolResult;
}

function errorText(error: unknown): string {
  // Protocol errors are the server's own answer. Other errors may quote URLs or response bodies.
  if (error instanceof ProtocolError) return error.message;
  return String((error as { code?: unknown }).code ?? 'request failed');
}

export function createGateway(
  policy: Policy,
  connected: ConnectedUpstream[],
  version: string,
  { log, logArgs = false }: GatewayOptions = {},
) {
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

  // State lives here, for the life of the process, whatever the connections do.
  let session = initialSession();
  const approvals = new ApprovalStore<Pending>();

  /** Writes the one log line of a finished call and marks its result. */
  function finish(
    call: Call,
    result: CallToolResult,
    meta: Omit<DecisionMeta, 'v'>,
    details: { matched: readonly string[]; untrustedBefore: boolean; upstreamMs: number | null },
  ): CallToolResult {
    log?.write('call', {
      call_id: call.id,
      server: call.server,
      tool: call.tool,
      labels: resolveTool(policy, call.server, call.tool).labels,
      arg_names: Object.keys(call.args),
      ...(logArgs && { args: call.args }),
      action: meta.action,
      reason: meta.reason,
      matched_args: details.matched,
      approval: meta.approval,
      outcome: meta.outcome,
      is_error: result.isError === true,
      untrusted_before: details.untrustedBefore,
      untrusted_after: session.untrusted,
      upstream_ms: details.upstreamMs,
    });
    return withDecision(result, { v: 1, ...meta });
  }

  function block(
    call: Call,
    { action, reason, matchedArgs }: Decision,
    approval: DecisionMeta['approval'],
  ): CallToolResult {
    const text = `[floodgate] Blocked: ${reason}. The call was not sent.`;
    return finish(
      call,
      { content: [{ type: 'text', text }], isError: true },
      { outcome: 'blocked', action, reason, approval },
      { matched: matchedArgs, untrustedBefore: session.untrusted, upstreamMs: null },
    );
  }

  async function forward(
    call: Call,
    route: Route,
    sendArgs: boolean,
    { action, reason, matchedArgs }: Decision,
    approval: DecisionMeta['approval'],
    signal: AbortSignal,
  ): Promise<CallToolResult> {
    const untrustedBefore = session.untrusted;
    const started = performance.now();
    let result: CallToolResult;
    try {
      const reply = await route.upstream.client.callTool(
        { name: route.tool, ...(sendArgs && { arguments: { ...call.args } }) },
        { signal },
      );
      result = asFinalResult(reply);
    } catch (error) {
      result = { content: [{ type: 'text', text: `Upstream error: ${errorText(error)}` }], isError: true };
    }
    const upstreamMs = Math.round((performance.now() - started) * 1000) / 1000;
    // Before the result leaves: nothing below can return it while the session still looks trusted.
    if (resolveTool(policy, route.server, route.tool).labels.includes('untrusted')) {
      session = recordUntrusted(session, result);
    }
    return finish(
      call,
      result,
      { outcome: 'forwarded', action, reason, approval },
      { matched: matchedArgs, untrustedBefore, upstreamMs },
    );
  }

  /** `serveStdio` calls this per connection, so it holds no state of its own. */
  return function createServer({ era }: { era: 'legacy' | 'modern' }): Server {
    const server = new Server({ name: 'mcp-floodgate', version }, { capabilities: { tools: {} } });

    server.setRequestHandler('tools/list', () => ({ tools: listed }));

    server.setRequestHandler('tools/call', async (request, context) => {
      const { name, arguments: given } = request.params;
      const args = given ?? {};
      const { inputResponses, droppedInputResponseKeys, signal } = context.mcpReq;
      const state = context.mcpReq.requestState();
      const isRetry =
        state !== undefined || inputResponses !== undefined || droppedInputResponseKeys !== undefined;
      // Looked up first, so that any use of a token spends it.
      const pending = approvals.redeem(state);

      const route = routes.get(name);
      const separator = name.indexOf('__');
      const call: Call = {
        id: randomUUID(),
        name,
        server: route?.server ?? (separator < 0 ? '' : name.slice(0, separator)),
        tool: route?.tool ?? (separator < 0 ? name : name.slice(separator + 2)),
        args,
      };
      const refused = (reason: Decision['reason']): Decision => ({
        action: 'block',
        reason,
        matchedArgs: [],
      });
      if (!route) return block(call, refused('unknown_tool'), isRetry ? 'invalid' : 'none');

      const decideNow = () => decide(policy, session, { server: route.server, tool: route.tool, args });
      const decision = decideNow();
      if (decision.action === 'block') return block(call, decision, 'none');

      const run = (made: Decision, approval: DecisionMeta['approval']) =>
        forward(call, route, given !== undefined, made, approval, signal);
      /** Acts on the user's answer. The policy is consulted again, as time has passed. */
      const answered = (answer: Answer, made: Decision) => {
        // A call the client has given up on is not sent, whatever the user said.
        if (answer === 'approved' && signal.aborted) return block(call, made, 'cancelled');
        if (answer !== 'approved') return block(call, made, answer);
        const current = decideNow();
        return current.action === 'block' ? block(call, current, 'none') : run(made, 'approved');
      };

      if (isRetry) {
        if (!pending || pending.fingerprint !== fingerprint(name, args)) {
          return block(call, refused('approval_invalid'), 'invalid');
        }
        call.id = pending.callId;
        return answered(readAnswer(inputResponses?.[APPROVAL_KEY]), pending.decision);
      }
      if (decision.action === 'allow') return run(decision, 'none');

      // A 2026-07-28 client declares its capabilities on each request, an older one at the start.
      const capabilities =
        era === 'modern'
          ? (context.mcpReq.envelope as Record<string, unknown> | undefined)?.[CLIENT_CAPABILITIES_META_KEY]
          : server.getClientCapabilities();
      if (!canAsk(capabilities)) return block(call, decision, 'unsupported');

      log?.write('approval_requested', {
        call_id: call.id,
        server: call.server,
        tool: call.tool,
        reason: decision.reason,
      });
      const question = {
        message: approvalMessage(name, decision, args, resolveTool(policy, route.server, route.tool).protect),
        requestedSchema: APPROVAL_SCHEMA,
      };
      if (era === 'modern') {
        const requestState = approvals.issue({
          callId: call.id,
          fingerprint: fingerprint(name, args),
          decision,
        });
        return inputRequired({
          inputRequests: { [APPROVAL_KEY]: inputRequired.elicit(question) },
          requestState,
        });
      }
      // Asked directly, not through the SDK's shim, whose failures carry no decision.
      let answer: Answer;
      try {
        answer = readAnswer(
          await server.elicitInput(question, {
            signal,
            timeout: APPROVAL_TTL_MS,
            relatedRequestId: context.mcpReq.id,
          }),
        );
      } catch {
        answer = 'cancelled';
      }
      return answered(answer, decision);
    });

    return server;
  };
}
