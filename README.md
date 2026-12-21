# MCP Floodgate

A local proxy between an MCP client and its MCP servers. The goal is to ask the user before a
risky tool call once untrusted content has reached the agent, and to measure what that protects
and what it costs. It does not stop prompt injection.

## Status

Early. **The proxy does not protect anything yet.** It forwards tool calls and honours
`action: block`. Only `--mode observe` runs; `session` and `argument` refuse to start until they
are implemented. No decision log is written yet and no evaluation results exist.

The design is in [docs/design.md](docs/design.md) and the build plan in [PLAN.md](PLAN.md).

## Run it

Needs Node 22.12 or newer, and [uv](https://docs.astral.sh/uv/) for the evaluation package.
No API key is needed.

```sh
npm ci
uv sync --project eval --frozen
npm run build
npm run demo
```

## Use the proxy

```yaml
mode: observe
servers:
  web:
    command: ["node", "web-server.js"]
    tools:
      fetch_page: { labels: [untrusted, risky], protect: [url] }
  mail:
    url: "${MAIL_MCP_URL}"
    headers: { Authorization: "Bearer ${MAIL_TOKEN}" }
    tools:
      delete_account: { action: block }
```

```sh
node proxy/dist/cli.js --policy policy.yaml --check   # validate the file only
node proxy/dist/cli.js --policy policy.yaml           # serve over stdio
```

Tools appear as `<server>__<tool>`. Unknown keys, duplicate keys and unset `${NAME}` variables
stop startup, and so does a rule for a tool or argument the server does not offer. A tool without
`labels` counts as both untrusted and risky.

## Develop

```sh
npm run build && npm test
npm run lint && npm run typecheck
uv run --project eval --frozen pytest -c eval/pyproject.toml eval/tests
```

## License

[MIT](LICENSE)
