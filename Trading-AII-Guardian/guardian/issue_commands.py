"""Human-in-the-loop issue controls over the private Guardian Telegram chat."""
from __future__ import annotations

import json
import math
import re
from datetime import datetime, timezone
from typing import Any

from .audit_store import (
    get_issue, get_runtime_state, recent_issues, update_issue_status, set_runtime_state,
    recent_improvement_proposals, get_improvement_proposal,
    update_improvement_proposal_status, recent_purpose_inventories,
    get_trace_event_page, record_paper_economic_terms,
    paper_observations_with_economic_terms,
)
from .notifications import configured_chat_id, poll_telegram_updates, send_telegram
from .health import check_health
from .sandbox import run_proposal_sandbox
from .backtest import run_source_walk_forward
from .llm_analysis import get_brain_status
from .memory import recent_memory, record_memory_event
from .paper import paper_summary
from .economics import summarize_paper_observations

ISSUE_ID = re.compile(r"^guardian-[0-9a-f]{24}$")
PROPOSAL_ID = re.compile(r"^guardian-proposal-[0-9a-f]{12}$")
TRACE_ID = re.compile(r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$")


def _record_memory_safely(issue_id: str, event_kind: str, event_key: str,
                          metadata: dict[str, Any]) -> None:
    """Best-effort audit append; a memory write failure never blocks user controls."""
    fingerprint = issue_id.removeprefix("guardian-")[:64]
    try:
        record_memory_event(
            issue_id=issue_id, fingerprint=fingerprint, event_kind=event_kind,
            event_key=event_key, metadata=metadata,
        )
    except Exception:
        # Existing issue/proposal decision storage remains authoritative.
        return


def _reply_for_command(text: str) -> str | None:
    parts = text.strip().split(maxsplit=2)
    command = parts[0].split("@", 1)[0].lower() if parts else ""
    if command in {"/help", "/start"}:
        return (
            "Trading-AII Guardian commands:\n"
            "/issues — recent open issues\n"
            "/memory guardian-<24hex> — issue recurrence and audit history\n"
            "/paper [days] — read-only paper ledger summary (default 30 days)\n"
            "/paper-terms TRACE_ID STAKE PAYOUT_RATE [FEE] [SLIPPAGE_BPS] — save explicit assumptions\n"
            "/paper-economics [days] STARTING_EQUITY — calculate estimated monetary metrics\n"
            "/ack guardian-<24hex> [note] — acknowledge; suppress ordinary repeats\n"
            "/ignore guardian-<24hex> [note] — suppress unless critical risk\n"
            "/fixed guardian-<24hex> [note] — you report a fix; Guardian has NOT verified it\n"
            "/reopen guardian-<24hex> [note] — ask Guardian to investigate again\n"
            "/proposals — show saved improvement proposals\n"
            "/approve-test guardian-proposal-<12hex> — approve isolated testing only\n"
            "/run-validation guardian-proposal-<12hex> SYMBOL BUY|SELL TIMEFRAME — run approved pinned reproducibility sandbox\n"
            "/reject-proposal guardian-proposal-<12hex> — reject the proposal\n"
            "/mode — show current mode\n"
            "/mode observer|investigator|improvement — change Guardian operating mode\n"
            "/health — Guardian database, trace-writer and system health summary\n"
            "/brain — local/cloud diagnostic model availability and circuit-breaker status\n"
            "/purpose [function_name] — source function purpose and runtime-observation map\n"
            "/validate SYMBOL BUY|SELL TIMEFRAME — read-only ML walk-forward evaluation\n"
            "/trace TRACE_ID [page] — inspect calculation events for a signal"
        )
    if command == "/memory":
        if len(parts) < 2 or not ISSUE_ID.fullmatch(parts[1]):
            return "ব্যবহার: /memory guardian-<24hex>"
        try:
            history = recent_memory(parts[1], limit=20)
        except Exception as exc:
            return f"Audit memory পড়া যায়নি ({type(exc).__name__})। Guardian database health পরীক্ষা করুন।"
        if not history:
            return "এই issue-এর জন্য এখনো কোনো audit memory নেই।"
        lines = [f"Guardian Audit Memory: {parts[1]}"]
        for item in history:
            meta = item.get("metadata") or {}
            stamp = item.get("created_at")
            if hasattr(stamp, "isoformat"):
                stamp = stamp.isoformat()
            lines.append(
                f"- {stamp} | {item.get('event_kind')} | "
                f"{meta.get('component', 'n/a')} | {meta.get('severity', 'n/a')} | "
                f"{meta.get('status', meta.get('validation_status', meta.get('decision', 'n/a')))}"
            )
            if meta.get("hypothesis_summary"):
                lines.append(
                    f"  Hypothesis (not confirmed): {meta['hypothesis_summary']} "
                    f"[{meta.get('confidence_band', 'unknown')}]"
                )
            if meta.get("decision"):
                lines.append(f"  User decision: {meta['decision']} | Proposal: {meta.get('proposal_id', 'n/a')}")
            if meta.get("validation_status"):
                lines.append(
                    f"  Validation: {meta['validation_status']} | "
                    f"{meta.get('market_symbol', 'n/a')} {meta.get('market_side', '')} "
                    f"{meta.get('timeframe', '')} | samples={meta.get('sample_count', 'n/a')} "
                    f"folds={meta.get('fold_count', 'n/a')} | OOS accuracy={meta.get('accuracy_percent', 'n/a')}"
                )
        lines.append("পুরোনো একই fingerprint-এর ঘটনা একই root cause প্রমাণ করে না; প্রতিবার নতুন evidence যাচাই করতে হবে।")
        return "\n".join(lines)
    if command == "/paper-terms":
        args = text.strip().split()
        if len(args) not in {4, 5, 6} or not TRACE_ID.fullmatch(args[1]):
            return "ব্যবহার: /paper-terms TRACE_ID STAKE PAYOUT_RATE [FEE] [SLIPPAGE_BPS]"
        try:
            stake = float(args[2])
            payout = float(args[3])
            fee = float(args[4]) if len(args) >= 5 else 0.0
            slippage = float(args[5]) if len(args) >= 6 else 0.0
            created = record_paper_economic_terms(
                args[1], stake=stake, payout_rate=payout,
                fee=fee, slippage_bps=slippage,
            )
        except (ValueError, TypeError) as exc:
            return f"Terms সংরক্ষণ হয়নি: {str(exc)[:180]}"
        except Exception as exc:
            return f"Terms সংরক্ষণ হয়নি ({type(exc).__name__}); Guardian DB পরীক্ষা করুন।"
        return (
            ("নতুন economic terms সংরক্ষিত হয়েছে।" if created else "একই economic terms আগে থেকেই আছে; কোনো পরিবর্তন হয়নি.")
            + "\nTerms immutable; ভুল হলে নতুন trace/corrected source evidence ছাড়া overwrite করা যাবে না।"
        )
    if command == "/paper-economics":
        args = text.strip().split()
        if len(args) not in {2, 3}:
            return "ব্যবহার: /paper-economics [days] STARTING_EQUITY"
        try:
            if len(args) == 2:
                days, starting_equity = 30, float(args[1])
            else:
                days, starting_equity = int(args[1]), float(args[2])
            if not 1 <= days <= 365 or not math.isfinite(starting_equity) or starting_equity <= 0:
                raise ValueError("invalid days or starting equity")
            observations, terms = paper_observations_with_economic_terms(days)
            report = summarize_paper_observations(
                observations, terms, starting_equity=starting_equity,
            )
        except (ValueError, TypeError) as exc:
            return f"ব্যবহার/ইনপুট ভুল: {str(exc)[:160]}"
        except Exception as exc:
            return f"Paper economics পড়া যায়নি ({type(exc).__name__}); Guardian DB পরীক্ষা করুন।"
        economics = report.get("economics")
        if not economics:
            return (
                f"Matched eligible trades: 0 | Missing terms: {report['missing_terms_count']} | "
                f"Integrity excluded: {report['integrity_excluded_count']}\n"
                "কোনো monetary estimate নেই; আগে matched trace-এর জন্য explicit /paper-terms দিন।"
            )
        return (
            f"Paper economics ({days} days) — {report['status']}\n"
            f"Eligible: {report['eligible_trade_count']} | Missing terms: {report['missing_terms_count']} | "
            f"Integrity excluded: {report['integrity_excluded_count']}\n"
            f"Net P&L: {economics['net_pnl']:.4f} | Expectancy/trade: {economics['expectancy_per_trade']:.4f}\n"
            f"Profit factor: {economics['profit_factor']} | Max drawdown: {economics['max_drawdown']:.4f} "
            f"({economics['max_drawdown_percent_of_peak_equity']:.2f}%)\n"
            "এটি explicit stake/payout/fee/slippage assumption-ভিত্তিক estimate; broker statement বা live P&L নয়।"
        )
    if command == "/paper":
        if len(parts) > 2:
            return "ব্যবহার: /paper [days] — 1 থেকে 365 দিনের মধ্যে দিন দিন।"
        try:
            days = int(parts[1]) if len(parts) == 2 else 30
            if not 1 <= days <= 365:
                return "দিনের সংখ্যা 1 থেকে 365-এর মধ্যে হতে হবে।"
            report = paper_summary(days)
        except (ValueError, TypeError):
            return "দিনের সংখ্যা 1 থেকে 365-এর মধ্যে হতে হবে।"
        except Exception as exc:
            return f"Paper ledger পড়া যায়নি ({type(exc).__name__})। Guardian database health পরীক্ষা করুন।"
        rate = report["win_rate_percent"]
        avg = report["average_gross_return_percent"]
        segments = report.get("breakdown") or []
        segment_lines = "\n".join(
            f"{item['symbol']} {item['timeframe']}: n={item['matched_total']} "
            f"win={item['win_rate_percent'] if item['win_rate_percent'] is not None else 'n/a'}%"
            for item in segments[:5]
        ) or "No integrity-matched asset/timeframe segments yet."
        return (
            f"Guardian read-only Paper Ledger | Last {days} days\n"
            f"Source observations: {report['total']} | Integrity matched: {report['matched_total']}\n"
            f"MATCHED — WIN {report['wins']} | LOSS {report['losses']} | DRAW {report['draws']}\n"
            f"Decisive win rate: {rate if rate is not None else 'Unavailable'}% | "
            f"Average gross price return: {avg if avg is not None else 'Unavailable'}%\n"
            f"Price/result mismatches: {report['result_price_mismatches']}\n"
            f"Top asset/timeframe segments:\n{segment_lines}\n"
            "কোনো broker order বা capital ব্যবহার হয়নি। Spread/fees/slippage বাদ; "
            "Twelve Data ফল broker/platform settlement থেকে আলাদা হতে পারে। এটি full strategy backtest নয়।"
        )
    if command == "/trace":
        if len(parts) < 2 or not TRACE_ID.fullmatch(parts[1]):
            return "ব্যবহার: /trace <UUID> [page] — signal message-এর Guardian Trace ID দিন।"
        try:
            page = int(parts[2]) if len(parts) > 2 else 1
            total, events = get_trace_event_page(parts[1], page=page, page_size=2)
        except (ValueError, TypeError):
            return "Trace ID অথবা page number সঠিক নয়।"
        except Exception as exc:
            return f"Trace পড়া যায়নি ({type(exc).__name__}). Guardian database health পরীক্ষা করুন।"
        if total == 0:
            return "এই Trace ID-তে কোনো calculation event পাওয়া যায়নি।"
        pages = (total + 1) // 2
        if not events:
            return f"এই Trace-এর page {page} নেই। মোট page: {pages}."
        lines = [f"Trace {parts[1]} | Events: {total} | Page {page}/{pages}"]
        for index, event in enumerate(events, start=(page - 1) * 2 + 1):
            occurred = event.get("occurred_at")
            if hasattr(occurred, "isoformat"):
                occurred = occurred.isoformat()
            lines.append(
                f"\n#{index} {occurred} | {event.get('component')}/{event.get('operation')} "
                f"[{event.get('status')}] | {event.get('duration_ms')} ms"
            )
            payload = event.get("payload") or {}
            for key in ("inputs", "parameters", "intermediates", "outputs", "decision", "data_quality"):
                if key in payload:
                    value = json.dumps(payload[key], ensure_ascii=False, default=str, separators=(",", ":"))
                    if len(value) > 220:
                        value = value[:217] + "..."
                    lines.append(f"{key}: {value}")
        if page < pages:
            lines.append(f"Next page: /trace {parts[1]} {page + 1}")
        lines.append("Trace values are bounded/redacted summaries; check completeness markers before treating them as full calculation capture.")
        return "\n".join(lines)
    if command == "/validate":
        args = text.strip().split()
        if len(args) != 4:
            return "ব্যবহার: /validate EUR/USD BUY 1min — এটি শুধু read-only historical ML validation চালায়; live strategy বা trade বদলায় না।"
        symbol, side, timeframe = args[1], args[2].upper(), args[3]
        if side not in {"BUY", "SELL"}:
            return "Side অবশ্যই BUY অথবা SELL হতে হবে।"
        try:
            report = run_source_walk_forward(symbol, side, timeframe)
        except Exception as exc:
            return (
                "Read-only validation চালানো যায়নি। "
                f"কারণ: {type(exc).__name__}. "
                "TRADING_AII_READONLY_DATABASE_URL এবং Guardian database configuration যাচাই করুন।"
            )
        metrics = report.get("pooled_out_of_sample_metrics") or {}
        return (
            f"Walk-forward validation: {report.get('status')}\n"
            f"Market: {report.get('symbol')} | {report.get('side')} | {report.get('timeframe')}\n"
            f"Usable samples: {report.get('usable_samples', 0)} | "
            f"Rejected rows: {report.get('rejected_rows', 0)} | "
            f"Folds: {report.get('fold_count', 0)}\n"
            f"OOS accuracy: {metrics.get('accuracy_percent', 'Unavailable')}% | "
            f"Majority baseline: {metrics.get('majority_baseline_accuracy_percent', 'Unavailable')}%\n"
            f"Brier score: {metrics.get('brier_score', 'Unavailable')} | "
            f"Log loss: {metrics.get('log_loss', 'Unavailable')}\n"
            f"Persistence: {report.get('persistence_status', 'Unavailable')}\n"
            "এটি stored ML feature/outcome mapping পরীক্ষা করে, full strategy backtest নয় এবং লাভের নিশ্চয়তা নয়।"
        )
    if command == "/purpose":
        inventories = recent_purpose_inventories(10)
        if not inventories:
            return "Guardian-এর purpose inventory এখনো তৈরি হয়নি। GitHub source monitoring configure আছে কি না দেখুন।"
        query = parts[1].strip() if len(parts) > 1 else ""
        if query:
            matches = []
            for stored in inventories:
                inventory = stored.get("inventory") or {}
                for item in inventory.get("functions", []):
                    if query.lower() in {
                        str(item.get("qualified_name", "")).lower(),
                        str(item.get("function", "")).lower(),
                    }:
                        matches.append((stored, item))
            if not matches:
                return f"এই function Guardian purpose map-এ পাওয়া যায়নি: {query}"
            if len(matches) > 1:
                names = sorted({item.get("qualified_name", item.get("function")) for _, item in matches})
                return "একাধিক match পাওয়া গেছে। সঠিক qualified name ব্যবহার করুন:\n" + "\n".join(names[:15])
            stored, item = matches[0]
            return (
                f"Function: {item.get('qualified_name')}\n"
                f"Purpose: {item.get('purpose_summary')}\n"
                f"Category: {item.get('purpose_category')} "
                f"({item.get('purpose_confidence')})\n"
                f"Runtime: {item.get('runtime_observation')} | "
                f"Events: {item.get('runtime_event_count_in_supplied_window', 0)}\n"
                f"Static callers: {item.get('static_callers', 0)}\n"
                f"Calls: {', '.join(item.get('calls', [])[:12])}\n"
                f"Source: {stored.get('source_path')} @ {str(stored.get('commit_sha', ''))[:12]}"
            )
        stored = inventories[0]
        inventory = stored.get("inventory") or {}
        functions = inventory.get("functions", [])
        observed = sum(item.get("runtime_observation") == "OBSERVED" for item in functions)
        unseen = sum(item.get("runtime_observation") == "NOT_SEEN_IN_WINDOW" for item in functions)
        ambiguous = sum(item.get("runtime_observation") == "AMBIGUOUS_RUNTIME_MATCH" for item in functions)
        lines = [
            f"Purpose map: {stored.get('source_path')} @ {str(stored.get('commit_sha', ''))[:12]}",
            f"Functions: {inventory.get('function_count', len(functions))} | "
            f"Dependencies: {inventory.get('dependency_edge_count', 0)}",
            f"Runtime observed: {observed} | Not seen in window: {unseen} | Ambiguous: {ambiguous}",
            "Purpose labels are heuristic, not proof. /purpose function_name for details.",
        ]
        for item in functions[:12]:
            lines.append(
                f"- {item.get('qualified_name')}: {item.get('purpose_category')} | "
                f"{item.get('runtime_observation')}"
            )
        return "\n".join(lines)
    if command == "/brain":
        status = get_brain_status()
        lines = ["Guardian Hybrid Brain (diagnostics only):"]
        for provider, state in status.items():
            lines.append(
                f"- {provider}: {state.get('status')} | "
                f"failures={state.get('consecutive_failures')} | "
                f"cooldown_remaining={state.get('cooldown_remaining_seconds')}s"
            )
        lines.append(
            "Local inference is preferred when enabled. Cloud use requires explicit "
            "configuration; model output is advisory and cannot change live trading."
        )
        return "\n".join(lines)
    if command == "/health":
        report = check_health()
        checks = report.get("checks") or {}
        lines = [f"Guardian Health: {str(report.get('status', 'unknown')).upper()}"]
        for name, check in checks.items():
            status = str(check.get("status", "unknown")).upper()
            details = []
            for key in ("queue_size", "queue_capacity", "age_seconds",
                        "disk_free_percent", "system_memory_available_percent",
                        "error_events_last_hour", "events_last_hour"):
                if key in check:
                    details.append(f"{key}={check[key]}")
            suffix = " | " + ", ".join(details) if details else ""
            lines.append(f"- {name}: {status}{suffix}")
        lines.append("Health checks are observations, not proof of successful trading or signal profitability.")
        return "\n".join(lines)
    if command == "/mode":
        modes = {"observer", "investigator", "improvement"}
        current = get_runtime_state("guardian_mode", "observer").lower()
        if len(parts) == 1:
            return (
                f"Guardian mode: {current}.\n"
                "observer = read-only monitoring and alerts\n"
                "investigator = evidence-linked investigation\n"
                "improvement = investigation plus saved improvement proposals\n"
                "No mode can edit live code, change strategy or execute trades."
            )
        requested = parts[1].lower()
        if requested not in modes:
            return "Mode সঠিক নয়। ব্যবহার করুন: /mode observer, /mode investigator, অথবা /mode improvement"
        set_runtime_state("guardian_mode", requested)
        return (
            f"Guardian mode changed to {requested}. "
            "এই mode live code/strategy পরিবর্তন বা trade execution অনুমোদন করে না."
        )
    if command == "/proposals":
        items = recent_improvement_proposals(30)
        if not items:
            return "Guardian: এখনো কোনো Improvement Proposal নেই।"
        return "Guardian improvement proposals:\n" + "\n".join(
            f"{x['status']} | {x['risk_level']} | {x['proposal_id']} | {x['title']}"
            for x in items[:10]
        )
    if command == "/issues":
        items = [x for x in recent_issues(50)
                 if x["status"] in {"open", "investigating", "acknowledged", "user_reported_fixed"}][:8]
        if not items:
            return "Guardian: বর্তমানে কোনো Pending/Acknowledged issue পাওয়া যায়নি।"
        return "Guardian recent issues:\n" + "\n".join(
            f"{x['severity'].upper()} | {x['status']} | {x['issue_id']} | {x['title']}"
            for x in items
        )
    if command == "/run-validation":
        args = text.strip().split()
        if len(args) != 5 or not PROPOSAL_ID.fullmatch(args[1]):
            return "ব্যবহার: /run-validation guardian-proposal-<12hex> EUR/USD BUY 1min"
        proposal_id, symbol, side, timeframe = args[1], args[2], args[3].upper(), args[4]
        if side not in {"BUY", "SELL"}:
            return "Side অবশ্যই BUY অথবা SELL হতে হবে।"
        proposal = get_improvement_proposal(proposal_id)
        if not proposal:
            return f"Proposal পাওয়া যায়নি: {proposal_id}"
        if proposal.get("status") != "approved_for_testing":
            return (
                f"এই Proposal-এর status {proposal.get('status')}। "
                "শুধু approved_for_testing হলে validation চালানো যাবে।"
            )
        try:
            update_improvement_proposal_status(
                proposal_id, "testing",
                f"User-approved pinned reproducibility sandbox started for {symbol} {side} {timeframe}",
            )
        except (ValueError, KeyError) as exc:
            return f"Proposal state পরিবর্তন করা যায়নি ({type(exc).__name__})।"
        try:
            report = run_proposal_sandbox(proposal, symbol, side, timeframe)
        except Exception as exc:
            try:
                update_improvement_proposal_status(
                    proposal_id, "failed",
                    f"Read-only validation could not complete: {type(exc).__name__}",
                )
            except Exception:
                pass
            _record_memory_safely(
                str(proposal.get("issue_id", "guardian-unknown")),
                "validation_result",
                f"validation:{proposal_id}:failed:{datetime.now(timezone.utc).isoformat()}",
                {
                    "proposal_id": proposal_id, "validation_status": "failed",
                    "market_symbol": symbol, "market_side": side, "timeframe": timeframe,
                    "note_code": type(exc).__name__,
                },
            )
            return (
                "অনুমোদিত read-only validation সম্পন্ন হয়নি। "
                f"কারণ: {type(exc).__name__}. Proposal failed হিসেবে চিহ্নিত হয়েছে; "
                "কোনো live code/strategy পরিবর্তন হয়নি।"
            )
        metrics = report.get("pooled_out_of_sample_metrics") or {}
        if report.get("sandbox_status") != "REPRODUCIBLE_FOR_HUMAN_REVIEW":
            try:
                update_improvement_proposal_status(
                    proposal_id, "failed",
                    "Sandbox replay was not reproducible; progression blocked.",
                )
            except Exception:
                pass
        _record_memory_safely(
            str(proposal.get("issue_id", "guardian-unknown")),
            "validation_result",
            f"validation:{proposal_id}:completed:{datetime.now(timezone.utc).isoformat()}",
            {
                "proposal_id": proposal_id,
                "validation_status": report.get("sandbox_status", "completed_for_human_review"),
                "proposal_sha256": report.get("proposal_sha256"),
                "dataset_sha256": report.get("dataset_sha256"),
                "replay_sha256": report.get("replay_sha256"),
                "source_commit_sha": (report.get("source_version") or {}).get("commit_sha"),
                "reproducible": report.get("reproducible"),
                "market_symbol": symbol, "market_side": side, "timeframe": timeframe,
                "sample_count": report.get("usable_samples", 0),
                "fold_count": report.get("fold_count", 0),
                "accuracy_percent": metrics.get("accuracy_percent"),
                "majority_baseline_accuracy_percent": metrics.get("majority_baseline_accuracy_percent"),
                "brier_score": metrics.get("brier_score"),
                "log_loss": metrics.get("log_loss"),
            },
        )
        return (
            f"Approved validation executed for {proposal_id}.\n"
            f"Status: {report.get('status')} | Market: {report.get('symbol')} "
            f"{report.get('side')} {report.get('timeframe')}\n"
            f"Samples: {report.get('usable_samples', 0)} | Folds: {report.get('fold_count', 0)}\n"
            f"OOS accuracy: {metrics.get('accuracy_percent', 'Unavailable')}% | "
            f"Majority baseline: {metrics.get('majority_baseline_accuracy_percent', 'Unavailable')}%\n"
            f"Brier: {metrics.get('brier_score', 'Unavailable')} | "
            f"Log loss: {metrics.get('log_loss', 'Unavailable')}\n"
            f"Sandbox: {report.get('sandbox_status', 'unknown')} | Reproducible: {report.get('reproducible')}\n"
            f"Source commit: {(report.get('source_version') or {}).get('commit_sha', 'Unavailable')}\n"
            f"Dataset SHA-256: {str(report.get('dataset_sha256', 'Unavailable'))[:16]}...\n"
            f"Proposal remains in {'testing for human review' if report.get('sandbox_status') == 'REPRODUCIBLE_FOR_HUMAN_REVIEW' else 'failed; progression blocked'}. "
            f"Validation report: {report.get('persistence_status', 'not persisted')}.\n"
            "এটি existing ML feature/outcome mapping-এর read-only reproducibility পরীক্ষা; proposed patch execute করে না, "
            "full strategy backtest নয় এবং live code/strategy release অনুমোদন করে না।"
        )
    if command in {"/approve-test", "/reject-proposal"}:
        if len(parts) < 2 or not PROPOSAL_ID.fullmatch(parts[1]):
            return "Proposal ID সঠিক নয়। /proposals দিয়ে ID দেখুন।"
        proposal_id = parts[1]
        proposal = get_improvement_proposal(proposal_id)
        if not proposal:
            return f"Proposal পাওয়া যায়নি: {proposal_id}"
        status = "approved_for_testing" if command == "/approve-test" else "rejected"
        try:
            update_improvement_proposal_status(proposal_id, status, parts[2] if len(parts) > 2 else None)
            _record_memory_safely(
                str(proposal.get("issue_id", "guardian-unknown")),
                "proposal_decision",
                f"proposal-decision:{proposal_id}:{status}:{datetime.now(timezone.utc).isoformat()}",
                {"proposal_id": proposal_id, "decision": status, "status": status},
            )
        except ValueError as exc:
            return f"এই Proposal transition অনুমোদিত নয়: {exc}"
        if status == "approved_for_testing":
            return (
                f"{proposal_id} — isolated testing-এর approval সংরক্ষিত হয়েছে। "
                "কিন্তু automated patch/test runner এখনো তৈরি হয়নি, তাই এখনো কোনো test চালানো হয়নি। "
                "এটি Live Code/Strategy পরিবর্তন বা Deployment-এর অনুমতি নয়।"
            )
        return f"{proposal_id} — proposal rejected; কোনো code পরিবর্তন করা হয়নি।"
    if command not in {"/ack", "/ignore", "/fixed", "/reopen"}:
        return None
    if len(parts) < 2 or not ISSUE_ID.fullmatch(parts[1]):
        return "Issue ID সঠিক নয়। /issues দিয়ে ID দেখুন।"
    issue_id = parts[1]
    note = parts[2] if len(parts) > 2 else None
    issue = get_issue(issue_id)
    if not issue:
        return f"এই Issue ID Guardian Database-এ পাওয়া যায়নি: {issue_id}"
    status = {
        "/ack": "acknowledged",
        "/ignore": "ignored",
        "/fixed": "user_reported_fixed",
        "/reopen": "open",
    }[command]
    update_issue_status(issue_id, status, note)
    _record_memory_safely(
        issue_id, "issue_status",
        f"issue-status:{issue_id}:{status}:{datetime.now(timezone.utc).isoformat()}",
        {"status": status, "decision": status},
    )
    if status == "user_reported_fixed":
        return (
            f"{issue_id} — তুমি জানিয়েছ সমস্যাটি ঠিক করেছ। "
            "Guardian এখনো স্বাধীনভাবে Test করে Resolved নিশ্চিত করেনি; "
            "পর্যবেক্ষণ ও Verification বাকি।"
        )
    if status == "acknowledged":
        return f"{issue_id} acknowledged. সাধারণ পুনরাবৃত্ত Alert বন্ধ থাকবে; নতুন Critical Evidence এলে জানানো হবে।"
    if status == "ignored":
        return f"{issue_id} ignored. সাধারণ Alert বন্ধ থাকবে; Critical Risk হলে Guardian আবার জানাবে।"
    return f"{issue_id} আবার Open করা হয়েছে। নতুন Evidence দিয়ে তদন্ত চলবে।"


def process_telegram_commands() -> int:
    """Process commands only from the configured chat and persist update offset."""
    allowed_chat = configured_chat_id()
    if not allowed_chat:
        return 0
    try:
        offset = int(get_runtime_state("telegram_update_offset", "0"))
    except ValueError:
        offset = 0
    updates = poll_telegram_updates(offset)
    processed = 0
    for update in updates:
        update_id = update.get("update_id")
        message = update.get("message") or {}
        chat_id = str((message.get("chat") or {}).get("id", ""))
        text = message.get("text") or ""
        if chat_id == allowed_chat and text.startswith("/"):
            reply = _reply_for_command(text)
            if reply:
                send_telegram(reply)
        if isinstance(update_id, int):
            set_runtime_state("telegram_update_offset", str(update_id + 1))
        processed += 1
    return processed
