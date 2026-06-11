"""
LittleCat Interactive Menu - Chọn Level → Stories → Lessons
Giao diện khung đẹp cho Windows PowerShell
"""
import asyncio
import json
import os
import html as html_mod
from pathlib import Path
from playwright.async_api import async_playwright

# ── Config ────────────────────────────────────────────────────────────────────
WORK_DIR  = Path(r"C:\Users\ema03\littlecat_automation")
LINK_FILE = WORK_DIR / "link.txt"

def get_urls() -> tuple:
    default_base    = "https://littlecat.vn"
    default_stories = "https://littlecat.vn/stories"
    try:
        if LINK_FILE.exists():
            url = LINK_FILE.read_text(encoding="utf-8").strip()
            if url:
                from urllib.parse import urlparse
                parsed   = urlparse(url)
                base_url = f"{parsed.scheme}://{parsed.netloc}"
                stories_url = (url if url.endswith("/stories")
                               else f"{base_url}/stories")
                return base_url, stories_url
    except Exception:
        pass
    return default_base, default_stories

BASE_URL, STORIES_URL = get_urls()
EDGE_EXE     = r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"
EDGE_PROFILE = os.path.join(os.environ["LOCALAPPDATA"], "Microsoft", "Edge", "User Data")
CACHE_FILE   = WORK_DIR / "course_structure.json"

# ── ANSI ──────────────────────────────────────────────────────────────────────
class C:
    RESET    = "\033[0m";  BOLD     = "\033[1m";  DIM      = "\033[2m"
    BLACK    = "\033[30m"; RED      = "\033[31m"; GREEN    = "\033[32m"
    YELLOW   = "\033[33m"; BLUE     = "\033[34m"; MAGENTA  = "\033[35m"
    CYAN     = "\033[36m"; WHITE    = "\033[37m"
    BRED     = "\033[91m"; BGREEN   = "\033[92m"; BYELLOW  = "\033[93m"
    BBLUE    = "\033[94m"; BMAGENTA = "\033[95m"; BCYAN    = "\033[96m"
    BWHITE   = "\033[97m"
    BG_BLUE  = "\033[44m"; BG_CYAN  = "\033[46m"; BG_GREEN = "\033[42m"
    BG_BLACK = "\033[40m"; BG_DARK  = "\033[100m"

def _enable_ansi():
    try:
        import ctypes
        ctypes.windll.kernel32.SetConsoleMode(
            ctypes.windll.kernel32.GetStdHandle(-11), 7)
    except Exception:
        pass

def cls():
    os.system("cls" if os.name == "nt" else "clear")

# ── Box drawing ───────────────────────────────────────────────────────────────
TL = "╔"; TR = "╗"; BL = "╚"; BR = "╝"
HL = "═"; VL = "║"
LM = "╠"; RM = "╣"
tl = "┌"; tr = "┐"; bl = "└"; br = "┘"
hl = "─"; vl = "│"
lm = "├"; rm = "┤"

def _get_w() -> int:
    """Lấy chiều rộng terminal, tối thiểu 60, tối đa 100"""
    try:
        import shutil
        cols = shutil.get_terminal_size(fallback=(80, 24)).columns
        return max(60, min(cols - 2, 100))
    except Exception:
        return 78

def _strip_ansi(s: str) -> str:
    import re
    return re.sub(r"\033\[[0-9;]*m", "", s)

def _vis_len(s: str) -> int:
    """Độ dài hiển thị: bỏ ANSI, emoji/CJK = 2 cột"""
    plain = _strip_ansi(s)
    w = 0
    for ch in plain:
        cp = ord(ch)
        if (0x1F300 <= cp <= 0x1FAFF or 0x2600 <= cp <= 0x27BF or
                0x4E00 <= cp <= 0x9FFF or 0xAC00 <= cp <= 0xD7AF):
            w += 2
        else:
            w += 1
    return w

def _pad(text: str, width: int, fill: str = " ") -> str:
    return text + fill * max(0, width - _vis_len(text))

def _trunc(text: str, max_w: int) -> str:
    if _vis_len(text) <= max_w:
        return text
    out, w = "", 0
    for ch in text:
        cw = 2 if ord(ch) > 0x2000 else 1
        if w + cw > max_w - 1:
            break
        out += ch; w += cw
    return out + "…"

# ── Box primitives (dùng W động) ─────────────────────────────────────────────

def box_top(color: str = C.BCYAN) -> str:
    W = _get_w()
    return f"{color}{TL}{HL * (W - 2)}{TR}{C.RESET}"

def box_bot(color: str = C.BCYAN) -> str:
    W = _get_w()
    return f"{color}{BL}{HL * (W - 2)}{BR}{C.RESET}"

def box_sep(color: str = C.BCYAN) -> str:
    W = _get_w()
    return f"{color}{LM}{HL * (W - 2)}{RM}{C.RESET}"

def box_title(title: str, color: str = C.BCYAN) -> str:
    W     = _get_w()
    inner = W - 2
    vis   = _vis_len(title)
    pl    = max(0, (inner - vis) // 2)
    pr    = max(0, inner - vis - pl)
    return f"{color}{VL}{C.RESET}{' ' * pl}{C.BOLD}{title}{C.RESET}{' ' * pr}{color}{VL}{C.RESET}"

def box_row(content: str = "", color: str = C.BCYAN) -> str:
    """Một dòng nội dung bên trong khung, tự pad đến đúng W"""
    W      = _get_w()
    inner  = W - 2          # không tính 2 ký tự ║ hai bên
    padded = _pad(f" {content}", inner - 1)
    # Nếu nội dung quá dài, cắt bớt
    if _vis_len(padded) > inner - 1:
        padded = _trunc(padded, inner - 2) + " "
    return f"{color}{VL}{C.RESET}{padded}{color}{VL}{C.RESET}"

# ── Banner ────────────────────────────────────────────────────────────────────
BANNER_LINES = [
    ("", False),
    ("///  LITTLECAT  AUTOMATION  ///", True),
    ("subtitle sync engine  v5", False),
    ("", False),
]

def print_banner():
    color = C.BBLUE
    print()
    print(box_top(color))
    for text, bold in BANNER_LINES:
        title = f"{C.BWHITE}{C.BOLD}{text}{C.RESET}" if bold else f"{C.DIM}{text}{C.RESET}"
        print(box_title(title, color))
    print(box_bot(color))
    print()

# ── Breadcrumb ────────────────────────────────────────────────────────────────
def print_breadcrumb(steps: list[tuple]):
    """[LEVEL: L3] > [STORY: Single Stories] > [LESSONS]"""
    W     = _get_w()
    parts = []
    for label, value in steps:
        if value:
            v = _trunc(str(value), 22)
            parts.append(f"{C.BGREEN}[{label}: {v}]{C.RESET}")
        else:
            parts.append(f"{C.DIM}[{label}]{C.RESET}")
    sep   = f" {C.DIM}>{C.RESET} "
    crumb = sep.join(parts)
    print(f"\n  {C.DIM}PATH >{C.RESET} {crumb}")

# ── Section header ────────────────────────────────────────────────────────────
def print_section(title: str, subtitle: str = "", color: str = C.BCYAN):
    print()
    print(box_top(color))
    print(box_title(f"{C.BOLD}{color}{title}{C.RESET}", color))
    if subtitle:
        print(box_title(f"{C.DIM}{subtitle}{C.RESET}", color))
    print(box_sep(color))

def print_section_end(color: str = C.BCYAN):
    print(box_bot(color))
def print_ok(msg: str):
    print(f"  {C.BGREEN}✔{C.RESET}  {msg}")

def print_warn(msg: str):
    print(f"  {C.BYELLOW}⚠{C.RESET}  {C.BYELLOW}{msg}{C.RESET}")

def print_err(msg: str):
    print(f"  {C.BRED}✘{C.RESET}  {C.BRED}{msg}{C.RESET}")

def print_tip(msg: str):
    print(f"  {C.DIM}ℹ  {msg}{C.RESET}")

def print_info(label: str, value: str):
    print(f"  {C.DIM}{label:<12}{C.RESET}  {C.BWHITE}{value}{C.RESET}")

# ── Prompt ────────────────────────────────────────────────────────────────────
def prompt(msg: str) -> str:
    return input(f"\n  {C.BYELLOW}▶  {msg}: {C.RESET}").strip()

# ── Help box ──────────────────────────────────────────────────────────────────
def print_help_box(rows: list[tuple], title: str = "SYNTAX"):
    W     = _get_w()
    hw    = W - 4
    color = C.DIM
    print()
    print(f"  {color}{tl}{hl * (hw - 2)}{tr}{C.RESET}")
    vis   = _vis_len(title)
    pad_l = (hw - 2 - vis) // 2
    pad_r = hw - 2 - vis - pad_l
    print(f"  {color}{vl}{C.RESET}{' ' * pad_l}"
          f"{C.BOLD}{C.BCYAN}{title}{C.RESET}"
          f"{' ' * pad_r}{color}{vl}{C.RESET}")
    print(f"  {color}{lm}{hl * (hw - 2)}{rm}{C.RESET}")
    key_w  = 12
    desc_w = hw - 2 - key_w - 4
    for key, desc in rows:
        key_str  = _pad(f"{C.BYELLOW}{key}{C.RESET}", key_w)
        desc_str = _trunc(desc, desc_w)
        line     = f" {key_str}  {C.DIM}{desc_str}{C.RESET}"
        padded   = _pad(line, hw - 2)
        print(f"  {color}{vl}{C.RESET}{padded}{color}{vl}{C.RESET}")
    print(f"  {color}{bl}{hl * (hw - 2)}{br}{C.RESET}")


def display_lesson_confidence_summary(segments: list, recovered_count: int, pdf_count: int):
    """Render a compact confidence summary box for the lesson."""
    total = len(segments)
    avg_conf = 0.0
    if total:
        avg_conf = sum(s.get("overall_confidence", 0.0) for s in segments) / total
    avg_conf = min(max(avg_conf, 0.0), 1.0)

    print()
    print(box_top(C.BBLUE))
    print(box_title(f"{C.BOLD}Lesson Confidence Summary{C.RESET}", C.BBLUE))
    print(box_sep(C.BBLUE))
    print(box_row(f"PDF steps: {pdf_count}", C.BBLUE))
    print(box_row(f"Final segments: {total}", C.BBLUE))
    print(box_row(f"Recovered from audio: {recovered_count}", C.BBLUE))
    print(box_row(f"Avg overall confidence: {avg_conf:.0%}", C.BBLUE))
    print(box_bot(C.BBLUE))

# ── Level colors / icons ──────────────────────────────────────────────────────
LEVEL_COLORS = {
    "L1": C.BGREEN, "L2": C.BCYAN, "L3": C.BBLUE,
    "L4": C.BMAGENTA, "L5": C.BYELLOW, "Unknown": C.DIM,
}
LEVEL_ICONS = {
    "L1": "🌱", "L2": "🌿", "L3": "🌳",
    "L4": "🌲", "L5": "🏔️", "Unknown": "❓",
}

# ── Data helpers ──────────────────────────────────────────────────────────────
async def get_page_props(page) -> dict:
    try:
        raw = await page.eval_on_selector(
            "[data-page]", "el => el.getAttribute('data-page')")
        if raw:
            return json.loads(html_mod.unescape(raw))
    except Exception:
        pass
    return {}

async def fetch_all_courses(page) -> list:
    print_tip("Đang tải danh sách courses từ server...")
    try:
        await page.goto(STORIES_URL, wait_until="domcontentloaded", timeout=30000)
        await asyncio.sleep(2)
        props   = await get_page_props(page)
        courses = props.get("props", {}).get("courses", [])
        if not courses:
            for v in props.get("props", {}).values():
                if (isinstance(v, list) and v
                        and isinstance(v[0], dict)
                        and any(k in v[0] for k in ("name", "slug", "lessons"))):
                    courses = v; break
        if courses:
            print_ok(f"Tìm thấy {len(courses)} courses")
        else:
            print_err("Không tìm thấy courses!")
        return courses
    except Exception as e:
        print_err(f"Lỗi tải courses: {e}")
        return []

async def fetch_course_lessons(page, course_id: str) -> list:
    try:
        await page.goto(f"{BASE_URL}/stories/{course_id}",
                        wait_until="domcontentloaded", timeout=30000)
        await asyncio.sleep(2)
        props  = await get_page_props(page)
        course = props.get("props", {}).get("course", {})
        return course.get("lessons", [])
    except Exception as e:
        print_err(f"Lỗi tải lessons: {e}")
        return []

def save_cache(data: dict):
    with open(CACHE_FILE, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)

def load_cache() -> dict:
    if CACHE_FILE.exists():
        try:
            with open(CACHE_FILE, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            pass
    return {}

# ── Course grouping ───────────────────────────────────────────────────────────
def group_courses_by_level(courses: list) -> tuple:
    levels = {}
    for course in courses:
        slug  = course.get("slug", "")
        level = "Unknown"
        for lv in ("l1", "l2", "l3", "l4", "l5"):
            if f"-{lv}" in slug:
                level = lv.upper(); break
        levels.setdefault(level, []).append(course)
    sorted_levels = sorted(levels.keys(), key=lambda x: (x == "Unknown", x))
    idx = 1; course_map = {}; level_map = {}
    for level in sorted_levels:
        lc = []
        for course in levels[level]:
            course_map[idx] = course; lc.append(idx); idx += 1
        level_map[level] = lc
    return course_map, level_map

# ── Lesson selection parser ───────────────────────────────────────────────────
def parse_lesson_selection(raw: str, max_val: int):
    raw = raw.strip().lower()
    if raw == "all":
        return list(range(1, max_val + 1))
    parts = raw.split("-")
    if len(parts) == 2 and all(p.strip().isdigit() for p in parts):
        s, e = int(parts[0]), int(parts[1])
        return list(range(s, e + 1)) if 1 <= s <= e <= max_val else None
    if len(parts) > 2:
        nums = []
        for p in parts:
            if not p.strip().isdigit(): return None
            n = int(p)
            if not (1 <= n <= max_val): return None
            nums.append(n)
        return sorted(set(nums))
    if raw.isdigit():
        n = int(raw)
        return [n] if 1 <= n <= max_val else None
    return None

# ── Display: Level menu ───────────────────────────────────────────────────────
def display_level_menu(level_map: dict, breadcrumb: list) -> list:
    W = _get_w()
    sorted_levels = sorted(level_map.keys(), key=lambda x: (x == "Unknown", x))
    print_breadcrumb(breadcrumb)
    print_section("[ SELECT LEVEL ]", "choose your target level", C.BCYAN)
    for i, level in enumerate(sorted_levels, 1):
        count = len(level_map[level])
        color = LEVEL_COLORS.get(level, C.BWHITE)
        icon  = LEVEL_ICONS.get(level, "?")
        num_s   = f"[ {i} ]"
        lv_s    = f"{icon} Level {level}"
        cnt_s   = f"{count} stories"
        num_vis = _vis_len(num_s)
        lv_vis  = _vis_len(lv_s)
        cnt_vis = _vis_len(cnt_s)
        gap     = max(2, W - 2 - 2 - num_vis - 2 - lv_vis - 2 - cnt_vis - 2)
        line    = (f"  {C.BOLD}{color}{num_s}{C.RESET}"
                   f"  {icon} {color}{C.BOLD}Level {level}{C.RESET}"
                   f"{' ' * gap}"
                   f"{C.DIM}{cnt_s}{C.RESET}")
        print(box_row(line, C.BCYAN))
    print_section_end(C.BCYAN)
    return sorted_levels


# ── Display: Story menu ───────────────────────────────────────────────────────
def display_story_menu(level: str, level_map: dict, course_map: dict,
                       breadcrumb: list) -> dict:
    W     = _get_w()
    color = LEVEL_COLORS.get(level, C.BWHITE)
    icon  = LEVEL_ICONS.get(level, "?")
    print_breadcrumb(breadcrumb)
    print_section(
        f"[ SELECT STORY ]  {icon} Level {level}",
        f"{len(level_map[level])} stories available",
        color,
    )
    story_map = {}
    for i, course_idx in enumerate(level_map[level], 1):
        course  = course_map[course_idx]
        name    = course.get("name", "Unknown")
        lcount  = course.get("lessons_count", len(course.get("lessons", [])))
        num_s   = f"[ {i:2d} ]"
        cnt_s   = f"{lcount:3d} lessons"
        num_vis = _vis_len(num_s)
        nm_trunc= _trunc(name, W - 2 - 2 - num_vis - 2 - _vis_len(cnt_s) - 4)
        nm_vis  = _vis_len(nm_trunc)
        cnt_vis = _vis_len(cnt_s)
        gap     = max(2, W - 2 - 2 - num_vis - 2 - nm_vis - 2 - cnt_vis - 2)
        line    = (f"  {C.BOLD}{color}{num_s}{C.RESET}"
                   f"  {C.BWHITE}{nm_trunc}{C.RESET}"
                   f"{' ' * gap}"
                   f"{C.DIM}{cnt_s}{C.RESET}")
        print(box_row(line, color))
        story_map[i] = course
    print_section_end(color)
    return story_map


# ── Display: Lesson menu ──────────────────────────────────────────────────────
def display_lesson_menu(course_name: str, lessons: list,
                        color: str, breadcrumb: list):
    W      = _get_w()
    inner  = W - 4          # nội dung bên trong (trừ ║ + 1 space mỗi bên)
    cols   = 2
    col_w  = (inner - 2) // cols   # -2 = khoảng cách giữa 2 cột
    num_w  = 6              # "[NNN]" = 5 vis + 1 space
    name_w = col_w - num_w - 1

    print_breadcrumb(breadcrumb)
    print_section(
        f"[ SELECT LESSONS ]",
        f"{course_name}  //  {len(lessons)} lessons total",
        color,
    )
    for row_start in range(0, len(lessons), cols):
        row_items = lessons[row_start: row_start + cols]
        cells = []
        for j, lesson in enumerate(row_items):
            idx      = row_start + j + 1
            name     = lesson.get("name", f"Lesson {idx}")
            num_str  = f"{C.BOLD}{color}[{idx:3d}]{C.RESET}"
            name_str = f"{C.BWHITE}{_trunc(name, name_w)}{C.RESET}"
            cell     = f"{num_str} {name_str}"
            cells.append(_pad(cell, col_w))
        while len(cells) < cols:
            cells.append(" " * col_w)
        print(box_row(" " + "  ".join(cells), color))
    print_section_end(color)


# ── Display: Queue ────────────────────────────────────────────────────────────
def display_queue(queue: list):
    W     = _get_w()
    total = sum(len(e["lesson_indices"]) for e in queue)
    print_section(
        "[ PROCESSING QUEUE ]",
        f"{len(queue)} stories  //  {total} lessons total",
        C.BGREEN,
    )
    for i, entry in enumerate(queue, 1):
        name    = entry["course"]["name"]
        indices = entry["lesson_indices"]
        # Dòng 1: tên story + số lesson
        num_s   = f"[ {i} ]"
        cnt_s   = f"{len(indices):3d} lessons"
        nm_trunc= _trunc(name, W - 2 - 2 - _vis_len(num_s) - 2 - _vis_len(cnt_s) - 4)
        nm_vis  = _vis_len(nm_trunc)
        gap     = max(2, W - 2 - 2 - _vis_len(num_s) - 2 - nm_vis - 2 - _vis_len(cnt_s) - 2)
        line1   = (f"  {C.BGREEN}{C.BOLD}{num_s}{C.RESET}"
                   f"  {C.BWHITE}{C.BOLD}{nm_trunc}{C.RESET}"
                   f"{' ' * gap}"
                   f"{C.BGREEN}{C.BOLD}{cnt_s}{C.RESET}")
        print(box_row(line1, C.BGREEN))
        # Dòng 2: danh sách indices (truncate vừa khung)
        idx_str  = ", ".join(str(x) for x in indices)
        max_ids  = W - 2 - 8
        ids_trunc= _trunc(idx_str, max_ids)
        line2    = f"       {C.DIM}{ids_trunc}{C.RESET}"
        print(box_row(line2, C.BGREEN))
    print(box_sep(C.BGREEN))
    print(box_row(
        f"  {C.BOLD}{C.BYELLOW}>> TOTAL: {total} lessons queued for processing{C.RESET}",
        C.BGREEN))
    print_section_end(C.BGREEN)


# ── Display: Summary ──────────────────────────────────────────────────────────
def display_summary(config: dict):
    W           = _get_w()
    lesson_urls = config.get("lesson_urls", [])
    story_groups: dict = {}
    for lu in lesson_urls:
        story_groups.setdefault(lu.get("story_name", "Unknown"), []).append(lu)

    print_section(
        "[ MISSION SUMMARY ]",
        f"Level {config.get('level','?')}  //  {len(lesson_urls)} lessons",
        C.BGREEN,
    )
    print(box_row(
        f"  {C.DIM}TARGET LEVEL{C.RESET}  {C.BWHITE}{C.BOLD}{config.get('level','?')}{C.RESET}",
        C.BGREEN))
    print(box_sep(C.BGREEN))

    max_count = max((len(v) for v in story_groups.values()), default=1)
    # name_w cố định, bar_w = phần còn lại
    name_w  = min(28, W // 3)
    cnt_w   = 4   # "NNN"
    bar_w   = max(8, W - 2 - 2 - name_w - 2 - cnt_w - 2 - 4)
    for sn, lus in story_groups.items():
        count  = len(lus)
        filled = max(1, int((count / max_count) * bar_w))
        empty  = bar_w - filled
        bar    = f"{C.BGREEN}{'█' * filled}{C.DIM}{'░' * empty}{C.RESET}"
        nm     = _pad(f"{C.BBLUE}{_trunc(sn, name_w)}{C.RESET}", name_w)
        cnt    = f"{C.BYELLOW}{count:3d}{C.RESET}"
        line   = f"  {nm}  {cnt}  {bar}"
        print(box_row(line, C.BGREEN))

    print(box_sep(C.BGREEN))
    print(box_row(
        f"  {C.BOLD}{C.BYELLOW}>> EXECUTE: {len(lesson_urls)} lessons will be processed{C.RESET}",
        C.BGREEN))
    print_section_end(C.BGREEN)


# ── Input helpers ─────────────────────────────────────────────────────────────
BACK = "__BACK__"

HELP_LESSON = [
    ("all",     "Chọn tất cả lessons"),
    ("1-10",    "Chọn từ lesson 1 đến 10 (range)"),
    ("1-3-6-8", "Chọn đúng các lesson 1, 3, 6, 8"),
    ("5",       "Chỉ chọn lesson 5"),
    ("b",       "← Quay lại bước trước"),
]
HELP_STORY = [
    ("all",   "Chọn tất cả stories trong level"),
    ("1-3",   "Chọn story 1 đến 3 (range)"),
    ("1-3-5", "Chọn đúng story 1, 3, 5"),
    ("2",     "Chỉ chọn story 2"),
    ("b",     "← Quay lại chọn Level"),
]


def ask_int(msg: str, max_val: int, allow_back: bool = True):
    if allow_back:
        print_tip("Nhập  b  để quay lại")
    while True:
        raw = prompt(msg)
        if allow_back and raw.lower() == "b":
            return BACK
        if raw.isdigit():
            n = int(raw)
            if 1 <= n <= max_val:
                return n
        print_err(f"Vui lòng nhập số từ 1 đến {max_val}"
                  + ("  hoặc  b  để quay lại" if allow_back else ""))


def ask_lesson_selection(msg: str, max_val: int, allow_back: bool = True):
    while True:
        raw = prompt(msg)
        if allow_back and raw.lower() == "b":
            return BACK
        result = parse_lesson_selection(raw, max_val)
        if result is not None:
            return result
        print_err(f"Nhập không hợp lệ!  max={max_val}"
                  + ("  hoặc  b  để quay lại" if allow_back else ""))


def ask_yes_no(msg: str, default: str = "y") -> bool:
    hint = "(Y/n)" if default == "y" else "(y/N)"
    raw  = prompt(f"{msg} {hint}").lower()
    if raw == "":
        return default == "y"
    return raw in ("y", "yes")


# ── State machine constants ───────────────────────────────────────────────────
_STEP_LEVEL   = "level"
_STEP_STORY   = "story"
_STEP_LESSONS = "lessons"
_STEP_CONFIRM = "confirm"
_STEP_DONE    = "done"


# ── Main interactive menu ─────────────────────────────────────────────────────
async def interactive_menu():
    _enable_ansi()
    cls()
    print_banner()

    # Cache check
    cache     = load_cache()
    use_cache = False
    if cache and cache.get("courses"):
        print_info("Cache", f"{len(cache['courses'])} courses có sẵn")
        use_cache = ask_yes_no("Sử dụng cache?", default="y")

    async with async_playwright() as pw:
        ctx = await pw.chromium.launch_persistent_context(
            user_data_dir=EDGE_PROFILE,
            executable_path=EDGE_EXE,
            channel="msedge",
            headless=False,
            ignore_https_errors=True,
            args=["--profile-directory=Default",
                  "--no-first-run", "--no-default-browser-check"],
            viewport={"width": 1400, "height": 900},
        )
        page = ctx.pages[0] if ctx.pages else await ctx.new_page()

        try:
            # Tải courses
            if use_cache:
                courses = cache["courses"]
                print_ok(f"Dùng cache: {len(courses)} courses")
            else:
                courses = await fetch_all_courses(page)
                if not courses:
                    print_err("Không thể tải courses!")
                    await ctx.close(); return None
                cache["courses"] = courses
                save_cache(cache)

            course_map, level_map = group_courses_by_level(courses)
            if not course_map:
                print_err("Không có courses nào!")
                await ctx.close(); return None

            sorted_levels = sorted(level_map.keys(),
                                   key=lambda x: (x == "Unknown", x))

            # ── State machine ─────────────────────────────────────────────────
            step             = _STEP_LEVEL
            selected_level   = None
            level_color      = C.BWHITE
            story_map        = {}
            selected_stories = []
            queue            = []
            lesson_cache     = {}

            while step != _STEP_DONE:

                # ── LEVEL ─────────────────────────────────────────────────────
                if step == _STEP_LEVEL:
                    bc = [("LEVEL", None), ("STORY", None), ("LESSONS", None)]
                    display_level_menu(level_map, bc)
                    choice = ask_int(
                        f"Chọn level (1-{len(sorted_levels)})",
                        len(sorted_levels), allow_back=False)
                    selected_level   = sorted_levels[choice - 1]
                    level_color      = LEVEL_COLORS.get(selected_level, C.BWHITE)
                    story_map        = {}
                    selected_stories = []
                    queue            = []
                    print_ok(f"Đã chọn Level {selected_level}")
                    step = _STEP_STORY

                # ── STORY ─────────────────────────────────────────────────────
                elif step == _STEP_STORY:
                    bc = [("LEVEL", selected_level), ("STORY", None), ("LESSONS", None)]
                    story_map = display_story_menu(
                        selected_level, level_map, course_map, bc)
                    if not story_map:
                        print_err("Không có stories nào!")
                        step = _STEP_LEVEL; continue
                    print_help_box(HELP_STORY, "CÁCH CHỌN STORY")
                    choice = ask_lesson_selection(
                        f"Chọn story (1-{len(story_map)}, range, danh sách, all)",
                        len(story_map))
                    if choice is BACK:
                        print_warn("← Quay lại chọn Level")
                        step = _STEP_LEVEL; continue
                    selected_stories = [story_map[i] for i in choice]
                    names = ", ".join(s["name"] for s in selected_stories[:4])
                    if len(selected_stories) > 4:
                        names += f" … +{len(selected_stories)-4}"
                    print_ok(f"Đã chọn {len(selected_stories)} story: {names}")
                    queue = []
                    step  = _STEP_LESSONS

                # ── LESSONS ───────────────────────────────────────────────────
                elif step == _STEP_LESSONS:
                    queue      = []
                    went_back  = False

                    for story_idx, course in enumerate(selected_stories, 1):
                        slug = course["slug"]
                        name = course["name"]

                        # Tải lessons
                        if slug in lesson_cache:
                            lessons = lesson_cache[slug]
                            print_ok(f"Cache: {len(lessons)} lessons")
                        elif use_cache and cache.get(f"lessons_{slug}"):
                            lessons = cache[f"lessons_{slug}"]
                            lesson_cache[slug] = lessons
                            print_ok(f"Cache: {len(lessons)} lessons")
                        else:
                            print_tip(f"Đang tải lessons cho '{name}'...")
                            lessons = await fetch_course_lessons(page, slug)
                            if not lessons:
                                print_warn(f"Không tìm thấy lessons — bỏ qua '{name}'")
                                continue
                            cache[f"lessons_{slug}"] = lessons
                            lesson_cache[slug]       = lessons
                            save_cache(cache)

                        bc = [
                            ("LEVEL",  selected_level),
                            ("STORY",  name),
                            ("LESSONS", f"{story_idx}/{len(selected_stories)}"),
                        ]
                        display_lesson_menu(name, lessons, level_color, bc)
                        print_help_box(HELP_LESSON, "CÁCH CHỌN LESSONS")

                        choice = ask_lesson_selection(
                            f"Chọn lessons cho '{name}' (1-{len(lessons)}, range, danh sách, all)",
                            len(lessons))
                        if choice is BACK:
                            print_warn("← Quay lại chọn Story")
                            went_back = True; break

                        raw_lessons = [lessons[i - 1] for i in choice]
                        print_ok(f"Đã chọn {len(raw_lessons)} lessons cho '{name}'")
                        queue.append({
                            "course":          course,
                            "lessons_raw":     raw_lessons,
                            "lesson_indices":  choice,
                        })

                    if went_back:
                        step = _STEP_STORY; continue
                    if not queue:
                        print_err("Không có story/lesson nào được chọn!")
                        step = _STEP_STORY; continue
                    step = _STEP_CONFIRM

                # ── CONFIRM ───────────────────────────────────────────────────
                elif step == _STEP_CONFIRM:
                    display_queue(queue)

                    lesson_urls = []
                    for entry in queue:
                        c_slug = entry["course"]["slug"]
                        c_name = entry["course"]["name"]
                        for lesson in entry["lessons_raw"]:
                            lesson_urls.append({
                                "url":        f"{BASE_URL}/stories/{c_slug}/{lesson['id']}",
                                "name":       lesson.get("name", "Unknown"),
                                "id":         lesson["id"],
                                "story_name": c_name,
                                "story_slug": c_slug,
                            })

                    config = {
                        "level":       selected_level,
                        "course_name": (queue[0]["course"]["name"] if len(queue) == 1
                                        else f"Multi ({len(queue)} stories)"),
                        "course_slug": (queue[0]["course"]["slug"] if len(queue) == 1
                                        else "multi"),
                        "lesson_urls": lesson_urls,
                        "multi_story": len(queue) > 1,
                        "stories": [
                            {"course_name":  e["course"]["name"],
                             "course_slug":  e["course"]["slug"],
                             "lesson_count": len(e["lessons_raw"])}
                            for e in queue
                        ],
                    }

                    display_summary(config)
                    print_tip("Nhập  y  để bắt đầu  ·  n  để hủy  ·  b  để chọn lại")
                    raw = prompt("Bắt đầu xử lý? (y / n / b)").lower()

                    if raw == "b":
                        print_warn("← Quay lại chọn Lessons")
                        step = _STEP_LESSONS; continue
                    if raw not in ("y", "yes"):
                        print_warn("Đã hủy!")
                        await ctx.close(); return None

                    # Lưu config
                    cfg_file = WORK_DIR / "selected_config.json"
                    with open(cfg_file, "w", encoding="utf-8") as f:
                        json.dump(config, f, indent=2, ensure_ascii=False)
                    print_ok(f"Đã lưu config: {cfg_file.name}")
                    await ctx.close()
                    return {
                        "level":   selected_level,
                        "course":  queue[0]["course"],
                        "lessons": lesson_urls,
                    }

            await ctx.close()
            return None

        except KeyboardInterrupt:
            print()
            print_warn("Đã hủy bởi người dùng!")
            await ctx.close(); return None

        except Exception as e:
            print_err(f"Lỗi: {e}")
            import traceback; traceback.print_exc()
            await ctx.close(); return None


# ── Main ──────────────────────────────────────────────────────────────────────
async def main():
    result = await interactive_menu()
    if result:
        print_section("HOÀN TẤT", "", C.BGREEN)
        print(box_line(f"  {C.BWHITE}Level  : {result['level']}{C.RESET}", C.BGREEN))
        print(box_line(f"  {C.BWHITE}Lessons: {len(result['lessons'])}{C.RESET}", C.BGREEN))
        print_section_end(C.BGREEN)
        print_ok("Config đã lưu — bắt đầu xử lý...")
    else:
        print_err("Không có gì để xử lý!")

if __name__ == "__main__":
    asyncio.run(main())
