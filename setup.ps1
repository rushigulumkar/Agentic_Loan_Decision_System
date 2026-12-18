# Agentic Loan Decision System - PowerShell Setup Script
# Cross-platform automation for Windows development environments

param(
    [Parameter(Position=0)]
    [ValidateSet("init", "api", "demo", "test", "clean", "help", "")]
    [string]$Command = "help"
)

function Show-Help {
    Write-Host "Agentic Loan Decision System - Available Commands:" -ForegroundColor Cyan
    Write-Host ""
    Write-Host "  .\setup.ps1 init    - Install API and training dependencies" -ForegroundColor Green
    Write-Host "  .\setup.ps1 api     - Start FastAPI backend server on port 8000" -ForegroundColor Green
    Write-Host "  .\setup.ps1 demo    - Start the synthetic investor demo on port 8765" -ForegroundColor Green
    Write-Host "  .\setup.ps1 test    - Run pytest test suite" -ForegroundColor Green
    Write-Host "  .\setup.ps1 clean   - Clean generated files and caches" -ForegroundColor Green
    Write-Host ""
    Write-Host "For detailed usage, see README.md" -ForegroundColor Yellow
}

function Initialize-System {
    Write-Host "Initializing Agentic Loan Decision System..." -ForegroundColor Cyan
    
    # Install dependencies
    Write-Host "Installing dependencies..." -ForegroundColor Yellow
    python -m pip install --upgrade pip
    python -m pip install -r requirements.txt
    
    python -m pip install -r requirements-training.txt

    Write-Host "Configure reviewed policy evidence: python -m pipeline.ingest_rag --help" -ForegroundColor Yellow
    Write-Host "Train and activate a PD release: see docs/pd-serving.md" -ForegroundColor Yellow
    
    Write-Host "Initialization complete!" -ForegroundColor Green
}

function Start-API {
    Write-Host "Starting FastAPI backend on http://localhost:8000" -ForegroundColor Cyan
    Write-Host "API documentation: http://localhost:8000/docs" -ForegroundColor Yellow
    uvicorn api.app:app --reload --port 8000
}

function Start-Demo {
    Write-Host "Starting synthetic demo: http://127.0.0.1:8765/apply/ and http://127.0.0.1:8765/manager/" -ForegroundColor Cyan
    python -m demo.run --port 8765
}

function Run-Tests {
    Write-Host "Running pytest test suite..." -ForegroundColor Cyan
    python -m pytest tests/ -v --tb=short
}

function Clean-Files {
    Write-Host "Cleaning generated files and caches..." -ForegroundColor Cyan
    
    # Remove Python cache directories
    Get-ChildItem -Path . -Recurse -Name "__pycache__" | ForEach-Object { 
        Remove-Item -Path $_ -Recurse -Force -ErrorAction SilentlyContinue 
    }
    
    # Remove pytest cache
    Get-ChildItem -Path . -Recurse -Name ".pytest_cache" | ForEach-Object { 
        Remove-Item -Path $_ -Recurse -Force -ErrorAction SilentlyContinue 
    }
    
    # Remove .pyc files
    Get-ChildItem -Path . -Recurse -Name "*.pyc" | ForEach-Object { 
        Remove-Item -Path $_ -Force -ErrorAction SilentlyContinue 
    }
    
    Write-Host "Cleanup complete!" -ForegroundColor Green
}

# Main command dispatcher
switch ($Command) {
    "init" { Initialize-System }
    "api" { Start-API }
    "demo" { Start-Demo }
    "test" { Run-Tests }
    "clean" { Clean-Files }
    "help" { Show-Help }
    "" { Show-Help }
    default { 
        Write-Host "Unknown command: $Command" -ForegroundColor Red
        Show-Help 
    }
}