param(
    [ValidateRange(1024, 65535)][int]$Port = 8765,
    [switch]$Background
)
$ErrorActionPreference = 'Stop'
Push-Location -LiteralPath $PSScriptRoot
try {
    Write-Host "Loan Intelligence  Borrower: http://127.0.0.1:$Port/apply/  Manager: http://127.0.0.1:$Port/manager/"
    if ($Background) {
        $demoLogDirectory = Join-Path $PSScriptRoot 'data'
        New-Item -ItemType Directory -Path $demoLogDirectory -Force | Out-Null
        $demoOutput = Join-Path $demoLogDirectory "investor-demo-$Port.stdout.log"
        $demoErrors = Join-Path $demoLogDirectory "investor-demo-$Port.stderr.log"
        $demoPython = (Get-Command python -ErrorAction Stop).Source
        $demoProcess = Start-Process -FilePath $demoPython -ArgumentList @('-m', 'demo.run', '--port', $Port) `
            -WorkingDirectory $PSScriptRoot -WindowStyle Hidden -PassThru `
            -RedirectStandardOutput $demoOutput -RedirectStandardError $demoErrors
        $demoRecord = @{ process_id = $demoProcess.Id; port = $Port; url = "http://127.0.0.1:$Port/manager/"; started_at = (Get-Date).ToUniversalTime().ToString('o') }
        $demoRecord | ConvertTo-Json | Set-Content -LiteralPath (Join-Path $demoLogDirectory "investor-demo-$Port.process.json")
        Write-Host "Started hidden demo process $($demoProcess.Id). Logs: $demoErrors"
        Write-Host 'Startup takes a few seconds. No production .env is loaded.'
    } else {
        Write-Host 'Leave this terminal running. Press Ctrl+C to stop. No production .env is loaded.'
        python -m demo.run --port $Port
    }
} finally {
    Pop-Location
}
