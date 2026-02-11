import os
from datetime import datetime
import pandas as pd
import streamlit as st

# -----------------------------
# 기본 설정
# -----------------------------
st.set_page_config(page_title="재고·LOT 추적 (MVP)", layout="wide")

DATA_DIR = "data"
PRODUCTS_CSV = os.path.join(DATA_DIR, "products.csv")
PROCESSES_CSV = os.path.join(DATA_DIR, "processes.csv")
INVENTORY_CSV = os.path.join(DATA_DIR, "inventory.csv")
LOTS_CSV = os.path.join(DATA_DIR, "lots.csv")
LOGS_CSV = os.path.join(DATA_DIR, "logs.csv")

os.makedirs(DATA_DIR, exist_ok=True)

# -----------------------------
# 유틸: CSV 로드/저장
# -----------------------------
def _read_csv(path, columns):
    if os.path.exists(path):
        df = pd.read_csv(path, dtype=str)
        # 필요한 컬럼 없으면 보강
        for c in columns:
            if c not in df.columns:
                df[c] = ""
        return df[columns]
    return pd.DataFrame(columns=columns)

def _write_csv(df, path):
    df.to_csv(path, index=False, encoding="utf-8-sig")

def load_all():
    products = _read_csv(PRODUCTS_CSV, ["product_id", "product_name", "process_count"])
    processes = _read_csv(PROCESSES_CSV, ["process_id", "process_name", "sequence"])
    inventory = _read_csv(INVENTORY_CSV, ["product_id", "process_id", "quantity", "min_quantity"])
    lots = _read_csv(LOTS_CSV, ["lot_id", "product_id", "current_process_id", "status", "created_at"])
    logs = _read_csv(LOGS_CSV, ["timestamp", "type", "product_id", "process_id", "lot_id", "quantity", "note"])
    return products, processes, inventory, lots, logs

def save_all(products, processes, inventory, lots, logs):
    _write_csv(products, PRODUCTS_CSV)
    _write_csv(processes, PROCESSES_CSV)
    _write_csv(inventory, INVENTORY_CSV)
    _write_csv(lots, LOTS_CSV)
    _write_csv(logs, LOGS_CSV)

# -----------------------------
# 유틸: 숫자 안전 변환
# -----------------------------
def to_int(x, default=0):
    try:
        if x is None or str(x).strip() == "":
            return default
        return int(float(str(x)))
    except:
        return default

# -----------------------------
# 유틸: LOT 생성
# -----------------------------
def generate_lot_id(product_id: str, lots_df: pd.DataFrame) -> str:
    # 규칙: YYYYMMDD-제품코드-순번(2자리)
    today = datetime.now().strftime("%Y%m%d")
    prefix = f"{today}-{product_id}-"
    if lots_df.empty:
        seq = 1
    else:
        same = lots_df["lot_id"].astype(str).str.startswith(prefix, na=False)
        if same.any():
            # 기존 순번 최댓값 + 1
            existing = lots_df.loc[same, "lot_id"].astype(str)
            nums = []
            for lid in existing:
                try:
                    nums.append(int(lid.split("-")[-1]))
                except:
                    pass
            seq = (max(nums) + 1) if nums else 1
        else:
            seq = 1
    return f"{prefix}{seq:02d}"

# -----------------------------
# 유틸: Inventory upsert
# -----------------------------
def get_inventory_row(inventory, product_id, process_id):
    cond = (inventory["product_id"] == product_id) & (inventory["process_id"] == process_id)
    idx = inventory.index[cond]
    if len(idx) == 0:
        return None
    return idx[0]

def ensure_inventory_row(inventory, product_id, process_id, min_quantity=0):
    idx = get_inventory_row(inventory, product_id, process_id)
    if idx is None:
        new = pd.DataFrame([{
            "product_id": product_id,
            "process_id": process_id,
            "quantity": "0",
            "min_quantity": str(min_quantity),
        }])
        inventory = pd.concat([inventory, new], ignore_index=True)
    return inventory

def update_inventory(inventory, product_id, process_id, delta_qty, min_quantity_if_new=0):
    inventory = ensure_inventory_row(inventory, product_id, process_id, min_quantity=min_quantity_if_new)
    idx = get_inventory_row(inventory, product_id, process_id)
    q = to_int(inventory.loc[idx, "quantity"], 0)
    q_new = q + int(delta_qty)
    if q_new < 0:
        q_new = 0  # MVP에서는 음수 방지(나중에 정책 바꿀 수 있음)
    inventory.loc[idx, "quantity"] = str(q_new)
    return inventory

def set_min_quantity(inventory, product_id, process_id, min_qty):
    inventory = ensure_inventory_row(inventory, product_id, process_id, min_quantity=min_qty)
    idx = get_inventory_row(inventory, product_id, process_id)
    inventory.loc[idx, "min_quantity"] = str(int(min_qty))
    return inventory

# -----------------------------
# 유틸: LOT 상태 업데이트
# -----------------------------
def update_lot_current_process(lots, lot_id, process_id, status=None):
    cond = (lots["lot_id"] == lot_id)
    idx = lots.index[cond]
    if len(idx) == 0:
        return lots
    i = idx[0]
    lots.loc[i, "current_process_id"] = process_id
    if status is not None:
        lots.loc[i, "status"] = status
    return lots

# -----------------------------
# 유틸: 로그 추가
# -----------------------------
def add_log(logs, type_, product_id, process_id, lot_id, qty, note=""):
    ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    new = pd.DataFrame([{
        "timestamp": ts,
        "type": type_,  # IN / OUT / MOVE / CREATE_LOT 등
        "product_id": product_id,
        "process_id": process_id,
        "lot_id": lot_id,
        "quantity": str(int(qty)),
        "note": note
    }])
    return pd.concat([logs, new], ignore_index=True)

def get_next_process(processes, current_process_id):
    df = processes.copy()
    df["sequence_num"] = df["sequence"].apply(lambda x: to_int(x, 0))
    df = df.sort_values(["sequence_num", "process_id"]).reset_index(drop=True)

    idx = df.index[df["process_id"] == current_process_id]
    if len(idx) == 0:
        return None
    i = idx[0]
    if i + 1 >= len(df):
        return None  # 마지막 공정
    return df.loc[i + 1, "process_id"]

def move_to_next_process(products, processes, inventory, lots, logs, lot_id, qty):
    lot_row = lots[lots["lot_id"] == lot_id]
    if lot_row.empty:
        return inventory, lots, logs, "LOT 없음"

    product_id = lot_row.iloc[0]["product_id"]
    current_process = lot_row.iloc[0]["current_process_id"]

    next_process = get_next_process(processes, current_process)
    if next_process is None:
        return inventory, lots, logs, "이미 마지막 공정입니다"

    # 현재 공정 출고
    inventory = update_inventory(inventory, product_id, current_process, -qty)
    logs = add_log(logs, "OUT", product_id, current_process, lot_id, qty, note="자동 공정 이동")

    # 다음 공정 입고
    inventory = update_inventory(inventory, product_id, next_process, +qty)
    logs = add_log(logs, "IN", product_id, next_process, lot_id, qty, note="자동 공정 이동")

    # LOT 위치 업데이트
    lots = update_lot_current_process(lots, lot_id, next_process)

    return inventory, lots, logs, f"{current_process} → {next_process} 이동 완료"


# -----------------------------
# 초기 데이터 로드
# -----------------------------
if "data_loaded" not in st.session_state:
    products, processes, inventory, lots, logs = load_all()
    st.session_state["products"] = products
    st.session_state["processes"] = processes
    st.session_state["inventory"] = inventory
    st.session_state["lots"] = lots
    st.session_state["logs"] = logs
    st.session_state["data_loaded"] = True

products = st.session_state["products"]
processes = st.session_state["processes"]
inventory = st.session_state["inventory"]
lots = st.session_state["lots"]
logs = st.session_state["logs"]

# -----------------------------
# 사이드바: 저장/리셋
# -----------------------------
st.sidebar.header("저장/관리")
if st.sidebar.button("💾 CSV 저장"):
    save_all(products, processes, inventory, lots, logs)
    st.sidebar.success("저장 완료")

if st.sidebar.button("🔄 CSV 다시 불러오기(덮어쓰기)"):
    products, processes, inventory, lots, logs = load_all()
    st.session_state["products"] = products
    st.session_state["processes"] = processes
    st.session_state["inventory"] = inventory
    st.session_state["lots"] = lots
    st.session_state["logs"] = logs
    st.sidebar.success("불러오기 완료")
    st.rerun()

st.sidebar.caption("데이터 파일은 ./data 폴더에 저장됩니다.")

# -----------------------------
# 제목
# -----------------------------
st.title("재고·LOT 추적관리 (Streamlit MVP)")
st.caption("공정별 입출고 + 재고부족 알림 + LOT 생성/추적 뼈대입니다. 실행하면서 정책/화면을 확장하면 됩니다.")

# -----------------------------
# 전제 체크: 프로세스/제품 없으면 안내
# -----------------------------
def require_basic_data():
    if products.empty or processes.empty:
        st.warning("먼저 [설정] 탭에서 제품/공정을 등록해 주세요.")
        return False
    return True

# -----------------------------
# 탭 구성
# -----------------------------
tab1, tab2, tab3, tab4 = st.tabs(["📊 재고 현황", "🧾 입출고", "🔎 LOT 추적", "⚙️ 설정(제품/공정)"])

# -----------------------------
# 탭4: 설정(제품/공정)
# -----------------------------
with tab4:
    c1, c2 = st.columns(2)

    with c1:
        st.subheader("제품 등록/관리")
        with st.form("product_form", clear_on_submit=True):
            pid = st.text_input("product_id (예: P001)", placeholder="P001")
            pname = st.text_input("product_name", placeholder="1번제품")
            pcount = st.number_input("process_count (참고용)", min_value=1, value=5, step=1)
            submitted = st.form_submit_button("제품 추가")
        if submitted:
            if pid.strip() == "" or pname.strip() == "":
                st.error("product_id / product_name은 필수입니다.")
            else:
                # 중복 체크
                if (products["product_id"] == pid).any():
                    st.error("이미 존재하는 product_id 입니다.")
                else:
                    new = pd.DataFrame([{
                        "product_id": pid.strip(),
                        "product_name": pname.strip(),
                        "process_count": str(int(pcount)),
                    }])
                    products = pd.concat([products, new], ignore_index=True)
                    st.session_state["products"] = products
                    st.success("제품 추가 완료")

        st.dataframe(products, use_container_width=True)

    with c2:
        st.subheader("공정 등록/관리")
        with st.form("process_form", clear_on_submit=True):
            prid = st.text_input("process_id (예: A)", placeholder="A")
            prname = st.text_input("process_name", placeholder="A 업무(절연)")
            seq = st.number_input("sequence (작을수록 앞공정)", min_value=1, value=1, step=1)
            submitted2 = st.form_submit_button("공정 추가")
        if submitted2:
            if prid.strip() == "" or prname.strip() == "":
                st.error("process_id / process_name은 필수입니다.")
            else:
                if (processes["process_id"] == prid).any():
                    st.error("이미 존재하는 process_id 입니다.")
                else:
                    new = pd.DataFrame([{
                        "process_id": prid.strip(),
                        "process_name": prname.strip(),
                        "sequence": str(int(seq)),
                    }])
                    processes = pd.concat([processes, new], ignore_index=True)
                    st.session_state["processes"] = processes
                    st.success("공정 추가 완료")

        # 정렬해서 표시
        proc_view = processes.copy()
        proc_view["sequence_num"] = proc_view["sequence"].apply(lambda x: to_int(x, 0))
        proc_view = proc_view.sort_values(["sequence_num", "process_id"]).drop(columns=["sequence_num"])
        st.dataframe(proc_view, use_container_width=True)

    st.divider()
    st.subheader("재고 최소수량(min) 설정")
    if require_basic_data():
        pmap = dict(zip(products["product_id"], products["product_name"]))
        proc_sorted = processes.copy()
        proc_sorted["sequence_num"] = proc_sorted["sequence"].apply(lambda x: to_int(x, 0))
        proc_sorted = proc_sorted.sort_values(["sequence_num", "process_id"])
        prmap = dict(zip(proc_sorted["process_id"], proc_sorted["process_name"]))

        colA, colB, colC = st.columns(3)
        with colA:
            p_sel = st.selectbox("제품 선택", list(pmap.keys()), format_func=lambda k: f"{k} | {pmap[k]}")
        with colB:
            pr_sel = st.selectbox("공정 선택", list(prmap.keys()), format_func=lambda k: f"{k} | {prmap[k]}")
        with colC:
            min_qty = st.number_input("min_quantity", min_value=0, value=10, step=1)

        if st.button("min 저장"):
            inventory = set_min_quantity(inventory, p_sel, pr_sel, min_qty)
            st.session_state["inventory"] = inventory
            st.success("min_quantity 저장 완료")

# -----------------------------
# 탭1: 재고 현황 + 부족 알림
# -----------------------------
with tab1:
    st.subheader("공정별 재고 현황 (부족 시 강조)")
    if require_basic_data():
        pmap = dict(zip(products["product_id"], products["product_name"]))
        proc_sorted = processes.copy()
        proc_sorted["sequence_num"] = proc_sorted["sequence"].apply(lambda x: to_int(x, 0))
        proc_sorted = proc_sorted.sort_values(["sequence_num", "process_id"])
        prmap = dict(zip(proc_sorted["process_id"], proc_sorted["process_name"]))

        inv = inventory.copy()
        if inv.empty:
            st.info("아직 재고 데이터가 없습니다. [입출고] 탭에서 입고를 먼저 해보세요.")
        else:
            inv["quantity_num"] = inv["quantity"].apply(lambda x: to_int(x, 0))
            inv["min_num"] = inv["min_quantity"].apply(lambda x: to_int(x, 0))
            inv["product_name"] = inv["product_id"].map(pmap).fillna("")
            inv["process_name"] = inv["process_id"].map(prmap).fillna("")
            inv = inv[["product_id", "product_name", "process_id", "process_name", "quantity_num", "min_num"]]
            inv = inv.rename(columns={"quantity_num": "quantity", "min_num": "min_quantity"})

            def highlight(row):
                if row["quantity"] < row["min_quantity"]:
                    return ["background-color: #ffdddd"] * len(row)
                return [""] * len(row)

            st.dataframe(inv.style.apply(highlight, axis=1), use_container_width=True)

            low = inv[inv["quantity"] < inv["min_quantity"]]
            if len(low) > 0:
                st.warning(f"재고 부족 항목 {len(low)}개가 있습니다. (표에서 빨간색 표시)")

# -----------------------------
# 탭2: 입출고 (버튼)
# -----------------------------
with tab2:
    st.subheader("입고/출고 처리 (로그 자동 기록 + LOT 연동)")
    if require_basic_data():
        pmap = dict(zip(products["product_id"], products["product_name"]))
        proc_sorted = processes.copy()
        proc_sorted["sequence_num"] = proc_sorted["sequence"].apply(lambda x: to_int(x, 0))
        proc_sorted = proc_sorted.sort_values(["sequence_num", "process_id"])
        prmap = dict(zip(proc_sorted["process_id"], proc_sorted["process_name"]))

        col1, col2, col3, col4 = st.columns([2, 2, 2, 2])
        with col1:
            p_sel = st.selectbox("제품", list(pmap.keys()), format_func=lambda k: f"{k} | {pmap[k]}")
        with col2:
            pr_sel = st.selectbox("공정", list(prmap.keys()), format_func=lambda k: f"{k} | {prmap[k]}")
        with col3:
            qty = st.number_input("수량", min_value=1, value=1, step=1)
        with col4:
            use_new_lot = st.checkbox("새 LOT 생성", value=True)

        colA, colB, colC = st.columns([2, 2, 6])
        with colA:
            if st.button("➕ 입고", use_container_width=True):
                # LOT 선택/생성
                if use_new_lot or lots.empty:
                    lot_id = generate_lot_id(p_sel, lots)
                    new_lot = pd.DataFrame([{
                        "lot_id": lot_id,
                        "product_id": p_sel,
                        "current_process_id": pr_sel,
                        "status": "IN_PROGRESS",
                        "created_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                    }])
                    lots = pd.concat([lots, new_lot], ignore_index=True)
                    logs = add_log(logs, "CREATE_LOT", p_sel, pr_sel, lot_id, 0, note="LOT 생성")
                else:
                    # 기존 LOT 중 해당 제품의 최신 LOT를 하나 골라서 사용(초간단 정책)
                    cand = lots[lots["product_id"] == p_sel].copy()
                    if cand.empty:
                        lot_id = generate_lot_id(p_sel, lots)
                        new_lot = pd.DataFrame([{
                            "lot_id": lot_id,
                            "product_id": p_sel,
                            "current_process_id": pr_sel,
                            "status": "IN_PROGRESS",
                            "created_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                        }])
                        lots = pd.concat([lots, new_lot], ignore_index=True)
                        logs = add_log(logs, "CREATE_LOT", p_sel, pr_sel, lot_id, 0, note="LOT 생성(대상 없음)")
                    else:
                        lot_id = cand.iloc[-1]["lot_id"]

                inventory = update_inventory(inventory, p_sel, pr_sel, +qty, min_quantity_if_new=0)
                lots = update_lot_current_process(lots, lot_id, pr_sel, status="IN_PROGRESS")
                logs = add_log(logs, "IN", p_sel, pr_sel, lot_id, qty, note="입고")
                st.session_state["inventory"] = inventory
                st.session_state["lots"] = lots
                st.session_state["logs"] = logs
                st.success(f"입고 완료: product={p_sel}, process={pr_sel}, qty={qty}, lot={lot_id}")

        with colB:
            if st.button("➖ 출고", use_container_width=True):
                # 출고는 기본적으로 '현재 공정'의 LOT가 있어야 의미가 있으니,
                # MVP에서는 해당 제품의 최신 LOT를 가져와서 기록합니다.
                cand = lots[lots["product_id"] == p_sel].copy()
                lot_id = cand.iloc[-1]["lot_id"] if not cand.empty else ""
                inventory = update_inventory(inventory, p_sel, pr_sel, -qty, min_quantity_if_new=0)
                logs = add_log(logs, "OUT", p_sel, pr_sel, lot_id, qty, note="출고")
                st.session_state["inventory"] = inventory
                st.session_state["logs"] = logs
                st.success(f"출고 완료: product={p_sel}, process={pr_sel}, qty={qty}, lot={lot_id if lot_id else '(없음)'}")

        with colC:
            st.info("MVP 정책: 입고 시 새 LOT를 만들거나, 같은 제품의 '최근 LOT'에 연결합니다. (다음 단계에서 LOT 직접 선택으로 개선)")

    st.divider()
    st.subheader("공정 자동 이동 (LOT 기준)")

    if not lots.empty:
        lot_list = lots["lot_id"].astype(str).tolist()
        selected_lot = st.selectbox("이동할 LOT 선택", lot_list)

        move_qty = st.number_input("이동 수량", min_value=1, value=1, step=1)

        if st.button("🚚 다음 공정으로 이동"):
            inventory, lots, logs, msg = move_to_next_process(
                products, processes, inventory, lots, logs,
                selected_lot, move_qty
            )
            st.session_state["inventory"] = inventory
            st.session_state["lots"] = lots
            st.session_state["logs"] = logs
            st.success(msg)
    else:
        st.info("이동할 LOT가 없습니다.")


# -----------------------------
# 탭3: LOT 추적
# -----------------------------
with tab3:
    st.subheader("LOT 검색 / 공정 이동 이력 확인")
    if lots.empty:
        st.info("아직 LOT가 없습니다. [입출고] 탭에서 입고를 하면 LOT가 생성됩니다.")
    else:
        # LOT 검색
        lot_list = lots["lot_id"].astype(str).tolist()
        selected = st.selectbox("LOT 선택", lot_list)

        lot_row = lots[lots["lot_id"] == selected].iloc[0].to_dict()
        st.write("### LOT 요약")
        st.json(lot_row)

        st.write("### LOT 이력(로그)")
        lot_logs = logs[logs["lot_id"] == selected].copy()
        if lot_logs.empty:
            st.write("이 LOT에 대한 로그가 없습니다.")
        else:
            st.dataframe(lot_logs, use_container_width=True)

        # (옵션) 현재 공정 기준 '공정 진행 현황' 느낌으로 표시
        st.write("### 현재 공정 위치")
        if not processes.empty:
            proc_sorted = processes.copy()
            proc_sorted["sequence_num"] = proc_sorted["sequence"].apply(lambda x: to_int(x, 0))
            proc_sorted = proc_sorted.sort_values(["sequence_num", "process_id"])
            cur = lot_row.get("current_process_id", "")
            lines = []
            for _, r in proc_sorted.iterrows():
                pid = r["process_id"]
                name = r["process_name"]
                mark = "✅" if pid == cur else "⬜"
                lines.append(f"{mark} {pid} | {name}")
            st.markdown("\n".join(lines))

# -----------------------------
# 변경된 df를 session_state에 다시 반영(탭 내에서 수정했을 수 있으므로)
# -----------------------------
st.session_state["products"] = products
st.session_state["processes"] = processes
st.session_state["inventory"] = inventory
st.session_state["lots"] = lots
st.session_state["logs"] = logs
