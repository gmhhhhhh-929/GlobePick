HARNESS_RUN_DIR ?= eval/verification/harness-local-$(shell date +%Y%m%d-%H%M%S)
HARNESS_SUITE ?= eval/harness/v1/suite.json
HARNESS_STRATEGIES ?= current,candidate
HARNESS_PYTHON ?= uv run python

.PHONY: eval-harness eval-harness-contracts eval-harness-dev eval-harness-release

# 每次 Harness 修改：安全契约 + 完整真实模型冒烟 + 同源码证据检查。
eval-harness:
	$(HARNESS_PYTHON) -m scripts.eval.harness run --suite $(HARNESS_SUITE) --profile smoke --strategies $(HARNESS_STRATEGIES) --output $(HARNESS_RUN_DIR)
	$(HARNESS_PYTHON) -m scripts.eval.harness verify $(HARNESS_RUN_DIR)

eval-harness-contracts:
	$(HARNESS_PYTHON) -m scripts.eval.harness run --suite $(HARNESS_SUITE) --profile contracts --output $(HARNESS_RUN_DIR)

eval-harness-dev:
	$(HARNESS_PYTHON) -m scripts.eval.harness run --suite $(HARNESS_SUITE) --profile dev --strategies $(HARNESS_STRATEGIES) --output $(HARNESS_RUN_DIR)

eval-harness-release:
	$(HARNESS_PYTHON) -m scripts.eval.harness run --suite $(HARNESS_SUITE) --profile release --strategies $(HARNESS_STRATEGIES) --output $(HARNESS_RUN_DIR) --require-benefit
	$(HARNESS_PYTHON) -m scripts.eval.harness verify $(HARNESS_RUN_DIR) --minimum release

.PHONY: test-core
test-core:
	uv run --extra retrieval python -m pytest -c packages/agent-core/pyproject.toml packages/agent-core/tests

.PHONY: check-secrets
check-secrets:
	python3 scripts/check_secrets.py

.PHONY: speech-download speech-server test-speech
speech-download:
	python3 scripts/setup_speech.py

speech-server:
	LC_ALL=en_US.UTF-8 LANG=en_US.UTF-8 .venv-speech/bin/python scripts/speech_server.py

test-speech:
	uv run python -m pytest tests/test_speech_routes.py tests/test_speech_limits.py tests/test_speech_worker.py
