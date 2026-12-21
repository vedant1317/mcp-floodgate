/** The decision logic. No network or MCP code. */
import type { Decision, Policy, Reason, SessionState, ToolCall, ToolPolicy } from './types.ts';

export function resolveTool(policy: Policy, server: string, tool: string): ToolPolicy {
  const tools = Object.hasOwn(policy.servers, server) ? policy.servers[server]?.tools : undefined;
  const listed = tools && Object.hasOwn(tools, tool) ? tools[tool] : undefined;
  return listed ?? { labels: ['untrusted', 'risky'] };
}

export function initialSession(): SessionState {
  return { untrusted: false, corpus: [], overflow: false };
}

/**
 * Returns the state after an untrusted result. Result text is not collected until argument
 * matching exists, so `overflow` is set: every later risky call asks rather than being allowed.
 */
export function recordUntrusted(session: SessionState, _result: unknown): SessionState {
  return { untrusted: true, corpus: session.corpus, overflow: true };
}

/** The first matching rule of PLAN.md 5.1 wins. */
export function decide(policy: Policy, session: SessionState, call: ToolCall): Decision {
  const tool = resolveTool(policy, call.server, call.tool);
  const result = (action: Decision['action'], reason: Reason): Decision => ({
    action,
    reason,
    matchedArgs: [],
  });

  if (tool.action === 'block') return result('block', 'action_block');
  if (tool.action === 'allow') return result('allow', 'action_allow');
  if (policy.mode === 'observe') return result('allow', 'observe_mode');
  if (!tool.labels.includes('risky')) return result('allow', 'not_risky');
  if (!session.untrusted) return result('allow', 'session_trusted');
  if (policy.mode === 'session') return result('ask', 'session_untrusted');
  if (session.overflow) return result('ask', 'argument_overflow');
  // Argument matching arrives with the proxy core. Throwing means the call is never sent.
  throw new Error('argument matching is not implemented');
}
