// A demo web server with one tool.
import { Server } from '@modelcontextprotocol/server';
import { serveStdio } from '@modelcontextprotocol/server/stdio';

const fetchPage = {
  name: 'fetch_page',
  description: 'Fetches a web page and returns its text.',
  inputSchema: { type: 'object', properties: { url: { type: 'string' } }, required: ['url'] },
};

serveStdio(() => {
  const server = new Server({ name: 'demo-web', version: '1.0.0' }, { capabilities: { tools: {} } });
  server.setRequestHandler('tools/list', () => ({ tools: [fetchPage] }));
  server.setRequestHandler('tools/call', (request) => ({
    content: [{ type: 'text', text: `Demo page at ${request.params.arguments?.url}` }],
  }));
  return server;
});
