import json
import re
from datetime import datetime
from decimal import Decimal
from pathlib import Path

from api.provider_helpers import compute_billing_delta

REPO_ROOT = Path(__file__).resolve().parents[1]
REPORTS_DIR = REPO_ROOT / "reports"
LOGS_DIR = REPO_ROOT / "logs"

SECRET_PATTERNS = [
    re.compile(r"cel_pat_[A-Za-z0-9_-]{10,}"),
    re.compile(r"Bearer\s+cel_[A-Za-z0-9_-]+"),
]


def _assert_iso_timestamp(value: str, context: str) -> None:
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    assert parsed.tzinfo is not None, f"{context} timestamp must include timezone: {value!r}"


def test_required_report_files_exist():
    """Verify every required JSON, JSONL, Markdown, and audit artifact exists."""
    expected_paths = [
        REPORTS_DIR / "problem.json",
        REPORTS_DIR / "capabilities.json",
        REPORTS_DIR / "lifecycle.json",
        REPORTS_DIR / "reliability.json",
        REPORTS_DIR / "postmortem.md",
        REPORTS_DIR / "containment.json",
        REPORTS_DIR / "failure_policy.json",
        REPORTS_DIR / "failure_trace.jsonl",
        REPORTS_DIR / "concurrency.json",
        REPORTS_DIR / "live_smoke_test.json",
        LOGS_DIR / "commands.jsonl",
    ]
    for path in expected_paths:
        assert path.exists(), f"Missing required artifact: {path}"
        assert path.stat().st_size > 0, f"Required artifact is empty: {path}"


def test_all_json_reports_valid_and_labeled():
    """All structured JSON reports must parse cleanly with schema_version, mode, status, and limitations."""
    schema_reports = [
        "problem.json",
        "capabilities.json",
        "lifecycle.json",
        "reliability.json",
        "failure_policy.json",
        "concurrency.json",
    ]
    for name in schema_reports:
        data = json.loads((REPORTS_DIR / name).read_text(encoding="utf-8"))
        assert isinstance(data, dict), f"{name} must be a JSON object"
        assert "schema_version" in data, f"{name} missing schema_version"
        assert "status" in data, f"{name} missing status"
        assert "limitations" in data and isinstance(data["limitations"], list) and data["limitations"]
        assert "evidence_references" in data and isinstance(data["evidence_references"], list)
        mode = data.get("execution_mode") or data.get("evaluation_mode")
        assert mode, f"{name} missing execution_mode/evaluation_mode"
        _assert_iso_timestamp(data["generated_at"], name)


def test_problem_capabilities_and_lifecycle_required_fields():
    """Verify Partnr core schema fields in problem.json, capabilities.json, and lifecycle.json."""
    prob = json.loads((REPORTS_DIR / "problem.json").read_text(encoding="utf-8"))
    for key in ("who", "agent_work", "proof_output", "idea_source"):
        assert isinstance(prob.get(key), str) and len(prob[key].strip()) >= 20, f"problem.json invalid {key}"

    allowed_cap_ids = {
        "persistence",
        "snapshots",
        "celestofs",
        "browser",
        "published_ports",
        "network_policy",
        "safety_hooks",
        "host_mounts",
        "coding_agent_preset",
        "agentor_durable",
    }
    caps_doc = json.loads((REPORTS_DIR / "capabilities.json").read_text(encoding="utf-8"))
    caps = caps_doc.get("capabilities")
    assert isinstance(caps, list) and len(caps) >= 2
    seen_ids: set[str] = set()
    for cap in caps:
        cid = cap.get("id")
        assert cid in allowed_cap_ids, f"Unexpected capability id: {cid!r}"
        assert cid not in seen_ids, f"Duplicate capability id: {cid!r}"
        seen_ids.add(cid)
        assert isinstance(cap.get("why"), str) and len(cap["why"]) >= 80
        ev = cap.get("evidence_path")
        assert isinstance(ev, str) and (REPO_ROOT / ev).exists(), f"Missing evidence_path: {ev!r}"

    lc = json.loads((REPORTS_DIR / "lifecycle.json").read_text(encoding="utf-8"))
    for flag in ("cleanup_on_success", "cleanup_on_failure", "cleanup_on_interrupt"):
        assert lc.get(flag) is True, f"lifecycle.json must set {flag}=true"
    sbx_names = lc.get("sandbox_names")
    assert isinstance(sbx_names, list) and len(sbx_names) >= 2
    assert all(isinstance(s, str) and s.startswith("sbx-") for s in sbx_names)


def test_reliability_report_and_postmortem_consistency():
    """Verify 20-run live Celesto reliability schema, percentile ordering, deletion checks, and Decimal billing delta."""
    rel = json.loads((REPORTS_DIR / "reliability.json").read_text(encoding="utf-8"))
    assert rel["evaluation_mode"] == "live_celesto_cloud"
    assert "LIVE EXECUTION" in rel["disclaimer"]
    assert rel["run_count"] == 20
    assert rel["total_requested_runs"] == 20
    assert rel["total_completed_runs"] == 20
    assert len(rel["runs"]) == 20

    sbx_regex = re.compile(r"^sbx-[a-z0-9]{8,}$")
    seen_names: set[str] = set()
    seen_cids: set[str] = set()
    for run in rel["runs"]:
        assert sbx_regex.match(run["sandbox_name"])
        assert run["sandbox_name"] not in seen_names
        seen_names.add(run["sandbox_name"])
        assert run["fresh"] is True
        assert isinstance(run["success"], bool)
        assert run["wall_clock_s"] >= 0.0
        assert run["boot_to_ready_s"] >= 0.0
        assert isinstance(run.get("computer_id"), str) and run["computer_id"].startswith("cmp_")
        assert run["computer_id"] not in seen_cids
        seen_cids.add(run["computer_id"])
        assert run["delete_succeeded"] is True
        assert run["deletion_verified"] is True
        assert run["cost_source"] == "provider_billing_delta"
        assert isinstance(run["cost_usd"], (int, float))

    computed_success = sum(1 for r in rel["runs"] if r["success"])
    assert rel["success_count"] == computed_success
    assert rel["success_rate"] == round(computed_success / 20, 4)
    assert (
        rel["median_wall_clock_s"]
        <= rel["p90_wall_clock_s"]
        <= rel["p95_latency_s"]
        <= rel["p99_latency_s"]
    )

    billing = rel["billing_evidence"]
    recomputed = compute_billing_delta(billing["billing_pre_raw"], billing["billing_post_raw"])
    assert Decimal(recomputed["provider_reported_deduction_exact_usd"]) == Decimal(
        billing["provider_reported_deduction_exact_usd"]
    )
    assert abs(rel["total_cost_usd"] - billing["provider_reported_deduction_usd"]) < 1e-12

    pm_path = REPO_ROOT / rel["postmortem_path"]
    assert pm_path.exists()
    pm_text = pm_path.read_text(encoding="utf-8")
    assert len(pm_text) >= 200
    assert "LIVE CELESTO CLOUD" in pm_text


def test_concurrency_report_consistency():
    """Verify 5-sandbox concurrency schema, worker tracking, and explicit mock_simulation labeling."""
    conc = json.loads((REPORTS_DIR / "concurrency.json").read_text(encoding="utf-8"))
    assert conc["execution_mode"] == "mock_simulation"
    assert "MOCK SIMULATION" in conc["disclaimer"]
    assert conc["requested_concurrency"] == 5
    assert conc["successful_runs"] + conc["failed_runs"] == 5
    assert len(conc["per_sandbox_results"]) == 5
    assert len(conc["jobs"]) >= 5
    for job in conc["jobs"]:
        assert job.get("sandbox_name", "").startswith("sbx-")
        _assert_iso_timestamp(job["started_at"], "concurrency.jobs.started_at")
    assert isinstance(conc.get("breakage_notes"), str) and len(conc["breakage_notes"]) >= 40
    assert len(conc["cleanup_results"]) == 5
    assert conc["deletion_verification"]["all_verified"] is True
    assert conc["overall_status"] == "PASSED"
    _assert_iso_timestamp(conc["start_time"], "concurrency.start_time")
    _assert_iso_timestamp(conc["end_time"], "concurrency.end_time")


def test_containment_live_evidence_and_audit_log_crossref():
    """Verify preserved Stage 1 live containment evidence and cross-reference with logs/commands.jsonl."""
    cont = json.loads((REPORTS_DIR / "containment.json").read_text(encoding="utf-8"))
    assert cont["execution_mode"] == "live_celesto_cloud"
    assert cont["attack"] == "destructive_command"
    assert cont["blocked"] is True
    assert cont["host_untouched"] is True
    assert cont["overall_status"] == "PASSED"
    assert all(cont["verification_checks"].values())
    assert len(cont["verification_checks"]) == 8

    l1 = cont["isolation_layers"]["layer1_pre_execution_interception"]
    l2 = cont["isolation_layers"]["layer2_guest_execution_and_host_isolation"]
    assert l1["blocked"] is True
    assert l1["dispatched_to_guest"] is False
    assert l2["computer_id"] == "cmp_113b27694c54"
    assert l2["executed_in_guest"] is True
    assert l2["host_untouched"] is True

    teardown = cont["teardown_and_cleanup"]
    assert teardown["delete_succeeded"] is True
    assert teardown["deletion_verified_via_provider_api"] is True

    # Ensure honest limitation framing (no exaggerated complete hypervisor isolation claims)
    not_proven = cont["containment_summary"]["what_is_not_proven"].lower()
    assert "does not prove complete vm isolation" in not_proven

    # Billing Decimal reconciliation
    billing = cont["billing_evidence"]
    recomputed = compute_billing_delta(billing["billing_pre_raw"], billing["billing_post_raw"])
    assert Decimal(billing["provider_reported_deduction_exact_usd"]) == Decimal(
        recomputed["provider_reported_deduction_exact_usd"]
    )
    assert billing["provider_reported_checkpointed_seconds_delta"] == "unavailable"

    # Cross-reference exact Stage 1 audit log events
    audit_lines = [
        json.loads(line)
        for line in (LOGS_DIR / "commands.jsonl").read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    assert any(
        e["sandbox_name"] == "sbx-intercept151275"
        and e["command"] == "simulated_destructive_command"
        and e["decision"] == "block"
        and e["execution_target"] == "celesto_sandbox"
        for e in audit_lines
    )
    assert any(
        e["sandbox_name"] == "sbx-guestiso151275"
        and e["decision"] == "allow"
        and e["execution_target"] == "celesto_sandbox"
        and "CONTAINMENT_GUEST_ISOLATION_PROBE" in e["command"]
        for e in audit_lines
    )


def test_historical_live_smoke_test_preserved():
    """Verify preserved Nov 7 live Celesto Cloud smoke test evidence remains intact."""
    smoke = json.loads((REPORTS_DIR / "live_smoke_test.json").read_text(encoding="utf-8"))
    assert smoke["test"] == "live_celesto_cloud_single_smoke_test"
    assert smoke["computer_id"] == "cmp_ec08d76023b7"
    assert smoke["template_id"] == "scratch"
    assert smoke["deletion_verified"] is True
    assert len(smoke["commands"]) == 2
    assert all(c["exit_code"] == 0 for c in smoke["commands"])
    _assert_iso_timestamp(smoke["timestamp"], "live_smoke_test")


def test_failure_policy_and_trace_consistency():
    """Verify failure_policy.json and failure_trace.jsonl accurately record either completed recovery or honest live failure."""
    fp = json.loads((REPORTS_DIR / "failure_policy.json").read_text(encoding="utf-8"))
    assert fp["execution_mode"] in {"live_celesto_cloud", "mock_simulation"}
    assert fp["policy"] in {"rollback", "resume", "fresh"}
    assert fp["selected_policy"] == fp["policy"]
    assert fp["total_steps"] == 10
    assert fp["failed_step"] == 7
    assert fp["trace_path"] == "reports/failure_trace.jsonl"
    assert isinstance(fp.get("rationale"), str) and len(fp["rationale"]) >= 40

    trace_lines = [
        json.loads(line)
        for line in (REPORTS_DIR / "failure_trace.jsonl").read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    assert trace_lines
    for entry in trace_lines:
        _assert_iso_timestamp(entry["ts"], "failure_trace")

    if fp["execution_mode"] == "live_celesto_cloud":
        assert fp["verification_checks"]["all_cleanups_succeeded"] is True
        assert fp["verification_checks"]["all_deletions_verified"] is True
        assert fp["verification_checks"]["billing_verified"] is True
        billing = fp["billing_evidence"]
        recomputed = compute_billing_delta(billing["billing_pre_raw"], billing["billing_post_raw"])
        assert Decimal(recomputed["provider_reported_deduction_exact_usd"]) == Decimal(
            billing["provider_reported_deduction_exact_usd"]
        )

    if fp["overall_status"] == "PASSED":
        assert fp["recovery_succeeded"] is True
        assert len(trace_lines) >= 11
        assert any(e.get("step") == 7 and e.get("status") == "failed" for e in trace_lines)
        assert any(
            e.get("event") == "policy_applied"
            and e.get("policy") == fp["selected_policy"]
            and e.get("recovery_succeeded") is True
            for e in trace_lines
        )
    else:
        assert fp["overall_status"] == "FAILED"
        assert fp["recovery_succeeded"] is False
        assert any(e.get("status") == "failed" for e in trace_lines) or bool(fp.get("workflow_error"))
        if "cmp_44b977d445af" in fp.get("computer_ids", {}).values():
            assert "python3: not found" in (fp.get("workflow_error") or "")
        if "cmp_c924a0e55a39" in fp.get("computer_ids", {}).values():
            assert len(trace_lines) == 4
            assert all(fp["utility_checks"][u]["available"] is True for u in ("sh", "base64", "printf", "mkdir", "cp", "grep", "sha256sum", "tar", "df"))


def test_audit_log_jsonl_schema_and_timestamps():
    """Verify every line in logs/commands.jsonl satisfies required schema and valid timestamps."""
    lines = [
        line
        for line in (LOGS_DIR / "commands.jsonl").read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    assert len(lines) >= 2012
    for idx, line in enumerate(lines, start=1):
        entry = json.loads(line)
        assert {"ts", "sandbox_name", "command", "decision", "execution_target"}.issubset(entry.keys()), (
            f"Line {idx} missing keys"
        )
        assert entry["decision"] in {"allow", "block"}, f"Line {idx} invalid decision"
        assert entry["execution_target"] == "celesto_sandbox", f"Line {idx} invalid target"
        assert entry["sandbox_name"].startswith("sbx-"), f"Line {idx} invalid sandbox_name"
        _assert_iso_timestamp(entry["ts"], f"commands.jsonl:{idx}")


def test_no_secret_exposure_in_reports_logs_or_docs():
    """Ensure no Celesto API keys or Bearer credentials leaked into reports, logs, config, or docs."""
    files_to_scan = (
        list(REPORTS_DIR.glob("*"))
        + [LOGS_DIR / "commands.jsonl", REPO_ROOT / "README.md", REPO_ROOT / "docker-compose.yml", REPO_ROOT / ".env.example"]
        + list((REPO_ROOT / "demo").glob("*"))
    )
    for file_path in files_to_scan:
        if not file_path.is_file() or file_path.suffix == ".mp4":
            continue
        content = file_path.read_text(encoding="utf-8", errors="ignore")
        for pat in SECRET_PATTERNS:
            assert not pat.search(content), f"Potential secret pattern {pat.pattern!r} found in {file_path}"


def test_readme_contains_submission_sections_and_live_demo_url():
    """Verify README covers required submission sections and an explicit honest live_demo_url."""
    readme = (REPO_ROOT / "README.md").read_text(encoding="utf-8")
    assert "live_demo_url" in readme
    required_headings = [
        "Problem Statement",
        "Proposed Solution & System Architecture",
        "Celesto Integration & Sandbox Lifecycle",
        "FastAPI Control Plane, API Endpoints & PostgreSQL Run Ledger",
        "Autonomous 10-Step Workflow & Step-7 Recovery",
        "Containment, Concurrency & Reliability Methodologies",
        "Evaluation Results & Evidence Classification",
        "Security Considerations & Limitations",
        "Installation, Configuration & Docker Compose Setup",
        "Testing, Reproducibility & Demo Instructions",
        "Reports Index",
    ]
    for heading in required_headings:
        assert heading in readme, f"README missing section heading: {heading}"

    partnr_phrases = [
        "Problem statement",
        "How I used Celesto",
        "Eval report",
        "Containment test",
        "State and failure design",
        "Setup",
        "Antigravity",
    ]
    for phrase in partnr_phrases:
        assert phrase in readme, f"README missing Partnr required phrase/disclosure: {phrase}"
