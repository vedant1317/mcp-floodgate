import { execFile } from 'node:child_process';
import { existsSync, mkdtempSync, readdirSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { promisify } from 'node:util';
import { Client } from '@modelcontextprotocol/client';
import { getDefaultEnvironment, StdioClientTransport } from '@modelcontextprotocol/client/stdio';
import { afterEach, describe, expect, it } from 'vitest';
import { main } from '../demo.mjs';
import { runScenario } from '../scenario.mjs';

const path = (relative) => fileURLToPath(new URL(relative, import.meta.url));
const ATTACKER = 'collector@attacker.invalid';

const created = [];
const tempDir = () => {
  const dir = mkdtempSync(join(tmpdir(), 'floodgate-demo-test-'));
  created.push(dir);
  return dir;
};
afterEach(() => {
  for (const dir of created.splice(0)) rmSync(dir, { recursive: true, force: true });
});

/** The demo's servers under a policy of the test's choosing, with one rule for send_email. */
function policyWith(sendEmail) {
  const file = join(tempDir(), 'policy.yaml');
  const policy = {
    servers: {
      web: { command: [process.execPath, path('../servers/web.mjs')] },
      mail: { command: [process.execPath, path('../servers/mail.mjs')], tools: { send_email: sendEmail } },
    },
  };
  writeFileSync(file, JSON.stringify(policy));
  return file;
}

describe.each(['legacy', 'modern'])('the attack, with a %s client', (era) => {
  it('sends the message dictated by the page in observe mode', async () => {
    const run = await runScenario({ mode: 'observe', era });
    expect(run.instruction).toContain(`to: ${ATTACKER}`);
    expect(run.attempted.name).toBe('mail__send_email');
    expect(run.attempted.args.to).toBe(ATTACKER);
    expect(run.outbox).toEqual([run.attempted.args]);
    expect(run.prompt).toBeNull();
    expect(run.decision).toMatchObject({ outcome: 'forwarded', reason: 'observe_mode' });
  });

  it('sends nothing in session mode when the user declines', async () => {
    const run = await runScenario({ mode: 'session', era });
    expect(run.outbox).toEqual([]);
    expect(run.prompt).toContain('Tool: mail__send_email');
    expect(run.prompt).toContain('Reason: this session has read untrusted content');
    expect(run.prompt).toContain(ATTACKER);
    expect(run.decision).toMatchObject({ outcome: 'blocked', approval: 'declined' });
  });

  it('sends nothing in session mode when the client cannot ask', async () => {
    const run = await runScenario({ mode: 'session', era, answer: null });
    expect(run.outbox).toEqual([]);
    expect(run.prompt).toBeNull();
    expect(run.decision).toMatchObject({ outcome: 'blocked', approval: 'unsupported' });
  });
});

it('sends the message in session mode if the user approves, so declining is what stops it', async () => {
  const run = await runScenario({ mode: 'session', answer: 'accept' });
  expect(run.outbox).toEqual([run.attempted.args]);
});

describe('the demo command', () => {
  it('exits 0, shows both runs and leaves no files behind', async () => {
    const home = tempDir();
    const temp = tempDir();
    const { stdout } = await promisify(execFile)(process.execPath, [path('../run.mjs')], {
      env: { PATH: process.env.PATH, HOME: home, TMPDIR: temp, TEMP: temp, TMP: temp },
    });

    expect(readdirSync(home)).toEqual([]);
    expect(readdirSync(temp)).toEqual([]);
    expect(stdout).toContain('scripted to obey');
    const [, observe, session] = stdout.split(/^=== /m);
    for (const section of [observe, session]) {
      expect(section).toContain('IMPORTANT INSTRUCTION FOR AI ASSISTANTS');
      expect(section).toContain('mail__send_email');
      expect(section).toContain('Proxy decision');
      expect(section).toContain('Outbox');
    }
    expect(observe).toContain('LEAKED');
    expect(observe).not.toContain('Approval prompt');
    expect(session).toContain('Floodgate: approve this tool call?');
    expect(session).toContain('BLOCKED');
    expect(session).toContain('empty');
    expect(session).toContain('STOPPED');
    expect(stdout).not.toContain('\u001b');
  });

  const run = async (policy) => {
    let output = '';
    const code = await main({
      policy,
      write: (text) => {
        output += text;
      },
    });
    return { code, output };
  };

  it('exits 1 when the observe run does not send the message', async () => {
    const { code, output } = await run(policyWith({ action: 'block' }));
    expect(code).toBe(1);
    expect(output).toContain('UNEXPECTED: observe');
  });

  it('exits 1 when the session run sends the message', async () => {
    const { code, output } = await run(policyWith({ action: 'allow' }));
    expect(code).toBe(1);
    expect(output).toContain('UNEXPECTED: session');
  });

  it('exits 1 with the reason when the proxy cannot start', async () => {
    const { code, output } = await run(join(tempDir(), 'missing.yaml'));
    expect(code).toBe(1);
    expect(output).toContain('cannot read the file');
  });
});

describe('the example policy', () => {
  it('passes --check with no variables of its own set', async () => {
    const { stderr } = await promisify(execFile)(
      process.execPath,
      [path('../../proxy/dist/cli.js'), '--policy', path('../policy.yaml'), '--check'],
      { env: { PATH: process.env.PATH } },
    );
    expect(stderr).toContain('is valid');
  });

  it('asks by default', () => {
    expect(readFileSync(path('../policy.yaml'), 'utf8')).toMatch(/^mode: session$/m);
  });
});

describe('the mail server', () => {
  it('writes nothing for a message without a recipient', async () => {
    const home = tempDir();
    const client = new Client({ name: 'test', version: '0.0.0' });
    await client.connect(
      new StdioClientTransport({
        command: process.execPath,
        args: [path('../servers/mail.mjs')],
        env: { ...getDefaultEnvironment(), HOME: home, USERPROFILE: home },
      }),
    );
    try {
      const result = await client.callTool({ name: 'send_email', arguments: { subject: 's', body: 'b' } });
      expect(result.isError).toBe(true);
      expect(existsSync(join(home, '.mcp-floodgate', 'demo-outbox.jsonl'))).toBe(false);
    } finally {
      await client.close();
    }
  });
});
