.PHONY: up down test demo logs shell migrations

up:            ## build and start API + Postgres on http://localhost:8010
	docker compose up -d --build web

down:          ## stop everything (add -v to also drop the DB volume)
	docker compose down

test:          ## run the whole test suite inside Docker (Postgres)
	docker compose run --rm web pytest -v

demo:          ## scripted end-to-end walkthrough against the running API (~65 s)
	python3 scripts/demo.py

logs:
	docker compose logs -f web

shell:
	docker compose run --rm web python manage.py shell

migrations:
	docker compose run --rm web python manage.py makemigrations
