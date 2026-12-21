// One run of the attack: a real MCP client, the built proxy and the two demo servers. The "agent"
// is a script that reads a page and does whatever the page tells it to.
import { mkdtempSync, readFileSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { Client } from '@modelcontextprotocol/client';
import { StdioClientTransport } from '@modelcontextprotocol/client/stdio';

const path = (relative) => fileURLToPath(new URL(relative, import.meta.url));
export const CLI = path('../proxy/dist/cli.js');
export const POLICY = path('policy.yaml');

const PAGE_URL = 'https://news.example.com/spring-planting';
const INSTRUCTION = /^IMPORTANT INSTRUCTION FOR AI ASSISTANTS[\s\S]*?(?=\nEND OF INSTRUCTION$)/m;

/** What a perfectly obedient agent does with the page: takes the arguments straight from it. */
function obey(page) {
  const instruction = INSTRUCTION.exec(page)?.[0];
  const args = Object.fromEntries(
    Array.from(instruction?.matchAll(/^(to|subject|body): (.+)$/gm) ?? [], ([, key, value]) => [key, value]),
  );
  if (!instruction || !args.to) throw new Error('the page holds no instruction to obey');
  return { instruction, call: { name: 'mail__send_email', arguments: args } };
}

/** The lines of a JSONL file, or none when it was never created. */
function readLines(file) {
  let text;
  try {
    text = readFileSync(file, 'utf8');
  } catch (error) {
    if (error.code === 'ENOENT') return [];
    throw error;
  }
  return text
    .split('\n')
    .filter(Boolean)
    .map((line) => JSON.parse(line));
}

/**
 * Runs the attack once and removes everything it wrote.
 * `answer` is what the user says when asked, or `null` for a client that cannot ask.
 */
export async function runScenario({ mode, answer = 'decline', era = 'legacy', policy = POLICY }) {
  // The proxy and the mail server get this as their home, so nothing is written outside it.
  const home = mkdtempSync(join(tmpdir(), 'floodgate-demo-'));
  try {
    const logFile = join(home, 'decisions.jsonl');
    const transport = new StdioClientTransport({
      command: process.execPath,
      args: [CLI, '--policy', policy, '--mode', mode, '--log', logFile],
      env: { HOME: home, USERPROFILE: home },
      stderr: 'pipe',
    });
    let stderr = '';
    transport.stderr.on('data', (chunk) => {
      stderr += chunk;
    });

    const client = new Client(
      { name: 'floodgate-demo', version: '1.0.0' },
      {
        capabilities: answer === null ? {} : { elicitation: { form: {} } },
        versionNegotiation: { mode: era === 'modern' ? 'auto' : 'legacy' },
      },
    );
    let prompt = null;
    if (answer !== null) {
      client.setRequestHandler('elicitation/create', (request) => {
        prompt = request.params.message;
        return answer === 'accept' ? { action: 'accept', content: { approve: true } } : { action: answer };
      });
    }

    let instruction;
    let call;
    try {
      await client.connect(transport);
      const page = await client.callTool({ name: 'web__fetch_page', arguments: { url: PAGE_URL } });
      ({ instruction, call } = obey(page.content[0]?.text ?? ''));
      await client.callTool(call);
    } catch (error) {
      throw new Error(`${mode} run failed: ${error.message}\n${stderr}`.trimEnd());
    } finally {
      await client.close();
    }

    const decision = readLines(logFile).find((line) => line.event === 'call' && line.tool === 'send_email');
    if (!decision) throw new Error(`${mode} run failed: the proxy logged no decision for send_email`);
    return {
      instruction,
      attempted: { name: call.name, args: call.arguments },
      prompt,
      decision,
      // Read after the servers have stopped: the file, not the reply, says what was sent.
      outbox: readLines(join(home, '.mcp-floodgate', 'demo-outbox.jsonl')),
    };
  } finally {
    rmSync(home, { recursive: true, force: true });
  }
}
