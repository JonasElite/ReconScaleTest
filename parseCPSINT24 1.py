
import pandas as pd 
import openpyxl

# Load the sheet
file_path = r"C:\Users\inurhan\Desktop\DEPS Output INT 24 comparison_Test.xlsx"
df_raw = pd.read_excel(file_path, sheet_name="CPS INT 24", header=None, engine="openpyxl")

# The data is in column 0 as strings
lines = df_raw[0].dropna().astype(str)

# Filter only PAYMENT RECORD rows (start with digits)
payment_lines = lines[lines.str.match(r"^\d{6}")].reset_index(drop=True)

# Define schema (name, width)
schema = [
    ("dest_sort_code", 6),
    ("dest_account", 8),
    ("account_type", 1),
    ("transaction_code", 2),
    ("orig_sort_code", 6),
    ("orig_account", 8),
    ("free_format", 4),
    ("amount", 11),
    ("user_name", 18),
    ("user_reference", 18),
    ("account_name", 18),
    ("bacs_day", 6),
]

def parse_fixed_width(line, schema):
    pos = 0
    record = {}
    for col, width in schema:
        record[col] = line[pos:pos+width].strip()
        pos += width
    return record

# Apply parsing
parsed_data = [parse_fixed_width(line, schema) for line in payment_lines]

df = pd.DataFrame(parsed_data)

# Convert numeric fields
#df["amount"] = df["amount"].astype(int) / 100  # pence to currency

print(df.head())

output_path = "parsed_INT24.xlsx"

df.to_excel(output_path, index=False, engine="openpyxl")
