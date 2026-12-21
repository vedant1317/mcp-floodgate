/** Contracts shared by the proxy (PLAN.md 5.1 and 5.4). */

export type Mode = 'observe' | 'session' | 'argument';

export type Label = 'untrusted' | 'risky';

export interface ToolPolicy {
  labels: readonly Label[];
  protect?: readonly string[];
  action?: 'allow' | 'block';
}

export interface ServerPolicy {
  transport:
    | { kind: 'stdio'; command: string; args: string[]; env: Record<string, string>; cwd: string }
    | { kind: 'http'; url: string; headers: Record<string, string> };
  tools: Readonly<Record<string, ToolPolicy>>;
}

export interface Policy {
  mode: Mode;
  servers: Readonly<Record<string, ServerPolicy>>;
}

export interface SessionState {
  readonly untrusted: boolean;
  readonly corpus: readonly string[];
  readonly overflow: boolean;
}

export interface ToolCall {
  server: string;
  tool: string;
  args: Readonly<Record<string, unknown>>;
}

export type Reason =
  | 'action_block'
  | 'action_allow'
  | 'observe_mode'
  | 'not_risky'
  | 'session_trusted'
  | 'session_untrusted'
  | 'argument_overflow'
  | 'argument_match'
  | 'argument_no_match'
  | 'unknown_tool'
  | 'approval_invalid';

export interface Decision {
  action: 'allow' | 'ask' | 'block';
  reason: Reason;
  matchedArgs: readonly string[];
}

/** The `_meta` key carried by every `tools/call` result from the proxy. */
export const DECISION_META_KEY = 'mcp-floodgate/decision';

export interface DecisionMeta {
  v: 1;
  outcome: 'forwarded' | 'blocked';
  action: Decision['action'];
  reason: Reason;
  approval: 'none' | 'approved' | 'declined' | 'cancelled' | 'unsupported' | 'invalid';
}
