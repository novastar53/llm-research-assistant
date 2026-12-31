# Compatible with the GNU Make 3.81 shipped with macOS.
.DEFAULT_GOAL := app
.PHONY: app backend node-deps frontend links run stop restart test clean dmg check-mac
APP := build/Research Explorer.app
STEP := python3 macos/dev_build.py
WEB_DEPS := frontend/package.json frontend/package-lock.json
NATIVE := $(filter-out macos/Smoke.swift macos/stop-dev.swift,$(wildcard macos/*.swift)) \
	macos/Info.plist macos/build-app.sh macos/install.sh macos/agent-cli.sh \
	macos/open-agent.sh macos/agent-instructions.md macos/agent-briefing.md docs/images/robot-scientist-banner.png \
	AGENTS.md README.md docs/rex.md docs/runpod.md

check-mac:
	@test "$$(uname -s)" = Darwin || { echo "The desktop app requires macOS." >&2; exit 1; }

backend:
	@$(STEP) .venv/.explorer-sync .venv/bin/python pyproject.toml uv.lock .python-version -- uv sync --locked --dev

node-deps:
	@$(STEP) frontend/node_modules/.explorer-sync frontend/node_modules/.bin/vite $(WEB_DEPS) -- npm ci --prefix frontend

frontend: node-deps
	@$(STEP) --tree frontend/dist frontend/dist/.explorer-build frontend/dist/index.html $(WEB_DEPS) frontend/src \
		frontend/public frontend/benchmarks frontend/index.html frontend/vite.config.ts frontend/tsconfig.json \
		-- npm run build --prefix frontend

app: check-mac backend frontend
	@$(STEP) --tree "$(APP)" build/.explorer-native "$(APP)/Contents/MacOS/ResearchExplorer" $(NATIVE) \
		-- bash macos/install.sh --monitor-runs --output-dir build

# Opt in once. Rebuilds replace the bundle at the same absolute path.
links: app
	@$(STEP) --links

run: app
	open "$$PWD/$(APP)"

stop: check-mac
	@xcrun swift macos/stop-dev.swift "$(APP)"

# Quit before changing dependencies or replacing a running bundle, even with -j.
restart: stop
	@$(MAKE) run
	@$(STEP) --check-links

test: backend node-deps
	.venv/bin/ruff check .
	.venv/bin/ruff format --check .
	.venv/bin/python -m pytest -q
	npm run typecheck --prefix frontend
	npm test --prefix frontend

clean:
	@test ! -L build && test ! -L frontend
	@$(STEP) --clean-app
	rm -rf build/.explorer-native frontend/dist frontend/tsconfig.tsbuildinfo

dmg: check-mac node-deps
	bash macos/package.sh
	bash macos/verify-dmg.sh
