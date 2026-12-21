/** Loads and validates the policy file (PLAN.md 5.2). Error messages never contain values. */
import { readFileSync } from 'node:fs';
import { dirname, resolve } from 'node:path';
import { isAlias, isMap, isScalar, isSeq, LineCounter, parseDocument } from 'yaml';
import { z } from 'zod';
import type { Policy, ServerPolicy, ToolPolicy } from './types.ts';

/** An invalid policy. The message names the bad path. */
export class PolicyError extends Error {
  override name = 'PolicyError';
}

type Path = readonly (string | number)[];

function fail(path: Path, message: string): never {
  throw new PolicyError(`${path.length > 0 ? path.join('.') : '(document)'}: ${message}`);
}

const toolSchema = z.strictObject({
  labels: z.array(z.enum(['untrusted', 'risky'])).optional(),
  protect: z.array(z.string().min(1)).min(1).optional(),
  action: z.enum(['allow', 'block']).optional(),
});

const stringMap = z.record(z.string(), z.string());

const serverSchema = z
  .strictObject({
    command: z.array(z.string()).min(1).optional(),
    cwd: z.string().min(1).optional(),
    env: stringMap.optional(),
    url: z.string().optional(),
    headers: stringMap.optional(),
    tools: z.record(z.string(), toolSchema).optional(),
  })
  .superRefine((server, context) => {
    const issue = (message: string, path: string[] = []) =>
      context.addIssue({ code: 'custom', message, path });
    if ((server.command === undefined) === (server.url === undefined)) {
      issue('needs exactly one of "command" and "url"');
      return;
    }
    if (server.url === undefined) {
      if (server.headers !== undefined) issue('only allowed with "url"', ['headers']);
    } else {
      if (server.cwd !== undefined) issue('only allowed with "command"', ['cwd']);
      if (server.env !== undefined) issue('only allowed with "command"', ['env']);
    }
  });

const serverName = z.string().regex(/^[a-z0-9][a-z0-9-]*$/, 'server names must match ^[a-z0-9][a-z0-9-]*$');

const policySchema = z.strictObject({
  mode: z.enum(['observe', 'session', 'argument']).default('session'),
  servers: z
    .record(serverName, serverSchema)
    .refine((servers) => Object.keys(servers).length > 0, 'needs at least one server'),
});

/** Walks the parsed document so that duplicate keys can be reported by path. */
function checkKeys(node: unknown, path: Path): void {
  if (isAlias(node)) return;
  if (isSeq(node)) {
    node.items.forEach((item, index) => {
      checkKeys(item, [...path, index]);
    });
    return;
  }
  if (!isMap(node)) return;
  const seen = new Set<string>();
  for (const { key, value } of node.items) {
    if (!isScalar(key)) fail(path, 'keys must be plain strings');
    const name = String(key.value);
    if (name === '__proto__') fail([...path, name], 'this key is not allowed');
    if (seen.has(name)) fail([...path, name], 'duplicate key');
    seen.add(name);
    checkKeys(value, [...path, name]);
  }
}

function parseYaml(text: string): unknown {
  const lineCounter = new LineCounter();
  const document = parseDocument(text, { uniqueKeys: false, prettyErrors: false, lineCounter });
  const [error] = document.errors;
  if (error) {
    const { line, col } = lineCounter.linePos(error.pos[0]);
    // The library's message can quote the source, so only the error code is shown.
    fail([], `YAML syntax error at line ${line}, column ${col} (${error.code})`);
  }
  checkKeys(document.contents, []);
  try {
    return document.toJS();
  } catch {
    return fail([], 'YAML aliases could not be resolved');
  }
}

function validate(value: unknown): z.infer<typeof policySchema> {
  const parsed = policySchema.safeParse(value);
  if (parsed.success) return parsed.data;
  const [issue] = parsed.error.issues;
  if (!issue) return fail([], 'invalid');
  const path = issue.path as Path;
  if (issue.code === 'unrecognized_keys') return fail([...path, issue.keys[0] ?? ''], 'unknown key');
  if (issue.code === 'invalid_key') return fail(path, issue.issues[0]?.message ?? issue.message);
  return fail(path, issue.message);
}

function expander(env: NodeJS.ProcessEnv) {
  return (text: string, path: Path): string =>
    // Matches every "${", closed or not, so that a mistyped reference cannot pass as literal text.
    text.replace(/\$\{([^}]*)(\}?)/g, (_match, name: string, close: string) => {
      // The text is not shown: it may hold a secret.
      if (close === '' || !/^[A-Za-z_][A-Za-z0-9_]*$/.test(name)) {
        fail(path, 'malformed ${NAME} reference');
      }
      const value = Object.hasOwn(env, name) ? env[name] : undefined;
      if (value === undefined) fail(path, `environment variable ${name} is not set`);
      return value;
    });
}

export function loadPolicy(file: string, env: NodeJS.ProcessEnv): Policy {
  let text: string;
  try {
    text = readFileSync(file, 'utf8');
  } catch (error) {
    throw new PolicyError(`cannot read the file (${(error as NodeJS.ErrnoException).code})`);
  }
  const data = validate(parseYaml(text));
  const base = dirname(resolve(file));
  const expand = expander(env);

  const servers = Object.entries(data.servers).map(([name, server]): [string, ServerPolicy] => {
    const at = (...rest: (string | number)[]) => ['servers', name, ...rest];
    const expandAll = (values: Record<string, string>, key: string) =>
      Object.fromEntries(Object.entries(values).map(([k, v]) => [k, expand(v, at(key, k))] as const));

    const tools = Object.fromEntries(
      Object.entries(server.tools ?? {}).map(([tool, entry]): [string, ToolPolicy] => [
        tool,
        {
          labels: [...new Set(entry.labels ?? (['untrusted', 'risky'] as const))],
          ...(entry.protect && { protect: entry.protect }),
          ...(entry.action && { action: entry.action }),
        },
      ]),
    );

    if (server.url !== undefined) {
      const url = expand(server.url, at('url'));
      if (!isHttpUrl(url)) fail(at('url'), 'must be an http or https URL');
      const headers = expandAll(server.headers ?? {}, 'headers');
      return [name, { transport: { kind: 'http', url, headers }, tools }];
    }

    const [command = '', ...args] = (server.command ?? []).map((item, index) =>
      expand(item, at('command', index)),
    );
    if (command === '') fail(at('command', 0), 'must not be empty');
    const transport: ServerPolicy['transport'] = {
      kind: 'stdio',
      command,
      args,
      env: expandAll(server.env ?? {}, 'env'),
      cwd: resolve(base, server.cwd ?? '.'),
    };
    return [name, { transport, tools }];
  });

  return { mode: data.mode, servers: Object.fromEntries(servers) };
}

function isHttpUrl(value: string): boolean {
  const protocol = URL.canParse(value) ? new URL(value).protocol : '';
  return protocol === 'http:' || protocol === 'https:';
}
