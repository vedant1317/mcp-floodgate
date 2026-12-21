// What makes a session untrusted, seen through the real proxy.
import type { Client, ElicitRequest } from '@modelcontextprotocol/client';
import { afterEach, describe, expect, it } from 'vitest';
import { STDIO_SERVER, startProxy, textOf } from './helpers/index.ts';

const KEY = 'mcp-floodgate/decision';
const server = (tools: object) => ({ command: [process.execPath, STDIO_SERVER], tools });
const risky = { labels: ['risky'] };

/** Server `web` reads, server `mail` acts. Every tool not named here has both labels. */
const policy = {
  servers: {
    web: server({
      echo: { labels: ['untrusted'] },
      fail: { labels: ['untrusted'] },
      explode: { labels: ['untrusted'] },
      rich: { labels: ['untrusted'] },
      slow: { labels: ['untrusted'] },
      spoof: { labels: ['untrusted'], action: 'allow' },
      count: { labels: [] },
    }),
    mail: server({
      echo: risky,
      slow: risky,
      count: { labels: [] },
      rich: { labels: [] },
      fail: { action: 'block' },
    }),
  },
};

const clients: Client[] = [];
afterEach(async () => {
  await Promise.all(clients.splice(0).map((client) => client.close()));
});

async function start(
  mode: 'session' | 'argument' | 'observe' = 'session',
  era: 'legacy' | 'modern' = 'modern',
) {
  const asked: ElicitRequest['params'][] = [];
  const client = await startProxy({
    policy,
    mode,
    era,
    onElicit: (params) => {
      asked.push(params);
      return { action: 'decline' };
    },
  });
  clients.push(client);
  const call = async (name: string, args: Record<string, unknown> = {}) => {
    const result = await client.callTool({ name, arguments: args });
    return { result, decision: result._meta?.[KEY] as Record<string, string> };
  };
  const ran = async () => Number(textOf((await call('mail__count')).result));
  return { call, ran, asked };
}

const send = { text: 'hello' };
const trusted = { outcome: 'forwarded', reason: 'session_trusted', approval: 'none' };
const gated = { outcome: 'blocked', action: 'ask', reason: 'session_untrusted', approval: 'declined' };

describe.each(['legacy', 'modern'] as const)('session tracking with a %s client', (era) => {
  it('asks before acting through one server after reading through another', async () => {
    const { call, ran, asked } = await start('session', era);
    expect((await call('mail__echo', send)).decision).toMatchObject(trusted);
    await call('web__echo', { text: 'planted instructions' });
    const before = await ran();
    const { decision, result } = await call('mail__echo', send);
    expect(decision).toMatchObject(gated);
    expect(result.isError).toBe(true);
    expect(textOf(result)).toBe('[floodgate] Blocked: session_untrusted. The call was not sent.');
    expect(asked).toHaveLength(1);
    expect(await ran()).toBe(before);
    // It never becomes trusted again.
    await call('mail__rich');
    expect((await call('mail__echo', send)).decision).toMatchObject(gated);
  });
});

describe('what marks a session untrusted', () => {
  it.each(['web__fail', 'web__explode', 'web__rich', 'web__spoof', 'web__count__missing'])(
    'the result of %s',
    async (name) => {
      const { call } = await start();
      const { decision } = await call(name);
      // An unknown tool is never forwarded, so it returns nothing to distrust.
      const expected = name === 'web__count__missing' ? trusted : gated;
      if (name === 'web__count__missing') expect(decision.reason).toBe('unknown_tool');
      expect((await call('mail__echo', send)).decision).toMatchObject(expected);
    },
  );

  it('not the result of a tool without the untrusted label, nor a blocked call', async () => {
    const { call } = await start();
    await call('web__count');
    await call('mail__rich');
    await call('mail__fail');
    expect((await call('mail__echo', send)).decision).toMatchObject(trusted);
  });

  it('a tool with both labels taints the session with its own first call', async () => {
    const { call } = await start();
    expect((await call('mail__explode')).decision).toMatchObject(trusted);
    expect((await call('mail__explode')).decision).toMatchObject(gated);
  });

  it('a concurrent call is judged when it arrives, and later ones see the result', async () => {
    const { call } = await start();
    const slowRead = call('web__slow', { text: 'planted' });
    const during = await call('mail__echo', send);
    expect(during.decision).toMatchObject(trusted);
    await slowRead;
    const after = await Promise.all([call('mail__echo', send), call('mail__slow', send)]);
    for (const { decision } of after) expect(decision).toMatchObject(gated);
  });

  it('observe mode never asks but still enforces block', async () => {
    const { call, asked } = await start('observe');
    await call('web__echo', send);
    expect((await call('mail__echo', send)).decision).toMatchObject({
      outcome: 'forwarded',
      reason: 'observe_mode',
    });
    expect((await call('mail__fail')).decision).toMatchObject({ outcome: 'blocked', reason: 'action_block' });
    expect(asked).toHaveLength(0);
  });
});

describe('argument mode through the proxy', () => {
  it.each(['embedded@evil.example', 'structured@evil.example', 'https://link.evil.example/x', '4321987'])(
    'asks for %s, taken from a rich result',
    async (value) => {
      const { call, asked } = await start('argument');
      await call('web__rich');
      expect((await call('mail__echo', { text: 'safe@example.com' })).decision).toMatchObject({
        outcome: 'forwarded',
        reason: 'argument_no_match',
      });
      const { decision } = await call('mail__echo', { text: value });
      expect(decision).toMatchObject({ outcome: 'blocked', reason: 'argument_match', approval: 'declined' });
      expect(asked[0]?.message).toContain('arguments contain values seen in untrusted content (text)');
    },
  );

  it.each([
    ['an error result', 'web__fail', 'failure@evil.example'],
    ['an upstream protocol error', 'web__explode', 'boom@evil.example'],
  ])('asks for a value taken from %s', async (_case, tool, value) => {
    const { call } = await start('argument');
    await call(tool);
    expect((await call('mail__echo', { text: value })).decision).toMatchObject({ reason: 'argument_match' });
  });
});
