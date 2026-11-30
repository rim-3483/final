# Data Lineage

```mermaid
flowchart TD
    CSV["Шесть исходных CSV"] --> LOADER["loader.py"]
    XLSX["field_mapping.xlsx"] --> LOADER
    LOADER --> NDB["global_id.db"]
    NDB --> MATCH["Алгоритм сопоставления"]
    MATCH --> UI["Streamlit: витрина и аномалии"]
    UI --> FIX["manual_fixes в global_id.db"]
    FIX --> UI
    MATCH --> REPORT["Три CSV-отчёта при запуске из терминала"]
    CSV --> CHECK["db/deals.db"]
    REPORT --> CHECK
```

Для аудита привязка и аномалия в `db/deals.db` ссылаются на исходную строку с именем файла и её номером. В Streamlit ручные исправления хранятся в `global_id.db` и применяются к отображаемым результатам. Терминальный запуск алгоритма выдаёт базовый автоматический расчёт.
