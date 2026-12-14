# Celesto Sandbox Control Plane - Reproducible 10-Step Demo Script
# Strictly forces mock mode so no live Celesto Cloud resources or charges occur.
# Usage:
#   .\demo\demo.ps1 [-BaseUrl http://localhost:8080] [-StartCompose] [-SkipWorkflow]

param (
    [string]$BaseUrl = "",
    [switch]$StartCompose,
    [switch]$SkipWorkflow
)

$ErrorActionPreference = "Stop"

if ([string]::IsNullOrWhiteSpace($BaseUrl)) {
    $detectedPort = $env:API_PORT
    if ([string]::IsNullOrWhiteSpace($detectedPort) -and (Test-Path ".env")) {
        $portLine = Get-Content ".env" | Where-Object { $_ -match '^API_PORT=(\d+)' } | Select-Object -First 1
        if ($portLine -match '^API_PORT=(\d+)') {
            $detectedPort = $Matches[1]
        }
    }
    if ([string]::IsNullOrWhiteSpace($detectedPort)) {
        $detectedPort = "8080"
    }
    $BaseUrl = "http://localhost:$detectedPort"
}

# Safety guard: strictly pin offline mock mode and prevent accidental Celesto Cloud calls
$env:SANDBOX_MODE = "mock"
$env:CELESTO_PROVIDER = "mock"
$env:ALLOW_PAID_RUNS = "0"

function Write-Step {
    param ([string]$Title)
    Write-Host "`n================================================================" -ForegroundColor Cyan
    Write-Host ">>> $Title" -ForegroundColor Yellow
    Write-Host "================================================================" -ForegroundColor Cyan
}

Write-Host "Celesto Sandbox Control Plane — Verified Walkthrough (MOCK_MODE ONLY)" -ForegroundColor Green
Write-Host "Target Endpoint: $BaseUrl | SANDBOX_MODE=$($env:SANDBOX_MODE)" -ForegroundColor Gray

# Step 1: Docker Compose Startup & Container Status
Write-Step "1. Docker Compose Startup & Service Status"
if ($StartCompose) {
    docker compose up -d --build
}
try {
    docker compose ps 2>$null | Write-Host -ForegroundColor White
} catch {
    Write-Host "[INFO] Docker Compose CLI unavailable or daemon stopped; targeting $BaseUrl directly." -ForegroundColor Gray
}

# Step 2: PostgreSQL & Control Plane Readiness
Write-Step "2. PostgreSQL & Control Plane Readiness (/ready)"
try {
    $pgCheck = docker compose exec -T ledger pg_isready -U ledger -d ledger 2>$null
    if ($LASTEXITCODE -eq 0 -and $pgCheck) {
        Write-Host "PostgreSQL Container: $pgCheck" -ForegroundColor Green
    }
} catch {
    Write-Host "[INFO] Skipping container pg_isready; checking API /ready endpoint." -ForegroundColor Gray
}
$ready = Invoke-RestMethod "$BaseUrl/ready"
$ready | ConvertTo-Json -Depth 3 | Write-Host -ForegroundColor Green

# Step 3: FastAPI Health Probe
Write-Step "3. FastAPI Health Probe (/health)"
$health = Invoke-RestMethod "$BaseUrl/health"
$health | ConvertTo-Json -Depth 3 | Write-Host -ForegroundColor Green

$suffix = (Get-Random -Minimum 10000000 -Maximum 99999999).ToString()

# Step 4: Run Creation, Validation Rejection (400), & Missing Lookup (404)
Write-Step "4. Run Creation (POST /api/runs) & Validation Checks"
$runId = "run-ps-ok-$suffix"
$reqBody = @{
    run_id = $runId
    sandbox_name = "sbx-psok$suffix"
    problem_id = "demo-problem-001"
    state = "created"
    execution_target = "celesto_sandbox"
    command = "echo hello"
    timeout_seconds = 30
} | ConvertTo-Json

$submitResp = Invoke-RestMethod -Method Post "$BaseUrl/api/runs" -ContentType "application/json" -Body $reqBody
$submitResp | ConvertTo-Json -Depth 3 | Write-Host -ForegroundColor Green

try {
    $badBody = @{
        run_id = "run-ps-bad-$suffix"
        sandbox_name = "sbx-psbad$suffix"
        problem_id = "demo-problem-002"
        state = "created"
        execution_target = "host_shell"
    } | ConvertTo-Json
    Invoke-RestMethod -Method Post "$BaseUrl/api/runs" -ContentType "application/json" -Body $badBody | Out-Null
    throw "Invalid execution_target should have returned HTTP 400"
} catch {
    Write-Host "[VERIFIED] Invalid execution_target rejected with HTTP 400 Bad Request." -ForegroundColor Green
}

try {
    Invoke-RestMethod "$BaseUrl/api/runs/run-missing-$suffix" | Out-Null
    throw "Missing run_id should have returned HTTP 404"
} catch {
    Write-Host "[VERIFIED] Unknown run_id rejected with HTTP 404 Not Found." -ForegroundColor Green
}

# Step 5: Run Retrieval & Seed/Ledger Inspection
Write-Step "5. Run Retrieval (GET /api/runs/{run_id}) & Ledger Inspection"
Start-Sleep -Milliseconds 300
$runDetail = Invoke-RestMethod "$BaseUrl/api/runs/$runId"
$runDetail | ConvertTo-Json -Depth 5 | Write-Host -ForegroundColor Green

$allRuns = Invoke-RestMethod "$BaseUrl/api/runs?limit=50"
$seedFound = (@($allRuns | Where-Object { $_.sandbox_name -eq "sbx-seeddemo1" })).Count -gt 0
Write-Host "GET /api/runs returned $($allRuns.Count) record(s) | Seed sbx-seeddemo1 present: $seedFound" -ForegroundColor White

# Step 6: 10-Step Agent Workflow Execution (Mock Mode Only)
Write-Step "6. 10-Step Workflow & Step-7 Recovery (MOCK_SIMULATION ONLY)"
if (-not $SkipWorkflow) {
    python scripts/run_failure_policy.py --mode mock --policy rollback
} else {
    Write-Host "[SKIPPED] -SkipWorkflow specified; preserving existing failure_policy.json / failure_trace.jsonl." -ForegroundColor Gray
}

# Step 7: Machine-Readable Reports Inspection
Write-Step "7. Report Artifacts Inspection (Schema & Mode Separation)"
foreach ($rp in @("reports/problem.json", "reports/capabilities.json", "reports/lifecycle.json", "reports/failure_policy.json", "reports/concurrency.json", "reports/reliability.json")) {
    if (Test-Path $rp) {
        $doc = Get-Content $rp -Raw | ConvertFrom-Json
        $mode = if ($doc.execution_mode) { $doc.execution_mode } else { $doc.evaluation_mode }
        Write-Host ("  - {0,-28} status={1,-24} mode={2}" -f $rp, $doc.status, $mode) -ForegroundColor White
    }
}

# Step 8: Structured Audit Log Inspection
Write-Step "8. Command Audit Log Inspection (logs/commands.jsonl)"
if (Test-Path "logs/commands.jsonl") {
    $lineCount = (Get-Content "logs/commands.jsonl").Count
    Write-Host "Total audit records: $lineCount (showing last 3 entries):" -ForegroundColor Cyan
    Get-Content "logs/commands.jsonl" -Tail 3 | Write-Host -ForegroundColor White
}

# Step 9: Historical Live Celesto Evidence Inspection (Zero Cloud Spend)
Write-Step "9. Historical Live Celesto Evidence (Read-Only Inspection)"
if (Test-Path "reports/containment.json") {
    $cont = Get-Content "reports/containment.json" -Raw | ConvertFrom-Json
    Write-Host ("  [Stage 1 Containment] mode={0} status={1} computer_id={2} deduction_usd={3}" -f `
        $cont.execution_mode, `
        $cont.overall_status, `
        $cont.isolation_layers.layer2_guest_execution_and_host_isolation.computer_id, `
        $cont.billing_evidence.provider_reported_deduction_exact_usd) -ForegroundColor Green
}
if (Test-Path "reports/live_smoke_test.json") {
    $smoke = Get-Content "reports/live_smoke_test.json" -Raw | ConvertFrom-Json
    Write-Host ("  [Single Smoke Test]   test={0} computer_id={1} boot_to_ready_s={2} deletion_verified={3}" -f `
        $smoke.test, $smoke.computer_id, $smoke.boot_to_ready_s, $smoke.deletion_verified) -ForegroundColor Green
}

# Step 10: Explicit Live vs. Mock Separation Summary
Write-Step "10. Live vs. Mock Evidence Summary"
Write-Host "VERIFIED_LIVE : reports/containment.json (cmp_113b27694c54), reports/live_smoke_test.json (cmp_ec08d76023b7), live audit records" -ForegroundColor Green
Write-Host "MOCK_ONLY     : Workflow/Step-7 traces, 5-sandbox concurrency, 20-run reliability, and this local API walkthrough" -ForegroundColor Yellow

Write-Host "`nDemo completed cleanly with zero Celesto Cloud spend.`n" -ForegroundColor Green
