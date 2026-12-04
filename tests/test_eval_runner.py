import json
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from eval import run_eval
from eval.gemini_provider import normalize_gemini_content


def test_value_match_allows_extra_columns_but_strict_shape_does_not():
    gold_rows = [(1, "category")]
    pred_rows = [(1, "category", 42)]

    assert run_eval.results_match(gold_rows, pred_rows)
    assert not run_eval.results_match_dimensions(gold_rows, pred_rows)
    assert not run_eval.results_match_strict_shape(gold_rows, pred_rows)
    assert run_eval.results_match_dimensions(gold_rows, [(2, "other")])


def test_gemini_content_normalization():
    assert normalize_gemini_content(
        [{"text": "SELECT "}, {"text": "1"}]
    ) == "SELECT 1"
    assert normalize_gemini_content("SELECT 1") == "SELECT 1"

    with pytest.raises(ValueError, match="no text content"):
        normalize_gemini_content([])
    with pytest.raises(TypeError, match="non-text"):
        normalize_gemini_content([{"image": "not text"}])


def test_summary_reports_pass_at_one_three_and_strict_shape():
    records = [
        {
            "id": "E01",
            "category": "easy",
            "passed": True,
            "dimension_shape_passed": False,
            "strict_shape_passed": False,
            "exec_ok": True,
            "refused": False,
            "attempts": 1,
            "latency_s": 1.0,
        },
        {
            "id": "E02",
            "category": "easy",
            "passed": True,
            "dimension_shape_passed": True,
            "strict_shape_passed": True,
            "exec_ok": True,
            "refused": False,
            "attempts": 2,
            "latency_s": 3.0,
        },
        {
            "id": "E03",
            "category": "easy",
            "passed": False,
            "dimension_shape_passed": None,
            "strict_shape_passed": None,
            "exec_ok": False,
            "refused": True,
            "attempts": 4,
            "latency_s": 2.0,
        },
    ]

    summary = run_eval._build_summary(
        run_name="test",
        provider="gemini",
        model="test-model",
        temperature=None,
        max_attempts=3,
        use_semantic_layer=True,
        records=records,
        status="running",
    )

    assert summary["pass_at_1"] == {
        "passed": 1,
        "total": 3,
        "accuracy_pct": 33.3,
    }
    assert summary["pass_at_3"] == {
        "passed": 2,
        "total": 3,
        "accuracy_pct": 66.7,
    }
    assert summary["output_dimensions"] == {
        "passed": 1,
        "total": 2,
        "accuracy_pct": 50.0,
    }
    assert summary["strict_result_match"] == {
        "passed": 1,
        "total": 2,
        "accuracy_pct": 50.0,
    }
    assert summary["sql_execution"] == {
        "passed": 2,
        "total": 3,
        "accuracy_pct": 66.7,
    }
    assert summary["overall_accuracy_pct"] is None
    assert "temperature is ignored" in summary["sampling_note"]


def test_run_benchmark_checkpoints_and_resumes_completed_cases(monkeypatch, tmp_path):
    case = {
        "id": "T01",
        "category": "easy",
        "question": "Return one.",
        "gold_sql": "SELECT 1",
    }
    monkeypatch.setattr(run_eval, "BENCHMARK_CASES", [case])
    monkeypatch.setattr(run_eval, "RESULTS_DIR", tmp_path)
    monkeypatch.setattr(run_eval, "_exec_gold", lambda *_: [(1,)])
    monkeypatch.setattr(run_eval, "_exec_pred", lambda *_: (True, [(1,)], ""))
    calls = []

    def fake_invoke(question, **kwargs):
        calls.append((question, kwargs))
        return {
            "refused": False,
            "sql_result": {"ok": True},
            "sql_query": "SELECT 1",
            "attempts": 1,
        }, 0.25

    monkeypatch.setattr(run_eval, "invoke_with_backoff", fake_invoke)
    run_options = {
        "run_name": "resume-test",
        "model": "test-model",
        "max_attempts": 3,
        "use_semantic_layer": True,
        "delay": 0,
        "provider": "groq",
        "temperature": 0,
    }

    run_eval.run_benchmark(**run_options)
    run_eval.run_benchmark(**run_options, resume=True)

    saved = json.loads((tmp_path / "resume-test.json").read_text(encoding="utf-8"))
    assert len(calls) == 1
    assert saved["status"] == "complete"
    assert saved["overall_passed"] == 1
    assert saved["records"][0]["strict_shape_passed"] is True


def test_run_benchmark_marks_provider_failure_interrupted(monkeypatch, tmp_path):
    case = {
        "id": "T02",
        "category": "easy",
        "question": "Return one.",
        "gold_sql": "SELECT 1",
    }
    monkeypatch.setattr(run_eval, "BENCHMARK_CASES", [case])
    monkeypatch.setattr(run_eval, "RESULTS_DIR", tmp_path)

    def fail_invoke(*_args, **_kwargs):
        raise RuntimeError("provider rate limit")

    monkeypatch.setattr(run_eval, "invoke_with_backoff", fail_invoke)

    with pytest.raises(RuntimeError, match="provider rate limit"):
        run_eval.run_benchmark(
            run_name="interrupted-test",
            model="test-model",
            max_attempts=3,
            use_semantic_layer=True,
            delay=0,
            provider="groq",
            temperature=0,
        )

    saved = json.loads(
        (tmp_path / "interrupted-test.json").read_text(encoding="utf-8")
    )
    assert saved["status"] == "interrupted"
    assert saved["completed_total"] == 0
    assert saved["overall_accuracy_pct"] is None


def test_regrade_applies_current_query_normalizers(monkeypatch, tmp_path):
    case = {
        "id": "T03",
        "category": "hard",
        "question": "Show the cumulative running total monthly revenue.",
        "gold_sql": "SELECT 1",
    }
    query = """
        WITH monthly AS (
            SELECT month, revenue FROM (VALUES
                (DATE '2020-01-01', 100.0)
            ) AS source(month, revenue)
        )
        SELECT month,
               SUM(revenue) OVER (ORDER BY month) AS cumulative_revenue
        FROM monthly
    """
    expected_rows = [("2020-01", 100.0, 100.0)]
    captured_queries = []
    monkeypatch.setattr(run_eval, "BENCHMARK_CASES", [case])
    monkeypatch.setattr(run_eval, "_exec_gold", lambda *_: expected_rows)

    def fake_exec_pred(sql):
        captured_queries.append(sql)
        return True, expected_rows, ""

    monkeypatch.setattr(run_eval, "_exec_pred", fake_exec_pred)
    report_path = tmp_path / "regrade.json"
    report_path.write_text(
        json.dumps(
            {
                "provider": "groq",
                "model": "test-model",
                "temperature": 0.0,
                "max_attempts": 3,
                "use_semantic_layer": True,
                "records": [
                    {
                        "id": case["id"],
                        "category": case["category"],
                        "question": case["question"],
                        "pred_sql": query,
                        "passed": False,
                        "exec_ok": True,
                        "refused": False,
                        "attempts": 1,
                        "latency_s": 1.0,
                    }
                ],
            }
        ),
        encoding="utf-8",
    )

    run_eval.regrade_results(str(report_path))
    saved = json.loads(report_path.read_text(encoding="utf-8"))

    assert "SELECT month, revenue," in captured_queries[0]
    assert saved["records"][0]["passed"] is True
    assert saved["records"][0]["strict_shape_passed"] is True
    assert saved["records"][0]["pred_sql"] == captured_queries[0]
    assert saved["regraded_with_current_sql_normalizers"] is True
