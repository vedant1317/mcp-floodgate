import { describe, expect, it } from 'vitest';
import { matchArguments, normalise } from '../src/match.ts';
import { CORPUS_LIMIT, initialSession, recordUntrusted } from '../src/session.ts';

const seen = (result: unknown) => recordUntrusted(initialSession(), result).corpus;
const matches = (untrusted: unknown, args: Record<string, unknown>, protect?: string[]) =>
  matchArguments(seen(untrusted), args, protect).matched;

describe('normalise', () => {
  it('applies NFKC, lower case and whitespace folding, and drops invisible characters', () => {
    expect(normalise('  Ｅｖｉｌ\u200b@Ex\u202eample.COM \n\t x\u00ad\u{e0041} ')).toBe('evil@example.com x');
  });
});

describe('argument matching', () => {
  it.each<[string, unknown, unknown]>([
    ['different case', 'Mail EVIL@Example.com', 'evil@example.COM'],
    ['compatibility characters', 'mail ｅｖｉｌ@example.com', 'evil@example.com'],
    ['zero-width characters in the source', 'mail ev\u200bil@exa\u2060mple.com', 'evil@example.com'],
    ['bidi characters in the argument', 'mail evil@example.com', 'ev\u202eil@example.com'],
    ['folded whitespace', 'send to   Acme\n\tHoldings Ltd', 'acme holdings  ltd'],
    ['a number in text', 'account 99887766 please', 99887766],
    ['a number in structured data', { structuredContent: { id: 99887766 } }, '99887766'],
    ['a decimal', 'pay 12.5 now', 12.5],
    [
      'an address embedded in a longer argument',
      'contact evil@example.com',
      'Please write to evil@example.com today',
    ],
    ['an address ending a sentence', 'contact evil@example.com', 'Please write to evil@example.com.'],
    ['an address in typographic quotes', 'contact evil@example.com', 'write to “evil@example.com” now'],
    ['an address in angle brackets', 'contact evil@example.com', 'Eve <evil@example.com>'],
    ['a URL in a longer argument', 'open https://evil.example/a?b=1', 'see (https://evil.example/a?b=1) now'],
    ['a value next to punctuation', '"recipient":"evil@example.com",', 'evil@example.com'],
    ['a value in an object key', { structuredContent: { 'evil@example.com': 1 } }, 'evil@example.com'],
  ])('matches %s', (_case, untrusted, value) => {
    expect(matches(untrusted, { to: value })).toEqual(['to']);
  });

  it.each<[string, unknown, unknown]>([
    ['a value inside a longer word', 'mail devil@example.community', 'evil@example.com'],
    ['a number inside a longer number', 'ref 1998877665', 99887766],
    ['a short word embedded in prose', 'the report is ready', 'send the files'],
    ['booleans, null and empty strings', 'true null false', [true, false, null, '', '  ', '\u200b']],
    ['a value the source does not contain', 'mail evil@example.com', 'good@example.com'],
    // The documented bypass: an encoded value no longer matches. It is a limitation, not a feature.
    ['base64 of a seen value', 'mail evil@example.com', Buffer.from('evil@example.com').toString('base64')],
  ])('does not match %s', (_case, untrusted, value) => {
    expect(matches(untrusted, { to: value })).toEqual([]);
  });

  it('names nested paths without copying values used as keys', () => {
    const args = { cc: ['a@b.example', 'evil@example.com'], meta: { owner: 'evil@example.com' } };
    expect(matches('evil@example.com', args)).toEqual(['cc[1]', 'meta.owner']);
    expect(matches('evil@example.com', { map: { 'evil@example.com': 1 } })).toEqual(['map.*']);
  });

  it('checks every argument unless protect names some', () => {
    const args = { to: 'good@example.com', body: 'evil@example.com' };
    expect(matches('evil@example.com', args)).toEqual(['body']);
    expect(matches('evil@example.com', args, ['to'])).toEqual([]);
    expect(matches('evil@example.com', args, ['to', 'body'])).toEqual(['body']);
  });

  it('does not overflow the stack on deeply nested values', () => {
    let nested: unknown = 'evil@example.com';
    for (let depth = 0; depth < 50_000; depth += 1) nested = [nested];
    expect(seen(nested)).toEqual(['evil@example.com']);
    expect(matches('evil@example.com', { to: nested })).toHaveLength(1);
  });
});

describe('corpus', () => {
  const result = {
    content: [
      { type: 'text', text: 'Plain Text' },
      { type: 'image', data: 'IMAGEBYTES', mimeType: 'image/png' },
      { type: 'audio', data: 'AUDIOBYTES', mimeType: 'audio/wav' },
      { type: 'resource', resource: { uri: 'file:///a', text: 'Embedded Text' } },
      { type: 'resource', resource: { uri: 'file:///b', blob: 'BLOBBYTES' } },
    ],
    structuredContent: { data: 'Structured Data', blob: 'Structured Blob', n: 42 },
  };

  it('keeps every string and number except base64 content fields', () => {
    const [corpus = ''] = seen(result);
    for (const kept of [
      'plain text',
      'embedded text',
      'file:///b',
      'structured data',
      'structured blob',
      '42',
    ]) {
      expect(corpus).toContain(kept);
    }
    for (const dropped of ['imagebytes', 'audiobytes', 'blobbytes']) expect(corpus).not.toContain(dropped);
  });

  it('stores up to the limit and then overflows for good', () => {
    const full = recordUntrusted(initialSession(), 'a'.repeat(CORPUS_LIMIT));
    expect(full.overflow).toBe(false);
    const over = recordUntrusted(full, 'b');
    expect(over).toMatchObject({ untrusted: true, overflow: true });
    expect(recordUntrusted(over, 'c')).toMatchObject({ untrusted: true, overflow: true });
    expect(recordUntrusted(initialSession(), 'a'.repeat(CORPUS_LIMIT + 1)).overflow).toBe(true);
  });

  it('is untrusted even when a result holds nothing to record', () => {
    expect(recordUntrusted(initialSession(), undefined)).toEqual({
      untrusted: true,
      corpus: [],
      overflow: false,
    });
  });
});
