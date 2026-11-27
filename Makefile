.PHONY: install seed run test cli screenshots docker

install:
	python -m pip install -r requirements-dev.txt

seed:
	python -m app.seed --force

run:
	python -m uvicorn app.main:app --reload --port 8000

test:
	python -m pytest -q

cli:
	python -m app.cli

screenshots:  ## needs a running server and `npm i playwright`
	node scripts/screenshots.js http://localhost:8000 docs/screenshots

docker:
	docker build -t ai-reporting-assistant . && docker run --rm -p 8000:8000 --env-file .env ai-reporting-assistant
