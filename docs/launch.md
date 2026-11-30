# Запуск и демонстрация

Команды выполняются в PowerShell из корня репозитория. Требуется Python 3.10 или новее.

```powershell
python -m pip install -r requirements.txt
python loader.py data/raw global_id.db
python -m streamlit run ui/app.py
```

Открой адрес из терминала. Найди `GID-8eb51edf` на вкладке сделок. Открой одну аномалию, посмотри исходную запись, сохрани контрольную привязку и проверь её на вкладке ручных исправлений после перезапуска. После демонстрации правку можно отменить через интерфейс.

## Базовый расчёт и SQL-проверка

Открой второй терминал в корне проекта и выполни:

```powershell
Push-Location data/raw
python ../../matching/matcher.py ../../global_id.db
Pop-Location
python db/import_fo1.py
python db/import_matches.py
python db/import_anomalies.py
python db/save_control_matches.py
```

`save_control_matches.py` выводит связанные строки FO1, FO2 и BO1 для контрольного Global ID. При работе с обновлёнными исходными выгрузками используй новую проверочную `deals.db`, так как импорт пропускает уже загруженные позиции файла.
