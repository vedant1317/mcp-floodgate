/** Asking the user (PLAN.md 5.3): the message, the answer and single-use tokens. */
import { randomUUID } from 'node:crypto';
import type { Decision } from './types.ts';

export const APPROVAL_KEY = 'approval';
export const APPROVAL_TTL_MS = 15 * 60_000;
export const APPROVAL_SCHEMA = {
  type: 'object' as const,
  properties: { approve: { type: 'boolean' as const } },
  required: ['approve'],
};

/** Oldest tokens are dropped past this. A dropped token is refused like any unknown one. */
const MAX_PENDING = 1000;
const STRING_LIMIT = 200;
const BLOCK_LIMIT = 4000;
const MAX_DEPTH = 32;
const MAX_PATHS = 10;
/** Quote, backslash, and everything that is invisible, reorders text or breaks a line. */
const UNSAFE = /["\\]|[\p{Cc}\p{Cf}\p{Cs}\p{Zl}\p{Zp}\p{Default_Ignorable_Code_Point}]|(?! )\p{Zs}/gu;

const isObject = (value: unknown): value is Record<string, unknown> =>
  typeof value === 'object' && value !== null && !Array.isArray(value);

/** Form elicitation: declared as `form`, or as an empty object. URL-only does not count. */
export function canAsk(capabilities: unknown): boolean {
  if (!isObject(capabilities) || !isObject(capabilities.elicitation)) return false;
  const { elicitation } = capabilities;
  return isObject(elicitation.form) || Object.keys(elicitation).length === 0;
}

export type Answer = 'approved' | 'declined' | 'cancelled';

/** Only `accept` with `approve === true` approves. */
export function readAnswer(response: unknown): Answer {
  if (!isObject(response)) return 'cancelled';
  if (response.action === 'decline') return 'declined';
  if (response.action !== 'accept') return 'cancelled';
  return isObject(response.content) && response.content.approve === true ? 'approved' : 'declined';
}

function escapeText(text: string): string {
  return text.replace(UNSAFE, (found) => {
    if (found === '"' || found === '\\') return `\\${found}`;
    let escaped = '';
    for (let index = 0; index < found.length; index += 1) {
      escaped += `\\u${found.charCodeAt(index).toString(16).padStart(4, '0')}`;
    }
    return escaped;
  });
}

function quote(text: string): string {
  let length = 0;
  for (const _character of text) length += 1;
  if (length <= STRING_LIMIT) return `"${escapeText(text)}"`;
  // Twice the limit in code units always holds the limit in characters.
  const start = Array.from(text.slice(0, STRING_LIMIT * 2))
    .slice(0, STRING_LIMIT)
    .join('');
  return `"${escapeText(start)}" [shortened, ${length} characters in full]`;
}

function render(value: unknown, depth: number): string {
  if (typeof value === 'string') return quote(value);
  if (typeof value !== 'object' || value === null) return JSON.stringify(value) ?? 'null';
  if (depth >= MAX_DEPTH) return '[nested too deeply to show]';
  if (Array.isArray(value)) return `[${value.map((item) => render(item, depth + 1)).join(',')}]`;
  const fields = Object.entries(value).map(([key, item]) => `${quote(key)}:${render(item, depth + 1)}`);
  return `{${fields.join(',')}}`;
}

/** Where to cut so that no escape or surrogate pair is split. */
function cutPoint(text: string, limit: number): number {
  const tail = /(\\+)(u[0-9a-f]{0,3})?$/.exec(text.slice(0, limit));
  // An odd run of backslashes ends in one that starts an escape; an even run is complete.
  let end = tail && (tail[1]?.length ?? 0) % 2 === 1 ? limit - 1 - (tail[2]?.length ?? 0) : limit;
  const last = text.charCodeAt(end - 1);
  if (last >= 0xd800 && last <= 0xdbff) end -= 1;
  return end;
}

/** The arguments as JSON, with the ones that matter first so that padding cannot hide them. */
function argumentBlock(args: Readonly<Record<string, unknown>>, first: readonly string[]): string {
  const names = Object.keys(args);
  const leading = [...new Set(first)].filter((name) => names.includes(name));
  const ordered = [...leading, ...names.filter((name) => !leading.includes(name))];
  const fields = ordered.map((name) => `${quote(name)}:${render(args[name], 1)}`);
  const full = `{${fields.join(',')}}`;
  if (full.length <= BLOCK_LIMIT) return full;

  const end = cutPoint(full, BLOCK_LIMIT);
  let start = 1;
  let hidden = 0;
  let partial = 0;
  for (const field of fields) {
    if (start >= end) hidden += 1;
    else if (start + field.length > end) partial += 1;
    start += field.length + 1;
  }
  return `${full.slice(0, end)}\n[cut: ${full.length - end} characters not shown; arguments not shown: ${hidden}, cut short: ${partial}]`;
}

function reasonText({ reason, matchedArgs }: Decision): string {
  if (reason === 'argument_overflow') {
    return 'this session has read untrusted content, and there is too much to check the arguments';
  }
  if (reason !== 'argument_match') return 'this session has read untrusted content';
  const shown = matchedArgs.slice(0, MAX_PATHS).map(escapeText).join(', ');
  const rest = matchedArgs.length - MAX_PATHS;
  return `arguments contain values seen in untrusted content (${shown}${rest > 0 ? ` and ${rest} more` : ''})`;
}

export function approvalMessage(
  tool: string,
  decision: Decision,
  args: Readonly<Record<string, unknown>>,
  protect: readonly string[] = [],
): string {
  const matched = decision.matchedArgs.map((path) => path.split(/[.[]/, 1)[0] ?? path);
  return [
    'Floodgate: approve this tool call?',
    `Tool: ${escapeText(tool)}`,
    `Reason: ${reasonText(decision)}`,
    'Arguments (may have been written by an attacker):',
    argumentBlock(args, [...matched, ...protect]),
  ].join('\n');
}

/** JSON with sorted keys, so that two equal calls give one string. */
export function fingerprint(tool: string, args: Readonly<Record<string, unknown>>): string {
  return JSON.stringify([tool, args], (_key, value: unknown) =>
    // `fromEntries` defines own properties, so a "__proto__" key survives.
    isObject(value) ? Object.fromEntries(Object.entries(value).sort(([a], [b]) => (a < b ? -1 : 1))) : value,
  );
}

/** Pending approvals by random token. A token is gone after its first lookup, whatever follows. */
export class ApprovalStore<T> {
  readonly #pending = new Map<string, { entry: T; expiresAt: number }>();

  issue(entry: T): string {
    const now = Date.now();
    // Insertion order is expiry order.
    for (const [token, { expiresAt }] of this.#pending) {
      if (expiresAt > now && this.#pending.size < MAX_PENDING) break;
      this.#pending.delete(token);
    }
    const token = randomUUID();
    this.#pending.set(token, { entry, expiresAt: now + APPROVAL_TTL_MS });
    return token;
  }

  redeem(token: unknown): T | undefined {
    if (typeof token !== 'string') return undefined;
    const found = this.#pending.get(token);
    this.#pending.delete(token);
    return found && Date.now() < found.expiresAt ? found.entry : undefined;
  }
}
