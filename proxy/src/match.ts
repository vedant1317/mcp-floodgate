/** Argument matching for `argument` mode (PLAN.md 5.1). No I/O and no MCP code. */

/** Zero-width, bidi and other characters that do not show on screen. */
const HIDDEN = /[\p{Default_Ignorable_Code_Point}\p{Bidi_Control}]/gu;
const SPACES = /[\s\u0085]+/g;
const TOKEN_BREAK = /[ ,;<>"'()[\]{}]+/;
const TOKEN_MARKER = /[0-9@./:_-]/;
const OUTER_PUNCTUATION = /^\p{P}+|\p{P}+$/gu;
const WORD_BEFORE = /[\p{L}\p{N}]$/u;
const WORD_AFTER = /^[\p{L}\p{N}]/u;
const PLAIN_NAME = /^[A-Za-z_][A-Za-z0-9_-]{0,63}$/;
/** More values than this are not searched for; the call is asked about instead. */
const MAX_CANDIDATES = 5000;

/** A doubled apostrophe, or a backslash escape as written by JSON, YAML or Python. */
const ESCAPE = /''|\\(?:x[0-9a-fA-F]{2}|u[0-9a-fA-F]{4}|U[0-9a-fA-F]{8}|\r?\n[ \t]*|[\s\S])/g;
/** What the single character after a backslash stands for. */
const ESCAPED: Readonly<Record<string, string>> = {
  '0': '\0',
  a: '\x07',
  b: '\b',
  t: '\t',
  '\t': '\t',
  n: '\n',
  v: '\v',
  f: '\f',
  r: '\r',
  e: '\x1b',
  ' ': ' ',
  '"': '"',
  "'": "'",
  '/': '/',
  '\\': '\\',
  N: '\x85',
  _: '\xa0',
  L: '\u2028',
  P: '\u2029',
};
/** Enough for JSON inside JSON. Text escaped more often than this may not be found. */
const ESCAPE_LAYERS = 2;

function unescapeOne(found: string): string {
  if (found === "''") return "'";
  const kind = found.charAt(1);
  // A backslash at the end of a line joins it to the next one.
  if (kind === '\r' || kind === '\n') return '';
  if (found.length === 2) return ESCAPED[kind] ?? found;
  const code = Number.parseInt(found.slice(2), 16);
  return code <= 0x10ffff ? String.fromCodePoint(code) : found;
}

/**
 * The text with its escapes undone, one entry per layer that changes something. These are searched
 * as well as the original, never instead of it, so they can only add matches. No format is parsed,
 * and anything that is not a complete escape stays as it is.
 */
export function unescapedForms(text: string): string[] {
  const forms: string[] = [];
  let current = text;
  for (let layer = 0; layer < ESCAPE_LAYERS; layer += 1) {
    const next = current.replace(ESCAPE, unescapeOne);
    if (next === current) break;
    forms.push(next);
    current = next;
  }
  return forms;
}

export function normalise(text: string): string {
  return (
    text
      .normalize('NFKC')
      .replace(HIDDEN, '')
      .normalize('NFC')
      .toLowerCase()
      // Lower-casing depends on the position of a Greek sigma, which would break matching.
      .replaceAll('ς', 'σ')
      .replace(SPACES, ' ')
      .trim()
  );
}

export interface Leaf {
  /** A string, or a number written as text. Object keys are reported with `isKey`. */
  text: string;
  path: string;
  isString: boolean;
  isKey: boolean;
}

/** Every string, number and object key inside a value. Iterative, so depth cannot overflow. */
export function* leaves(value: unknown, root = ''): Generator<Leaf> {
  const stack: { value: unknown; path: string; isKey: boolean }[] = [{ value, path: root, isKey: false }];
  for (let next = stack.pop(); next; next = stack.pop()) {
    const { value: current, path, isKey } = next;
    if (typeof current === 'string' || typeof current === 'number') {
      yield { text: String(current), path, isString: typeof current === 'string', isKey };
      continue;
    }
    if (typeof current !== 'object' || current === null) continue;
    // Pushed in reverse so that values come out in their own order.
    if (Array.isArray(current)) {
      for (let index = current.length - 1; index >= 0; index -= 1) {
        stack.push({ value: current[index], path: extend(path, `[${index}]`), isKey: false });
      }
      continue;
    }
    for (const [key, child] of Object.entries(current).reverse()) {
      // A key that is not a plain name may itself be a value, so paths do not repeat it.
      const at = extend(path, `.${PLAIN_NAME.test(key) ? key : '*'}`);
      stack.push({ value: child, path: at, isKey: false }, { value: key, path: at, isKey: true });
    }
  }
}

/** Paths are only for messages and logs, so very deep ones are cut. */
function extend(path: string, step: string): string {
  return path.length < 200 ? `${path}${step}` : path;
}

/** The whole value, plus any part of it that looks like an address, number or identifier. */
function candidatesOf({ text, isString, isKey }: Leaf): string[] {
  const whole = normalise(text);
  if (!isString) return [whole];
  const tokens = whole
    .split(TOKEN_BREAK)
    // Also without surrounding punctuation, so "write to a@b.example." still matches.
    .flatMap((token) => [token, token.replace(OUTER_PUNCTUATION, '')])
    .filter((token) => token.length >= 6 && TOKEN_MARKER.test(token));
  // Keys are field names more often than data, so only their address-like parts count.
  return isKey ? tokens : [whole, ...tokens];
}

/** Whether the candidate occurs with no letter or digit directly on either side. */
function occurs(entry: string, candidate: string): boolean {
  for (let at = entry.indexOf(candidate); at !== -1; at = entry.indexOf(candidate, at + 1)) {
    const end = at + candidate.length;
    // Two units, so that a character outside the basic plane is seen whole.
    if (
      !WORD_BEFORE.test(entry.slice(Math.max(0, at - 2), at)) &&
      !WORD_AFTER.test(entry.slice(end, end + 2))
    ) {
      return true;
    }
  }
  return false;
}

export interface ArgumentMatches {
  /** Paths of the arguments holding a value seen in an untrusted result. */
  matched: string[];
  /** There were too many values to check. */
  tooMany: boolean;
}

export function matchArguments(
  corpus: readonly string[],
  args: Readonly<Record<string, unknown>>,
  protect?: readonly string[],
): ArgumentMatches {
  const matched = new Set<string>();
  const found = new Map<string, boolean>();
  for (const [name, value] of Object.entries(args)) {
    if (protect && !protect.includes(name)) continue;
    for (const leaf of leaves(value, PLAIN_NAME.test(name) ? name : '*')) {
      if (matched.has(leaf.path)) continue;
      for (const candidate of candidatesOf(leaf)) {
        if (candidate === '') continue;
        let seen = found.get(candidate);
        if (seen === undefined) {
          if (found.size >= MAX_CANDIDATES) return { matched: [...matched], tooMany: true };
          seen = corpus.some((entry) => occurs(entry, candidate));
          found.set(candidate, seen);
        }
        if (seen) {
          matched.add(leaf.path);
          break;
        }
      }
    }
  }
  return { matched: [...matched], tooMany: false };
}
