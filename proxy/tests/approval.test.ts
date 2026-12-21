// Approvals through the real proxy, and tokens driven by hand.
import type { CallToolResult, Client, ElicitRequest, ElicitResult } from '@modelcontextprotocol/client';
import { afterEach, describe, expect, it } from 'vitest';
import { STDIO_SERVER, type StartProxyOptions, startProxy, textOf } from './helpers/index.ts';

const KEY = 'mcp-floodgate/decision';
const policy = {
  servers: {
    s: {
      command: [process.execPath, STDIO_SERVER],
      tools: {
        rich: { labels: ['untrusted'] },
        echo: { labels: ['risky'] },
        slow: { labels: ['risky'] },
        fail: { action: 'block' },
        count: { labels: [] },
      },
    },
  },
};

const clients: Client[] = [];
afterEach(async () => {
  await Promise.all(clients.splice(0).map((client) => client.close()));
});

async function tainted(options: Omit<StartProxyOptions, 'policy'>): Promise<Client> {
  const client = await startProxy({ policy, ...options });
  clients.push(client);
  await client.callTool({ name: 's__rich' });
  return client;
}

const ran = async (client: Client) => Number(textOf(await client.callTool({ name: 's__count' })));
const decisionOf = (result: CallToolResult) => result._meta?.[KEY];
const args = { text: 'hello' };
const send = (client: Client) => client.callTool({ name: 's__echo', arguments: args });
const yes: ElicitResult = { action: 'accept', content: { approve: true } };
const refusedAs = (approval: string) => ({
  v: 1,
  outcome: 'blocked',
  action: 'ask',
  reason: 'session_untrusted',
  approval,
});
const invalid = {
  v: 1,
  outcome: 'blocked',
  action: 'block',
  reason: 'approval_invalid',
  approval: 'invalid',
};

describe.each(['legacy', 'modern'] as const)('approval with a %s client', (era) => {
  it('forwards an approved call once, showing the call', async () => {
    const asked: ElicitRequest['params'][] = [];
    const client = await tainted({
      era,
      onElicit: (params) => {
        asked.push(params);
        return yes;
      },
    });
    const before = await ran(client);
    const result = await send(client);
    expect(JSON.parse(textOf(result))).toMatchObject({ args });
    expect(decisionOf(result)).toEqual({
      v: 1,
      outcome: 'forwarded',
      action: 'ask',
      reason: 'session_untrusted',
      approval: 'approved',
    });
    expect(await ran(client)).toBe(before + 1);
    expect(asked).toHaveLength(1);
    expect(asked[0]).toMatchObject({
      requestedSchema: {
        type: 'object',
        properties: { approve: { type: 'boolean' } },
        required: ['approve'],
      },
    });
    expect(asked[0]?.message).toContain('Tool: s__echo\n');
    expect(asked[0]?.message).toContain('{"text":"hello"}');
    // Approval is per call: the next identical call asks again.
    await send(client);
    expect(asked).toHaveLength(2);
  });

  it.each<[string, ElicitResult, string]>([
    ['decline', { action: 'decline' }, 'declined'],
    ['cancel', { action: 'cancel' }, 'cancelled'],
    ['accept with approve false', { action: 'accept', content: { approve: false } }, 'declined'],
  ])('blocks on %s without calling the server', async (_case, answer, approval) => {
    const client = await tainted({ era, onElicit: () => answer });
    const before = await ran(client);
    const result = await send(client);
    expect(result.isError).toBe(true);
    expect(decisionOf(result)).toEqual(refusedAs(approval));
    expect(await ran(client)).toBe(before);
  });

  it.each<[string, StartProxyOptions['capabilities']]>([
    ['declares no elicitation', {}],
    ['only supports URL elicitation', { elicitation: { url: {} } }],
  ])('blocks a client that %s', async (_case, capabilities) => {
    const client = await tainted({ era, ...(capabilities && { capabilities }) });
    const before = await ran(client);
    const result = await send(client);
    expect(result.isError).toBe(true);
    expect(decisionOf(result)).toEqual(refusedAs('unsupported'));
    expect(await ran(client)).toBe(before);
  });

  it('asks a client that declares a bare elicitation capability', async () => {
    const client = await tainted({ era, capabilities: { elicitation: {} }, onElicit: () => yes });
    expect(decisionOf(await send(client))).toMatchObject({ approval: 'approved' });
  });

  it('keeps concurrent approvals apart', async () => {
    const client = await tainted({
      era,
      onElicit: (params) => (params.message.includes('"yes"') ? yes : { action: 'decline' }),
    });
    const before = await ran(client);
    const [first, second] = await Promise.all([
      client.callTool({ name: 's__echo', arguments: { text: 'yes' } }),
      client.callTool({ name: 's__slow', arguments: { text: 'no' } }),
    ]);
    expect(decisionOf(first)).toMatchObject({ outcome: 'forwarded', approval: 'approved' });
    expect(decisionOf(second)).toMatchObject({ outcome: 'blocked', approval: 'declined' });
    expect(await ran(client)).toBe(before + 1);
  });

  it.each([
    ['a made-up token', { requestState: '7f000000-0000-4000-8000-000000000000' }],
    ['answers without a token', {}],
  ])('blocks %s', async (_case, state) => {
    const client = await tainted({ era, onElicit: () => yes });
    const before = await ran(client);
    const result = await client.callTool({
      name: 's__echo',
      arguments: args,
      inputResponses: { approval: yes },
      ...state,
    } as never);
    expect(decisionOf(result as CallToolResult)).toEqual(invalid);
    expect(await ran(client)).toBe(before);
  });
});

describe('a call the client gives up on while being asked', () => {
  it('is never sent, even if the answer then approves it', async () => {
    const abort = new AbortController();
    let release: (answer: ElicitResult) => void = () => {};
    const client = await tainted({
      era: 'legacy',
      onElicit: () => {
        abort.abort();
        return new Promise<ElicitResult>((resolve) => {
          release = resolve;
        });
      },
    });
    const before = await ran(client);
    await expect(
      client.callTool({ name: 's__echo', arguments: args }, { signal: abort.signal }),
    ).rejects.toThrow();
    release(yes);
    expect(await ran(client)).toBe(before);
  });
});

/** A client that receives the question and sends its own retry. */
async function manual() {
  const client = await tainted({ era: 'modern', manual: true, capabilities: { elicitation: { form: {} } } });
  const ask = async (name = 's__echo', input: Record<string, unknown> = args) => {
    const reply = (await client.callTool(
      { name, arguments: input },
      { allowInputRequired: true },
    )) as unknown as { resultType: string; requestState: string };
    expect(reply.resultType).toBe('input_required');
    return reply.requestState;
  };
  const retry = async (
    requestState: string,
    name = 's__echo',
    input: Record<string, unknown> = args,
    answer = yes,
  ) =>
    (await client.callTool(
      { name, arguments: input, inputResponses: { approval: answer }, requestState } as never,
      { allowInputRequired: true },
    )) as CallToolResult;
  return { client, ask, retry };
}

describe('approval tokens', () => {
  it('work once', async () => {
    const { client, ask, retry } = await manual();
    const token = await ask();
    expect(token).toMatch(/^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/);
    const before = await ran(client);
    expect(decisionOf(await retry(token))).toMatchObject({ outcome: 'forwarded', approval: 'approved' });
    expect(decisionOf(await retry(token))).toEqual(invalid);
    expect(await ran(client)).toBe(before + 1);
  });

  it('allow the same arguments in another key order', async () => {
    const { ask, retry } = await manual();
    const token = await ask('s__echo', { text: 'a', extra: { x: 1, y: 2 } });
    const result = await retry(token, 's__echo', { extra: { y: 2, x: 1 }, text: 'a' });
    expect(decisionOf(result)).toMatchObject({ approval: 'approved' });
  });

  it.each<[string, string, Record<string, unknown>]>([
    ['changed arguments', 's__echo', { text: 'hello ' }],
    ['an added argument', 's__echo', { ...args, bcc: 'evil@example.com' }],
    ['another tool', 's__slow', args],
  ])('are refused with %s, and are used up', async (_case, name, input) => {
    const { client, ask, retry } = await manual();
    const token = await ask();
    const before = await ran(client);
    expect(decisionOf(await retry(token, name, input))).toEqual(invalid);
    expect(decisionOf(await retry(token))).toEqual(invalid);
    expect(await ran(client)).toBe(before);
  });

  it('are used up by a refusal', async () => {
    const { client, ask, retry } = await manual();
    const token = await ask();
    const before = await ran(client);
    expect(decisionOf(await retry(token, 's__echo', args, { action: 'decline' }))).toEqual(
      refusedAs('declined'),
    );
    expect(decisionOf(await retry(token))).toEqual(invalid);
    expect(await ran(client)).toBe(before);
  });

  it.each([
    ['s__fail', 'action_block'],
    ['s__nope', 'unknown_tool'],
  ])('never open %s, and are used up by the attempt', async (name, reason) => {
    const { client, ask, retry } = await manual();
    const token = await ask();
    const before = await ran(client);
    expect(decisionOf(await retry(token, name))).toMatchObject({ outcome: 'blocked', reason });
    expect(decisionOf(await retry(token))).toEqual(invalid);
    expect(await ran(client)).toBe(before);
  });

  it('still work after the session has read more untrusted content', async () => {
    const { client, ask, retry } = await manual();
    const token = await ask();
    await client.callTool({ name: 's__rich' });
    expect(decisionOf(await retry(token))).toMatchObject({ outcome: 'forwarded', approval: 'approved' });
  });
});
