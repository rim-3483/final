import json
import sqlite3
import sys
from datetime import datetime
from pathlib import Path

import pandas as pd
import streamlit as st

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

import loader
from matching.matcher import run_matching

DATA_DIR = ROOT_DIR / "data" / "raw"
DB_PATH = ROOT_DIR / "global_id.db"


def ensure_database(db_path: Path, data_dir: Path) -> None:
    """Если базы нет или в ней нет таблицы records — автоматически запускает loader.py."""
    need_load = not db_path.exists()
    if not need_load:
        with sqlite3.connect(db_path) as con:
            tables = {
                row[0]
                for row in con.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'"
                ).fetchall()
            }
            if not {"source_rows", "records"}.issubset(tables):
                need_load = True

    if need_load:
        if not data_dir.exists():
            raise FileNotFoundError(f"Не найдена папка с выгрузками: {data_dir}")
        loader.load_all(str(data_dir), str(db_path))

    # Таблица для сохранения ручных исправлений аномалий
    with sqlite3.connect(db_path) as con:
        con.execute(
            """
            CREATE TABLE IF NOT EXISTS manual_fixes (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                source_system TEXT NOT NULL,
                local_deal_id TEXT NOT NULL,
                old_global_id TEXT,
                new_global_id TEXT NOT NULL,
                comment TEXT,
                updated_at TEXT NOT NULL,
                UNIQUE(source_system, local_deal_id)
            )
            """
        )
        con.commit()


def load_manual_fixes(db_path: Path) -> pd.DataFrame:
    with sqlite3.connect(db_path) as con:
        return pd.read_sql_query(
            """
            SELECT source_system, local_deal_id, old_global_id,
                   new_global_id, comment, updated_at
            FROM manual_fixes
            ORDER BY updated_at DESC
            """,
            con,
        )


def save_manual_fix(
    db_path: Path,
    source_system: str,
    local_deal_id: str,
    old_global_id: str | None,
    new_global_id: str,
    comment: str,
) -> None:
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    with sqlite3.connect(db_path) as con:
        con.execute(
            """
            INSERT INTO manual_fixes (
                source_system, local_deal_id, old_global_id,
                new_global_id, comment, updated_at
            )
            VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(source_system, local_deal_id) DO UPDATE SET
                old_global_id = excluded.old_global_id,
                new_global_id = excluded.new_global_id,
                comment = excluded.comment,
                updated_at = excluded.updated_at
            """,
            (
                source_system,
                local_deal_id,
                old_global_id or "",
                new_global_id.strip(),
                comment.strip(),
                now,
            ),
        )
        con.commit()


def delete_manual_fix(db_path: Path, source_system: str, local_deal_id: str) -> None:
    with sqlite3.connect(db_path) as con:
        con.execute(
            "DELETE FROM manual_fixes WHERE source_system = ? AND local_deal_id = ?",
            (source_system, local_deal_id),
        )
        con.commit()


def reset_all_fixes(db_path: Path) -> None:
    with sqlite3.connect(db_path) as con:
        con.execute("DELETE FROM manual_fixes")
        con.commit()


def apply_manual_fixes(
    master_df: pd.DataFrame,
    anomalies_df: pd.DataFrame,
    links_df: pd.DataFrame,
    base_metrics: dict,
    fixes_df: pd.DataFrame,
) -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame, dict]:
    """Применяет сохранённые ручные исправления и пересчитывает отчёт/метрики."""
    master = master_df.copy()
    anomalies = anomalies_df.copy()
    links = links_df.copy()
    metrics = dict(base_metrics)

    if fixes_df.empty:
        metrics["manual_fixes_count"] = 0
        return master, anomalies, links, metrics

    fixed_keys = set(zip(fixes_df["source_system"], fixes_df["local_deal_id"]))

    # 1. Убираем исправленные записи из списка активных аномалий
    if not anomalies.empty:
        mask_fixed = [
            (sys_name, local_id) in fixed_keys
            for sys_name, local_id in zip(
                anomalies["source_system"], anomalies["local_deal_id"]
            )
        ]
        anomalies = anomalies[~pd.Series(mask_fixed, index=anomalies.index)].reset_index(
            drop=True
        )

    # 2. Обновляем master и links
    for _, fix in fixes_df.iterrows():
        sys_name = fix["source_system"]
        local_id = fix["local_deal_id"]
        new_gid = fix["new_global_id"]
        comment = fix["comment"] or "Исправлено вручную"

        if sys_name == "FO1 / Cross-System":
            m_mask = master["fo1_deal_id"] == local_id
            master.loc[m_mask, "global_id"] = new_gid
            master.loc[m_mask, "match_status"] = "MANUAL_FIXED"
            master.loc[m_mask, "anomaly_reason"] = f"Исправлено вручную: {comment}"

            l_mask = (links["source_system"] == "FO1") & (
                links["local_deal_id"] == local_id
            )
            links.loc[l_mask, "global_id"] = new_gid
            links.loc[l_mask, "link_method"] = "manual_fix"
            links.loc[l_mask, "is_manual"] = True
        else:
            l_mask = (links["source_system"] == sys_name) & (
                links["local_deal_id"] == local_id
            )
            links.loc[l_mask, "global_id"] = new_gid
            links.loc[l_mask, "link_method"] = "manual_fix"
            links.loc[l_mask, "is_manual"] = True

    # 3. Пересчёт итоговых метрик
    total_deals = len(master)
    matched_count = int(master["match_status"].isin(["MATCHED_1_TO_1", "MANUAL_FIXED"]).sum())
    metrics["matched_1_to_1_count"] = matched_count
    metrics["match_rate_percent"] = (
        round((matched_count / total_deals) * 100, 2) if total_deals > 0 else 0.0
    )
    metrics["anomalies_total_count"] = len(anomalies)
    metrics["manual_fixes_count"] = len(fixes_df)
    return master, anomalies, links, metrics


def get_source_rows_for_ids(db_path: Path, local_ids: list[str]) -> pd.DataFrame:
    clean_ids = [x.strip() for x in local_ids if x and str(x).strip() and str(x).strip().lower() != "nan"]
    if not clean_ids:
        return pd.DataFrame()
    placeholders = ",".join(["?"] * len(clean_ids))
    with sqlite3.connect(db_path) as con:
        df = pd.read_sql_query(
            f"""
            SELECT source_file, row_number, local_id, original_global_id, raw_json
            FROM source_rows
            WHERE local_id IN ({placeholders})
            ORDER BY source_file, row_number
            """,
            con,
            params=clean_ids,
        )
    if not df.empty:
        parsed = df["raw_json"].apply(json.loads)
        df["deal_type"] = parsed.apply(lambda d: d.get("deal_type", ""))
        df["amount"] = parsed.apply(lambda d: d.get("amount") or d.get("volume_amount") or "")
        df["currency"] = parsed.apply(lambda d: d.get("currency", ""))
        df["counterparty"] = parsed.apply(lambda d: d.get("counterparty_name", ""))
        df = df.drop(columns=["raw_json"])
    return df


@st.cache_data(show_spinner="Загрузка данных и запуск алгоритма сопоставления...")
def run_base_pipeline() -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame, dict]:
    ensure_database(DB_PATH, DATA_DIR)
    return run_matching(str(DB_PATH))


def main() -> None:
    st.set_page_config(page_title="Global ID — Сверка сделок", layout="wide")
    st.title("Сквозное сопоставление сделок (Global ID)")

    try:
        base_master, base_anomalies, base_links, base_metrics = run_base_pipeline()
    except FileNotFoundError as exc:
        st.error(str(exc))
        st.stop()

    fixes_df = load_manual_fixes(DB_PATH)
    master_df, anomalies_df, links_df, metrics = apply_manual_fixes(
        base_master, base_anomalies, base_links, base_metrics, fixes_df
    )

    tab_dash, tab_deals, tab_anom, tab_fixed = st.tabs(
        [
            "Отчёт и метрики",
            "Все сделки",
            f"Аномалии ({len(anomalies_df)})",
            f"Исправлено вручную ({len(fixes_df)})",
        ]
    )

    # --- Вкладка 1: Отчёт и метрики ---
    with tab_dash:
        c1, c2, c3, c4 = st.columns(4)
        c1.metric("Сопоставлено 1:1", f"{metrics['match_rate_percent']}%")
        c2.metric("Сделок ОК / исправлено", f"{metrics['matched_1_to_1_count']} / {metrics['total_fo1_deals']}")
        c3.metric("Открытых аномалий", metrics["anomalies_total_count"])
        c4.metric("Время алгоритма", f"{metrics['processing_time_sec']} сек")

        st.subheader("Сводка по статусам")
        status_counts = master_df["match_status"].value_counts().reset_index()
        status_counts.columns = ["Статус", "Количество сделок"]
        st.dataframe(status_counts, use_container_width=True, hide_index=True)

        if not anomalies_df.empty:
            st.subheader("Основные причины аномалий")
            top_reasons = (
                anomalies_df["reason"]
                .value_counts()
                .head(10)
                .reset_index()
            )
            top_reasons.columns = ["Причина", "Количество"]
            st.dataframe(top_reasons, use_container_width=True, hide_index=True)

    # --- Вкладка 2: Все сделки (включая составные 1:2) ---
    with tab_deals:
        col_f1, col_f2, col_f3 = st.columns([2, 1, 1])
        search_q = col_f1.text_input("Поиск по Global ID или локальному ID (например, GID-8eb51edf или f1_...)")
        status_filter = col_f2.selectbox(
            "Статус",
            ["Все", "MATCHED_1_TO_1", "ANOMALY", "MANUAL_FIXED"],
        )
        only_composite = col_f3.checkbox("Только составные (1:2)")

        filtered = master_df.copy()
        if status_filter != "Все":
            filtered = filtered[filtered["match_status"] == status_filter]
        if only_composite:
            filtered = filtered[filtered["fo2_legs_count"] > 1]
        if search_q.strip():
            q = search_q.strip().lower()
            mask = (
                filtered["global_id"].astype(str).str.lower().str.contains(q, na=False)
                | filtered["fo1_deal_id"].astype(str).str.lower().str.contains(q, na=False)
                | filtered["fo2_deal_ids"].astype(str).str.lower().str.contains(q, na=False)
                | filtered["bo1_deal_ids"].astype(str).str.lower().str.contains(q, na=False)
                | filtered["bo2_deal_ids"].astype(str).str.lower().str.contains(q, na=False)
            )
            filtered = filtered[mask]

        st.caption(f"Найдено сделок: {len(filtered)}")
        show_cols = [
            "global_id", "match_status", "fo1_deal_id", "deal_type",
            "fo1_amount", "currency", "fo2_legs_count", "fo2_deal_ids",
            "bo1_deal_ids", "bo2_deal_ids", "anomaly_reason",
        ]
        st.dataframe(filtered[show_cols], use_container_width=True, hide_index=True)

        # Просмотр исходных строк для выбранной сделки
        if not filtered.empty:
            st.subheader("Исходные записи по сделке")
            selected_gid = st.selectbox(
                "Выберите Global ID для просмотра исходных строк из выгрузок",
                filtered["global_id"].head(200).tolist(),
            )
            row = filtered[filtered["global_id"] == selected_gid].iloc[0]
            local_ids = [str(row["fo1_deal_id"])]
            for col in ("fo2_deal_ids", "bo1_deal_ids", "bo2_deal_ids"):
                val = row[col]
                if pd.notna(val):
                    local_ids.extend([x.strip() for x in str(val).split(",")])
            raw_df = get_source_rows_for_ids(DB_PATH, local_ids)
            st.dataframe(raw_df, use_container_width=True, hide_index=True)

    # --- Вкладка 3: Аномалии и ручное исправление ---
    with tab_anom:
        if anomalies_df.empty:
            st.success("Все аномалии исправлены!")
        else:
            sys_filter = st.selectbox(
                "Фильтр по системе",
                ["Все"] + sorted(anomalies_df["source_system"].dropna().unique().tolist()),
            )
            anom_view = anomalies_df.copy()
            if sys_filter != "Все":
                anom_view = anom_view[anom_view["source_system"] == sys_filter]

            st.dataframe(anom_view, use_container_width=True, hide_index=True)

            st.divider()
            st.subheader("Ручное исправление аномалии")

            options = [
                f"{r['source_system']} | {r['local_deal_id']} — {r['reason']}"
                for _, r in anom_view.iterrows()
            ]
            selected_idx = st.selectbox(
                "Выберите аномальную запись для исправления",
                range(len(options)),
                format_func=lambda i: options[i],
            )
            sel_row = anom_view.iloc[selected_idx]

            # Показываем исходную строку из базы
            src_df = get_source_rows_for_ids(DB_PATH, [str(sel_row["local_deal_id"])])
            if not src_df.empty:
                st.caption("Исходная запись в базе:")
                st.dataframe(src_df, use_container_width=True, hide_index=True)

            default_gid = (
                str(sel_row["global_id"])
                if pd.notna(sel_row["global_id"]) and str(sel_row["global_id"]).strip()
                else "GID-"
            )

            with st.form("manual_fix_form"):
                new_gid = st.text_input(
                    "Новый / подтверждённый Global ID",
                    value=default_gid,
                    help="Укажите корректный Global ID (например, GID-8eb51edf)",
                )
                comment = st.text_input(
                    "Комментарий (причина исправления)",
                    placeholder="Например: подтверждена привязка по номеру сделки и контрагенту",
                )
                submitted = st.form_submit_button("Сохранить исправление")

                if submitted:
                    if not new_gid.strip() or new_gid.strip() == "GID-":
                        st.error("Укажите корректный Global ID.")
                    else:
                        save_manual_fix(
                            DB_PATH,
                            str(sel_row["source_system"]),
                            str(sel_row["local_deal_id"]),
                            None if pd.isna(sel_row["global_id"]) else str(sel_row["global_id"]),
                            new_gid.strip(),
                            comment,
                        )
                        st.success(
                            f"Сохранено: {sel_row['local_deal_id']} -> {new_gid.strip()}. Отчёт обновлён."
                        )
                        st.rerun()

    # --- Вкладка 4: История ручных исправлений ---
    with tab_fixed:
        if fixes_df.empty:
            st.info("Пока нет ручных исправлений.")
        else:
            st.dataframe(fixes_df, use_container_width=True, hide_index=True)
            col_b1, col_b2 = st.columns([3, 1])
            with col_b1:
                del_idx = st.selectbox(
                    "Отменить конкретное исправление",
                    range(len(fixes_df)),
                    format_func=lambda i: f"{fixes_df.iloc[i]['source_system']} | {fixes_df.iloc[i]['local_deal_id']} -> {fixes_df.iloc[i]['new_global_id']}",
                )
                if st.button("Отменить выбранную правку"):
                    r = fixes_df.iloc[del_idx]
                    delete_manual_fix(DB_PATH, r["source_system"], r["local_deal_id"])
                    st.rerun()
            with col_b2:
                if st.button("Сбросить все правки"):
                    reset_all_fixes(DB_PATH)
                    st.rerun()


if __name__ == "__main__":
    main()
