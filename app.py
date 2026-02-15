import random
from dataclasses import dataclass
from typing import List, Optional

import pandas as pd
import streamlit as st
from supabase import create_client, Client


# -------------------------
# Supabase client
# -------------------------
@st.cache_resource
def get_supabase() -> Client:
    url = st.secrets["SUPABASE_URL"]
    key = st.secrets["SUPABASE_SERVICE_ROLE_KEY"]
    return create_client(url, key)


sb = get_supabase()


# -------------------------
# DB utilities (Supabase)
# -------------------------
def upsert_words_from_df(df: pd.DataFrame) -> tuple[int, int]:
    """
    Returns (upserted_count, skipped_count)
    """
    inserted = 0
    skipped = 0

    # normalize columns
    cols = [c.strip().lower() for c in df.columns]
    df.columns = cols

    if "word" not in df.columns:
        raise ValueError("CSVに 'word' 列がありません。例: word,hint")

    if "hint" not in df.columns:
        df["hint"] = None

    # clean
    df["word"] = df["word"].astype(str).str.strip()
    df["hint"] = df["hint"].astype(str).where(df["hint"].notna(), None)
    df = df[df["word"] != ""]

    records: List[dict] = []
    for _, row in df.iterrows():
        w = str(row["word"]).strip()
        h = row["hint"]
        if not w:
            skipped += 1
            continue
        records.append(
            {"word": w, "hint": None if (pd.isna(h) or h == "nan") else str(h)}
        )

    if not records:
        return 0, skipped

    # Upsert by unique key "word"
    # Supabase Python: upsert(records, on_conflict="word")
    try:
        res = sb.table("words").upsert(records, on_conflict="word").execute()
        # res.data は upsertされた行（返却設定に依存）だが、数だけ見たいなら records 数でOK
        inserted = len(records)
    except Exception:
        # まとめて失敗した場合は全部スキップ扱いに寄せる
        skipped += len(records)
        inserted = 0

    return inserted, skipped


def fetch_random_word() -> Optional[dict]:
    # RPC function: get_random_word()
    res = sb.rpc("get_random_word", {}).execute()
    data = res.data or []
    if not data:
        return None
    # data[0] = {"id":..., "word":..., "hint":...}
    return data[0]


def fetch_all_words() -> List[dict]:
    res = sb.table("words").select("id, word, hint").order("word", desc=False).execute()
    return res.data or []


def delete_word(word_id: int) -> None:
    sb.table("words").delete().eq("id", word_id).execute()


# -------------------------
# Game logic
# -------------------------
@dataclass
class Question:
    word_id: int
    word: str
    hint: Optional[str]
    pool: List[str]  # candidate letters to click
    target: str  # normalized target (exact match)
    progress: str = ""


def normalize_word(word: str) -> str:
    return word.strip().lower()


def build_letter_pool(target: str, pool_size: int = 12) -> List[str]:
    """
    Pool includes all letters from target + random extra letters.
    pool_size >= len(target) recommended.
    """
    letters = list(target)
    extras_needed = max(0, pool_size - len(letters))

    alphabet = list("abcdefghijklmnopqrstuvwxyz")
    for _ in range(extras_needed):
        letters.append(random.choice(alphabet))

    random.shuffle(letters)
    return letters


def new_question(pool_size: int = 12) -> Optional[Question]:
    row = fetch_random_word()
    if not row:
        return None
    word_id = int(row["id"])
    word = row["word"]
    hint = row.get("hint")
    target = normalize_word(word)
    pool = build_letter_pool(target, pool_size=pool_size)
    return Question(word_id=word_id, word=word, hint=hint, pool=pool, target=target)


def reset_round_state():
    st.session_state.pop("q", None)
    st.session_state.pop("message", None)
    st.session_state.pop("cleared", None)


def ensure_state():
    if "message" not in st.session_state:
        st.session_state["message"] = ""
    if "cleared" not in st.session_state:
        st.session_state["cleared"] = False


# -------------------------
# UI
# -------------------------
st.set_page_config(page_title="英語スペル学習", layout="centered")
ensure_state()

st.title("🧩 英語スペル学習（クリックで並べる）")

tab_game, tab_admin = st.tabs(["🎮 学習", "🗂️ 単語DB（CSV登録）"])

# --------
# Admin tab (CSV import + list)
# --------
with tab_admin:
    st.subheader("CSVで単語を登録 / 更新")
    st.caption("CSV列: word（必須）, hint（任意）")

    uploaded = st.file_uploader("CSVをアップロード", type=["csv"])
    if uploaded is not None:
        try:
            df = pd.read_csv(uploaded)
            st.write("プレビュー")
            st.dataframe(df, use_container_width=True)

            if st.button("このCSVをDBに反映", type="primary"):
                inserted, skipped = upsert_words_from_df(df)
                st.success(f"反映しました: {inserted} 件 / スキップ: {skipped} 件")
                reset_round_state()
        except Exception as e:
            st.error(f"CSVの読み込み/反映でエラー: {e}")

    st.divider()
    st.subheader("登録済み単語")
    rows = fetch_all_words()
    if not rows:
        st.info(
            "まだ単語が登録されていません。上のCSVアップロードから登録してください。"
        )
    else:
        for r in rows:
            wid = int(r["id"])
            w = r["word"]
            h = r.get("hint")

            c1, c2, c3 = st.columns([3, 4, 2])
            with c1:
                st.write(f"**{w}**")
            with c2:
                st.write(h if h else "—")
            with c3:
                if st.button("削除", key=f"del_{wid}"):
                    delete_word(wid)
                    st.warning(f"削除しました: {w}")
                    reset_round_state()
                    st.rerun()

# --------
# Game tab
# --------
with tab_game:
    st.subheader("問題")

    pool_size = st.slider("候補文字の数", min_value=6, max_value=20, value=12, step=1)

    # Load or create question
    if "q" not in st.session_state:
        q = new_question(pool_size=pool_size)
        if q is None:
            st.info("まずは「単語DB」タブからCSVで単語を登録してください。")
            st.stop()
        st.session_state["q"] = q
    else:
        q: Question = st.session_state["q"]
        if pool_size < len(normalize_word(q.word)):
            st.session_state["q"] = new_question(pool_size=pool_size)
            q = st.session_state["q"]

    q: Question = st.session_state["q"]

    hint_text = q.hint if q.hint else "（ヒントなし）"
    st.write(f"ヒント: {hint_text}")
    st.write(f"文字数: **{len(normalize_word(q.word))}**")

    st.divider()

    st.write("入力中:")
    st.markdown(
        f"<div style='font-size: 28px; letter-spacing: 6px; padding: 8px 0;'><b>{q.progress or '—'}</b></div>",
        unsafe_allow_html=True,
    )

    st.write("候補の文字を順番にクリックしてください:")

    cols = st.columns(6)
    for i, ch in enumerate(q.pool):
        with cols[i % 6]:
            if st.button(
                ch, key=f"ch_{i}_{ch}", disabled=st.session_state.get("cleared", False)
            ):
                q.progress += ch
                st.session_state["message"] = ""
                st.session_state["cleared"] = False

                target = q.target
                if not target.startswith(q.progress):
                    st.session_state["message"] = "❌ 間違い！最初からやり直し。"
                    q.progress = ""
                elif q.progress == target:
                    st.session_state["message"] = "✅ クリア！"
                    st.session_state["cleared"] = True

                st.session_state["q"] = q
                st.rerun()

    st.divider()
    if st.session_state["message"]:
        if st.session_state["cleared"]:
            st.success(st.session_state["message"])
        else:
            st.error(st.session_state["message"])

    c1, c2, c3 = st.columns([2, 2, 3])
    with c1:
        if st.button("🔁 リセット"):
            q.progress = ""
            st.session_state["message"] = ""
            st.session_state["cleared"] = False
            st.session_state["q"] = q
            st.rerun()
    with c2:
        if st.button("➡️ 次の問題"):
            reset_round_state()
            st.rerun()
    with c3:
        show_answer = st.checkbox("答えを表示（学習用）", value=False)
        if show_answer:
            st.info(f"答え: {normalize_word(q.word)}")
