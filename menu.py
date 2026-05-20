"""
LittleCat Interactive Menu - Chọn Level → Story → Lesson
"""
import asyncio
import json
import os
import html as html_mod
from pathlib import Path
from urllib.parse import urlparse
from playwright.async_api import async_playwright

# ── Config ────────────────────────────────────────────────────────────────────
WORK_DIR = Path(r"C:\Users\ema03\littlecat_automation")
LINK_FILE = WORK_DIR / "link.txt"

# Đọc URL từ link.txt
def get_urls() -> tuple:
    """Đọc URL từ link.txt và trả về (base_url, stories_url)"""
    default_base = "https://littlecat.vn"
    default_stories = "https://littlecat.vn/stories"
    
    try:
        if LINK_FILE.exists():
            url = LINK_FILE.read_text(encoding="utf-8").strip()
            if url:
                from urllib.parse import urlparse
                parsed = urlparse(url)
                base_url = f"{parsed.scheme}://{parsed.netloc}"
                
                # Nếu URL là /stories hoặc kết thúc bằng /stories thì dùng trực tiếp
                if url.endswith("/stories") or "/stories" in url:
                    stories_url = url if url.endswith("/stories") else f"{base_url}/stories"
                else:
                    stories_url = f"{base_url}/stories"
                
                print(f"📍 Base URL: {base_url}")
                print(f"📍 Stories URL: {stories_url}")
                return base_url, stories_url
    except Exception as e:
        print(f"⚠️  Lỗi đọc link.txt: {e}")
    
    print(f"📍 Base URL: {default_base} (default)")
    print(f"📍 Stories URL: {default_stories} (default)")
    return default_base, default_stories

BASE_URL, STORIES_URL = get_urls()
EDGE_EXE = r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"
EDGE_PROFILE = os.path.join(os.environ["LOCALAPPDATA"], "Microsoft", "Edge", "User Data")
CACHE_FILE = WORK_DIR / "course_structure.json"


# ── Helper functions ──────────────────────────────────────────────────────────

async def get_page_props(page) -> dict:
    """Lấy dữ liệu Inertia.js từ thuộc tính data-page"""
    try:
        raw = await page.eval_on_selector(
            "[data-page]", "el => el.getAttribute('data-page')"
        )
        if raw:
            return json.loads(html_mod.unescape(raw))
    except Exception as e:
        print(f"Error getting page props: {e}")
    return {}


async def fetch_all_courses(page) -> list:
    """Lấy danh sách tất cả các courses (levels/stories)"""
    print("\n🔍 Đang tải danh sách courses...")
    
    try:
        await page.goto(STORIES_URL, wait_until="domcontentloaded", timeout=30000)
        await asyncio.sleep(2)
        
        props = await get_page_props(page)
        courses = props.get("props", {}).get("courses", [])
        
        if not courses:
            # Thử tìm các key khác có thể chứa courses
            all_props = props.get("props", {})
            for key, value in all_props.items():
                if isinstance(value, list) and len(value) > 0:
                    if isinstance(value[0], dict) and any(k in value[0] for k in ['name', 'slug', 'lessons']):
                        courses = value
                        break
        
        if not courses:
            print("❌ Không tìm thấy courses!")
            return []
        
        print(f"✅ Tìm thấy {len(courses)} courses")
        return courses
    
    except Exception as e:
        print(f"❌ Lỗi: {e}")
        return []


async def fetch_course_lessons(page, course_id: str) -> list:
    """Lấy danh sách lessons của một course"""
    try:
        url = f"{BASE_URL}/stories/{course_id}"
        await page.goto(url, wait_until="domcontentloaded", timeout=30000)
        await asyncio.sleep(2)
        
        props = await get_page_props(page)
        course = props.get("props", {}).get("course", {})
        lessons = course.get("lessons", [])
        
        return lessons
    
    except Exception as e:
        print(f"❌ Lỗi: {e}")
        return []


def save_cache(data: dict):
    """Lưu cache cấu trúc courses"""
    with open(CACHE_FILE, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)
    print(f"💾 Đã lưu cache vào {CACHE_FILE}")


def load_cache() -> dict:
    """Đọc cache cấu trúc courses"""
    if CACHE_FILE.exists():
        try:
            with open(CACHE_FILE, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            pass
    return {}


# ── Menu functions ────────────────────────────────────────────────────────────

def print_header(title: str):
    """In header đẹp"""
    print("\n" + "=" * 70)
    print(f"  {title}")
    print("=" * 70)


def get_user_choice(prompt: str, max_val: int, allow_range: bool = False) -> any:
    """
    Nhận input từ user với validation
    allow_range: cho phép nhập dạng "1-5" hoặc "all"
    """
    while True:
        try:
            choice = input(f"\n{prompt}: ").strip().lower()
            
            if allow_range:
                if choice == "all":
                    return "all"
                if "-" in choice:
                    parts = choice.split("-")
                    if len(parts) == 2:
                        start = int(parts[0])
                        end = int(parts[1])
                        if 1 <= start <= end <= max_val:
                            return (start, end)
                        else:
                            print(f"❌ Phạm vi không hợp lệ! Nhập từ 1-{max_val}")
                            continue
            
            num = int(choice)
            if 1 <= num <= max_val:
                return num
            else:
                print(f"❌ Vui lòng nhập số từ 1 đến {max_val}")
        
        except ValueError:
            if allow_range:
                print(f"❌ Nhập không hợp lệ! Nhập số (1-{max_val}), phạm vi (1-5), hoặc 'all'")
            else:
                print(f"❌ Vui lòng nhập số từ 1 đến {max_val}")
        except KeyboardInterrupt:
            print("\n\n👋 Đã hủy!")
            exit(0)


def display_courses(courses: list) -> dict:
    """Hiển thị danh sách courses và cho phép chọn"""
    # Group courses by level (L1, L2, L3, L4, L5)
    levels = {}
    for course in courses:
        slug = course.get("slug", "")
        # Extract level from slug (e.g., "phonics-l3" -> "L3")
        level = "Unknown"
        if "-l1" in slug:
            level = "L1"
        elif "-l2" in slug:
            level = "L2"
        elif "-l3" in slug:
            level = "L3"
        elif "-l4" in slug:
            level = "L4"
        elif "-l5" in slug:
            level = "L5"
        
        if level not in levels:
            levels[level] = []
        levels[level].append(course)
    
    # Sort levels
    sorted_levels = sorted(levels.keys(), key=lambda x: (x != "Unknown", x))
    
    # Build maps
    idx = 1
    course_map = {}
    level_map = {}
    
    for level in sorted_levels:
        items = levels[level]
        level_courses = []
        for course in items:
            course_map[idx] = course
            level_courses.append(idx)
            idx += 1
        level_map[level] = level_courses
    
    return course_map, level_map


def display_levels(level_map: dict) -> str:
    """Hiển thị danh sách levels và cho phép chọn"""
    print_header("🎯 CHỌN LEVEL")
    
    sorted_levels = sorted(level_map.keys(), key=lambda x: (x == "Unknown", x))
    
    for i, level in enumerate(sorted_levels, 1):
        count = len(level_map[level])
        print(f"  {i}. Level {level} ({count} stories)")
    
    return sorted_levels


def display_stories_in_level(level: str, level_map: dict, course_map: dict) -> dict:
    """Hiển thị danh sách stories trong một level"""
    print_header(f"📚 STORIES - LEVEL {level}")
    
    story_indices = level_map[level]
    story_map = {}
    
    for i, course_idx in enumerate(story_indices, 1):
        course = course_map[course_idx]
        name = course.get("name", "Unknown")
        lesson_count = len(course.get("lessons", []))
        print(f"  {i:2d}. {name} ({lesson_count} lessons)")
        story_map[i] = course
    
    return story_map


def display_lessons(course_name: str, lessons: list) -> dict:
    """Hiển thị danh sách lessons"""
    print_header(f"📝 LESSONS - {course_name}")
    print(f"Tổng số: {len(lessons)} lessons\n")
    
    lesson_map = {}
    for idx, lesson in enumerate(lessons, 1):
        name = lesson.get("name", "Unknown")
        print(f"  {idx:3d}. {name}")
        lesson_map[idx] = lesson
    
    return lesson_map


async def interactive_menu():
    """Menu tương tác chính"""
    print_header("🎯 LITTLECAT AUTOMATION - INTERACTIVE MENU")
    
    # Kiểm tra cache
    cache = load_cache()
    use_cache = False
    
    if cache and cache.get("courses"):
        print(f"\n💾 Tìm thấy cache với {len(cache['courses'])} courses")
        choice = input("Sử dụng cache? (y/n, mặc định y): ").strip().lower()
        use_cache = choice != "n"
    
    async with async_playwright() as pw:
        ctx = await pw.chromium.launch_persistent_context(
            user_data_dir=EDGE_PROFILE,
            executable_path=EDGE_EXE,
            channel="msedge",
            headless=False,
            args=[
                "--profile-directory=Default",
                "--no-first-run",
                "--no-default-browser-check",
            ],
            viewport={"width": 1400, "height": 900},
        )
        page = ctx.pages[0] if ctx.pages else await ctx.new_page()
        
        try:
            # Bước 1: Lấy/hiển thị courses
            if use_cache:
                courses = cache["courses"]
            else:
                courses = await fetch_all_courses(page)
                if not courses:
                    print("❌ Không thể tải courses!")
                    return None
                cache["courses"] = courses
                save_cache(cache)
            
            course_map, level_map = display_courses(courses)
            
            if not course_map:
                print("❌ Không có courses nào!")
                return None
            
            # Bước 2: Chọn Level
            sorted_levels = display_levels(level_map)
            
            level_choice = get_user_choice(
                f"Chọn level (1-{len(sorted_levels)})", 
                len(sorted_levels)
            )
            selected_level = sorted_levels[level_choice - 1]
            
            print(f"\n✅ Đã chọn: Level {selected_level}")
            
            # Bước 3: Hiển thị stories trong level và chọn story
            story_map = display_stories_in_level(selected_level, level_map, course_map)
            
            if not story_map:
                print("❌ Không có stories nào trong level này!")
                return None
            
            story_choice = get_user_choice(
                f"Chọn story (1-{len(story_map)})", 
                len(story_map)
            )
            selected_course = story_map[story_choice]
            course_slug = selected_course["slug"]
            course_name = selected_course["name"]
            
            print(f"\n✅ Đã chọn: {course_name}")
            
            # Bước 4: Lấy lessons của story
            print(f"\n🔍 Đang tải lessons...")
            
            # Kiểm tra cache lessons
            cache_key = f"lessons_{course_slug}"
            if use_cache and cache.get(cache_key):
                lessons = cache[cache_key]
                print(f"💾 Cache: {len(lessons)} lessons")
            else:
                lessons = await fetch_course_lessons(page, course_slug)
                if not lessons:
                    print("❌ Không tìm thấy lessons!")
                    return None
                cache[cache_key] = lessons
                save_cache(cache)
            
            lesson_map = display_lessons(course_name, lessons)
            
            if not lesson_map:
                print("❌ Không có lessons nào!")
                return None
            
            # Bước 5: Chọn lesson(s)
            print("\n" + "=" * 70)
            print("📌 CHỌN LESSONS ĐỂ XỬ LÝ:")
            print("  - Nhập số (vd: 5) để chọn 1 lesson")
            print("  - Nhập phạm vi (vd: 1-10) để chọn nhiều lessons")
            print("  - Nhập 'all' để chọn tất cả")
            print("=" * 70)
            
            choice = get_user_choice(
                f"Lựa chọn của bạn (1-{len(lesson_map)}, 1-10, hoặc all)",
                len(lesson_map),
                allow_range=True
            )
            
            # Xác định danh sách lessons cần xử lý
            selected_lessons = []
            
            if choice == "all":
                selected_lessons = list(lesson_map.values())
                print(f"\n✅ Đã chọn TẤT CẢ {len(selected_lessons)} lessons")
            
            elif isinstance(choice, tuple):
                start, end = choice
                for i in range(start, end + 1):
                    selected_lessons.append(lesson_map[i])
                print(f"\n✅ Đã chọn lessons {start}-{end} ({len(selected_lessons)} lessons)")
            
            else:
                selected_lessons = [lesson_map[choice]]
                print(f"\n✅ Đã chọn lesson {choice}: {selected_lessons[0]['name']}")
            
            # Tạo lesson URLs
            lesson_urls = []
            for lesson in selected_lessons:
                url = f"{BASE_URL}/stories/{course_slug}/{lesson['id']}"
                lesson_urls.append({
                    "url": url,
                    "name": lesson["name"],
                    "id": lesson["id"]
                })
            
            # Đoạn code nhập thời gian step 1 đã bị loại bỏ vì thuật toán mới tự động bắt chuẩn thời gian.
            
            # Hiển thị tóm tắt
            print_header("📋 TÓM TẮT")
            print(f"Level: {selected_level}")
            print(f"Story: {course_name}")
            print(f"Lessons: {len(lesson_urls)}")
            
            # Xác nhận
            print("\n" + "=" * 70)
            confirm = input("Bắt đầu xử lý? (y/n): ").strip().lower()
            
            if confirm != "y":
                print("\n❌ Đã hủy!")
                await ctx.close()
                return None
            
            # Tạo kết quả
            result = {
                "level": selected_level,
                "course": selected_course,
                "lessons": lesson_urls
            }
            
            # Lưu config TRƯỚC KHI đóng browser
            config = {
                "level": result["level"],
                "course_name": result["course"]["name"],
                "course_slug": result["course"]["slug"],
                "lesson_urls": result["lessons"]
            }
            
            config_file = WORK_DIR / "selected_config.json"
            with open(config_file, "w", encoding="utf-8") as f:
                json.dump(config, f, indent=2, ensure_ascii=False)
            
            print(f"\n💾 Đã lưu config vào: {config_file}")
            
            await ctx.close()
            return result
        
        except KeyboardInterrupt:
            print("\n\n👋 Đã hủy!")
            await ctx.close()
            return None
        
        except Exception as e:
            print(f"\n❌ Lỗi: {e}")
            import traceback
            traceback.print_exc()
            await ctx.close()
            return None


# ── Main ──────────────────────────────────────────────────────────────────────

async def main():
    """Entry point"""
    result = await interactive_menu()
    
    if result:
        print_header("✅ HOÀN TẤT CHỌN LESSONS")
        print(f"Level: {result['level']}")
        print(f"Story: {result['course']['name']}")
        print(f"Số lessons: {len(result['lessons'])}")
        print("\n🚀 Config đã được lưu!")
        print("   Bây giờ sẽ bắt đầu xử lý các lessons...")
    
    else:
        print("\n❌ Không có gì để xử lý!")


if __name__ == "__main__":
    asyncio.run(main())
