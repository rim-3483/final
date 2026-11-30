import hashlib
import json
import re
import sqlite3
import sys
import time
from collections import defaultdict
import numpy as np
import pandas as pd


def make_fallback_gid(seed: str) -> str:
    """
    Генерирует детерминированный резервный Global ID формата GID-xxxxxxxx (8 hex-символов)
    на основе MD5-хэша от переданной строки (например, fo1_deal_id).
    Нужен для случаев, когда в главной системе FO1 отсутствует валидный global_id
    и его не удалось восстановить по другим системам.
    """
    digest = hashlib.md5(seed.encode("utf-8")).hexdigest()[:8]
    return f"GID-{digest}"


def extract_f2_from_bo_id(bo_id) -> str | None:
    """
    Извлекает идентификатор сделки FO2 (формата f2_xxxxxxxx) из составного локального ID
    бэк-офиса вида 'b1_f2_317d13c1_0001'.
    Используется как резервный ключ связи, если в колонке fo2_deal_id пусто или стоит заглушка.
    """
    if not bo_id:
        return None
    m = re.search(r"(f2_[0-9a-f]{8})", str(bo_id).strip().lower())
    return m.group(1) if m else None


def recover_f2_no_underscore(raw_fo2) -> str | None:
    """
    Восстанавливает ID сделки FO2, в котором при выгрузке потерялось нижнее подчеркивание
    (например, 'f20d3fea626' -> 'f2_0d3fea626').
    Искусственные заглушки вида 'f2_missing_...' игнорирует и возвращает None.
    """
    if not raw_fo2:
        return None
    s = str(raw_fo2).strip().lower()
    if s.startswith("f2_missing"):
        return None
    m = re.fullmatch(r"f2([0-9a-f]{8})", s)
    return f"f2_{m.group(1)}" if m else None
def recover_7digit_gid(raw_gid) -> str | None:
    """
    Формирует кандидата формата GID-0xxxxxxx для 7-значных hex-идентификаторов,
    у которых при открытии в Excel был отброшен ведущий ноль (например, '7799928' -> 'GID-07799928').
    По спецификации loader.py такой ID считается нераспознанным, поэтому проверяется
    только на этапе матчинга при наличии точного совпадения в FO1.
    """
    if not raw_gid:
        return None
    s = re.sub(r"^(?:gid[-:])", "", str(raw_gid).strip(), flags=re.IGNORECASE).lower()
    if re.fullmatch(r"[0-9a-f]{7}", s):
        return f"GID-0{s}"
    return None


def clean_text(val) -> str | None:
    """
    Приводит текстовое поле (название контрагента) к нижнему регистру,
    удаляет крайние пробелы и схлопывает повторяющиеся пробелы внутри строки.
    """
    if val is None or (isinstance(val, float) and np.isnan(val)) or str(val).strip() == "":
        return None
    return re.sub(r"\s+", " ", str(val).strip().lower())


def parse_decimal_text(val) -> float:
    """
    Преобразует строковое представление суммы из SQLite (которое loader.py сохраняет
    как текст из Decimal) в число с плавающей точкой float для агрегации и сверки.
    """
    if val is None or (isinstance(val, float) and np.isnan(val)) or str(val).strip() == "":
        return np.nan
    try:
        return float(str(val).strip())
    except ValueError:
        return np.nan


def load_from_db(db_path: str) -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame, pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    """
    Загружает предварительно нормализованные данные из SQLite-базы, сформированной модулем loader.py.
    Объединяет таблицу очищенных полей (records) с таблицей исходных строк (source_rows),
    извлекая из raw_json дополнительные атрибуты (тип сделки, контрагента, ISIN, портфели, потоки),
    а также исходные ID для работы алгоритмов резервного восстановления ключей.
    Возвращает 6 DataFrame по каждой из систем: FO1, FO2, BO1, BO1_portfolio, BO2, BO2_cashflows.
    """
    con = sqlite3.connect(db_path)
    df = pd.read_sql_query(
        """
        SELECT
            r.row_id, r.system, r.local_id, r.global_id_norm, r.fo2_id,
            r.deal_no_norm, r.amount, r.currency, r.trade_date, r.maturity_date,
            r.report_date, r.review_date, r.valuation_date, r.cashflow_date,
            r.leg, r.counterparty_inn, r.raw_id_corrupted,
            s.source_file, s.original_global_id, s.raw_json
        FROM records r
        JOIN source_rows s ON r.row_id = s.row_id
        """,
        con,
    )
    con.close()

    raw_dicts = df["raw_json"].apply(json.loads)
    df["deal_type"] = raw_dicts.apply(lambda d: d.get("deal_type") or None)
    df["counterparty_name"] = raw_dicts.apply(lambda d: clean_text(d.get("counterparty_name")))
    df["isin"] = raw_dicts.apply(lambda d: d.get("isin") or None)
    df["portfolio_code"] = raw_dicts.apply(lambda d: d.get("portfolio_code") or None)
    df["quantity"] = raw_dicts.apply(lambda d: d.get("quantity") or None)
    df["cashflow_type"] = raw_dicts.apply(lambda d: d.get("cashflow_type") or None)
    df["raw_fo1_deal_id"] = raw_dicts.apply(lambda d: (d.get("fo1_deal_id") or "").strip().lower() or None)
    df["raw_fo2_ref_id"] = raw_dicts.apply(lambda d: d.get("fo2_ref_id") or None)
    df["raw_fo2_deal_id"] = raw_dicts.apply(lambda d: d.get("fo2_deal_id") or None)
    df["amount_num"] = df["amount"].apply(parse_decimal_text)

    fo1 = df[df["source_file"] == "FO1"].copy()
    fo2 = df[df["source_file"] == "FO2"].copy()
    bo1 = df[df["source_file"] == "BO1"].copy()
    bo1_port = df[df["source_file"] == "BO1_portfolio"].copy()
    bo2 = df[df["source_file"] == "BO2"].copy()
    bo2_cf = df[df["source_file"] == "BO2_cashflows"].copy()
    return fo1, fo2, bo1, bo1_port, bo2, bo2_cf
def run_matching(db_path: str = "global_id.db") -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame, dict]:
    """
    Основной конвейер межинтеграционного сопоставления сделок поверх базы loader.py:
    1. Сворачивает дочерние таблицы портфелей (BO1_portfolio) и денежных потоков (BO2_cashflows).
    2. Определяет эталонный global_id для всех сделок мастер-системы FO1.
    3. Каскадно привязывает записи FO2, BO1 и BO2 к FO1 (от прямых ключей до связки ИНН+дата+сумма).
    4. Агрегирует составные ноги (BUY/SELL) по каждому global_id и сверяет суммы, валюты и полноту данных.
    5. Возвращает кортеж: (витрина master, таблица аномалий anomalies_df, таблица связей links_df, метрики).
    """
    start_time = time.time()
    fo1, fo2, bo1, bo1_port, bo2, bo2_cf = load_from_db(db_path)

    # Подготовка резервных ключей из исходных строковых значений
    fo1["fo1_id_clean"] = fo1["local_id"].str.strip().str.lower()
    fo1["fo2_ref_backup"] = fo1["raw_fo2_ref_id"].apply(recover_f2_no_underscore)

    fo2["fo1_id_clean"] = fo2["raw_fo1_deal_id"]
    fo2["fo2_id_backup"] = fo2["raw_fo2_deal_id"].apply(recover_f2_no_underscore)

    for bo_df in (bo1, bo2):
        bo_df["fo2_id_from_local"] = bo_df["local_id"].apply(extract_f2_from_bo_id)
        bo_df["fo2_id_backup"] = bo_df["raw_fo2_deal_id"].apply(recover_f2_no_underscore)

    # 1. Агрегация дочерних таблиц (1 сделка -> 1 строка, чтобы избежать дублирования при merge)
    port_agg = bo1_port.groupby("local_id", as_index=False).agg(
        portfolios=("portfolio_code", lambda x: ", ".join(sorted(set(x.dropna())))),
        portfolio_rows_count=("portfolio_code", "count"),
    )
    bo1 = bo1.merge(port_agg, on="local_id", how="left")

    cf_agg = bo2_cf.groupby("local_id", as_index=False).agg(
        cashflow_types=("cashflow_type", lambda x: ", ".join(sorted(set(x.dropna())))),
        cashflow_count=("cashflow_type", "count"),
        total_cashflow=("amount_num", "sum"),
    )
    bo2 = bo2.merge(cf_agg, on="local_id", how="left")

    # 2. Определение эталонного global_id для главной системы FO1
    donor_gid_by_f1 = (
        fo2.dropna(subset=["fo1_id_clean", "global_id_norm"])
        .drop_duplicates("fo1_id_clean")
        .set_index("fo1_id_clean")["global_id_norm"]
        .to_dict()
    )

    def resolve_fo1_gid(row):
        """Определяет итоговый global_id для строки FO1: штатный -> из FO2 -> сгенерированный."""
        if pd.notna(row["global_id_norm"]):
            return row["global_id_norm"], "native_gid"
        if pd.notna(row["fo1_id_clean"]) and row["fo1_id_clean"] in donor_gid_by_f1:
            return donor_gid_by_f1[row["fo1_id_clean"]], "donor_gid_by_f1_id"
        seed = str(row["fo1_id_clean"] or row["deal_no_norm"] or row["row_id"])
        return make_fallback_gid(seed), "generated_gid"

    fo1["resolved_gid"], fo1["link_method"] = zip(*fo1.apply(resolve_fo1_gid, axis=1))
    # Индексные словари по FO1 для быстрого поиска O(1)
    f1_by_id = dict(zip(fo1["fo1_id_clean"].dropna(), fo1["resolved_gid"]))
    f1_by_f2ref = dict(zip(fo1["fo2_id"].dropna(), fo1["resolved_gid"]))
    f1_by_f2ref_backup = dict(zip(fo1["fo2_ref_backup"].dropna(), fo1["resolved_gid"]))
    f1_by_dealno = dict(zip(fo1["deal_no_norm"].dropna(), fo1["resolved_gid"]))
    valid_gids = set(fo1["resolved_gid"].dropna())

    # Индекс по бизнес-ключу (ИНН, дата сделки, сумма) с хранением множества всех найденных GID
    f1_gids_by_biz_key: dict[tuple, set[str]] = defaultdict(set)
    for _, r in fo1.iterrows():
        if pd.notna(r["counterparty_inn"]) and pd.notna(r["trade_date"]) and pd.notna(r["amount_num"]):
            key = (r["counterparty_inn"], r["trade_date"], round(float(r["amount_num"]), 2))
            f1_gids_by_biz_key[key].add(r["resolved_gid"])

    def _lookup_biz_key(row) -> tuple[str | None, bool]:
        """
        Запасной поиск сделки в FO1 по тройке (ИНН контрагента, дата сделки, сумма).
        Возвращает кортеж (найденный_gid, флаг_неоднозначности):
        - если найден ровно 1 уникальный global_id — возвращаем его;
        - если найдено >= 2 разных сделок — связь не ставим и помечаем неоднозначность для аномалий.
        """
        if pd.notna(row["counterparty_inn"]) and pd.notna(row["trade_date"]) and pd.notna(row["amount_num"]):
            key = (row["counterparty_inn"], row["trade_date"], round(float(row["amount_num"]), 2))
            gids = f1_gids_by_biz_key.get(key, set())
            if len(gids) == 1:
                return next(iter(gids)), False
            if len(gids) >= 2:
                return None, True
        return None, False

    # 3. Каскадная привязка записей FO2 к FO1
    def resolve_fo2_gid(row):
        """Ищет пару для записи FO2 в FO1 по приоритету ключей от прямого ID до бизнес-ключа."""
        if pd.notna(row["fo1_id_clean"]) and row["fo1_id_clean"] in f1_by_id:
            return f1_by_id[row["fo1_id_clean"]], "fo1_deal_id", False
        if pd.notna(row["global_id_norm"]) and row["global_id_norm"] in valid_gids:
            return row["global_id_norm"], "global_id", False
        cand_7 = recover_7digit_gid(row["original_global_id"])
        if cand_7 and cand_7 in valid_gids:
            return cand_7, "recovered_7digit_gid", False
        if pd.notna(row["fo2_id"]) and row["fo2_id"] in f1_by_f2ref:
            return f1_by_f2ref[row["fo2_id"]], "fo2_ref_id", False
        if pd.notna(row["fo2_id_backup"]) and row["fo2_id_backup"] in f1_by_f2ref:
            return f1_by_f2ref[row["fo2_id_backup"]], "recovered_f2_no_underscore", False
        if pd.notna(row["deal_no_norm"]) and row["deal_no_norm"] in f1_by_dealno:
            return f1_by_dealno[row["deal_no_norm"]], "deal_no", False
        biz_gid, is_amb = _lookup_biz_key(row)
        if biz_gid:
            return biz_gid, "inn_date_amount", False
        return None, None, is_amb

    fo2["resolved_gid"], fo2["link_method"], fo2["biz_key_ambiguous"] = zip(*fo2.apply(resolve_fo2_gid, axis=1))

    f2_to_gid = (
        fo2.dropna(subset=["fo2_id", "resolved_gid"])
        .drop_duplicates("fo2_id")
        .set_index("fo2_id")["resolved_gid"]
        .to_dict()
    )

    # 4. Каскадная привязка записей бэк-офиса (BO1 и BO2) через FO2 или напрямую к FO1
    def resolve_bo_gid(row):
        """Ищет пару для записи бэк-офиса (BO1/BO2) через связку с FO2 или напрямую по ключам FO1."""
        if pd.notna(row["fo2_id"]) and row["fo2_id"] in f2_to_gid:
            return f2_to_gid[row["fo2_id"]], "fo2_deal_id", False
        if pd.notna(row["fo2_id_from_local"]) and row["fo2_id_from_local"] in f2_to_gid:
            return f2_to_gid[row["fo2_id_from_local"]], "extracted_f2_from_bo_id", False
        if pd.notna(row["fo2_id_backup"]) and row["fo2_id_backup"] in f2_to_gid:
            return f2_to_gid[row["fo2_id_backup"]], "recovered_f2_no_underscore", False
        if pd.notna(row["global_id_norm"]) and row["global_id_norm"] in valid_gids:
            return row["global_id_norm"], "global_id", False
        cand_7 = recover_7digit_gid(row["original_global_id"])
        if cand_7 and cand_7 in valid_gids:
            return cand_7, "recovered_7digit_gid", False
        if pd.notna(row["fo2_id"]) and row["fo2_id"] in f1_by_f2ref:
            return f1_by_f2ref[row["fo2_id"]], "fo2_ref_id", False
        if pd.notna(row["fo2_id_from_local"]) and row["fo2_id_from_local"] in f1_by_f2ref:
            return f1_by_f2ref[row["fo2_id_from_local"]], "extracted_f2_ref_id", False
        if pd.notna(row["fo2_id_backup"]) and row["fo2_id_backup"] in f1_by_f2ref_backup:
            return f1_by_f2ref_backup[row["fo2_id_backup"]], "recovered_f2_ref_id", False
        if pd.notna(row["deal_no_norm"]) and row["deal_no_norm"] in f1_by_dealno:
            return f1_by_dealno[row["deal_no_norm"]], "deal_no", False
        biz_gid, is_amb = _lookup_biz_key(row)
        if biz_gid:
            return biz_gid, "inn_date_amount", False
        return None, None, is_amb

    for bo_df in (bo1, bo2):
        bo_df["resolved_gid"], bo_df["link_method"], bo_df["biz_key_ambiguous"] = zip(
            *bo_df.apply(resolve_bo_gid, axis=1)
        )
    # 5. Схлопывание составных сделок (BUY/SELL ног) по resolved_gid для сверки 1-к-1 с FO1
    fo2_agg = fo2.dropna(subset=["resolved_gid"]).groupby("resolved_gid", as_index=False).agg(
        fo2_deal_ids=("local_id", lambda x: ", ".join(sorted(set(x.dropna())))),
        fo2_legs_count=("local_id", "count"),
        fo2_legs=("leg", lambda x: "/".join(sorted(set(x.dropna())))),
        fo2_total_amount=("amount_num", "sum"),
    )

    bo1_agg = bo1.dropna(subset=["resolved_gid"]).groupby("resolved_gid", as_index=False).agg(
        bo1_deal_ids=("local_id", lambda x: ", ".join(sorted(set(x.dropna())))),
        bo1_records_count=("local_id", "count"),
        bo1_total_amount=("amount_num", "sum"),
        bo1_currencies=("currency", lambda x: ", ".join(sorted(set(x.dropna())))),
        bo1_portfolios=("portfolios", lambda x: ", ".join(sorted(set(x.dropna())))),
        bo1_isin=("isin", lambda x: ", ".join(sorted(set(x.dropna())))),
    )

    bo2_agg = bo2.dropna(subset=["resolved_gid"]).groupby("resolved_gid", as_index=False).agg(
        bo2_deal_ids=("local_id", lambda x: ", ".join(sorted(set(x.dropna())))),
        bo2_records_count=("local_id", "count"),
        bo2_total_amount=("amount_num", "sum"),
        bo2_currencies=("currency", lambda x: ", ".join(sorted(set(x.dropna())))),
        bo2_cashflows=("cashflow_types", lambda x: ", ".join(sorted(set(x.dropna())))),
        bo2_isin=("isin", lambda x: ", ".join(sorted(set(x.dropna())))),
    )

    # 6. Сборка итоговой витрины master на базе записей FO1
    master = fo1[
        [
            "resolved_gid", "local_id", "deal_no_norm", "deal_type",
            "amount_num", "currency", "trade_date", "maturity_date",
            "counterparty_name", "counterparty_inn",
        ]
    ].rename(
        columns={
            "resolved_gid": "global_id",
            "local_id": "fo1_deal_id",
            "deal_no_norm": "deal_no",
            "amount_num": "fo1_amount",
        }
    )

    master = master.merge(fo2_agg, left_on="global_id", right_on="resolved_gid", how="left").drop(columns=["resolved_gid"])
    master = master.merge(bo1_agg, left_on="global_id", right_on="resolved_gid", how="left").drop(columns=["resolved_gid"])
    master = master.merge(bo2_agg, left_on="global_id", right_on="resolved_gid", how="left").drop(columns=["resolved_gid"])
    def evaluate_row(row):
        """
        Бизнес-валидатор строки витрины master. Проверяет:
        - наличие пары в FO2 и ровно в одной из бэк-офисных систем (BO1 или BO2);
        - заполненность обязательных атрибутов в FO1 (сумма, валюта, дата сделки);
        - совпадение числа составных частей (ног) между FO2 и бэк-офисом;
        - совпадение валюты и итоговой суммы (с допуском 1.0 на округление копеек).
        Возвращает статус ('MATCHED_1_TO_1' / 'ANOMALY') и текстовый перечень причин.
        """
        reasons = []
        has_fo2 = pd.notna(row["fo2_deal_ids"])
        has_bo1 = pd.notna(row["bo1_deal_ids"])
        has_bo2 = pd.notna(row["bo2_deal_ids"])

        if not has_fo2:
            reasons.append("Отсутствует запись в FO2")
        if not has_bo1 and not has_bo2:
            reasons.append("Не найдена в бэк-офисе (BO1/BO2)")
        elif has_bo1 and has_bo2:
            reasons.append("Конфликт: сделка есть и в BO1, и в BO2")

        if pd.isna(row["fo1_amount"]) or row["fo1_amount"] == 0:
            reasons.append("Не заполнена сумма в FO1")
        if pd.isna(row["currency"]):
            reasons.append("Не указана валюта в FO1")
        if pd.isna(row["trade_date"]):
            reasons.append("Нет даты сделки в FO1")

        if has_fo2 and (has_bo1 ^ has_bo2):
            fo2_legs = int(row["fo2_legs_count"])
            bo_recs = int(row["bo1_records_count"] if has_bo1 else row["bo2_records_count"])
            bo_name = "BO1" if has_bo1 else "BO2"
            if fo2_legs != bo_recs:
                reasons.append(f"Несовпадение числа ног: FO2={fo2_legs}, {bo_name}={bo_recs}")

        if pd.notna(row["currency"]) and (has_bo1 ^ has_bo2):
            bo_curr_str = row["bo1_currencies"] if has_bo1 else row["bo2_currencies"]
            bo_name = "BO1" if has_bo1 else "BO2"
            if pd.notna(bo_curr_str) and str(bo_curr_str).strip() != "":
                bo_currs = {c.strip() for c in str(bo_curr_str).split(",") if c.strip()}
                if bo_currs and bo_currs != {row["currency"]}:
                    reasons.append(f"Расхождение валюты: FO1={row['currency']}, {bo_name}={bo_curr_str}")

        bo_sum = row["bo1_total_amount"] if has_bo1 else (row["bo2_total_amount"] if has_bo2 else np.nan)
        if pd.notna(row["fo1_amount"]) and pd.notna(bo_sum) and abs(row["fo1_amount"] - bo_sum) > 1.0:
            reasons.append(f"Расхождение суммы: FO1={row['fo1_amount']:.2f}, BO={bo_sum:.2f}")

        return ("ANOMALY", "; ".join(reasons)) if reasons else ("MATCHED_1_TO_1", "ОК")

    master["match_status"], master["anomaly_reason"] = zip(*master.apply(evaluate_row, axis=1))

    # 7. Формирование реестра аномалий (сматченные с расхождениями + несвязанные записи)
    def _missing_fields_note(row) -> str:
        """Формирует пояснение о незаполненных ключевых полях для несвязанных («висячих») записей."""
        checks = {
            "global_id": row["global_id_norm"],
            "deal_no": row["deal_no_norm"],
            "currency": row["currency"],
            "trade_date": row["trade_date"],
            "counterparty_inn": row["counterparty_inn"],
        }
        missing = [k for k, v in checks.items() if pd.isna(v)]
        return f" | Отсутствуют поля: {', '.join(missing)}" if missing else ""

    anomalies_list = []
    for _, r in master[master["match_status"] == "ANOMALY"].iterrows():
        anomalies_list.append({
            "global_id": r["global_id"],
            "source_system": "FO1 / Cross-System",
            "local_deal_id": r["fo1_deal_id"],
            "deal_no": r["deal_no"],
            "deal_type": r["deal_type"],
            "amount": r["fo1_amount"],
            "reason": r["anomaly_reason"],
        })

    for sys_name, df_sys, base_reason in [
        ("FO2", fo2, "Запись FO2 без пары в FO1"),
        ("BO1", bo1, "Запись BO1 без пары в FO"),
        ("BO2", bo2, "Запись BO2 без пары в FO"),
    ]:
        for _, r in df_sys[df_sys["resolved_gid"].isna()].iterrows():
            if r.get("biz_key_ambiguous"):
                reason_text = "Найдено несколько сделок с одинаковыми ИНН, датой и суммой"
            else:
                reason_text = f"{base_reason}{_missing_fields_note(r)}"
            anomalies_list.append({
                "global_id": r["global_id_norm"],
                "source_system": sys_name,
                "local_deal_id": r["local_id"],
                "deal_no": r["deal_no_norm"],
                "deal_type": r["deal_type"],
                "amount": r["amount_num"],
                "reason": reason_text,
            })

    anomalies_df = pd.DataFrame(anomalies_list)

    # 8. Формирование таблицы связей links_df для save_control_matches.py и ручной перепривязки
    links_records = []
    for sys_name, df_sys in [("FO1", fo1), ("FO2", fo2), ("BO1", bo1), ("BO2", bo2)]:
        for _, r in df_sys.iterrows():
            links_records.append({
                "global_id": r["resolved_gid"],
                "source_system": sys_name,
                "local_deal_id": r["local_id"],
                "link_method": r["link_method"] if pd.notna(r["resolved_gid"]) else "unmatched",
                "is_manual": False,
            })

    links_df = pd.DataFrame(
        links_records,
        columns=["global_id", "source_system", "local_deal_id", "link_method", "is_manual"],
    )

    total_deals = len(master)
    matched_count = int((master["match_status"] == "MATCHED_1_TO_1").sum())

    metrics = {
        "total_fo1_deals": total_deals,
        "matched_1_to_1_count": matched_count,
        "match_rate_percent": round((matched_count / total_deals) * 100, 2) if total_deals > 0 else 0.0,
        "anomalies_total_count": len(anomalies_df),
        "links_total_count": len(links_df),
        "processing_time_sec": round(time.time() - start_time, 3),
    }

    return master, anomalies_df, links_df, metrics


if __name__ == "__main__":
    db_file = sys.argv[1] if len(sys.argv) > 1 else "global_id.db"
    m_df, a_df, l_df, stats = run_matching(db_file)
    print(stats)
    m_df.to_csv("result_master_1to1.csv", index=False)
    a_df.to_csv("result_anomalies.csv", index=False)
    l_df.to_csv("result_links.csv", index=False)
