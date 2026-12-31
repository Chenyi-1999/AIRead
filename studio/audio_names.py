"""Readable audio labels for downloads and desktop chapter copies."""
import re

try:
    from .library import chapter_number
except ImportError:
    from library import chapter_number


def _name(text, fallback, limit):
    clean = re.sub(r'[<>:"/\\|?*\x00-\x1f\u202a-\u202e\u2066-\u2069]+', ' ', str(text or ''))
    clean = ' '.join(clean.split()).strip(' .')[:limit].rstrip(' .') or fallback
    if re.match(r'^(CON|AUX|NUL|PRN|COM[1-9¹²³]|LPT[1-9¹²³])(\.|$)', clean, re.I):
        clean = '_' + clean
    return clean


def audio_names(job):
    """Return a book folder and a safe MP3 filename, without internal IDs."""
    snapshot = job.get("snapshot") or {}
    title = str(snapshot.get("title") or "").strip()
    chapter = str(job.get("chapter") or snapshot.get("chapter") or "").strip()
    # Script packs often use “书名 · 第十章 章名” or a range as the book title.
    parts = re.split(r"\s+·\s+", title)
    if len(parts) > 1 and (parts[1] == chapter or re.match(r"第[\d一二三四五六七八九零〇十百千万两–—~\-至 ]+[回章节]", parts[1])):
        title = " · ".join([parts[0], *parts[2:]])
    # Keep edition labels, without repeating a whole book's chapter range.
    title = re.sub(r"（第\d+[\-—–至~]\d+章）$", "", title)
    book = _name(title, "未命名作品", 48)
    if chapter.startswith(title + " · "):
        chapter = chapter[len(title) + 3:]
    number = chapter_number("", chapter)
    if number is not None:
        chapter = re.sub(r"第\s*[\d零〇一二两三四五六七八九十百千万]+\s*([章回节])[\s:：、]*",
                         lambda match: f"第{number:03d}{match[1]} ", chapter, count=1)
    stem = book
    if chapter and chapter != title:
        stem += " - " + _name(chapter, "未命名章节", 64)
    if job.get("kind") == "line":
        line_id = job.get("lineId")
        for n, line in enumerate(snapshot.get("lines", []), 1):
            if line.get("id") == line_id:
                role = next((r.get("name") for r in snapshot.get("roles", []) if r.get("id") == line.get("role")), "")
                stem += f" - 第{n:03d}句 " + _name(role, "台词", 18)
                break
        else:
            stem += " - 单句试听"
        if job.get("model"):
            label = {"qwen3": "Qwen3-TTS", "indextts25": "IndexTTS2.5", "indextts2": "IndexTTS2",
                     "cosyvoice3": "CosyVoice3", "voxcpm1": "VoxCPM"}.get(job["model"], job["model"])
            stem += " - " + _name(label, "试听", 20)
    return book, stem + ".mp3"
