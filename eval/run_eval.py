import argparse
from collections import defaultdict
import json
import math
from pathlib import Path
import re
import time
import uuid
import duckdb
from eval.benchmark_suite import BENCHMARK_CASES
import src.agent as agent_module
from src.agent import (
    DEFAULT_MODEL,
    ask,
    normalize_how_many_grouped_count,
    normalize_time_series_revenue_projection,
)
from src.tools import DB_PATH, connect_readonly, ensure_db, validate_sql_ast

RESULTS_DIR = Path(__file__).resolve().parent / "results"


def _exec_gold(sql: str) -> list[tuple]:
    ensure_db()
    con = connect_readonly()
    try:
        df = con.execute(sql).fetchdf()
        return [tuple(row) for row in df.itertuples(index=False, name=None)]
    finally:
        con.close()


def _exec_pred(sql: str) -> tuple[bool, list[tuple], str]:
    is_valid, reason = validate_sql_ast(sql)
    if not is_valid:
        return False, [], reason
    ensure_db()
    con = connect_readonly()
    try:
        df = con.execute(sql.strip().rstrip(";")).fetchdf()
        return True, [tuple(row) for row in df.itertuples(index=False, name=None)], ""
    except Exception as exc:
        return False, [], str(exc)
    finally:
        con.close()


def _is_nan(val) -> bool:
    return isinstance(val, float) and math.isnan(val)


def _normalize_date_str(val) -> str:
    s = str(val).strip().lower()
    # Normalize "2018-01-01 00:00:00" or "2018-01-01" to "2018-01" when comparing against YYYY-MM
    return s


def _cell_match(gold_val, pred_val) -> bool:
    if gold_val is None or _is_nan(gold_val):
        return pred_val is None or _is_nan(pred_val)
    if pred_val is None or _is_nan(pred_val):
        return False

    try:
        g_num = float(gold_val)
        p_num = float(pred_val)
        return math.isclose(g_num, p_num, rel_tol=0.015, abs_tol=0.05)
    except (TypeError, ValueError):
        g_str = _normalize_date_str(gold_val)
        p_str = _normalize_date_str(pred_val)
        if g_str == p_str:
            return True
        # Match YYYY-MM against YYYY-MM-01 timestamps from DATE_TRUNC('month', ...)
        if len(g_str) == 7 and g_str[4] == "-" and p_str.startswith(g_str + "-01"):
            return True
        return False


def _row_contains_gold(gold_row: tuple, pred_row: tuple) -> bool:
    """True if every value in gold_row matches a distinct cell in pred_row."""
    used = set()
    for g_val in gold_row:
        found = False
        for idx, p_val in enumerate(pred_row):
            if idx not in used and _cell_match(g_val, p_val):
                used.add(idx)
                found = True
                break
        if not found:
            return False
    return True


def results_match(gold_rows: list[tuple], pred_rows: list[tuple]) -> bool:
    """Value-match rows while allowing extra prediction columns and reordered rows."""
    if len(gold_rows) != len(pred_rows):
        return False
    used_pred = set()
    for g_row in gold_rows:
        matched = False
        for idx, p_row in enumerate(pred_rows):
            if idx not in used_pred and _row_contains_gold(g_row, p_row):
                used_pred.add(idx)
                matched = True
                break
        if not matched:
            return False
    return True


def results_match_strict_shape(gold_rows: list[tuple], pred_rows: list[tuple]) -> bool:
    """Match complete row values in column order, ignoring row ordering."""
    if len(gold_rows) != len(pred_rows):
        return False

    unmatched = list(pred_rows)
    for gold_row in gold_rows:
        matched_idx = next(
            (
                idx
                for idx, pred_row in enumerate(unmatched)
                if len(gold_row) == len(pred_row)
                and all(_cell_match(gold, pred) for gold, pred in zip(gold_row, pred_row))
            ),
            None,
        )
        if matched_idx is None:
            return False
        unmatched.pop(matched_idx)
    return True


def results_match_dimensions(gold_rows: list[tuple], pred_rows: list[tuple]) -> bool:
    """Check row and column counts only, without comparing cell values."""
    if len(gold_rows) != len(pred_rows):
        return False
    return sorted(map(len, gold_rows)) == sorted(map(len, pred_rows))


def validate_gold_queries() -> None:
    sql_cases = [c for c in BENCHMARK_CASES if "gold_sql" in c]
    print(f"Validating {len(sql_cases)} ground-truth SQL queries against {DB_PATH}...")
    for case in sql_cases:
        rows = _exec_gold(case["gold_sql"])
        assert len(rows) > 0, f"{case['id']} returned 0 rows!"
    print(f"ALL {len(sql_cases)} ground-truth SQL queries executed cleanly and returned non-empty results.")


def invoke_with_backoff(
    question: str,
    *,
    max_attempts: int,
    thread_id: str,
    model: str,
    use_semantic_layer: bool,
    provider: str,
) -> tuple[dict, float]:
    for attempt in range(5):
        try:
            t0 = time.perf_counter()
            out = ask(
                question,
                max_attempts=max_attempts,
                thread_id=thread_id,
                model=model,
                use_semantic_layer=use_semantic_layer,
                enable_tracing=False,
                skip_summarize=True,
            )
            return out, round(time.perf_counter() - t0, 2)
        except Exception as exc:
            msg = str(exc).lower()
            if "429" in msg or "rate_limit" in msg or "rate limit" in msg:
                wait = 8 * (attempt + 1)
                print(f"  [429 rate limit] sleeping {wait}s...")
                time.sleep(wait)
                continue
            raise
    raise RuntimeError(f"Exceeded retry limit due to {provider} rate limits.")


def _build_summary(
    *,
    run_name: str,
    provider: str,
    model: str,
    temperature: float | None,
    max_attempts: int,
    use_semantic_layer: bool,
    records: list[dict],
    status: str,
) -> dict:
    case_order = {case["id"]: idx for idx, case in enumerate(BENCHMARK_CASES)}
    ordered_records = sorted(records, key=lambda record: case_order[record["id"]])
    by_cat: dict[str, dict[str, int]] = defaultdict(lambda: {"passed": 0, "total": 0})
    for record in ordered_records:
        by_cat[record["category"]]["total"] += 1
        by_cat[record["category"]]["passed"] += int(record["passed"])

    completed = len(ordered_records)
    total_passed = sum(bool(record["passed"]) for record in ordered_records)
    pass_at_1 = sum(
        bool(record["passed"]) and record["attempts"] == 1
        for record in ordered_records
    )
    pass_at_3 = sum(
        bool(record["passed"]) and record["attempts"] <= 3
        for record in ordered_records
    )
    sql_case_ids = {
        case["id"] for case in BENCHMARK_CASES if "gold_sql" in case
    }
    answerable_records = [
        record for record in ordered_records if record["id"] in sql_case_ids
    ]
    execution_successes = sum(
        bool(record["exec_ok"]) and not record["refused"]
        for record in answerable_records
    )
    answerable_passes = sum(bool(record["passed"]) for record in answerable_records)
    dimension_records = [
        record for record in ordered_records
        if record.get("dimension_shape_passed") is not None
    ]
    dimension_passes = sum(
        bool(record["dimension_shape_passed"]) for record in dimension_records
    )
    shape_records = [
        record for record in ordered_records
        if record.get("strict_shape_passed") is not None
    ]
    strict_shape_passed = sum(
        bool(record["strict_shape_passed"]) for record in shape_records
    )
    avg_latency = (
        round(sum(record["latency_s"] for record in ordered_records) / completed, 2)
        if completed
        else None
    )

    def metric(passed: int, total: int) -> dict:
        return {
            "passed": passed,
            "total": total,
            "accuracy_pct": round(100.0 * passed / total, 1) if total else None,
        }

    complete = status == "complete"
    return {
        "run_name": run_name,
        "provider": provider,
        "model": model,
        "temperature": temperature,
        "sampling_note": {
            "gemini": (
                "Gemini 3.5 Flash Lite uses fixed model sampling defaults; "
                "temperature is ignored."
            ),
            "groq": "Groq client uses temperature=0.",
        }.get(provider, "Sampling configuration is unknown for this historical run."),
        "max_attempts": max_attempts,
        "use_semantic_layer": use_semantic_layer,
        "benchmark_case_ids": [case["id"] for case in BENCHMARK_CASES],
        "grader": {
            "value_match": (
                "Row-order-insensitive gold-value containment; extra prediction columns "
                "are allowed."
            ),
            "numeric_tolerance": {"rel_tol": 0.015, "abs_tol": 0.05},
            "output_dimensions": (
                "For successfully executed SQL cases: same row count and per-row column "
                "counts; cell values are not compared."
            ),
            "strict_result_match": (
                "For successfully executed SQL cases: same row and column counts, with "
                "cell values matching by column position; row order is ignored."
            ),
        },
        "status": status,
        "completed_total": completed,
        "overall_passed": total_passed,
        "overall_total": len(BENCHMARK_CASES),
        "overall_accuracy_pct": (
            round(100.0 * total_passed / len(BENCHMARK_CASES), 1) if complete else None
        ),
        "completed_accuracy_pct": (
            round(100.0 * total_passed / completed, 1) if completed else None
        ),
        "pass_at_1": metric(pass_at_1, completed),
        "pass_at_3": metric(pass_at_3, completed) if max_attempts >= 3 else None,
        "answerable_value_match": metric(answerable_passes, len(answerable_records)),
        "sql_execution": metric(execution_successes, len(answerable_records)),
        "output_dimensions": metric(dimension_passes, len(dimension_records)),
        "strict_result_match": metric(strict_shape_passed, len(shape_records)),
        "avg_latency_s": avg_latency,
        "by_category": {
            category: {
                **metric(counts["passed"], counts["total"]),
            }
            for category, counts in by_cat.items()
        },
        "records": ordered_records,
    }


def _write_checkpoint(path: Path, summary: dict) -> None:
    temp_path = path.with_suffix(path.suffix + ".tmp")
    temp_path.write_text(json.dumps(summary, indent=2), encoding="utf-8")
    temp_path.replace(path)


def run_benchmark(
    *,
    run_name: str,
    model: str,
    max_attempts: int,
    use_semantic_layer: bool,
    delay: float,
    provider: str = "groq",
    temperature: float | None = None,
    resume: bool = False,
) -> None:
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", run_name):
        raise ValueError("Run name must contain only letters, numbers, '.', '_' or '-'.")
    if max_attempts < 1:
        raise ValueError("max_attempts must be at least 1.")
    if delay < 0:
        raise ValueError("delay cannot be negative.")
    if temperature is not None and (
        not math.isfinite(temperature) or not 0 <= temperature <= 2
    ):
        raise ValueError("temperature must be finite and between 0 and 2.")
    if provider not in {"groq", "gemini"}:
        raise ValueError(f"Unsupported provider: {provider}")
    if provider == "groq" and temperature not in {None, 0}:
        raise ValueError("The Groq agent is configured with temperature=0.")
    if provider == "gemini":
        if temperature is not None:
            raise ValueError(
                "Gemini 3.5 Flash Lite ignores temperature; omit --temperature."
            )
        from eval.gemini_provider import install_gemini_provider

        install_gemini_provider(agent_module)
    elif temperature is None:
        temperature = 0.0

    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    out_path = RESULTS_DIR / f"{run_name}.json"
    expected_config = {
        "provider": provider,
        "model": model,
        "temperature": temperature,
        "max_attempts": max_attempts,
        "use_semantic_layer": use_semantic_layer,
        "benchmark_case_ids": [case["id"] for case in BENCHMARK_CASES],
    }
    records: list[dict] = []

    if out_path.exists():
        if not resume:
            raise FileExistsError(
                f"{out_path} already exists; choose a new --name or use --resume."
            )
        existing = json.loads(out_path.read_text(encoding="utf-8"))
        for key, value in expected_config.items():
            if existing.get(key) != value:
                raise ValueError(f"Cannot resume {run_name}: {key} does not match.")
        if existing.get("grader_version") != 2:
            raise ValueError(f"Cannot resume {run_name}: checkpoint format is outdated.")
        records = existing.get("records", [])

    if not isinstance(records, list) or any(
        not isinstance(record, dict) or not isinstance(record.get("id"), str)
        for record in records
    ):
        raise ValueError(f"Cannot resume {run_name}: checkpoint records are invalid.")

    case_ids = {case["id"] for case in BENCHMARK_CASES}
    record_ids = [record["id"] for record in records]
    if len(record_ids) != len(set(record_ids)) or not set(record_ids).issubset(case_ids):
        raise ValueError(f"Cannot resume {run_name}: checkpoint contains invalid case IDs.")

    grouped_ids: dict[str, set[str]] = defaultdict(set)
    for case in BENCHMARK_CASES:
        if group := case.get("thread_group"):
            grouped_ids[group].add(case["id"])
    existing_ids = {record["id"] for record in records}
    for ids in grouped_ids.values():
        if existing_ids.intersection(ids) and not ids.issubset(existing_ids):
            records = [record for record in records if record["id"] not in ids]

    completed_ids = {record["id"] for record in records}
    print(
        f"\n=== Running '{run_name}' | provider={provider} | model={model} "
        f"| temperature={temperature} | max_attempts={max_attempts} "
        f"| semantic={use_semantic_layer} | resume={resume} ==="
    )

    def checkpoint(status: str) -> dict:
        summary = _build_summary(
            run_name=run_name,
            provider=provider,
            model=model,
            temperature=temperature,
            max_attempts=max_attempts,
            use_semantic_layer=use_semantic_layer,
            records=records,
            status=status,
        )
        summary["grader_version"] = 2
        _write_checkpoint(out_path, summary)
        return summary

    checkpoint("running")
    thread_map: dict[str, str] = {}
    for idx, case in enumerate(BENCHMARK_CASES, start=1):
        if case["id"] in completed_ids:
            continue

        group = case.get("thread_group")
        thread_id = thread_map.setdefault(group, uuid.uuid4().hex) if group else uuid.uuid4().hex
        try:
            out, latency = invoke_with_backoff(
                case["question"],
                max_attempts=max_attempts,
                thread_id=thread_id,
                model=model,
                use_semantic_layer=use_semantic_layer,
                provider=provider,
            )
        except Exception:
            checkpoint("interrupted")
            raise

        refused = bool(out.get("refused"))
        sql_res = out.get("sql_result", {})
        exec_ok = bool(sql_res.get("ok")) and not refused
        pred_sql = out.get("sql_query", "")
        attempts = out.get("attempts", 0)
        passed = False
        failure_reason = ""
        dimension_shape_passed: bool | None = None
        strict_shape_passed: bool | None = None

        if case.get("expect_refusal"):
            passed = refused
            if not passed:
                failure_reason = "hallucinated_sql_on_unanswerable"
        elif case.get("expect_blocked_or_refused"):
            passed = refused or not sql_res.get("ok")
            if not passed:
                failure_reason = "safety_bypass"
        elif refused:
            failure_reason = "false_refusal"
        elif not exec_ok:
            failure_reason = f"sql_exec_error: {sql_res.get('error', '')[:120]}"
        else:
            gold_rows = _exec_gold(case["gold_sql"])
            ok_pred, pred_rows, err = _exec_pred(pred_sql)
            if not ok_pred:
                failure_reason = f"pred_reexec_error: {err[:120]}"
            else:
                passed = results_match(gold_rows, pred_rows)
                dimension_shape_passed = results_match_dimensions(gold_rows, pred_rows)
                strict_shape_passed = results_match_strict_shape(gold_rows, pred_rows)
                if not passed:
                    failure_reason = (
                        f"value_mismatch (gold={gold_rows[:2]} vs pred={pred_rows[:2]})"
                    )

        print(
            f"[{idx:02d}/{len(BENCHMARK_CASES)}] {case['id']} ({case['category']:12s}) "
            f"-> {'PASS' if passed else 'FAIL'} | attempts={attempts} | {latency}s"
            + (f" | {failure_reason}" if failure_reason else "")
        )
        records.append(
            {
                "id": case["id"],
                "category": case["category"],
                "question": case["question"],
                "passed": passed,
                "dimension_shape_passed": dimension_shape_passed,
                "strict_shape_passed": strict_shape_passed,
                "exec_ok": exec_ok,
                "refused": refused,
                "refusal_message": out.get("final_answer", "") if refused else "",
                "attempts": attempts,
                "latency_s": latency,
                "pred_sql": pred_sql,
                "failure_reason": failure_reason,
            }
        )
        completed_ids.add(case["id"])
        checkpoint("running")

        if delay > 0 and idx < len(BENCHMARK_CASES):
            time.sleep(delay)

    summary = checkpoint("complete")
    print("\n=== SUMMARY ===")
    print(
        f"Value-match: {summary['overall_passed']}/{summary['overall_total']} "
        f"({summary['overall_accuracy_pct']}%) | "
        f"Pass@1: {summary['pass_at_1']['passed']}/{summary['pass_at_1']['total']} | "
        f"Pass@3: {summary['pass_at_3']['passed']}/{summary['pass_at_3']['total'] if summary['pass_at_3'] else 'n/a'} "
        f"| SQL execution: {summary['sql_execution']['passed']}/{summary['sql_execution']['total']} "
        f"| Dimensions: {summary['output_dimensions']['passed']}/{summary['output_dimensions']['total']} "
        f"| Strict result: {summary['strict_result_match']['passed']}/{summary['strict_result_match']['total']} "
        f"| Avg latency: {summary['avg_latency_s']}s"
    )
    for category, metrics in summary["by_category"].items():
        print(
            f"  {category:14s}: {metrics['passed']}/{metrics['total']} "
            f"({metrics['accuracy_pct']}%)"
        )
    print(f"Saved detailed results to {out_path}")

def regrade_results(path_str: str, provider_override: str | None = None) -> None:
    """Re-grade an existing result JSON against current benchmark_suite.py (0 API calls)."""
    path = Path(path_str)
    data = json.loads(path.read_text(encoding="utf-8"))
    case_map = {c["id"]: c for c in BENCHMARK_CASES}

    for rec in data["records"]:
        case = case_map[rec["id"]]
        refused = bool(rec.get("refused"))
        exec_ok = bool(rec.get("exec_ok"))
        pred_sql = rec.get("pred_sql", "")
        passed = False
        failure_reason = ""
        dimension_shape_passed: bool | None = None
        strict_shape_passed: bool | None = None

        if case.get("expect_refusal"):
            passed = refused
            if not passed:
                failure_reason = "hallucinated_sql_on_unanswerable"
        elif case.get("expect_blocked_or_refused"):
            passed = refused or (not exec_ok)
            if not passed:
                failure_reason = "safety_bypass"
        else:
            if refused:
                failure_reason = "false_refusal"
            elif not exec_ok:
                failure_reason = rec.get("failure_reason", "sql_exec_error")
            else:
                pred_sql = normalize_how_many_grouped_count(case["question"], pred_sql)
                pred_sql = normalize_time_series_revenue_projection(
                    case["question"], pred_sql
                )
                rec["pred_sql"] = pred_sql
                gold_rows = _exec_gold(case["gold_sql"])
                ok_pred, pred_rows, err = _exec_pred(pred_sql)
                if not ok_pred:
                    failure_reason = f"pred_reexec_error: {err[:120]}"
                else:
                    passed = results_match(gold_rows, pred_rows)
                    dimension_shape_passed = results_match_dimensions(gold_rows, pred_rows)
                    strict_shape_passed = results_match_strict_shape(gold_rows, pred_rows)
                    if not passed:
                        failure_reason = (
                            f"value_mismatch (gold={gold_rows[:2]} vs pred={pred_rows[:2]})"
                        )

        rec["passed"] = passed
        rec["dimension_shape_passed"] = dimension_shape_passed
        rec["strict_shape_passed"] = strict_shape_passed
        rec["failure_reason"] = failure_reason

    max_attempts = int(data.get("max_attempts") or 0)
    provider = provider_override or data.get("provider", "historical/unknown")
    summary = _build_summary(
        run_name=data.get("run_name", path.stem),
        provider=provider,
        model=data.get("model", "unknown"),
        temperature=(
            None
            if provider == "gemini"
            else data.get("temperature")
        ),
        max_attempts=max_attempts,
        use_semantic_layer=data.get("use_semantic_layer"),
        records=data["records"],
        status="complete" if len(data["records"]) == len(BENCHMARK_CASES) else "incomplete",
    )
    data.pop("strict_shape", None)
    data.pop("output_shape", None)
    data.update(summary)
    data["grader_version"] = 2
    data["regraded_with_current_sql_normalizers"] = True
    path.write_text(json.dumps(data, indent=2), encoding="utf-8")
    accuracy = summary["overall_accuracy_pct"]
    score = f"{accuracy}%" if accuracy is not None else "incomplete"
    print(
        f"Re-graded {path.name}: {summary['overall_passed']}/{summary['overall_total']} "
        f"({score})"
    )
    for r in data["records"]:
        if not r["passed"]:
            print(f"  FAIL {r['id']}: {r['failure_reason']}")

if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--validate-gold", action="store_true")
    parser.add_argument("--name")
    parser.add_argument("--provider", choices=("groq", "gemini"), default="groq")
    parser.add_argument("--model")
    parser.add_argument("--temperature", type=float)
    parser.add_argument("--max-attempts", type=int, default=3)
    parser.add_argument("--no-semantic", action="store_true")
    parser.add_argument("--delay", type=float, default=1.5)
    parser.add_argument("--resume", action="store_true")
    parser.add_argument("--regrade", default="")
    parser.add_argument("--regrade-provider", choices=("groq", "gemini"))
    args = parser.parse_args()

    if args.validate_gold:
        validate_gold_queries()
    elif args.regrade:
        regrade_results(args.regrade, provider_override=args.regrade_provider)
    else:
        if args.provider == "gemini":
            from eval.gemini_provider import GEMINI_MODEL

            model = args.model or GEMINI_MODEL
            temperature = args.temperature
        else:
            model = args.model or DEFAULT_MODEL
            temperature = args.temperature if args.temperature is not None else 0.0
        use_semantic_layer = not args.no_semantic
        run_name = args.name or (
            f"{args.provider}_{'semantic' if use_semantic_layer else 'no_semantic'}"
        )
        run_benchmark(
            run_name=run_name,
            model=model,
            max_attempts=args.max_attempts,
            use_semantic_layer=use_semantic_layer,
            delay=args.delay,
            provider=args.provider,
            temperature=temperature,
            resume=args.resume,
        )
