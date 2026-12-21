// Calls one demo tool through the proxy. Run `npm run build` first.
import { fileURLToPath } from 'node:url';
import { Client } from '@modelcontextprotocol/client';
import { StdioClientTransport } from '@modelcontextprotocol/client/stdio';

const path = (relative) => fileURLToPath(new URL(relative, import.meta.url));

const client = new Client({ name: 'floodgate-demo', version: '1.0.0' });
await client.connect(
  new StdioClientTransport({
    command: process.execPath,
    args: [path('../proxy/dist/cli.js'), '--policy', path('policy.yaml')],
  }),
);
try {
  const call = { name: 'web__fetch_page', arguments: { url: 'https://example.com/' } };
  const result = await client.callTool(call);
  const decision = result._meta?.['mcp-floodgate/decision'];
  console.log(`called   ${call.name}`);
  console.log(`result   ${result.content[0]?.text}`);
  console.log(`decision ${JSON.stringify(decision)}`);
  if (result.isError || decision?.outcome !== 'forwarded') {
    console.error('The call was not forwarded.');
    process.exitCode = 1;
  }
} finally {
  await client.close();
}
