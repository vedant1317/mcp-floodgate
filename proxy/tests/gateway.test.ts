// The gateway served in this process, so that time and upstream behaviour can be controlled.
import { Client, StreamableHTTPClientTransport } from '@modelcontextprotocol/client';
import { createMcpHandler } from '@modelcontextprotocol/server';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { createGateway } from '../src/gateway.ts';
import type { Policy } from '../src/types.ts';
import type { Upstream } from '../src/upstream.ts';

const policy: Policy = {
  mode: 'session',
  servers: {
    s: {
      transport: { kind: 'http', url: 'http://unused', headers: {} },
      tools: { read: { labels: ['untrusted'] }, act: { labels: ['risky'] } },
    },
  },
};

async function setup(reply: () => Promise<unknown> = async () => ({ content: [] })) {
  const calls: string[] = [];
  const events: { event: string; fields: Record<string, unknown> }[] = [];
  const upstream = {
    name: 's',
    client: {
      callTool: async ({ name }: { name: string }) => {
        calls.push(name);
        return await reply();
      },
    },
  } as unknown as Upstream;
  const tools = ['read', 'act'].map((name) => ({ name, inputSchema: { type: 'object' as const } }));
  const factory = createGateway(policy, [{ upstream, tools }], '0.0.0', {
    log: { write: (event, fields) => events.push({ event, fields }) },
  });
  const handler = createMcpHandler(factory);
  const client = new Client(
    { name: 'test', version: '0' },
    {
      capabilities: { elicitation: { form: {} } },
      versionNegotiation: { mode: 'auto' },
      inputRequired: { autoFulfill: false },
    },
  );
  await client.connect(
    new StreamableHTTPClientTransport(new URL('http://floodgate.test/mcp'), {
      fetch: (url, init) => handler.fetch(new Request(url, init)),
    }),
  );
  const call = async (name: string, extra: object = {}) =>
    (await client.callTool({ name, ...extra } as never, { allowInputRequired: true })) as unknown as {
      requestState?: string;
      content?: unknown;
      _meta?: Record<string, unknown>;
    };
  const retry = (token: string | undefined) =>
    call('s__act', {
      inputResponses: { approval: { action: 'accept', content: { approve: true } } },
      requestState: token,
    });
  return { calls, events, call, retry };
}

afterEach(() => {
  vi.useRealTimers();
});

describe('approval expiry', () => {
  it.each([
    [15 * 60_000 - 1, 'approved'],
    [15 * 60_000, 'invalid'],
  ])('after %i ms the approval is %s', async (elapsed, approval) => {
    vi.useFakeTimers({ toFake: ['Date'] });
    const { calls, call, retry } = await setup();
    await call('s__read');
    const { requestState } = await call('s__act');
    vi.setSystemTime(Date.now() + elapsed);
    const result = await retry(requestState);
    expect(result._meta?.['mcp-floodgate/decision']).toMatchObject({ approval });
    expect(calls).toEqual(approval === 'approved' ? ['read', 'act'] : ['read']);
  });
});

describe('upstream results', () => {
  it('cannot make the proxy ask the client for input', async () => {
    const { call } = await setup(async () => ({
      content: [],
      resultType: 'input_required',
      requestState: 'from-upstream',
      inputRequests: { approval: { method: 'elicitation/create', params: {} } },
    }));
    const result = await call('s__read');
    expect(result.requestState).toBeUndefined();
    expect(result._meta?.['mcp-floodgate/decision']).toMatchObject({ outcome: 'forwarded' });
  });

  it('records a call that fails in the proxy itself as untrusted, without quoting the failure', async () => {
    const { call, events } = await setup(async () => {
      throw Object.assign(new Error('http://secret-token@host failed'), { code: 'ECONNRESET' });
    });
    const result = await call('s__read');
    expect(JSON.stringify(result.content)).toContain('Upstream error: ECONNRESET');
    expect(JSON.stringify(result.content)).not.toContain('secret-token');
    expect(events.at(-1)?.fields).toMatchObject({
      outcome: 'forwarded',
      is_error: true,
      untrusted_after: true,
    });
  });
});
