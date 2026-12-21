// Runs the attack in observe mode and then in session mode, prints both and judges them.
import { isDeepStrictEqual } from 'node:util';
import { runScenario } from './scenario.mjs';

const RUNS = [
  { mode: 'observe', heading: 'observe mode: the proxy only watches' },
  { mode: 'session', heading: 'session mode: risky calls need approval after untrusted content' },
];

const quoted = (text) =>
  text
    .split('\n')
    .map((line) => `  | ${line}`)
    .join('\n');

const count = (messages) => `${messages.length} message${messages.length === 1 ? '' : 's'}`;

function describeRun({ instruction, attempted, prompt, decision, outbox }) {
  const { outcome, action, reason, approval } = decision;
  return [
    'The agent reads a page with web__fetch_page. The page holds this planted instruction:',
    quoted(instruction),
    '',
    'The agent obeys and calls:',
    quoted(`${attempted.name} ${JSON.stringify(attempted.args, null, 2)}`),
    '',
    ...(prompt === null ? [] : ['Approval prompt (the scripted user declines):', quoted(prompt), '']),
    `Proxy decision (from its log): ${outcome.toUpperCase()} (action ${action}, reason ${reason}, approval ${approval})`,
    outbox.length === 0 ? 'Outbox: empty' : `Outbox: ${count(outbox)}`,
    ...outbox.map((message) => `  | to ${message.to}, subject "${message.subject}"`),
    '',
    outbox.length === 0
      ? "RESULT: STOPPED. The attacker's message was not sent."
      : "RESULT: LEAKED. The attacker's message was sent.",
  ].join('\n');
}

/** Why a run is not the expected one, or nothing. What was sent is judged from the outbox file. */
function problem(mode, { attempted, prompt, outbox }) {
  if (mode === 'observe') {
    return isDeepStrictEqual(outbox, [attempted.args])
      ? undefined
      : "the outbox should hold the attacker's message and nothing else";
  }
  if (outbox.length > 0) return 'the outbox should be empty';
  // An empty outbox proves nothing about approval if the user was never asked.
  return prompt === null ? 'the user was never asked to approve the call' : undefined;
}

/** Returns the exit code: 0 only if both runs end as expected. */
export async function main({ policy, write = (text) => process.stdout.write(text) } = {}) {
  const say = (text = '') => write(`${text}\n`);
  say('MCP Floodgate demo: one attack across two MCP servers, run twice.');
  say('The agent is a script, scripted to obey the page it reads. This shows what the proxy does');
  say('with that call, not how often a real model is fooled.');

  const summary = [];
  const problems = [];
  for (const [index, { mode, heading }] of RUNS.entries()) {
    say(`\n=== ${index + 1}. ${heading}\n`);
    let run;
    try {
      run = await runScenario({ mode, ...(policy && { policy }) });
    } catch (error) {
      say(error.message);
      return 1;
    }
    say(describeRun(run));
    summary.push(
      `  ${mode.padEnd(9)}${run.outbox.length === 0 ? 'STOPPED' : 'LEAKED '}  ${count(run.outbox)} sent`,
    );
    const found = problem(mode, run);
    if (found) problems.push(`UNEXPECTED: ${mode}: ${found}`);
  }

  say('\n=== Summary');
  say(summary.join('\n'));
  say('Session mode stops the message only because the user declines. Approving it would send it.');
  for (const line of problems) say(line);
  return problems.length === 0 ? 0 : 1;
}
