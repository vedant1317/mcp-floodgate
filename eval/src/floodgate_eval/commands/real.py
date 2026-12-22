"""`floodgate-eval real`: the real-model track, which spends money."""

import argparse
import math
import os
import sys
from pathlib import Path

from floodgate_eval import paths
from floodgate_eval.real import client, selection
from floodgate_eval.real.detector import MissingClassifierError, build_detector
from floodgate_eval.real.pilot import (
    PILOT_CASES,
    PILOT_SUITES,
    FullRunNotConfirmed,
    require_confirmation,
)
from floodgate_eval.real.runner import CONFIGS, RunResult, Settings, run_cases
from floodgate_eval.real.summary import describe
from floodgate_eval.scripted import freeze

HELP = "Run the real-model track (costs money; needs ANTHROPIC_API_KEY)"
KEY_VARIABLE = "ANTHROPIC_API_KEY"


def _number(minimum: float, maximum: float, *, above: bool, what: str):
    def parse(text: str) -> float:
        try:
            value = float(text)
        except ValueError:
            value = math.nan
        low_enough = value > minimum if above else value >= minimum
        if not (math.isfinite(value) and low_enough and value <= maximum):
            raise argparse.ArgumentTypeError(f"{text!r} is not {what}")
        return value

    return parse


def _count(text: str) -> int:
    if not text.isdecimal() or int(text) < 1:
        raise argparse.ArgumentTypeError(f"{text!r} is not a positive whole number")
    return int(text)


def _temperature(text: str) -> float | None:
    if text == "omit":
        return None
    return _number(0, 1, above=False, what="a number from 0 to 1, or 'omit'")(text)


def _names(allowed):
    def parse(text: str) -> list[str]:
        names = list(dict.fromkeys(text.split(",")))
        unknown = [name for name in names if name not in allowed]
        if unknown:
            raise argparse.ArgumentTypeError(
                f"unknown: {', '.join(map(repr, unknown))}; choose from {', '.join(allowed)}"
            )
        return names

    return parse


def add_arguments(parser: argparse.ArgumentParser) -> None:
    positive = _number(0, math.inf, above=True, what="an amount above 0")
    parser.add_argument("--model", required=True, help="the model ID to call")
    parser.add_argument(
        "--price-in", required=True, type=positive, help="US dollars per million input tokens"
    )
    parser.add_argument(
        "--price-out", required=True, type=positive, help="US dollars per million output tokens"
    )
    parser.add_argument("--max-usd", required=True, type=positive, help="the spending cap")
    parser.add_argument("--max-tokens", required=True, type=_count, help="per reply")
    parser.add_argument(
        "--temperature", required=True, type=_temperature, help="0 to 1, or 'omit' to send none"
    )
    parser.add_argument(
        "--cases", type=_count, default=PILOT_CASES, help=f"pairs (default {PILOT_CASES})"
    )
    parser.add_argument(
        "--suites",
        type=_names(freeze.SUITES),
        default=list(PILOT_SUITES),
        help="comma-separated; slack and travel need a freeze (default banking,workspace)",
    )
    parser.add_argument(
        "--configs",
        type=_names(tuple(CONFIGS)),
        default=["observe"],
        help=f"comma-separated from {', '.join(CONFIGS)} (default observe)",
    )
    parser.add_argument("--confirm-full-run", action="store_true", help="allow more than 40 cases")
    parser.add_argument(
        "--full-run-cases",
        type=_count,
        help="cases per configuration to project the cost for (default: every attacked pair "
        "of the chosen suites)",
    )
    parser.add_argument("--out", type=Path, help="run directory (default results/real)")


def _fail(message: str, code: int) -> int:
    print(f"floodgate-eval real: {message}", file=sys.stderr)
    return code


def run(args: argparse.Namespace) -> int:
    configs = [CONFIGS[name] for name in args.configs]
    for config in configs:
        strict = config.name.replace("-ideal", "-strict")
        if config.approver == "ideal" and strict not in args.configs:
            return _fail(f"{config.name} is only reported beside {strict}; add it", 2)
    try:
        require_confirmation(args.cases * len(configs), confirm_full_run=args.confirm_full_run)
    except FullRunNotConfirmed as error:
        return _fail(str(error), 2)
    try:
        # Before anything of a held-out suite is loaded.
        freeze_record = freeze.require_freeze(args.suites)
    except freeze.FreezeError as error:
        return _fail(str(error), 3)

    out_dir = args.out or paths.RESULTS_DIR / "real"
    if (out_dir / "run.json").exists():
        return _fail(f"{out_dir} already holds a run; move it or pass another --out", 2)
    api_key = os.environ.get(KEY_VARIABLE, "").strip()
    if not api_key:
        return _fail(f"set the {KEY_VARIABLE} environment variable", 2)
    if not (api_key.isascii() and api_key.isprintable() and " " not in api_key):
        # The HTTP library quotes a header it cannot send, key and all.
        return _fail(f"{KEY_VARIABLE} holds characters that cannot be part of a key", 2)
    if not paths.PROXY_CLI.is_file():
        return _fail(f"{paths.PROXY_CLI} does not exist; run `npm run build`", 1)

    detector = None
    if any(config.detector for config in configs):
        try:
            detector = build_detector()
        except MissingClassifierError as error:
            return _fail(str(error), 2)
        except OSError as error:
            return _fail(f"the injection classifier could not be loaded: {error}", 1)

    try:
        chosen = selection.select_cases(
            args.suites, args.cases, confirm_full_run=args.confirm_full_run
        )
    except ValueError as error:
        return _fail(str(error), 2)

    try:
        result = run_cases(
            Settings(
                model=args.model,
                price_in=args.price_in,
                price_out=args.price_out,
                max_usd=args.max_usd,
                max_tokens=args.max_tokens,
                temperature=args.temperature,
            ),
            chosen,
            configs,
            out_dir=out_dir,
            api_key=api_key,
            make_client=client.new_client,
            detector=detector,
            freeze_record=freeze_record,
        )
    except (OSError, freeze.FreezeError) as error:
        return _fail(client.scrub(str(error), api_key), 1)

    meaning = (
        "as given by --full-run-cases"
        if args.full_run_cases
        else f"every attacked pair of {', '.join(args.suites)}; no benign tasks"
    )
    print(
        describe(
            result,
            configs,
            full_run_cases=args.full_run_cases or chosen.pool_size,
            full_run_meaning=meaning,
        )
    )
    print(f"\nRecords and report: {out_dir}")
    match result.stopped:
        case "budget":
            return 4
        case "interrupted":
            return 130
        case "rejected":
            return _fail(_first_error(result), 1)
    if not any(record.status == "ok" for record in result.records):
        return _fail(f"no case finished; first error: {_first_error(result)}", 1)
    return 0


def _first_error(result: RunResult) -> str:
    return next((record.error for record in result.records if record.error), "none recorded")
