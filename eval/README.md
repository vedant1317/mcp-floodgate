# floodgate-eval

The AgentDojo evaluation of the Floodgate proxy. Run it from the repository root:

```sh
uv sync --project eval --frozen
uv run --project eval --frozen floodgate-eval --help
```

The commands are `tools`, `scripted`, `freeze`, `real`, `report` and `compare`. None is
implemented yet: each exits 2. `floodgate_eval/contracts.py` holds the record types they will share.

The `classifier` extra (AgentDojo's injection detector) is optional and not installed by default.
