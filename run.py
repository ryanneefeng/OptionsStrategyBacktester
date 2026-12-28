"""Cross-platform entry point for the V2 research pipeline."""

import argparse
import json
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent
STAGES = ("development", "validation", "holdout")
POLICIES = ("conservative_extended", "indicative_midpoint", "strict")
ACTIONS = {
    "demo": "Run the synthetic demonstration",
    "backtest": "Backtest one stage using authorized local data",
    "analytics": "Analyze an existing replay",
    "simulate": "Run portfolio and GBM simulations with metrics (no figures by default)",
    "visualize": "Generate figures with metrics and simulations",
    "settings": "View or configure experiment settings",
    "all": "Run one historical stage and generate its research report",
}


def parser():
    p = argparse.ArgumentParser(description="Options Strategy Backtester V2. No arguments opens the menu.",
                                allow_abbrev=False)
    actions = p.add_mutually_exclusive_group(required=True)
    for action, label in ACTIONS.items():
        actions.add_argument("--" + action, dest="action", action="store_const", const=action, help=label)
    p.add_argument("--output", type=Path, help="External destination (default ~/OptionsResearch/<timestamp>)")
    p.add_argument("--replay", type=Path, help="Existing Schema 4 root for analysis")
    p.add_argument("--cost-replay", type=Path, help="Separate matched cost variant for analysis")
    p.add_argument("--dataset", type=Path, help="Authorized external Phase 1 directory")
    p.add_argument("--pm-code", help="Locally verified PM settlement code")
    p.add_argument("--replay-config", type=Path, default=ROOT / "configs/phase-4.json")
    p.add_argument("--config", "--analytics-config", type=Path, default=ROOT / "configs/phase-5.json")
    p.add_argument("--stage", choices=STAGES, help="One replay stage or last stage to analyze")
    p.add_argument("--policy", choices=POLICIES)
    for key in ("paths", "horizon", "length", "seed"):
        p.add_argument("--" + key, type=int)
    p.add_argument("--figures", action=argparse.BooleanOptionalAction)
    return p


def read(path):
    obj = json.loads(path.read_text(encoding="utf-8-sig"))
    if not isinstance(obj, dict):
        raise ValueError(f"Expected a JSON object in {path}")
    return obj


def external(*paths):
    seen = [ROOT]
    for path in paths:
        if path is None:
            continue
        path = path.resolve()
        if any(path.is_relative_to(other) or other.is_relative_to(path) for other in seen):
            raise ValueError("Use separate external directories outside the repository")
        seen.append(path)


def log(message):
    print(message, flush=True)


def summary(report, cfg):
    rows = read(report / cfg.stage / "metrics.json")
    log(f"\n{cfg.stage.capitalize()}  |  {cfg.policy}  |  {len(rows)} portfolios")
    log(f"{'Strategy':26} {'PnL (USD)':>12} {'Trades':>7} {'Coverage':>10}")
    for name, row in rows.items():
        pnl = row["metrics"]["cumulative_pnl"]["value"]
        value = "unknown" if pnl is None else f"{pnl:,.2f}"
        log(f"{name:26} {value:>12} {row['completed_trades']:7} {row['coverage']:10.2%}")
    log(f"Report and methodology: {report}")
    log(f"Development simulations: {report / 'development/simulation'}")
    if cfg.figures:
        for stage in STAGES[:STAGES.index(cfg.stage)+1]:
            log(f"Figures: {report / stage / 'figures'}")
    log("Review audit warnings and sample sizes before interpreting results.")


def execute(args):
    from src.analytics.runner import Config, run as analyze
    from src.demo import PERIOD, PM, generate
    from src.replay.config import parse_config
    from src.replay.runner import run as replay_stage

    demo = args.action == "demo"
    historical = args.action in ("backtest", "all")
    analyze_only = args.action in ("analytics", "simulate", "visualize")
    options = read(args.config)
    if args.action == "simulate":
        options["figures"] = False
    elif args.action == "visualize":
        options["figures"] = True
    for k in ("stage", "policy", "paths", "horizon", "length", "seed", "figures"):
        if getattr(args, k) is not None:
            options[k] = getattr(args, k)
    if args.action == "settings":
        print(json.dumps(dict(replay=read(args.replay_config), analytics=options), indent=2))
        return
    if not historical and (args.dataset is not None or args.pm_code is not None):
        raise ValueError("Only --backtest and --all accept --dataset and --pm-code")
    if not analyze_only and (args.replay or args.cost_replay):
        raise ValueError("--replay and --cost-replay require an existing-replay analysis action")
    if analyze_only and not args.replay:
        raise ValueError("Supply --replay pointing to the experiment directory")
    if historical and (not args.dataset or not args.pm_code):
        raise ValueError("Supply --dataset and a verified --pm-code for authorized replay")
    output = args.output or (Path.home() / "OptionsResearch" /
                             datetime.now().strftime("%Y%m%d-%H%M%S-%f"))
    output = output.expanduser().resolve()
    external(output, args.dataset, args.replay, args.cost_replay)
    if analyze_only:
        manifest = read(args.replay / "experiment.json")
        demo_source = manifest["settings"]["pm_code"] == PM
    else:
        demo_source = demo
    if options.get("synthetic") and not demo_source:
        raise ValueError("Refusing a synthetic label on a historical experiment")
    options["synthetic"] = demo_source
    cfg = Config(**options)
    stage = cfg.stage
    if demo and stage != "development":
        raise ValueError("The demonstration is development only")
    if historical and args.pm_code == PM:
        raise ValueError("The demo settlement code is reserved for generated inputs")
    if historical and stage != "development" and args.output is None:
        raise ValueError("Supply --output pointing to the prior experiment")
    if output.exists() and not (historical and stage != "development"):
        raise FileExistsError(f"Choose a new destination. Already exists at {output}")
    replay = output / "replay" if demo or args.action == "all" else output
    report = output / "reports" / stage if args.action == "all" else output
    if demo:
        report = output / "report"
    if analyze_only:
        replay = args.replay
    if demo or historical:
        plan = read(args.replay_config)
        dataset = output / "market" if demo else args.dataset
        if demo:
            # The generated tenors and coverage are specific to the baseline.
            baseline = read(ROOT / "configs/phase-4.json")
            for key in ("commission", "slippage"):
                if key in plan:
                    baseline[key] = plan[key]
            if plan != baseline:
                raise ValueError("Only commission and slippage can vary in a demo replay plan")
            parse_config(dict(plan, pm_code=PM, periods=[PERIOD]))
            log(f"Synthetic illustration. Generating prices and option chains in {dataset}")
            plan = generate(dataset, plan)
        else:
            plan["pm_code"] = args.pm_code
            settings, periods = parse_config(plan)
            period = next((v for v in periods if v.stage == stage), None)
            if period is None:
                raise ValueError("Stage absent from replay configuration")
            files = ["manifest.json", "underlying.parquet"]
            if settings.diagnostic_yield:
                files.append("curves.parquet")
            files.extend(f"options/{year}.parquet" for year in range(period.start.year, period.end.year+1))
            for name in files:
                if not (dataset / name).is_file():
                    raise FileNotFoundError(f"Missing Phase 1 file {dataset / name}")
            external(dataset, replay)
            if (replay / stage).exists() or (args.action == "all" and report.exists()):
                raise FileExistsError("Stage or report already exists. Choose a fresh experiment.")
            if args.action == "all":
                external(replay, report, dataset)
        log(f"Replaying {stage} into {replay}")
        replay_stage(dataset, replay, plan, stage)
        log(f"Replay completed. Review {replay / stage / 'complete.json'}")
        if args.action == "backtest":
            return
    if demo_source:
        log("Synthetic data only. Results illustrate methodology.")
    analyze(replay, report, cfg, args.cost_replay, progress=log)
    summary(report, cfg)


def dispatch(args):
    try:
        import duckdb
        execute(args)
    except ImportError as exc:
        print(f"Missing dependency ({exc}). Run python -m pip install -r requirements.txt "
              "-r requirements-ivydb.txt", file=sys.stderr)
        return 2
    except (ValueError, TypeError, KeyError, OSError, ArithmeticError, RuntimeError, duckdb.Error) as exc:
        print(f"Cannot complete research run. {exc}", file=sys.stderr)
        return 2
    return 0


def menu(p):
    defaults = {}
    while True:
        print("\nOptions Strategy Backtester V2")
        for i, label in enumerate(ACTIONS.values(), 1):
            print(f"  {i}. {label}")
        choice = input("  0. Exit\nChoice: ").strip()
        if choice == "0":
            return 0
        if choice not in ("1", "2", "3", "4", "5", "6", "7"):
            print("Choose 0 through 7.")
            continue
        action = list(ACTIONS)[int(choice)-1]
        args = p.parse_args(["--" + action])
        if action == "settings":
            print("Current session overrides", defaults)
            dispatch(args)
            print("Enter a value or leave blank to keep the current setting.")
            for key in ("paths", "horizon", "length", "seed", "policy"):
                value = input(key + ": ").strip()
                if value:
                    if key == "policy" and value in POLICIES:
                        defaults[key] = value
                    elif key != "policy" and value.isdecimal() and (int(value) or key == "seed"):
                        defaults[key] = int(value)
                    else:
                        print("Invalid setting. Kept previous value.")
            continue
        vars(args).update(defaults)
        if action in ("backtest", "all"):
            args.dataset = Path(input("Authorized Phase 1 directory: ").strip()).expanduser()
            args.pm_code = input("Verified PM code: ").strip()
        elif action != "demo":
            args.replay = Path(input("Schema 4 replay directory: ").strip()).expanduser()
        if action != "demo":
            args.stage = input("Stage [development]: ").strip() or "development"
        destination = input("Output directory [automatic for a new run]: ").strip()
        if destination:
            args.output = Path(destination)
        dispatch(args)


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    p = parser()
    try:
        return dispatch(p.parse_args(argv)) if argv else menu(p)
    except (KeyboardInterrupt, EOFError):
        print("\nExiting.")
        return 130


if __name__ == "__main__":
    sys.exit(main())
