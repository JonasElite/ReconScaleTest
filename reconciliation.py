import pandas as pd

file_path = r"C:\Users\inurhan\Desktop\DEPS Output INT 24 comparison_Test.xlsx"
file_path2= r"C:\Users\inurhan\Documents\Reconciliation\parsed_INT24.xlsx"

# -----------------------------
# 1. Load parsed INT24 (your new sheet)
# -----------------------------
int24 = pd.read_excel(
    file_path2,
    engine="openpyxl"
)

# -----------------------------
# 2. Load DLA DEPS
# -----------------------------

# Load DLA DEPS with correct header
deps = pd.read_excel(
    file_path,
    sheet_name="DLA DEPS",
    skiprows=2,       # ✅ THIS is the key fix
    engine="openpyxl"
)

# Keep only relevant columns (drop empty ones)
deps = deps.iloc[:, :4]

# Rename columns
deps.columns = [
    "su_number",
    "bacs_field_9L",
    "account_name",
    "amount_deps"
]

# Clean data
deps = deps.dropna(subset=["bacs_field_9L"])
deps["bacs_field_9L"] = deps["bacs_field_9L"].astype(str).str.strip()
deps["amount_deps"] = deps["amount_deps"].astype(int)

print(deps.head())


# -----------------------------
# 3. Clean DEPS
# -----------------------------
# deps.columns = [
#     "su_number", "bacs_field_9L", "account_name", "amount_deps"
# ]

# deps = deps.dropna(subset=["bacs_field_9L"])

# deps["bacs_field_9L"] = deps["bacs_field_9L"].astype(str).str.strip()
# deps["amount_deps"] = deps["amount_deps"].astype(int) 

# -----------------------------
# 4. Clean INT24
# -----------------------------
int24["user_name"] = int24["user_name"].astype(str).str.strip()
int24["amount_int24"] = int24["amount"].astype(int) 

# -----------------------------
# 5. Merge
# -----------------------------
merged = int24.merge(
    deps,
    left_on="user_name",
    right_on="bacs_field_9L",
    how="inner"
)

# -----------------------------
# 6. Compute difference
# -----------------------------
merged["difference"] =  merged["amount_int24"] - merged["amount_deps"] 

# -----------------------------
# 7. Classify
# -----------------------------
def classify(diff):
    if diff == 0:
        return "Correct"
    elif diff > 0:
        return "Overpayment"
    else:
        return "Underpayment"

merged["payment_status"] = merged["difference"].apply(classify)

# Optional: convert to GBP
merged["difference_gbp"] = merged["difference"] / 100

# -----------------------------
# 8. Summary
# -----------------------------
summary = merged["payment_status"].value_counts()

print(summary)

# -----------------------------
# 9. Export
# -----------------------------
with pd.ExcelWriter("reconciliation_output.xlsx", engine="openpyxl") as writer:
    merged.to_excel(writer, sheet_name="Comparison", index=False)
    summary.to_frame("count").to_excel(writer, sheet_name="Summary")

print("✅ Reconciliation completed")