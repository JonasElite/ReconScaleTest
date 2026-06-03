import pandas as pd

file_path = r"C:\Users\inurhan\Desktop\DEPS Output INT 24 comparison_Test.xlsx"

# -----------------------------
# 1. Load HBS01
# -----------------------------
hbs = pd.read_excel(
    file_path,
    sheet_name="HBS01",
    header=None,
    engine="openpyxl"
)

# Single column → raw text
hbs_lines = hbs[0].dropna().astype(str)

# -----------------------------
# 2. Parse HBS01 records
# -----------------------------
records = []

current_id = None

for line in hbs_lines:
    parts = line.split("|")

    record_type = parts[0]

    if record_type == "CLN":
        # Extract identifier (column 4 in your structure)
        current_id = parts[4].strip()

    elif record_type == "CMP" and current_id is not None:
        # Amount is last column
        amount = float(parts[-1])

        records.append({
            "claim_id": current_id,
            "amount_component": amount
        })

# Convert to DataFrame
hbs_df = pd.DataFrame(records)

# -----------------------------
# 3. Aggregate actual payments
# -----------------------------
hbs_agg = hbs_df.groupby("claim_id")["amount_component"].sum().reset_index()

hbs_agg.rename(columns={
    "amount_component": "amount_actual"
}, inplace=True)

# -----------------------------
# 4. Load SP DEPS
# -----------------------------
sp_deps = pd.read_excel(
    file_path,
    sheet_name="SP DEPS",
    skiprows=2,
    engine="openpyxl"
)


sp_raw = pd.read_excel(
    file_path,
    sheet_name="SP DEPS",
    header=None,
    engine="openpyxl"
)

print(sp_raw.head(10))


# Keep relevant columns
sp_deps = sp_deps.iloc[:, :4]

sp_deps.columns = [
    "su_number",
    "claim_id",
    "account_name",
    "amount_expected"
]

# Clean
sp_deps = sp_deps.dropna(subset=["claim_id"])
# Extract only claim ID (first token)
sp_deps["claim_id"] = sp_deps["claim_id"].str.split().str[0]
sp_deps["amount_expected"] = sp_deps["amount_expected"].astype(float)

# -----------------------------
# 5. Merge datasets
# -----------------------------
merged = hbs_agg.merge(
    sp_deps,
    on="claim_id",
    how="inner"
)


# -----------------------------
# 6. Compare
# -----------------------------
merged["difference"] = merged["amount_actual"] - merged["amount_expected"]

def classify(diff):
    if diff == 0:
        return "Correct"
    elif diff > 0:
        return "Overpayment"
    else:
        return "Underpayment"

merged["payment_status"] = merged["difference"].apply(classify)

# -----------------------------
# 7. Summary
# -----------------------------
summary = merged["payment_status"].value_counts()

print(summary)

# -----------------------------
# 8. Export
# -----------------------------
with pd.ExcelWriter("hbs01_reconciliation.xlsx", engine="openpyxl") as writer:
    merged.to_excel(writer, sheet_name="Comparison", index=False)
    summary.to_frame("count").to_excel(writer, sheet_name="Summary")

print("✅ HBS01 vs SP DEPS reconciliation complete")