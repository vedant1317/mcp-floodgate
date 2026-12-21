/** The decision logic. No I/O and no MCP code. */
import { matchArguments } from './match.ts';
import type { Decision, Policy, Reason, SessionState, ToolCall, ToolPolicy } from './types.ts';

export { initialSession, recordUntrusted } from './session.ts';

export function resolveTool(policy: Policy, server: string, tool: string): ToolPolicy {
  const tools = Object.hasOwn(policy.servers, server) ? policy.servers[server]?.tools : undefined;
  const listed = tools && Object.hasOwn(tools, tool) ? tools[tool] : undefined;
  return listed ?? { labels: ['untrusted', 'risky'] };
}

/** The first matching rule of PLAN.md 5.1 wins. */
export function decide(policy: Policy, session: SessionState, call: ToolCall): Decision {
  const tool = resolveTool(policy, call.server, call.tool);
  const result = (action: Decision['action'], reason: Reason, matchedArgs: readonly string[] = []) => ({
    action,
    reason,
    matchedArgs,
  });

  if (tool.action === 'block') return result('block', 'action_block');
  if (tool.action === 'allow') return result('allow', 'action_allow');
  if (policy.mode === 'observe') return result('allow', 'observe_mode');
  if (!tool.labels.includes('risky')) return result('allow', 'not_risky');
  if (!session.untrusted) return result('allow', 'session_trusted');
  if (policy.mode === 'session') return result('ask', 'session_untrusted');
  if (session.overflow) return result('ask', 'argument_overflow');
  const { matched, tooMany } = matchArguments(session.corpus, call.args, tool.protect);
  if (tooMany) return result('ask', 'argument_overflow');
  if (matched.length > 0) return result('ask', 'argument_match', matched);
  return result('allow', 'argument_no_match');
}
