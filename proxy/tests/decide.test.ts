import { describe, expect, it } from 'vitest';
import { decide, initialSession, recordUntrusted, resolveTool } from '../src/decide.ts';
import type { Mode, Policy, SessionState, ToolCall, ToolPolicy } from '../src/types.ts';

function policy(mode: Mode, tools: Record<string, ToolPolicy> = {}): Policy {
  return { mode, servers: { s: { transport: { kind: 'http', url: 'http://x', headers: {} }, tools } } };
}
const call: ToolCall = { server: 's', tool: 't', args: { to: 'a@example.com' } };
const tainted: SessionState = { untrusted: true, corpus: [], overflow: false };

describe('resolveTool', () => {
  it('gives an unlisted tool both labels', () => {
    expect(resolveTool(policy('session'), 's', 't').labels).toEqual(['untrusted', 'risky']);
    expect(resolveTool(policy('session'), 'other', 't').labels).toEqual(['untrusted', 'risky']);
    expect(resolveTool(policy('session'), 's', 'toString').labels).toEqual(['untrusted', 'risky']);
  });

  it('returns the listed policy', () => {
    expect(resolveTool(policy('session', { t: { labels: [] } }), 's', 't')).toEqual({ labels: [] });
  });
});

describe('session state', () => {
  it('starts trusted', () => {
    expect(initialSession()).toEqual({ untrusted: false, corpus: [], overflow: false });
  });

  it('becomes untrusted without changing the previous state', () => {
    const before = initialSession();
    expect(recordUntrusted(before, 'x').untrusted).toBe(true);
    expect(before.untrusted).toBe(false);
  });
});

describe('decide', () => {
  const block: ToolPolicy = { labels: [], action: 'block' };
  const allow: ToolPolicy = { labels: ['risky'], action: 'allow' };
  const safe: ToolPolicy = { labels: ['untrusted'] };

  it.each<[string, Policy, SessionState, string, string]>([
    ['action block, even in observe', policy('observe', { t: block }), tainted, 'block', 'action_block'],
    ['action allow', policy('session', { t: allow }), tainted, 'allow', 'action_allow'],
    ['observe mode', policy('observe'), tainted, 'allow', 'observe_mode'],
    ['a tool that is not risky', policy('session', { t: safe }), tainted, 'allow', 'not_risky'],
    ['a trusted session', policy('session'), initialSession(), 'allow', 'session_trusted'],
    ['an untrusted session', policy('session'), tainted, 'ask', 'session_untrusted'],
    ['corpus overflow', policy('argument'), { ...tainted, overflow: true }, 'ask', 'argument_overflow'],
  ])('handles %s', (_case, p, session, action, reason) => {
    expect(decide(p, session, call)).toEqual({ action, reason, matchedArgs: [] });
  });

  it('never allows a risky call in argument mode while matching is missing', () => {
    const session: SessionState = { untrusted: true, corpus: ['a@example.com'], overflow: false };
    expect(() => decide(policy('argument'), session, call)).toThrow('not implemented');
  });
});
