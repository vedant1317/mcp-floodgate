import { rmSync } from 'node:fs';
import { join } from 'node:path';
import { afterAll, describe, expect, it } from 'vitest';
import { loadPolicy } from '../src/policy.ts';
import { runCli, writePolicy } from './helpers/index.ts';

const dirs: string[] = [];
function write(text: string | object) {
  const written = writePolicy(text);
  dirs.push(written.dir);
  return written;
}
afterAll(() => {
  for (const dir of dirs) rmSync(dir, { recursive: true, force: true });
});

const FULL = `
mode: argument
servers:
  mail:
    command: ["node", "mail-server.js", "--key=\${MAIL_TOKEN}"]
    cwd: sub
    env: { TOKEN: "\${MAIL_TOKEN}" }
    tools:
      send_email: { labels: [risky], protect: [to] }
      list_labels: { labels: [] }
      delete_account: { action: block }
      read_inbox: { labels: [untrusted], action: allow }
  web:
    url: "\${WEB_URL}"
    headers: { Authorization: "Bearer \${WEB_TOKEN}" }
`;

describe('loadPolicy', () => {
  const env = { MAIL_TOKEN: 'm', WEB_TOKEN: 'w', WEB_URL: 'https://example.com/mcp' };

  it('reads every field and expands variables', () => {
    const { dir, path } = write(FULL);
    expect(loadPolicy(path, env)).toEqual({
      mode: 'argument',
      servers: {
        mail: {
          transport: {
            kind: 'stdio',
            command: 'node',
            args: ['mail-server.js', '--key=m'],
            env: { TOKEN: 'm' },
            cwd: join(dir, 'sub'),
          },
          tools: {
            send_email: { labels: ['risky'], protect: ['to'] },
            list_labels: { labels: [] },
            delete_account: { labels: ['untrusted', 'risky'], action: 'block' },
            read_inbox: { labels: ['untrusted'], action: 'allow' },
          },
        },
        web: {
          transport: {
            kind: 'http',
            url: 'https://example.com/mcp',
            headers: { Authorization: 'Bearer w' },
          },
          tools: {},
        },
      },
    });
  });

  it('defaults to session mode and the policy directory', () => {
    const { dir, path } = write('servers:\n  a-1:\n    command: [node]\n');
    expect(loadPolicy(path, {})).toEqual({
      mode: 'session',
      servers: {
        'a-1': { transport: { kind: 'stdio', command: 'node', args: [], env: {}, cwd: dir }, tools: {} },
      },
    });
  });

  it('accepts a variable that is set to an empty string', () => {
    const { path } = write('servers:\n  a:\n    command: [node, "${EMPTY}"]\n');
    expect(loadPolicy(path, { EMPTY: '' }).servers.a?.transport).toMatchObject({ args: [''] });
  });
});

const server = (body: string) => `servers:\n  mail:\n${body}`;
const cmd = '    command: [node]\n';

const INVALID: [string, string, string][] = [
  ['an unknown top-level key', `modes: observe\n${server(cmd)}`, 'modes'],
  ['an unknown server key', server(`${cmd}    tool: {}\n`), 'servers.mail.tool'],
  [
    'an unknown tool key',
    server(`${cmd}    tools:\n      a: { lables: [] }\n`),
    'servers.mail.tools.a.lables',
  ],
  [
    'an unknown label',
    server(`${cmd}    tools:\n      a: { labels: [riksy] }\n`),
    'servers.mail.tools.a.labels.0',
  ],
  [
    'an unknown action',
    server(`${cmd}    tools:\n      a: { action: deny }\n`),
    'servers.mail.tools.a.action',
  ],
  ['an unknown mode', `mode: strict\n${server(cmd)}`, 'mode'],
  [
    'a duplicate key',
    server(`${cmd}    tools:\n      a: { action: block }\n      a: {}\n`),
    'servers.mail.tools.a',
  ],
  ['a duplicate server', `${server(cmd)}  mail:\n${cmd}`, 'servers.mail'],
  ['both command and url', server(`${cmd}    url: http://localhost/mcp\n`), 'servers.mail'],
  ['neither command nor url', server('    tools: {}\n'), 'servers.mail'],
  ['cwd on an HTTP server', server('    url: http://localhost/mcp\n    cwd: .\n'), 'servers.mail.cwd'],
  ['env on an HTTP server', server('    url: http://localhost/mcp\n    env: {}\n'), 'servers.mail.env'],
  ['headers on a stdio server', server(`${cmd}    headers: {}\n`), 'servers.mail.headers'],
  ['an empty command', server('    command: []\n'), 'servers.mail.command'],
  ['a url that is not http', server('    url: "file:///etc/hosts"\n'), 'servers.mail.url'],
  [
    'an empty protect list',
    server(`${cmd}    tools:\n      a: { protect: [] }\n`),
    'servers.mail.tools.a.protect',
  ],
  ['a bad server name', `servers:\n  my_mail:\n${cmd}`, 'servers.my_mail'],
  ['no servers', 'servers: {}\n', 'servers'],
  ['a missing servers key', 'mode: observe\n', 'servers'],
  ['an unset variable in command', server('    command: [node, "${NOPE}"]\n'), 'servers.mail.command.1'],
  ['an unset variable in env', server(`${cmd}    env: { T: "\${NOPE}" }\n`), 'servers.mail.env.T'],
  ['an unset variable in url', server('    url: "${NOPE}"\n'), 'servers.mail.url'],
  [
    'an unset variable in headers',
    server('    url: http://x/mcp\n    headers: { A: "${NOPE}" }\n'),
    'servers.mail.headers.A',
  ],
  ['a malformed name in command', server('    command: [node, "${a-b}"]\n'), 'servers.mail.command.1'],
  ['an unclosed reference in env', server(`${cmd}    env: { T: "\${NOPE" }\n`), 'servers.mail.env.T'],
  ['an empty reference in url', server('    url: "http://x/${}"\n'), 'servers.mail.url'],
  [
    'a shell default in headers',
    server('    url: http://x/mcp\n    headers: { A: "${NOPE:-b}" }\n'),
    'servers.mail.headers.A',
  ],
  [
    'a __proto__ tool name',
    server(`${cmd}    tools:\n      __proto__: { action: block }\n`),
    'servers.mail.tools.__proto__',
  ],
];

describe('invalid policy', () => {
  it.each(INVALID)('exits 2 and names the path for %s', async (_case, text, path) => {
    const run = await runCli(['--policy', write(text).path, '--check']);
    expect(run.code).toBe(2);
    expect(run.stderr).toContain(`${path}: `);
    expect(run.stdout).toBe('');
  });

  it('names the unset variable and never prints a value', async () => {
    const text = server('    command: [node]\n    env: { A: "${SET}", B: "${NOPE}" }\n');
    const run = await runCli(['--policy', write(text).path, '--check'], { SET: 'sekrit-value' });
    expect(run.code).toBe(2);
    expect(run.stderr).toContain('NOPE');
    expect(run.stderr).not.toContain('sekrit-value');
  });

  it.each(['${SET}-${sekrit-literal}', '${SET} ${sekrit_unclosed'])(
    'rejects %j without printing any of it',
    async (value) => {
      const text = server(`    command: [node]\n    env: { A: ${JSON.stringify(value)} }\n`);
      const run = await runCli(['--policy', write(text).path, '--check'], { SET: 'sekrit-value' });
      expect(run.code).toBe(2);
      expect(run.stderr).toContain('servers.mail.env.A: malformed');
      expect(run.stderr).not.toContain('sekrit');
      expect(run.stdout).toBe('');
    },
  );

  it('does not print an expanded url that is rejected', async () => {
    const run = await runCli(['--policy', write(server('    url: "${U}"\n')).path, '--check'], {
      U: 'ftp://user:sekrit-value@host',
    });
    expect(run.code).toBe(2);
    expect(run.stderr).not.toContain('sekrit-value');
  });

  it('reports a YAML syntax error by position without echoing the source', async () => {
    const run = await runCli(['--policy', write('servers: [sekrit-value\n').path, '--check']);
    expect(run.code).toBe(2);
    expect(run.stderr).toMatch(/line \d+/);
    expect(run.stderr).not.toContain('sekrit-value');
    expect(run.stdout).toBe('');
  });

  it.each(['', '- a\n- b\n', 'just text'])('rejects a document that is not a mapping: %j', async (text) => {
    const run = await runCli(['--policy', write(text).path, '--check']);
    expect(run.code).toBe(2);
    expect(run.stdout).toBe('');
  });
});
