"""Read plain text or EPUB spine content without extracting archives to disk."""
import io
import posixpath
import re
import zipfile
from html.parser import HTMLParser
from pathlib import PurePosixPath
from urllib.parse import unquote, urlsplit
from xml.etree import ElementTree


MAX_PAYLOAD = 32 * 1024 * 1024
MAX_EXPANDED = 64 * 1024 * 1024
MAX_TEXT = 10_000_000
HEADING = re.compile(
    r"^(?:第[零〇一二三四五六七八九十百千万两\d]{1,12}[章回卷节部]"
    r"(?:\s*[:：·、.．-]?\s*[^。！？]{0,50})?|chapter\s+\d+\b.{0,55})$", re.I
)


def split_text(text, fallback):
    chapters = []
    name, body = fallback, []
    def flush():
        content = "\n".join(body).strip()
        if content:
            chapters.append({"name": name, "text": content})
        body.clear()
    for raw in text.splitlines():
        line = raw.strip().strip("\ufeff")
        if not line:
            continue
        if len(line) <= 72 and HEADING.fullmatch(line):
            flush()
            name = line
        else:
            body.append(line)
    flush()
    return chapters


class Prose(HTMLParser):
    BLOCKS = {"p", "div", "section", "h1", "h2", "h3", "h4", "br", "li", "blockquote", "article"}
    SKIP = {"head", "style", "script", "nav", "svg", "rt"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts = []
        self.heading = []
        self.in_heading = False
        self.heading_seen = False
        self.hidden = 0

    def handle_starttag(self, tag, attrs):
        tag = tag.split(":")[-1]
        if tag in self.SKIP:
            self.hidden += 1
        if self.hidden:
            return
        if tag in self.BLOCKS:
            self.parts.append("\n")
        if tag in ("h1", "h2", "h3") and not self.heading_seen:
            self.in_heading = True

    def handle_endtag(self, tag):
        tag = tag.split(":")[-1]
        if tag in self.SKIP:
            self.hidden = max(0, self.hidden - 1)
            return
        if self.hidden:
            return
        if self.in_heading and tag in ("h1", "h2", "h3"):
            self.heading_seen = True
            self.in_heading = False
        if tag in self.BLOCKS:
            self.parts.append("\n")

    def handle_data(self, data):
        if not self.hidden:
            self.parts.append(data)
            if self.in_heading:
                self.heading.append(data)


def decode(raw):
    encodings = ["utf-8-sig", "gb18030"]
    if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        encodings = ["utf-16"]
    for encoding in encodings:
        try:
            s = raw.decode(encoding)
            if "\x00" not in s:
                return s
        except UnicodeError:
            pass
    raise ValueError("无法识别文本编码，请用 UTF-8、GB18030 或带 BOM 的 UTF-16 保存。")


def epub(data, fallback):
    def xml(raw):
        if re.search(br"<!\s*(?:doctype|entity)", raw, re.I):
            raise ValueError("电子书目录包含不支持的 XML 声明。")
        return ElementTree.fromstring(raw)
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            entries = z.infolist()
            if len(entries) > 10000 or sum(x.file_size for x in entries) > MAX_EXPANDED:
                raise ValueError("电子书解压内容超出限制。")
            tree = xml(z.read("META-INF/container.xml"))
            opf = next(x.attrib["full-path"] for x in tree.iter() if x.tag.split("}")[-1] == "rootfile")
            package = xml(z.read(opf))
            title = next((x.text.strip() for x in package.iter() if x.tag.split("}")[-1] == "title" and x.text and x.text.strip()), fallback)
            manifest = {x.get("id"): x for x in package.findall(".//{*}manifest/{*}item")}
            chapters = []
            total_text = 0
            for index, ref in enumerate(package.findall(".//{*}spine/{*}itemref"), 1):
                item = manifest.get(ref.get("idref"))
                if item is None or ref.get("linear") == "no" or item.get("media-type") not in ("application/xhtml+xml", "text/html"):
                    continue
                location = urlsplit(item.attrib["href"])
                if location.scheme or location.netloc:
                    continue
                path = posixpath.normpath(posixpath.join(posixpath.dirname(opf), unquote(location.path)))
                parser = Prose()
                parser.feed(decode(z.read(path)))
                parser.close()
                title_line = "".join(parser.heading).strip()
                lines = [s.strip() for s in "".join(parser.parts).splitlines() if s.strip()]
                if lines and lines[0] == title_line:
                    lines.pop(0)
                text = "\n".join(lines)
                total_text += len(text)
                if total_text > MAX_TEXT:
                    raise ValueError("电子书正文超过 1000 万字。")
                chapters.extend(split_text(text, title_line[:100] or f"第 {index} 节"))
            return title, chapters
    except (zipfile.BadZipFile, ElementTree.ParseError, KeyError, RuntimeError, StopIteration, OSError, NotImplementedError) as e:
        raise ValueError("无法读取 EPUB 目录或正文。请检查文件是否完整、是否带有加密保护。") from e


def parse_book(data, filename):
    if not data or len(data) > MAX_PAYLOAD:
        raise ValueError("请选择一个有效文件，大小上限为 32 MiB。")
    path = PurePosixPath(filename.replace("\\", "/"))
    title = path.stem[:140] or "未命名书稿"
    if path.suffix.lower() == ".txt":
        s = decode(data)
        if len(s) > MAX_TEXT:
            raise ValueError("文本超过 1000 万字。")
        chapters = split_text(s, "正文")
    elif path.suffix.lower() == ".epub":
        title, chapters = epub(data, title)
    else:
        raise ValueError("支持 TXT 和 EPUB 文件。")
    if not chapters:
        raise ValueError("文件中没有可朗读的正文。")
    return {"title": title[:140], "chapters": chapters}
