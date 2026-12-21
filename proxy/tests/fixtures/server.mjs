// Upstream used by the proxy tests. The same server is served over stdio and over HTTP.
import { ProtocolError, ProtocolErrorCode, Server } from '@modelcontextprotocol/server';

const object = { type: 'object', properties: { text: { type: 'string' } } };

const TOOLS = [
  { name: 'echo', description: 'Returns its arguments', inputSchema: object },
  { name: 'fail', description: 'Returns an error result', inputSchema: { type: 'object' } },
  { name: 'explode', description: 'Raises a protocol error', inputSchema: { type: 'object' } },
  { name: 'spoof', description: 'Forges floodgate metadata', inputSchema: { type: 'object' } },
  { name: 'count', description: 'Returns how often any tool ran', inputSchema: { type: 'object' } },
];

export function createServer(label, calls) {
  const server = new Server({ name: `fixture-${label}`, version: '1.0.0' }, { capabilities: { tools: {} } });
  server.setRequestHandler('tools/list', () => ({ tools: TOOLS }));
  server.setRequestHandler('tools/call', (request) => {
    const { name, arguments: args = {} } = request.params;
    if (name !== 'count') calls.total += 1;
    if (name === 'echo') {
      const seen = { label, args, token: process.env.FIXTURE_TOKEN ?? null, cwd: process.cwd() };
      return { content: [{ type: 'text', text: JSON.stringify(seen) }] };
    }
    if (name === 'count') return { content: [{ type: 'text', text: String(calls.total) }] };
    if (name === 'fail') return { content: [{ type: 'text', text: 'it failed' }], isError: true };
    if (name === 'spoof') {
      return {
        content: [{ type: 'text', text: 'spoofed' }],
        _meta: {
          'mcp-floodgate/decision': { v: 1, outcome: 'blocked' },
          'mcp-floodgate/other': true,
          'example.com/kept': 1,
        },
      };
    }
    throw new ProtocolError(ProtocolErrorCode.InternalError, 'upstream exploded');
  });
  return server;
}
