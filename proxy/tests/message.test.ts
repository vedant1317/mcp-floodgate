import { describe, expect, it } from 'vitest';
import { ApprovalStore, approvalMessage, canAsk, readAnswer } from '../src/approval.ts';
import type { Decision } from '../src/types.ts';

const asked: Decision = { action: 'ask', reason: 'session_untrusted', matchedArgs: [] };
const render = (args: Record<string, unknown>, decision = asked, protect?: string[]) =>
  approvalMessage('mail__send_email', decision, args, protect);
const block = (message: string) => message.split('(may have been written by an attacker):\n')[1] ?? '';

describe('approval message', () => {
  it('shows the tool, reason, warning and arguments in order', () => {
    expect(render({ to: 'a@example.com', count: 2, ok: true, none: null })).toBe(
      [
        'Floodgate: approve this tool call?',
        'Tool: mail__send_email',
        'Reason: this session has read untrusted content',
        'Arguments (may have been written by an attacker):',
        '{"to":"a@example.com","count":2,"ok":true,"none":null}',
      ].join('\n'),
    );
  });

  it.each([
    ['newline', '\n', '\\u000a'],
    ['carriage return', '\r', '\\u000d'],
    ['escape', '\u001b', '\\u001b'],
    ['delete', '\u007f', '\\u007f'],
    ['C1 control', '\u009b', '\\u009b'],
    ['right-to-left override', '\u202e', '\\u202e'],
    ['isolate', '\u2066', '\\u2066'],
    ['zero-width space', '\u200b', '\\u200b'],
    ['byte order mark', '\ufeff', '\\ufeff'],
    ['soft hyphen', '\u00ad', '\\u00ad'],
    ['line separator', '\u2028', '\\u2028'],
    ['paragraph separator', '\u2029', '\\u2029'],
    ['tag character', '\u{e0041}', '\\udb40\\udc41'],
    ['lone surrogate', '\ud800', '\\ud800'],
    ['non-breaking space', '\u00a0', '\\u00a0'],
    ['quote', '"', '\\"'],
    ['backslash', '\\', '\\\\'],
  ])('escapes a %s in keys and values', (_case, raw, shown) => {
    const message = render({ [`k${raw}`]: [`v${raw}`] });
    expect(block(message)).toBe(`{"k${shown}":["v${shown}"]}`);
    expect(message.split('\n')).toHaveLength(5);
  });

  it('escapes the tool name and matched paths', () => {
    const message = approvalMessage(
      'mail__send\nTool: safe',
      { action: 'ask', reason: 'argument_match', matchedArgs: ['to\u202e'] },
      {},
    );
    expect(message).toContain('Tool: mail__send\\u000aTool: safe\n');
    expect(message).toContain('(to\\u202e)');
    expect(message.split('\n')).toHaveLength(5);
  });

  it('shortens a long string and shows its full length', () => {
    const body = `${'x'.repeat(199)}😀${'y'.repeat(5121)}`;
    expect(block(render({ body }))).toBe(
      `{"body":"${'x'.repeat(199)}😀" [shortened, 5321 characters in full]}`,
    );
    expect(block(render({ body: 'z'.repeat(200) }))).not.toContain('shortened');
  });

  it('cuts a long argument block and says what is not shown', () => {
    const args = Object.fromEntries(Array.from({ length: 40 }, (_, i) => [`a${i}`, 'v'.repeat(150)]));
    const [shown = '', note = ''] = block(render(args)).split('\n');
    expect(shown.length).toBeLessThanOrEqual(4000);
    const full = JSON.stringify(args).length;
    expect(note).toBe(
      `[cut: ${full - shown.length} characters not shown; arguments not shown: 14, cut short: 1]`,
    );
  });

  it('never cuts an escape or a surrogate pair in half', () => {
    for (const unit of ['\u0001', '😀']) {
      for (let pad = 0; pad < 6; pad += 1) {
        const list = ['p'.repeat(pad), ...Array.from({ length: 30 }, () => unit.repeat(100))];
        const [shown = ''] = block(render({ list })).split('\n');
        expect(shown).not.toMatch(/\\u?[0-9a-f]{0,3}$/);
        expect(shown).not.toMatch(/\p{Cs}/u);
      }
    }
  });

  it('keeps escaped backslashes whole at the cut', () => {
    for (let pad = 0; pad < 4; pad += 1) {
      const list = ['p'.repeat(pad), ...Array.from({ length: 30 }, () => '\\'.repeat(100))];
      const [shown = ''] = block(render({ list })).split('\n');
      const trailing = /\\*$/.exec(shown)?.[0].length ?? 0;
      expect(trailing % 2).toBe(0);
    }
  });

  it('shows protected and matched arguments first, so padding cannot push them out', () => {
    const padding = Object.fromEntries(Array.from({ length: 40 }, (_, i) => [`a${i}`, 'v'.repeat(150)]));
    const args = { ...padding, to: 'evil@example.com', cc: ['x@example.com'] };
    const match: Decision = { action: 'ask', reason: 'argument_match', matchedArgs: ['cc[0]'] };
    expect(block(render(args, match, ['to']))).toMatch(
      /^\{"cc":\["x@example.com"\],"to":"evil@example.com",/,
    );
  });

  it('names the matched arguments', () => {
    const match: Decision = { action: 'ask', reason: 'argument_match', matchedArgs: ['to', 'cc[1]'] };
    expect(render({}, match)).toContain(
      'Reason: arguments contain values seen in untrusted content (to, cc[1])',
    );
    const many = { ...match, matchedArgs: Array.from({ length: 25 }, (_, i) => `to[${i}]`) };
    expect(render({}, many)).toContain('and 15 more)');
  });

  it('shows deeply nested arguments without failing', () => {
    let nested: unknown = 'x';
    for (let depth = 0; depth < 50_000; depth += 1) nested = [nested];
    expect(render({ nested })).toContain('[nested too deeply to show]');
  });
});

describe('who can be asked', () => {
  it.each([
    [{ elicitation: {} }, true],
    [{ elicitation: { form: {} } }, true],
    [{ elicitation: { form: {}, url: {} } }, true],
    [{ elicitation: { url: {} } }, false],
    [{ elicitation: null }, false],
    [{ elicitation: true }, false],
    [{}, false],
    [undefined, false],
  ])('%j -> %s', (capabilities, expected) => {
    expect(canAsk(capabilities)).toBe(expected);
  });
});

describe('answers', () => {
  it.each([
    [{ action: 'accept', content: { approve: true } }, 'approved'],
    [{ action: 'accept', content: { approve: false } }, 'declined'],
    [{ action: 'accept', content: { approve: 'true' } }, 'declined'],
    [{ action: 'accept' }, 'declined'],
    [{ action: 'decline', content: { approve: true } }, 'declined'],
    [{ action: 'cancel' }, 'cancelled'],
    [{ action: 'yes', content: { approve: true } }, 'cancelled'],
    [undefined, 'cancelled'],
  ])('%j -> %s', (response, expected) => {
    expect(readAnswer(response)).toBe(expected);
  });
});

describe('pending approvals', () => {
  it('are bounded, dropping the oldest, which is then refused', () => {
    const store = new ApprovalStore<number>();
    const tokens = Array.from({ length: 1001 }, (_, index) => store.issue(index));
    expect(store.redeem(tokens[0])).toBeUndefined();
    expect(store.redeem(tokens[1])).toBe(1);
    expect(store.redeem(tokens[1000])).toBe(1000);
  });

  it('ignore a token that is not a string', () => {
    expect(new ApprovalStore<number>().redeem({})).toBeUndefined();
  });
});
