# ER-диаграммы

## База нормализации и интерфейса `global_id.db`

```mermaid
erDiagram
    source_rows ||--o| records : "row_id"
    source_rows ||--o{ load_issues : "row_id"
    source_rows {
        INTEGER row_id PK
        TEXT source_file
        TEXT local_id
        TEXT raw_json
    }
    records {
        INTEGER row_id PK, FK
        TEXT global_id_norm
        TEXT fo2_id
        TEXT deal_no_norm
    }
    load_issues {
        INTEGER row_id FK
        TEXT field
        TEXT raw_value
    }
    manual_fixes {
        TEXT source_system PK
        TEXT local_deal_id PK
        TEXT new_global_id
        TEXT comment
    }
```

Интерфейс применяет ручную правку по паре «система, локальный ID». Между `manual_fixes` и исходными строками связь реализована на уровне приложения.

## База SQL-проверки `db/deals.db`

```mermaid
erDiagram
    source_rows ||--o| matches : "source_row_id"
    deals ||--o{ matches : "global_id"
    source_rows ||--o{ anomalies : "source_row_id"
    source_rows {
        INTEGER id PK
        TEXT file_name
        INTEGER row_number
        TEXT local_id
    }
    deals {
        TEXT global_id PK
    }
    matches {
        INTEGER source_row_id PK, FK
        TEXT global_id FK
        TEXT reason
    }
    anomalies {
        INTEGER id PK
        INTEGER source_row_id FK
        TEXT reason
        TEXT status
    }
```

[Полная схема базы SQL-проверки](../../db/schema.sql)
