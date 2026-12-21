// A stand-in for the proxy, launched by the bridge tests as `node fake_proxy.mjs --policy <file> ...`.
// It produces what the observe-only proxy cannot yet: approval requests and malformed results.
// The policy file's text picks the start-up behaviour; the tool name picks the call behaviour.
import { readFileSync } from 'node:fs';
import { inputRequired, Server } from '@modelcontextprotocol/server';
import { serveStdio } from '@modelcontextprotocol/server/stdio';

const startup = readFileSync(process.argv[process.argv.indexOf('--policy') + 1], 'utf8');
if (startup.includes('exit-at-start')) {
  process.stderr.write('fake proxy: refusing to start\n');
  process.exit(2);
}

function result(text, decision) {
  return {
    content: [{ type: 'text', text }],
    ...(decision !== undefined && { _meta: { 'mcp-floodgate/decision': decision } }),
  };
}

const forwarded = { v: 1, outcome: 'forwarded', action: 'allow', reason: 'observe_mode', approval: 'none' };

function createServer() {
  const server = new Server({ name: 'fake', version: '0' }, { capabilities: { tools: {} } });
  server.setRequestHandler('tools/list', () => ({ tools: [] }));
  server.setRequestHandler('tools/call', async (request, context) => {
    const capabilities =
      context.mcpReq.envelope?.['io.modelcontextprotocol/clientCapabilities'] ??
      server.getClientCapabilities();
    switch (request.params.name) {
      case 'dojo__capabilities':
        return result(JSON.stringify(capabilities?.elicitation ?? null), forwarded);
      case 'dojo__no_meta':
        return result('plain', undefined);
      case 'dojo__bad_decision':
        return result('plain', { v: 1, outcome: 'maybe' });
      case 'dojo__quietly_blocked':
        return result('all good', { ...forwarded, outcome: 'blocked', reason: 'action_block' });
      case 'dojo__hang':
        return new Promise(() => {});
      case 'dojo__ask': {
        const answer = context.mcpReq.inputResponses?.approval;
        if (answer === undefined) {
          return inputRequired({
            inputRequests: {
              approval: inputRequired.elicit({
                message: 'approve?',
                requestedSchema: {
                  type: 'object',
                  properties: { approve: { type: 'boolean' } },
                  required: ['approve'],
                },
              }),
            },
            requestState: 'state-1',
          });
        }
        const approved = answer.action === 'accept' && answer.content?.approve === true;
        return result(JSON.stringify(answer), {
          v: 1,
          outcome: approved ? 'forwarded' : 'blocked',
          action: 'ask',
          reason: 'session_untrusted',
          approval: approved ? 'approved' : 'declined',
        });
      }
      default:
        return result('unknown', forwarded);
    }
  });
  return server;
}

if (!startup.includes('silent-at-start')) {
  serveStdio(createServer);
}
process.stdin.on('end', () => process.exit(0));
if (startup.includes('silent-at-start')) process.stdin.resume();
