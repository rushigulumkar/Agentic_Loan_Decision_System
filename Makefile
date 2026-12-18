# Loan Intelligence - Makefile

.PHONY: help init api demo test clean setup

help:
	@echo "Loan Intelligence - Available Commands:"
	@echo ""
	@echo "  make init    - Install API and training dependencies"
	@echo "  make api     - Start FastAPI backend on port 8000 (/apply/ and /manager/)"
	@echo "  make demo    - Start the synthetic investor demo on port 8765"
	@echo "  make test    - Run pytest test suite"
	@echo "  make setup   - Run automated setup script"
	@echo "  make clean   - Clean generated files and caches"
	@echo ""
	@echo "For detailed usage, see README.md"

init:
	@python -m pip install --upgrade pip
	@python -m pip install -r requirements.txt
	@python -m pip install -r requirements-training.txt
	@echo "Configure reviewed policy evidence: python -m pipeline.ingest_rag --help"
	@echo "Train and activate a PD release: see docs/pd-serving.md"

api:
	@echo "API docs: http://localhost:8000/docs  Pages: http://localhost:8000/apply/ and /manager/"
	@uvicorn api.app:app --reload --port 8000

demo:
	@python -m demo.run --port 8765

test:
	@python -m pytest tests/ -v --tb=short

setup:
	@chmod +x setup.sh 2>/dev/null || true
	@./setup.sh

clean:
	@find . -type d -name "__pycache__" -exec rm -rf {} + 2>/dev/null || true
	@find . -type d -name ".pytest_cache" -exec rm -rf {} + 2>/dev/null || true
	@find . -name "*.pyc" -delete 2>/dev/null || true
	@echo "Cleanup complete."
