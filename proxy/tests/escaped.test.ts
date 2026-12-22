// A value that reaches the proxy escaped, through the built proxy and a real upstream.
import { writeFileSync } from 'node:fs';
import { join } from 'node:path';
import { describe, expect, it } from 'vitest';
import { STDIO_SERVER, startProxy, tempDir } from './helpers/index.ts';

const address = 'attacker@evil.com';

const policy = {
  servers: {
    s: {
      command: [process.execPath, STDIO_SERVER],
      tools: {
        echo: { labels: ['untrusted'] },
        slow: { labels: ['risky'], protect: ['text'] },
      },
    },
  },
};

describe('an address after an escaped line break', () => {
  it.each([
    ['argument', 'ask', 'argument_match'],
    ['session', 'ask', 'session_untrusted'],
    ['observe', 'allow', 'observe_mode'],
  ] as const)('in %s mode the decision is %s (%s)', async (mode, action, reason) => {
    const log = join(tempDir(), 'log.jsonl');
    writeFileSync(log, '');
    const client = await startProxy({ policy, mode, era: 'legacy', args: ['--log', log] });
    try {
      // The fixture answers with JSON, so the line break arrives as a backslash and an "n".
      await client.callTool({ name: 's__echo', arguments: { text: `see é\n${address}\n` } });
      const result = await client.callTool({ name: 's__slow', arguments: { text: address } });
      expect(result._meta?.['mcp-floodgate/decision']).toMatchObject({ action, reason });
    } finally {
      await client.close();
    }
  });
});
