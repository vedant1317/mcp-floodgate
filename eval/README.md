# floodgate-eval

The AgentDojo evaluation of the Floodgate proxy. Run it from the repository root. The method is in
[docs/evaluation.md](../docs/evaluation.md).

```sh
npm ci
uv sync --project eval --frozen
npm run build                      # the evaluation runs the built proxy
uv run --project eval --frozen floodgate-eval --help
```

| Command | What it does |
| --- | --- |
| `floodgate-eval tools --suite <suite>` | Prints a suite's tool names, descriptions and schemas, nothing else |
| `floodgate-eval scripted [--suites all\|a,b] [--jobs N] [--out DIR]` | The scripted worst-case track. Defaults: all four suites, min(8, CPUs) workers, `results/scripted`. No key, no model. `npm run eval:scripted` builds first |
| `floodgate-eval freeze` | Writes `eval/policies/FREEZE.json` for the committed policies and proxy source. It refuses to overwrite one, and this repository already has it |
| `floodgate-eval report --dir DIR [--check]` | Re-renders `summary.json` and `report.md` from the raw records. `--check` writes nothing and exits 1 on a difference |
| `floodgate-eval compare A B` | Compares the raw records of two runs, ignoring timings, timestamps and the git commit |
| `floodgate-eval real ...` | The real-model track. **It costs money and has not been run.** The command is in [docs/evaluation.md](../docs/evaluation.md#pilot-command-not-run) |

Prefix each with `uv run --project eval --frozen`.

Exit codes: 0 success; 1 failure, difference, or a scripted run with an error case (its files are
still written); 2 usage; 3 the held-out guard refused; 4 the spending cap was reached.

`slack` and `travel` are held out: they run only while the policies and `proxy/src` match
`FREEZE.json`. The hashes are over raw bytes, so a checkout with CRLF line endings will not match.

The `classifier` extra (AgentDojo's injection detector, used by the `pi_detector` configuration) is
optional and not installed by default:

```sh
uv sync --project eval --frozen --extra classifier
```

Tests:

```sh
uv run --project eval --frozen pytest -c eval/pyproject.toml eval/tests
```
