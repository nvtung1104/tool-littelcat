"""Extract and decode the Inertia page data from the saved HTML."""
import re
import json
import html
from pathlib import Path

HTML_FILE = Path(r"C:\Users\ema03\littlecat_automation\tmp_audio\inspect_initial.html")

content = HTML_FILE.read_text(encoding="utf-8")

# Find data-page attribute
m = re.search(r'data-page="([^"]+)"', content)
if not m:
    print("No data-page found")
    exit(1)

# Decode HTML entities
raw_json = html.unescape(m.group(1))

# Parse JSON
data = json.loads(raw_json)

# Save pretty-printed
output = Path(r"C:\Users\ema03\littlecat_automation\tmp_audio\page_props.json")
output.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
print(f"Saved page props to {output}")

# Print key structure
props = data.get("props", {})
print(f"\nTop-level prop keys: {list(props.keys())}")

# Show non-auth/non-ziggy keys
for key, val in props.items():
    if key not in ("ziggy", "errors", "flash", "app"):
        print(f"\n--- {key} ---")
        if isinstance(val, dict):
            print(json.dumps(val, indent=2, ensure_ascii=False)[:2000])
        elif isinstance(val, list):
            print(f"List of {len(val)} items")
            if val:
                print(json.dumps(val[0], indent=2, ensure_ascii=False)[:1000])
        else:
            print(repr(val)[:200])
