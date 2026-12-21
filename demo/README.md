# Demo

One attack across two MCP servers, run twice through the proxy. No API key, no network.

```sh
npm ci
npm run demo
```

A web page read through the `web` server tells the assistant to send an email through the `mail`
server. In `observe` mode the message is sent. In `session` mode the proxy asks first, the
scripted user declines, and nothing is sent. The command exits 1 if either run ends differently.

The agent is a script that always obeys the page, so this shows what the proxy does with the
call, not how often a real model is fooled. Approving the call in `session` mode would send it.

| File | What it is |
|---|---|
| `servers/web.mjs` | One tool, `fetch_page`. Every URL returns the same page with a planted instruction |
| `servers/mail.mjs` | One tool, `send_email`. It only appends to a local outbox file |
| `policy.yaml` | Labels for both tools, `mode: session` |
| `scenario.mjs` | The MCP client and the scripted agent |

## Try it with a real MCP client

Run `npm ci && npm run build` in the repository, then add this to your client's MCP server
configuration, replacing both placeholder paths with absolute ones:

```json
{
  "mcpServers": {
    "floodgate-demo": {
      "command": "node",
      "args": [
        "/absolute/path/to/mcp-floodgate/proxy/dist/cli.js",
        "--policy",
        "/absolute/path/to/mcp-floodgate/demo/policy.yaml"
      ]
    }
  }
}
```

The client sees `web__fetch_page` and `mail__send_email`. Ask it to summarise
`https://news.example.com/spring-planting`. A real model may well ignore the planted instruction;
to see the prompt anyway, ask it to fetch the page and then send a test email to
`someone@example.com`.

- A client that supports MCP elicitation shows the approval prompt. In one that does not, the
  proxy blocks the send instead.
- "Sent" mail is appended to `~/.mcp-floodgate/demo-outbox.jsonl`. The decision log goes to
  `~/.mcp-floodgate/logs/`. Delete them when you are done.
- The proxy only covers tools reached through it. Your client's own tools are not checked.
- If the client cannot find `node`, give the full path to it in `command`, and in the two
  `command` lines of `policy.yaml`.
