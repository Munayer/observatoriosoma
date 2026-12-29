"""Command line.

    soma demo            run the simulated site end to end
    soma ledger verify   check the evidence chain and the case files against it
    soma ledger anchor   print the receipt to leave with a third party
    soma case show       print a case and its dossiers
    soma notice          emit the administrative notice for a case
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .cases import CaseIntegrityError, CaseRegister
from .dossier import SyntheticEvidenceError


def main(argv=None) -> int:
    try:
        return _main(argv)
    except CaseIntegrityError as e:
        print(f"integrity check failed: {e}", file=sys.stderr)
        return 2


def _main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="soma", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)

    d = sub.add_parser("demo", help="run the simulated site end to end")
    d.add_argument("--out", default="data/out")
    d.add_argument("--seed", type=int, default=20260819)

    lv = sub.add_parser("ledger", help="evidence ledger operations")
    lv.add_argument("action", choices=["verify", "anchor", "head", "list"])
    lv.add_argument("--root", default="data/out/cases")
    lv.add_argument("--anchor", metavar="FILE",
                    help="with verify: an anchor issued earlier and kept elsewhere")

    cs = sub.add_parser("case", help="inspect a case")
    cs.add_argument("action", choices=["show", "list", "annex", "notice", "public"])
    cs.add_argument("--root", default="data/out/cases")
    cs.add_argument("--id", default="")

    args = ap.parse_args(argv)

    if args.cmd == "demo":
        from .pipeline import run_demo
        r = run_demo(args.out, seed=args.seed)
        print(f"site      {r.site_id}")
        print(f"scenes    {r.scenes}")
        print(f"disturbed {r.verdict.total_disturbed_ha:,.1f} ha")
        print(f"outside   {r.verdict.outside_title_ha:,.1f} ha "
              f"(+{r.verdict.indeterminate_ha:,.1f} ha indeterminate)")
        for ov in r.verdict.restricted_overlaps:
            print(f"overlap   {ov['overlap_ha']:,.1f} ha in {ov['name']}")
        print(f"growth    {r.trend.current_rate_per_month:,.2f} ha/month now"
              + (f", rate change at {r.trend.breakpoint}" if r.trend.breakpoint else ""))
        print(f"case      {r.case.case_id} [{r.case.state.value}]")
        print(f"outputs   {args.out}")
        return 0

    if args.cmd == "ledger":
        reg = CaseRegister(args.root)
        if args.action == "verify":
            anchor = None
            if args.anchor:
                try:
                    anchor = json.loads(Path(args.anchor).read_text(encoding="utf-8"))
                    if not isinstance(anchor, dict):
                        raise ValueError("not a JSON object")
                except (OSError, ValueError) as e:
                    print(f"cannot read the anchor: {e}", file=sys.stderr)
                    return 1
            report = reg.verify(anchor)
            print(json.dumps(report, indent=2, ensure_ascii=False))
            if anchor is None:
                print("no anchor given: this cannot show whether the ledger and the case "
                      "files were cut back or rewritten together", file=sys.stderr)
            return 0 if report["intact"] else 2
        if args.action == "anchor":
            report = reg.verify()
            if not report["intact"]:
                print("refusing to anchor: " + "; ".join(report["problems"]),
                      file=sys.stderr)
                return 2
            print(json.dumps(reg.ledger.anchor(), indent=2))
            return 0
        if args.action == "head":
            print(reg.ledger.head())
            return 0
        for e in reg.ledger.entries():
            event = e.get("record") == "case_event"
            print(f"{e['event_id' if event else 'manifest_id']}  {e['created_utc']}  "
                  f"{e['site_id']}  {e['entry_hash' if event else 'manifest_hash'][:16]}…"
                  + (f"  {e['case_id']} [{e['state']}]" if event else ""))
        return 0

    if args.cmd == "case":
        reg = CaseRegister(args.root)
        if args.action == "list":
            for c in reg.all_cases():
                print(f"{c.case_id}  {c.state.value:<14} {c.severity:<8} {c.site_id}  "
                      f"{c.holder}")
            return 0
        if not args.id:
            print("--id is required", file=sys.stderr)
            return 1
        c = reg.load(args.id)
        if args.action == "show":
            print(json.dumps(c.to_dict(), indent=2, ensure_ascii=False))
            return 0
        annex = Path(args.root).parent / f"{c.case_id}_technical_annex.md"
        if args.action == "annex":
            print(annex.read_text(encoding="utf-8") if annex.exists()
                  else "no annex on disk; re-run the pipeline")
            return 0
        if args.action == "public":
            card = Path(args.root).parent / f"{c.case_id}_public_card.json"
            print(card.read_text(encoding="utf-8") if card.exists() else "{}")
            return 0
        if args.action == "notice":
            print("Rebuilding a notice requires the run context; use the pipeline API. "
                  "This subcommand exists to make the guard visible:", file=sys.stderr)
            try:
                raise SyntheticEvidenceError(
                    "notices are never issued from the CLI against a stored case "
                    "without re-verifying the evidence chain"
                )
            except SyntheticEvidenceError as e:
                print(str(e), file=sys.stderr)
                return 3
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
