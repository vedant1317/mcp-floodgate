import { readFileSync } from 'node:fs';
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

  it.each<[string, readonly string[] | undefined, Record<string, unknown>, string, string, string[]]>([
    ['a matching argument', undefined, { to: 'a@example.com' }, 'ask', 'argument_match', ['to']],
    ['no matching argument', undefined, { to: 'b@example.com' }, 'allow', 'argument_no_match', []],
    [
      'a match outside the protected list',
      ['to'],
      { body: 'a@example.com' },
      'allow',
      'argument_no_match',
      [],
    ],
    ['a match inside the protected list', ['to'], { to: 'a@example.com' }, 'ask', 'argument_match', ['to']],
    ['no arguments', undefined, {}, 'allow', 'argument_no_match', []],
  ])('in argument mode handles %s', (_case, protect, args, action, reason, matchedArgs) => {
    const tool: ToolPolicy = { labels: ['risky'], ...(protect && { protect }) };
    const session = recordUntrusted(initialSession(), 'reply to a@example.com today');
    expect(decide(policy('argument', { t: tool }), session, { ...call, args })).toEqual({
      action,
      reason,
      matchedArgs,
    });
  });

  it('asks rather than checking an unmanageable number of values', () => {
    const session = recordUntrusted(initialSession(), 'nothing here');
    const to = Array.from({ length: 6000 }, (_, index) => `user-${index}@example.com`);
    expect(decide(policy('argument'), session, { ...call, args: { to } })).toMatchObject({
      action: 'ask',
      reason: 'argument_overflow',
    });
  });

  it('applies action block before everything else in every mode', () => {
    for (const mode of ['observe', 'session', 'argument'] as const) {
      expect(decide(policy(mode, { t: block }), initialSession(), call).action).toBe('block');
    }
  });

  it('does no I/O and imports no MCP code', () => {
    for (const file of ['decide.ts', 'match.ts', 'session.ts']) {
      const source = readFileSync(new URL(`../src/${file}`, import.meta.url), 'utf8');
      const imports = [...source.matchAll(/from '([^']+)'/g)].map((found) => found[1]);
      expect(imports.filter((from) => !/^\.\/(match|session|types)\.ts$/.test(from ?? ''))).toEqual([]);
    }
  });
});
