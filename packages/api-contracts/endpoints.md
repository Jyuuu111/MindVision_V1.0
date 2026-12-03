# API Contracts

## Health

- `GET /health`

## Crawl

- `POST /crawl/tasks`
- `GET /crawl/tasks`

## Contents

- `GET /contents`
- `GET /contents/{id}`

## Risks

- `POST /risk/analyze/{content_id}`
- `GET /risks`
- `GET /risks/{id}`

## Reports

- `POST /reports/content/{content_id}`
- `GET /reports`
- `GET /reports/{id}`

## Migrated BettaFish Interfaces

- `GET /agents/capabilities`
- `POST /agents/query/preview`
- `POST /media/inspect`
- `POST /sentiment/analyze`
- `GET /insights/summary`
- `POST /forum/moderate/{risk_id}`
- `GET /legacy/ui/inventory`
- `GET /system/apps`
- `GET /system/config-schema`
- `POST /workflows/bettafish/preview`
- `GET /exports/examples`
- `POST /exports/report/{report_id}`
