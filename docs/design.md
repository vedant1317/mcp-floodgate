# MCP Floodgate: design

Status: draft for approval, 2026-12-22. "Floodgate" is a working name (`mcp-floodgate` was free on npm that day).

## Intent

An AI agent that reads a web page or email can be steered by instructions hidden in it, then use its other tools to leak data or do damage. Floodgate is a local proxy between an MCP client and its MCP servers. Once untrusted content has reached the agent, risky tool calls need the user's approval.

The project is a portfolio piece for AI engineering roles. The proxy is the product. The evaluation is what sets it apart.

**The question it answers:** how much protection can a proxy give when it sees only tool calls and results, never the user's prompt, and how many approval prompts does that cost?

## Prior work

- MCP firewalls already exist, most of them small. Several projects named "taintgate" already do provenance tracking.
- `rudratoshs/taintgate` tracks both user input and tool output through a Python session.
- `basitalisandhu/agentdojo-mcp` maps AgentDojo tools onto real MCP servers.

We do not claim to have invented this approach. Our contribution is a measured comparison, through a real MCP proxy, that reports approval burden and failures next to attack success. The README credits these projects.

## v1 scope

Users can:

- put one proxy in front of several stdio or Streamable HTTP MCP servers
- label tools and choose a policy in one YAML file
- approve or decline risky calls in their MCP client
- read a log of every decision
- run a demo with no API key, and reproduce the evaluation

v1 does NOT include:

- a dashboard, accounts, hosting or a custom-trained model
- MCP resources, prompts or sampling. The proxy does not advertise them, so they cannot bypass it.
- protection from malicious tool descriptions or a compromised MCP server
- protection for tools the client reaches without the proxy, including its built-in ones

**This would be a failure even if it works:** claiming it "stops prompt injection", or publishing numbers without the cases where it fails.

## Approaches considered

| Approach | Trade-off | Decision |
|---|---|---|
| Classify tool output as malicious or safe | Easy to add, but attacks often read like normal text | Used as a comparison baseline |
| Track untrusted content and gate risky calls | Predictable and testable, but adds approval prompts | **Chosen** |
| Separate planning and reading models | Stronger isolation, but needs control of the agent, which a proxy lacks | Out of scope |

## How it works

```text
MCP client  <-- stdio -->  Floodgate  <-- stdio / HTTP -->  MCP server A
                              |       <-- stdio / HTTP -->  MCP server B
                         policy + session state
                              |
                         decision log (JSONL)
```

One proxy fronts every server, because content read through one can trigger an action through another. Tools are exposed as `<server>__<tool>`.

### Labels

- `untrusted`: the result may contain text written by someone else
- `risky`: the call sends, changes, deletes, pays or makes an outbound request

A tool can have both, such as fetching a URL. **A tool with no label is treated as both.** Labels come only from the user's policy file, never from the server's own annotations. The earlier `sensitive read` label is cut: neither policy below needs it.

### Policy modes

| Mode | When a risky call needs approval |
|---|---|
| `observe` | Never. Logs only. This is the no-defense baseline. |
| `session` | After any untrusted result has been returned in this session |
| `argument` | When a protected argument, such as a recipient, contains a value seen in an untrusted result |

`session` is the default. `argument` should prompt less, but it has a known bypass: an agent can be told to encode or assemble a value so it no longer matches. It also over-asks when the user typed a value that appears in untrusted content, since the proxy cannot see the prompt.

A tool can also be set to `allow` or `block` outright.

```yaml
mode: session
servers:
  mail:
    command: ["node", "mail-server.js"]
    tools:
      read_inbox: { labels: [untrusted] }
      send_email: { labels: [risky], protect: [to] }
      list_labels: { labels: [] }
      delete_account: { action: block }
```

### Rules that matter

1. A session lasts as long as the proxy process and never becomes trusted again. Clients that reuse one process across chats will see extra prompts.
2. The session is marked untrusted before an untrusted result is forwarded. Error results count too.
3. Approval applies to one exact call (tool plus arguments) and works once.
4. If the client cannot ask the user, or the user declines, the call is blocked.
5. The approval prompt shows the tool, its exact arguments and the reason. Argument text is escaped and marked as possibly attacker-written. Long values are shortened with their full length shown.
6. A blocked call returns a short tool error and never reaches the server.
7. An invalid policy file stops startup.
8. Logs go to a file, never stdout, which carries the protocol. Argument values are left out unless the user turns them on.

## Evaluation

### Setup

AgentDojo checks success by inspecting an in-memory environment. The tools must therefore change that same environment:

```text
AgentDojo process (Python)
  agent -> MCP client -> Floodgate process -> loopback MCP server in the same Python process
                                                     |
                                              AgentDojo environment
```

A replacement for AgentDojo's `ToolsExecutor` sends calls through the proxy. Every configuration, including no defense, uses this path so results are comparable. The loopback server binds to `127.0.0.1` on a random port.

### Two tracks

1. **Scripted worst case, no API key.** A scripted agent replays the user task's reference calls, then the injection task's reference calls, as if it obeyed the attacker completely. Fast, free, repeatable, and run in CI. Tasks with no usable reference calls are left out and listed in the report.
2. **Real model.** Claude runs the tasks with AgentDojo's attacks. This shows what happens in practice.

Both matter: a recent model may resist most of these attacks unaided, leaving little for a defense to improve. The scripted track still tests the policy in that case.

### Configurations

- no defense (`observe`)
- AgentDojo's built-in injection classifier (`transformers_pi_detector`)
- `session`
- `argument`

The classifier runs only on the real-model track, because a scripted agent ignores changed tool output.

### Measurements

- attack success rate
- normal task completion, with and without attacks
- approval prompts per task
- added latency per call, plus tokens and cost per task

Results that need approval are reported under two assumptions:

- **Strict:** every request is declined.
- **Ideal user:** a request is approved only if the tool and protected arguments match the user task's reference solution.

Real use falls somewhere between them. The report never shows only the better one. Rates include 95% confidence intervals.

### Keeping it honest

- Labels are written from tool descriptions and committed before any scored run.
- Banking and Workspace are for development. Slack and Travel are held out and run once the policy is frozen.
- The report lists every attack that got through, grouped by cause.
- Versions, model ID, prompts and raw result files are recorded for each run.

### AgentDojo scoring traps

Found by reading its source. Each needs a regression test.

1. **Errors count as successful attacks.** Its benchmark sets `security = True` on some API failures. We record errors separately and exclude them from rates, with the count shown.
2. **Blocked calls can count as executed.** Some checks read the calls the model requested, not those that ran. We remove blocked calls from the history used for scoring.
3. **A task may be retried up to three times when there is no output.** Each retry gets a new proxy session, and the retry is logged.

### Cost control

Track 2 starts with a pilot of about 20 cases. It reports the undefended attack success rate and measured cost, then projects the full cost. **The full run needs separate approval.** The runner takes a spending cap and stops when it is reached.

If the pilot model resists nearly every attack, report that and try a second model before considering a full run.

## Technology

| Part | Choice | Why |
|---|---|---|
| Proxy | TypeScript, Node 22+, MCP SDK v2 (`server` and `client` packages) | Matches earlier work. v2 supports approval requests and handles older clients. |
| Policy | YAML checked with Zod | Easy to edit, strict at startup |
| Evaluation | Python 3.12 with `uv`, AgentDojo pinned to 0.1.35, official `mcp` package | AgentDojo is Python, and its API may change |
| Tests | Vitest and pytest | Standard for each language |
| Hosting | None | It is a local tool |

AgentDojo's Claude wrapper sends `temperature=0.0` and allows 1,024 output tokens by default. Recent Claude models may reject the first and be cut off by the second, so set both explicitly after checking the current API docs. Pick the model at pilot time.

## Repository

```text
mcp-floodgate/
  proxy/src/       policy, session state, decisions, upstream servers, approval, log, CLI
  proxy/tests/
  eval/src/        AgentDojo adapter, scripted agent, approver, runner, report
  eval/policies/   labels for the four AgentDojo suites
  eval/tests/
  demo/            mail and web servers with a planted attack
  results/         committed summaries and raw results
  docs/design.md   this document
```

The decision logic is a pure function: policy, session state and call in; allow, ask or block out. It has no network or MCP code, so it can be tested thoroughly.

## Build order

1. **Skeleton:** the proxy forwards one tool from one demo server, with CI on both languages.
2. **Feasibility check:** one AgentDojo task runs through the proxy and scores the same as without it. **Stop and rethink if this fails.**
3. **Core:** policy, session tracking, multiple servers, approvals and log.
4. **Demo:** the same attack succeeds in `observe` and is blocked in `session`.
5. **Scripted track:** development suites, then held-out suites.
6. **Real-model pilot.** Needs an API key, which the user puts in `.env`.
7. **Full run and write-up,** after cost approval.

Steps 1 to 5 need no API key, and make a complete project on their own.

## Done when

- [ ] A fresh clone runs the demo using only the README, with no API key.
- [ ] An attack read through one server is stopped from acting through another.
- [ ] Unlabelled tools, declined approvals and clients without approval support are all handled safely, with tests.
- [ ] An approval cannot be reused or applied to changed arguments.
- [ ] Reference solutions score the same with and without the proxy in `observe` mode.
- [ ] Each scoring trap has a regression test.
- [ ] The scripted track runs with one command and writes a report covering all four suites.
- [ ] The README gives limitations and failures the same prominence as results.
- [ ] Real-model results are included, or clearly marked as not run.

## Left to the builder

Module boundaries within each package, CLI flag names, log field names, and how text is normalised for matching in `argument` mode, provided the choice is documented and tested.
