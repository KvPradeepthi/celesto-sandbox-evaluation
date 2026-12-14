import pytest


@pytest.fixture(autouse=True)
def isolate_repo_artifacts_and_credentials(request, tmp_path, monkeypatch):
    """Isolate offline unit/regression tests from live Celesto credentials and repo artifacts.

    Prevents offline pytest runs from ever writing to reports/*, data/canary_host_probe.txt,
    or logs/commands.jsonl, and strips CELESTO_API_KEY for all non-integration tests.
    """
    is_integration = request.node.get_closest_marker("integration") is not None
    if is_integration:
        return

    monkeypatch.delenv("CELESTO_API_KEY", raising=False)
    monkeypatch.setenv("SANDBOX_MODE", "mock")

    audit_path = tmp_path / "logs" / "commands.jsonl"
    monkeypatch.setattr("api.audit.COMMAND_AUDIT_LOG_PATH", audit_path, raising=False)

    import scripts.run_containment_test as rct

    monkeypatch.setattr(rct, "COMMAND_AUDIT_LOG_PATH", audit_path, raising=False)
    monkeypatch.setattr(rct, "CONTAINMENT_REPORT_PATH", tmp_path / "reports" / "containment.json", raising=False)
    monkeypatch.setattr(rct, "CANARY_PROBE_PATH", tmp_path / "data" / "canary_host_probe.txt", raising=False)

    import scripts.run_reliability_eval as rre

    monkeypatch.setattr(rre, "RELIABILITY_REPORT_PATH", tmp_path / "reports" / "reliability.json", raising=False)
    monkeypatch.setattr(rre, "POSTMORTEM_PATH", tmp_path / "reports" / "postmortem.md", raising=False)

    import scripts.run_concurrency_test as rcct

    monkeypatch.setattr(rcct, "CONCURRENCY_REPORT_PATH", tmp_path / "reports" / "concurrency.json", raising=False)

    import scripts.run_failure_policy as rfp

    monkeypatch.setattr(rfp, "TRACE_PATH", tmp_path / "reports" / "failure_trace.jsonl", raising=False)
    monkeypatch.setattr(rfp, "POLICY_PATH", tmp_path / "reports" / "failure_policy.json", raising=False)

    import agent.workflow as wf

    monkeypatch.setattr(wf, "DEFAULT_TRACE_PATH", tmp_path / "reports" / "failure_trace.jsonl", raising=False)
    monkeypatch.setattr(wf, "DEFAULT_POLICY_PATH", tmp_path / "reports" / "failure_policy.json", raising=False)
