/** What the proxy remembers about a session. It only ever becomes less trusted. */
import { leaves, normalise, unescapedForms } from './match.ts';
import type { SessionState } from './types.ts';

/** Normalised characters of untrusted text kept for matching. */
export const CORPUS_LIMIT = 5_000_000;

export function initialSession(): SessionState {
  return { untrusted: false, corpus: [], overflow: false };
}

type Fields = Record<string, unknown>;

const isObject = (value: unknown): value is Fields =>
  typeof value === 'object' && value !== null && !Array.isArray(value);

/**
 * A result without the base64 in its content blocks. Only those positions are dropped: a field
 * called `data` anywhere else, such as in structured content, is ordinary text.
 */
function withoutBase64(result: unknown): unknown {
  if (!isObject(result) || !Array.isArray(result.content)) return result;
  const content = result.content.map((block: unknown) => {
    if (!isObject(block)) return block;
    const { type, ...fields } = block;
    if (type === 'image' || type === 'audio') delete fields.data;
    if (type === 'resource' && isObject(fields.resource)) {
      const { blob: _base64, ...resource } = fields.resource;
      fields.resource = resource;
    }
    return fields;
  });
  return { ...result, content };
}

/** The strings and numbers of a result as one corpus entry, or `null` when they do not fit. */
function corpusEntry(result: unknown, room: number): string | null {
  const values: string[] = [];
  let used = 0;
  const add = (text: string): boolean => {
    if (text.length > CORPUS_LIMIT) return false;
    // The escaped forms are values of their own, so nothing matches across two of them.
    for (const form of [text, ...unescapedForms(text)]) {
      const value = normalise(form);
      used += value.length;
      if (used > room) return false;
      if (value !== '') values.push(value);
    }
    return true;
  };
  const view = withoutBase64(result);
  const structured = isObject(view) ? view.structuredContent : undefined;
  for (const leaf of leaves(view)) {
    if (!leaf.isKey && !add(leaf.text)) return null;
  }
  // Keys of structured content can be data, such as a map from address to amount.
  for (const leaf of leaves(structured)) {
    if (leaf.isKey && !add(leaf.text)) return null;
  }
  // Normalised values hold no line breaks, so nothing can match across two of them.
  return values.join('\n');
}

/** Returns the state after an untrusted result. */
export function recordUntrusted(session: SessionState, result: unknown): SessionState {
  const overflowed = { untrusted: true, corpus: session.corpus, overflow: true };
  if (session.overflow) return overflowed;
  const stored = session.corpus.reduce((total, entry) => total + entry.length, 0);
  let entry: string | null;
  try {
    entry = corpusEntry(result, CORPUS_LIMIT - stored);
  } catch {
    // Text that cannot be processed cannot be matched, so every later risky call must ask.
    return overflowed;
  }
  if (entry === null) return overflowed;
  const corpus = entry === '' ? session.corpus : [...session.corpus, entry];
  return { untrusted: true, corpus, overflow: false };
}
