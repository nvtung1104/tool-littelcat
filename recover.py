import json
import re

transcript_path = r"C:\Users\ema03\.gemini\antigravity\brain\97ef2b7a-5022-406f-b0de-acf23a9dda6f\.system_generated\logs\transcript.jsonl"

lines_extracted = {}

with open(transcript_path, "r", encoding="utf-8") as f:
    for line in f:
        try:
            entry = json.loads(line)
            content = entry.get("content", "")
            # check tool_calls output as well if it's there
            tool_calls = entry.get("tool_calls", [])
            for tc in tool_calls:
                response = tc.get("response", {})
                if "output" in response:
                    content += "\n" + str(response["output"])
                
            if "File Path: `file:///c:/Users/ema03/littlecat_automation/main.py`" in content:
                for text_line in content.split("\n"):
                    m = re.match(r"^(\d+):\s(.*)", text_line)
                    if m:
                        line_num = int(m.group(1))
                        line_content = m.group(2)
                        lines_extracted[line_num] = line_content
        except Exception as e:
            pass

if not lines_extracted:
    print("Failed to find any lines!")
else:
    print(f"Extracted {len(lines_extracted)} lines!")
    max_line = max(lines_extracted.keys())
    with open(r"c:\Users\ema03\littlecat_automation\main_recovered.py", "w", encoding="utf-8") as out:
        for i in range(1, max_line + 1):
            out.write(lines_extracted.get(i, "") + "\n")
    print("Saved to main_recovered.py")
