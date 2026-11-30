import streamlit as st
import pandas as pd
import sys
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent

if str(ROOT_DIR) not in sys.path:
    sys.path.append(str(ROOT_DIR))

from matching.matcher import run_matching

st.set_page_config(page_title="Сверка сделок", layout="wide")
st.title("Сквозной мэппинг сделок")

DATA_DIR = ROOT_DIR / "data" / "raw"


@st.cache_data(show_spinner="Выполняется алгоритм связывания данных...")
def load_and_process():
    try:
        fo1 = pd.read_csv(DATA_DIR / "FO1.csv")
        fo2 = pd.read_csv(DATA_DIR / "FO2.csv")
        bo1 = pd.read_csv(DATA_DIR / "BO1.csv")
        bo1_p = pd.read_csv(DATA_DIR / "BO1_portfolio.csv")
        bo2 = pd.read_csv(DATA_DIR / "BO2.csv")
        bo2_c = pd.read_csv(DATA_DIR / "BO2_cashflows.csv")
    except FileNotFoundError as e:
        st.error(f"Не найден файл: {e.filename}. Проверьте папку data/raw/")
        st.stop()

    master, anomalies, links, metrics = run_matching(str(ROOT_DIR / "global_id.db"))
    return master, anomalies, links, metrics


with st.spinner("Загрузка..."):
    master_df, anomalies_df, links_df, metrics = load_and_process()

tab1, tab2, tab3 = st.tabs(["Дашборд", "Аномалии", "Исправление аномалий"])

with tab1:
    col1, col2, col3 = st.columns(3)
    col1.metric("Успешный мэппинг", f"{metrics['match_rate_percent']}%")
    col2.metric("Всего аномалий", metrics['anomalies_total_count'])
    col3.metric("Время обработки", f"{metrics['processing_time_sec']} сек")


with tab2:
    st.dataframe(anomalies_df, use_container_width=True)

if 'manual_fixes' not in st.session_state:
    st.session_state['manual_fixes'] = {}



with tab3:
    st.header("Аномалии и обогащение данных")
    st.info("Вы можете редактировать пустые ячейки (NaN) прямо в таблице, чтобы помочь алгоритму найти связь.")

    if 'user_comment' not in anomalies_df.columns:
        anomalies_df['user_comment'] = ""

    edited_df = st.data_editor(
        anomalies_df[['source_system', 'local_deal_id', 'deal_no', 'amount', 'reason', 'user_comment']],
        use_container_width=True,
        hide_index=True,
        num_rows="fixed",
        column_config={
            "source_system": st.column_config.TextColumn("Система", disabled=True),
            "local_deal_id": st.column_config.TextColumn("ID сделки", disabled=True),
            "deal_no": st.column_config.TextColumn("Deal No", disabled=True),
            "amount": st.column_config.NumberColumn("Сумма", format="%.2f"),
            "reason": st.column_config.TextColumn("Причина аномалии", disabled=True, width="large"),
            "user_comment": st.column_config.TextColumn("Комментарий (что исправили)"),
        },
        key="anomaly_editor"
    )

    if st.button("Применить исправления и перезапустить алгоритм", type="primary"):
        changed_rows = edited_df[edited_df['amount'] != anomalies_df['amount']]

        if changed_rows.empty:
            st.warning("Вы не внесли изменений в данные.")
        else:
            if 'data_fixes' not in st.session_state:
                st.session_state['data_fixes'] = {}

            for _, row in changed_rows.iterrows():
                st.session_state['data_fixes'][row['local_deal_id']] = {
                    'new_amount': row['amount'],
                    'comment': row['user_comment']
                }

            st.success(f"Исправлено {len(changed_rows)} записей. Перезапуск...")

            st.cache_data.clear()
            st.rerun()