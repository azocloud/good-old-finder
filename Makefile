.DEFAULT_GOAL := help

.PHONY: help setup setup-pipeline setup-decision-model setup-decision-model-rocm setup-extension \
	test test-pipeline test-extension \
	lint lint-pipeline lint-extension lint-firefox \
	build-extension build-chrome build-firefox \
	pipeline-demo pipeline-demo-gemini pipeline-seed pipeline-seed-decision-gpu \
	pipeline-update pipeline-update-decision pipeline-update-decision-gpu \
	pipeline-update-decision-gemini pipeline-verify-pending pipeline-verify-pending-gpu \
	pipeline-verify-pending-gemini pipeline-recheck-matched pipeline-recheck-matched-decision \
	pipeline-recheck-matched-decision-gpu pipeline-recheck-matched-decision-gemini \
	pipeline-sync-missing pipeline-overrides \
	pipeline-gpu-info pipeline-inspect-log \
	check-file-limits clean

PIPELINE_DIR := pipeline
EXTENSION_DIR := extension
DATA_DIR := $(abspath data)
DATASET ?= data/all.parquet
RETRY_BATCH_SIZE ?= 100
UPDATE_BATCH_SIZE ?= $(RETRY_BATCH_SIZE)
RECHECK_BATCH_SIZE ?= 100
RECHECK_MIN_SCORE ?= 0.0
RECHECK_MAX_SCORE ?= 0.95
RECHECK_EXCLUDE_MODELS ?=
RECHECK_WEIGHT_POWER ?= 3.0
RECHECK_FLAGS := --batch-size "$(RECHECK_BATCH_SIZE)" --min-score "$(RECHECK_MIN_SCORE)" --max-score "$(RECHECK_MAX_SCORE)" --weight-power "$(RECHECK_WEIGHT_POWER)" $(if $(RECHECK_EXCLUDE_MODELS),--exclude-decision-model "$(RECHECK_EXCLUDE_MODELS)",)
DECISION_MODEL ?= hf/d3-mini
DECISION_RPM ?=
DECISION_TPM ?=
DECISION_RPD ?=
DECISION_RATE_FLAGS := $(if $(DECISION_RPM),--decision-rpm "$(DECISION_RPM)",) $(if $(DECISION_TPM),--decision-tpm "$(DECISION_TPM)",) $(if $(DECISION_RPD),--decision-rpd "$(DECISION_RPD)",)
ROCM_INDEX_URL ?= https://download.pytorch.org/whl/rocm7.2
MAX_LINES := 1000

help: ## Show available targets
	@grep -E '^[a-zA-Z0-9_-]+:.*?## ' $(MAKEFILE_LIST) | \
		awk 'BEGIN {FS = ":.*?## "}; {printf "  \033[36m%-22s\033[0m %s\n", $$1, $$2}'

setup: setup-pipeline setup-extension ## Install dependencies for both pipeline and extension

setup-pipeline: ## Install Python pipeline dependencies with uv
	cd $(PIPELINE_DIR) && uv sync

setup-decision-model: ## Install optional Decision 3.0 (transformers/torch) dependencies
	cd $(PIPELINE_DIR) && uv sync --extra decision-model

setup-decision-model-rocm: ## Install optional Decision 3.0 dependencies with AMD ROCm PyTorch wheels
ifeq ($(ROCM_INDEX_URL),https://download.pytorch.org/whl/rocm7.2)
	cd $(PIPELINE_DIR) && uv sync --extra decision-model-rocm --reinstall-package triton-rocm
else
	cd $(PIPELINE_DIR) && uv sync --extra decision-model-rocm && (uv pip uninstall triton triton-rocm pytorch-triton-rocm 2>/dev/null || true) && uv pip install --index-url "$(ROCM_INDEX_URL)" --reinstall torch torchvision
endif

setup-extension: ## Install Node dependencies for the browser extension
	cd $(EXTENSION_DIR) && npm install

test: test-pipeline test-extension ## Run all pipeline and extension tests

test-pipeline: ## Run Python pipeline unit tests
	cd $(PIPELINE_DIR) && uv run pytest

test-extension: ## Run browser extension Vitest suite
	cd $(EXTENSION_DIR) && npm test

lint: lint-pipeline lint-extension ## Run linters and typecheckers for pipeline and extension

lint-pipeline: ## Run ruff and mypy on the pipeline
	cd $(PIPELINE_DIR) && uv run ruff check . && uv run mypy src

lint-extension: ## Run eslint and TypeScript typecheck on the extension
	cd $(EXTENSION_DIR) && npm run lint && npm run typecheck

lint-firefox: build-firefox ## Build and validate the final Firefox bundle with Mozilla web-ext lint
	cd $(EXTENSION_DIR) && npm run lint:firefox

build-extension: ## Build both Chrome and Firefox MV3 extension bundles
	cd $(EXTENSION_DIR) && npm run build

build-chrome: ## Build Chrome MV3 extension bundle
	cd $(EXTENSION_DIR) && npm run build:chrome

build-firefox: ## Build Firefox MV3 extension bundle
	cd $(EXTENSION_DIR) && npm run build:firefox

pipeline-demo: ## Run bounded 3-game live API smoke demo into /tmp/gof-demo
	cd $(PIPELINE_DIR) && uv run gof-pipeline demo --limit 3 --output-dir /tmp/gof-demo

pipeline-demo-gemini: ## Run bounded 3-game offline fixture demo with gemini/gemini-decision-2 (requires GEMINI_API_KEY)
	cd $(PIPELINE_DIR) && uv run gof-pipeline demo --offline --limit 3 --output-dir /tmp/gof-demo --with-decision-model --decision-model gemini/gemini-decision-2 $(DECISION_RATE_FLAGS)

pipeline-seed: ## Run initial catalog seed (override DATASET=path/to/all.parquet)
	cd $(PIPELINE_DIR) && uv run gof-pipeline seed --dataset "$(abspath $(DATASET))" --data-dir "$(DATA_DIR)"

pipeline-seed-decision-gpu: ## Run initial catalog seed with decision model on GPU (override DECISION_MODEL=hf/d3-mini)
	cd $(PIPELINE_DIR) && uv run gof-pipeline seed --dataset "$(abspath $(DATASET))" --data-dir "$(DATA_DIR)" --with-decision-model --decision-model "$(DECISION_MODEL)" --use-gpu $(DECISION_RATE_FLAGS)

pipeline-update: ## Run weekly incremental GOG-to-Steam update (override UPDATE_BATCH_SIZE=100)
	cd $(PIPELINE_DIR) && uv run gof-pipeline update --data-dir "$(DATA_DIR)" --batch-size "$(UPDATE_BATCH_SIZE)"

pipeline-update-decision: ## Run weekly update with decision model (default DECISION_MODEL=hf/d3-mini on CPU)
	cd $(PIPELINE_DIR) && uv run gof-pipeline update --data-dir "$(DATA_DIR)" --with-decision-model --decision-model "$(DECISION_MODEL)" --batch-size "$(UPDATE_BATCH_SIZE)" $(DECISION_RATE_FLAGS)

pipeline-update-decision-gpu: ## Run weekly update with local HF decision model on opt-in ROCm/CUDA GPU
	cd $(PIPELINE_DIR) && uv run gof-pipeline update --data-dir "$(DATA_DIR)" --with-decision-model --decision-model "$(DECISION_MODEL)" --use-gpu --batch-size "$(UPDATE_BATCH_SIZE)" $(DECISION_RATE_FLAGS)

pipeline-update-decision-gemini: ## Run weekly update with Gemini Decisions API (default gemini/gemini-decision-2; requires GEMINI_API_KEY)
	cd $(PIPELINE_DIR) && uv run gof-pipeline update --data-dir "$(DATA_DIR)" --with-decision-model --decision-model gemini/gemini-decision-2 --batch-size "$(UPDATE_BATCH_SIZE)" $(DECISION_RATE_FLAGS)

pipeline-verify-pending: ## Backfill unverified cached games using decision model (default DECISION_MODEL=hf/d3-mini)
	cd $(PIPELINE_DIR) && uv run gof-pipeline verify-pending --data-dir "$(DATA_DIR)" --decision-model "$(DECISION_MODEL)" $(DECISION_RATE_FLAGS)

pipeline-verify-pending-gpu: ## Backfill unverified cached games using local HF decision model on GPU
	cd $(PIPELINE_DIR) && uv run gof-pipeline verify-pending --data-dir "$(DATA_DIR)" --decision-model "$(DECISION_MODEL)" --use-gpu $(DECISION_RATE_FLAGS)

pipeline-verify-pending-gemini: ## Backfill unverified cached games using Gemini Decisions API (requires GEMINI_API_KEY)
	cd $(PIPELINE_DIR) && uv run gof-pipeline verify-pending --data-dir "$(DATA_DIR)" --decision-model gemini/gemini-decision-2 $(DECISION_RATE_FLAGS)

pipeline-recheck-matched: ## Recheck a score-weighted random batch of matched games (heuristics only)
	cd $(PIPELINE_DIR) && uv run gof-pipeline recheck-matched --data-dir "$(DATA_DIR)" $(RECHECK_FLAGS)

pipeline-recheck-matched-decision: ## Recheck matched games with decision model (default DECISION_MODEL=hf/d3-mini on CPU)
	cd $(PIPELINE_DIR) && uv run gof-pipeline recheck-matched --data-dir "$(DATA_DIR)" --with-decision-model --decision-model "$(DECISION_MODEL)" $(RECHECK_FLAGS) $(DECISION_RATE_FLAGS)

pipeline-recheck-matched-decision-gpu: ## Recheck matched games with local HF decision model on opt-in ROCm/CUDA GPU
	cd $(PIPELINE_DIR) && uv run gof-pipeline recheck-matched --data-dir "$(DATA_DIR)" --with-decision-model --decision-model "$(DECISION_MODEL)" --use-gpu $(RECHECK_FLAGS) $(DECISION_RATE_FLAGS)

pipeline-recheck-matched-decision-gemini: ## Recheck matched games with Gemini Decisions API (requires GEMINI_API_KEY)
	cd $(PIPELINE_DIR) && uv run gof-pipeline recheck-matched --data-dir "$(DATA_DIR)" --with-decision-model --decision-model gemini/gemini-decision-2 $(RECHECK_FLAGS) $(DECISION_RATE_FLAGS)

pipeline-sync-missing: ## Crawl full GOG catalog index and queue missing entries in data/unmatched_gog.json
	cd $(PIPELINE_DIR) && uv run gof-pipeline sync-missing --data-dir "$(DATA_DIR)"

pipeline-overrides: ## Regenerate primary and potential JSONs with data/manual_overrides.json
	cd $(PIPELINE_DIR) && uv run gof-pipeline apply-overrides --data-dir "$(DATA_DIR)"

pipeline-gpu-info: ## Show detected PyTorch/Transformers and ROCm/CUDA GPU status
	cd $(PIPELINE_DIR) && uv run gof-pipeline gpu-info

pipeline-inspect-log: ## Query local data/match_log.sqlite3 (pass GOG_ID=<id>)
	cd $(PIPELINE_DIR) && uv run gof-pipeline inspect-log $(if $(GOG_ID),$(GOG_ID),) --log-file "$(DATA_DIR)/match_log.sqlite3"

check-file-limits: ## Verify all source files under pipeline/ and extension/{src,tests,scripts} are < 1000 lines
	@failed=0; \
	files=$$( { \
		[ -d $(PIPELINE_DIR) ] && find $(PIPELINE_DIR) \
			\( -name '.venv' -o -name '__pycache__' -o -name '.pytest_cache' -o -name '.mypy_cache' -o -name '.ruff_cache' -o -name 'dist' -o -name 'build' -o -name '*.egg-info' \) -prune -o \
			-type f \( -name '*.py' -o -path '$(PIPELINE_DIR)/src/*' -o -path '$(PIPELINE_DIR)/tests/*' \) -print; \
		for d in $(EXTENSION_DIR)/src $(EXTENSION_DIR)/tests $(EXTENSION_DIR)/scripts; do \
			[ -d "$$d" ] && find "$$d" -type f; \
		done; \
	} ); \
	for f in $$files; do \
		lines=$$(wc -l < "$$f"); \
		if [ "$$lines" -ge $(MAX_LINES) ]; then \
			echo "FAIL: $$f has $$lines lines (limit < $(MAX_LINES))"; \
			failed=1; \
		fi; \
	done; \
	if [ "$$failed" -ne 0 ]; then \
		exit 1; \
	fi; \
	echo "OK: all checked source files are under $(MAX_LINES) lines."

clean: ## Remove build artifacts and caches (preserves data/*.json and datasets/)
	rm -rf $(EXTENSION_DIR)/dist $(EXTENSION_DIR)/build \
		$(PIPELINE_DIR)/.pytest_cache $(PIPELINE_DIR)/.mypy_cache $(PIPELINE_DIR)/.ruff_cache \
		/tmp/gof-demo
	[ -d $(PIPELINE_DIR) ] && find $(PIPELINE_DIR) -type d -name '__pycache__' -exec rm -rf {} + 2>/dev/null || true
