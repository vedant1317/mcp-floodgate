# Progress

## Done

- The proxy (`observe`, `session` and `argument` modes), the no-key demo and the decision log.
- The scripted evaluation on all four AgentDojo suites. Labels and proxy source were frozen before Slack and Travel were first run. Results and limits are in [README.md](README.md), the method in [docs/evaluation.md](docs/evaluation.md).
- The real-model runner with a spending cap, tested against a fake model only.

## Not done

- The real-model pilot has not been run. It costs money and needs an API key. The command is in [docs/evaluation.md](docs/evaluation.md#pilot-command-not-run).
- No particular MCP client application has been tried.

## Known limits

- A full rerun can differ in `argument` mode approval counts, because AgentDojo stamps files with the current time and short values can match it. One of 3,530 cases differed.
- `argument` mode asks nothing when a call leaves out its protected argument. 16 Travel attacks got through that way.
- The proxy source and labels are frozen for the published results. Changing either means a new freeze and a new run, disclosed as such.

## Run it

`npm ci && npm run demo`. Everything else is in the README.
