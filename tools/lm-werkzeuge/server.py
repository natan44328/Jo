"""Local tool server for LM Studio (stdio, no network port). Self-check: python server.py --test"""
import base64, ctypes, difflib, functools, html, json, os, re, shutil, subprocess, sys, tempfile, threading, time, winreg, zipfile
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
if sys.argv[1:2] == ["--tool"]:  # the plan mode calls tools one by one: without mcp each call is two seconds faster
    ToolError, mcp = type("ToolError", (Exception,), {}), None
else:
    from mcp.server.mcpserver import MCPServer
    from mcp.server.mcpserver.exceptions import ToolError
    mcp = MCPServer("pc")

HOME = Path.home()


def _environment():
    """The variables of every program the user starts. LM Studio hands over only 14, without the rest the Briefscanner stops and Windows finds no commands."""
    token, block, env = ctypes.c_void_p(), ctypes.c_void_p(), {}
    user = ctypes.WinDLL("userenv")
    ctypes.WinDLL("advapi32").OpenProcessToken(ctypes.c_void_p(-1), 0xA, ctypes.byref(token))
    if user.CreateEnvironmentBlock(ctypes.byref(block), token, False):
        at = block.value
        while line := ctypes.wstring_at(at):
            name, _, value = line.partition("=")
            env[name] = value
            at += 2 * len(line) + 2
        user.DestroyEnvironmentBlock(block)
    ctypes.WinDLL("kernel32").CloseHandle(token)
    return {k: v for k, v in env.items() if k}


for _k, _v in _environment().items():
    os.environ.setdefault(_k, _v)
# Not the Documents folder: that one is synced to OneDrive.
BASE = HOME / "LM-Dateien"
SOFFICE = r"C:\Program Files\LibreOffice\program\soffice.com"
MAX = 3000  # shortcut: cut long output so it fits the small model context, raise with a bigger context
WRITER = {".odt": "odt:writer8", ".docx": "docx:MS Word 2007 XML", ".pdf": "pdf:writer_pdf_Export"}
CALC = {".ods": "ods:calc8", ".xlsx": "xlsx:Calc MS Excel 2007 XML"}
READ = {".odt": "txt:Text (encoded):UTF8", ".docx": "txt:Text (encoded):UTF8",
        ".ods": "csv:Text - txt - csv (StarCalc):44,34,76,1", ".xlsx": "csv:Text - txt - csv (StarCalc):44,34,76,1"}
IMAGES = {".png", ".jpg", ".jpeg", ".bmp", ".gif", ".webp", ".tif", ".tiff"}
PHOTOS = IMAGES | {".heic", ".heif"}  # of an iPhone, can only be read
TEXT = {".txt", ".md", ".py", ".js", ".css", ".json", ".xml", ".log", ".ini", ".bat", ".ps1"}
# The PDF tool has its own Python with its own packages.
PDF = Path(__file__).parent / "pdf-werkzeug" / "pdf.py"
PDF_PYTHON = str(PDF.parent / "umgebung" / "Scripts" / "python.exe")
PC = Path(__file__).resolve().parent / "pc.ps1"
DENIED = re.compile(r"verweigert|denied|erhöhte|elevat|als Administrator|Administratorrecht|unzureichend|Systemfehler 5\b", re.I)


def _shell_folder(name):
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                        r"Software\Microsoft\Windows\CurrentVersion\Explorer\User Shell Folders") as k:
        return os.path.expandvars(winreg.QueryValueEx(k, name)[0])


# OneDrive moves these folders, so the path a model guesses (C:\Users\x\Desktop) does not exist.
REAL = {"desktop": _shell_folder("Desktop"), "documents": _shell_folder("Personal"),
        "dokumente": _shell_folder("Personal"), "pictures": _shell_folder("My Pictures"),
        "bilder": _shell_folder("My Pictures"), "lm-dateien": str(BASE)}
BRIEF = Path(REAL["documents"], "Briefscanner", "Briefscanner.exe")  # the user's own program
BRIEF_TIME = 120  # seconds for a page. How long LM Studio waits for a tool stands in its mcp.json, and the other way must still fit in
GUESSED = re.compile(r"(?:" + re.escape(str(HOME)).replace(r"\\", r"[\\/]+") +
                     r"|~|%USERPROFILE%|\$env:USERPROFILE|\$HOME)[\\/]+(" + "|".join(REAL) +
                     r")(?=[\\/\"'\s;),|}]|$)", re.I)


def _real(text):
    return GUESSED.sub(lambda m: REAL[m.group(1).lower()], text)


def _path(p):
    p = re.sub(r"^(" + "|".join(REAL) + r")(?=[\\/]|$)", lambda m: REAL[m.group(1).lower()], p.strip(), flags=re.I)
    p = Path(os.path.expandvars(_real(p))).expanduser()
    return p if p.is_absolute() else BASE / p


def _cut(s):
    return s if len(s) <= MAX else s[:MAX] + f"\n[gekürzt, insgesamt {len(s)} Zeichen]"


def _target(path, overwrite):
    p = _path(path)
    if p.exists() and not overwrite:
        raise ValueError(f"{p} existiert schon. Frage den Nutzer, erst dann overwrite=true.")
    if p.is_file():  # the model may set overwrite on its own: keep the old version
        n = 1
        while (old := p.with_name(f"{p.stem} (alt {n}){p.suffix}")).exists():
            n += 1
        p.rename(old)
    p.parent.mkdir(parents=True, exist_ok=True)
    return p


_failed = set()


def tool(fn, to=None, **options):
    """MCP 2.x hides exception texts from the model; pass the reason on and stop identical retries. to: another server that uses these tools."""
    @functools.wraps(fn)
    def inner(*a, **k):
        call = (fn.__name__, repr(a), repr(sorted(k.items())))
        try:
            r = fn(*a, **k)
        except ToolError:  # a tool used by another one, the reason is already in it
            raise
        except Exception as e:
            again = call in _failed
            _failed.add(call)
            hint = " STOPP: derselbe Versuch ist schon gescheitert. Nicht wiederholen, frage den Nutzer." if again else ""
            raise ToolError(_cut(f"{type(e).__name__}: {e}") + hint) from e
        _failed.discard(call)
        return r
    return (to or mcp).tool(**options)(inner) if mcp else inner


OFFICE_TIME = 180


def _convert(src, infilter, out, ext, workdir):
    # Own profile, so it also works while the user has LibreOffice open.
    profile, ready = Path(workdir, "profile"), PDF.parent / "profil"
    if ready.is_dir() and not profile.exists():  # making a new one takes 3 seconds more
        shutil.copytree(ready, profile)
    cmd = [SOFFICE, f"-env:UserInstallation={profile.as_uri()}", "--headless"]
    cmd += [f"--infilter={infilter}"] if infilter else []
    try:
        r = subprocess.run(cmd + ["--convert-to", out, "--outdir", str(Path(workdir, "out")), str(src)],
                           capture_output=True, text=True, errors="replace", timeout=OFFICE_TIME, stdin=subprocess.DEVNULL)
    except subprocess.TimeoutExpired:
        raise RuntimeError("LibreOffice ist nicht rechtzeitig fertig geworden, der PC ist gerade sehr beschäftigt. Bitte gleich noch einmal versuchen.") from None
    made = Path(workdir, "out", src.stem + ext)
    if not made.exists():  # soffice exits 0 even when the conversion fails
        raise RuntimeError("LibreOffice-Fehler: " + _cut(r.stderr + r.stdout))
    return made


@tool
def write_file(path: str, content: str, overwrite: bool = False) -> str:
    """Create a text or code file. Desktop/x and Documents/x work; other relative paths go to LM-Dateien."""
    if _path(path).suffix.lower() in set(WRITER) | set(CALC) | {".odg", ".pptx", ".odp"}:
        raise ValueError("Das ist ein Dokument, kein Text: nimm create_document oder scan_document.")
    p = _target(path, overwrite)
    p.write_text(content, encoding="utf-8")
    return f"Gespeichert: {p}"


def _pdf(do, **job):
    r = subprocess.run([PDF_PYTHON, str(PDF), "-"], input=json.dumps({"do": do, **job}).encode(), capture_output=True, timeout=600)
    out = r.stdout.decode("utf-8", "replace").strip().replace("\r\n", "\n")
    if r.returncode:
        raise ValueError(out.removeprefix("FEHLER: ") or r.stderr.decode("utf-8", "replace")[-300:])
    return out


def _ticked(path):
    """What is ticked in an .odt form ("angekreuzt") and its text without the other answers, {} when that is not clear."""
    try:
        r = json.loads(_pdf("angekreuzt", src=str(path)))
    except (ValueError, OSError, subprocess.TimeoutExpired):  # the letter itself can still be read
        return {}
    return r if r["angekreuzt"] is not None else {}


def _boxes(path):
    with zipfile.ZipFile(path) as z:
        return any(b"<draw:text-box" in z.read(n) or b"<w:txbxContent" in z.read(n) for n in ("content.xml", "word/document.xml") if n in z.namelist())


@tool
def read_file(path: str) -> str:
    """Read a text file or a document (.odt .docx .ods .xlsx .pdf)."""
    p = _path(path)
    if p.suffix.lower() == ".pdf":
        return _cut(_pdf("text", src=str(p)))
    out = READ.get(p.suffix.lower())
    if not out:
        return _cut(p.read_text(encoding="utf-8", errors="replace"))
    with tempfile.TemporaryDirectory() as t:
        src = Path(t, "in" + p.suffix.lower())
        shutil.copyfile(p, src)
        if src.suffix in WRITER and _boxes(src):  # the text export leaves out every text box
            return _cut(_pdf("text", src=str(_convert(src, None, WRITER[".pdf"], ".pdf", t))))
        return _cut(_convert(src, None, out, "." + out[:3], t).read_text(encoding="utf-8-sig", errors="replace"))


@tool
def list_dir(path: str = ".") -> str:
    """List a folder."""
    items = sorted(_path(path).iterdir(), key=lambda x: x.name.lower())
    return _cut("\n".join(i.name + ("/" if i.is_dir() else "") for i in items) or "(leer)")


WEB_UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
WEB_MAX = 5_000_000  # a page is read up to here
WEB_DL_MAX = 500_000_000  # a download stops here


@functools.lru_cache(maxsize=1)
def _ssl_context():
    import ssl
    try:  # uses the Windows certificate store like a browser, finds missing intermediates
        import truststore
        return truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    except Exception:
        try:
            import certifi
            return ssl.create_default_context(cafile=certifi.where())
        except Exception:
            return ssl.create_default_context()


def _web_open(url, timeout=30):
    import urllib.request
    if not re.match(r"https?://", url.strip(), re.I):
        raise ValueError("Nur Adressen, die mit http:// oder https:// beginnen.")
    req = urllib.request.Request(url.strip(), headers={"User-Agent": WEB_UA, "Accept-Language": "de,en;q=0.8"})
    return urllib.request.urlopen(req, timeout=timeout, context=_ssl_context())


def _html_to_text(data, charset="utf-8"):
    s = data.decode(charset, "replace") if isinstance(data, bytes) else data
    s = re.sub(r"(?is)<(script|style|noscript|template|head)\b[^>]*>.*?</\1>", " ", s)
    s = re.sub(r"(?is)<br\s*/?>", "\n", s)
    s = re.sub(r"(?is)</(p|div|li|tr|h[1-6]|section|article)>", "\n", s)
    s = re.sub(r"(?s)<[^>]+>", " ", s)
    s = html.unescape(s)
    s = re.sub(r"[ \t\u00a0]+", " ", s)
    return re.sub(r"\n[ \t]*\n[ \t]*\n+", "\n\n", s).strip()


@tool
def web_search(query: str, count: int = 5) -> str:
    """Search the web and return the top results with title and address. Follow one with web_read. No anonymizing."""
    import urllib.parse
    with _web_open("https://html.duckduckgo.com/html/?q=" + urllib.parse.quote(query)) as r:
        page = r.read(WEB_MAX).decode("utf-8", "replace")
    out, seen = [], set()
    for m in re.finditer(r'<a[^>]+class="result__a"[^>]+href="([^"]+)"[^>]*>(.*?)</a>', page, re.S):
        link = m.group(1)
        if "uddg=" in link:
            link = urllib.parse.unquote(re.sub(r".*[?&]uddg=([^&]*).*", r"\1", link))
        if link in seen:
            continue
        seen.add(link)
        out.append(f"{len(out) + 1}. {_html_to_text(m.group(2))}\n   {link}")
        if len(out) >= max(1, min(count, 10)):
            break
    return "\n".join(out) or "Keine Treffer. Andere Stichwörter versuchen."


@tool
def web_read(url: str) -> str:
    """Read a web page as plain text. Find the address with web_search or get it from the user."""
    with _web_open(url) as r:
        ctype, charset = r.headers.get_content_type(), r.headers.get_content_charset() or "utf-8"
        data = r.read(WEB_MAX)
    if "html" in ctype or "xml" in ctype:
        return _cut(_html_to_text(data, charset))
    if ctype.startswith("text") or "json" in ctype:
        return _cut(data.decode(charset, "replace"))
    raise ValueError(f"Das ist kein lesbarer Text ({ctype}). Zum Speichern nimm web_download.")


@tool
def web_download(url: str, path: str = "", overwrite: bool = False) -> str:
    """Download a file from the web. Without path it goes to LM-Dateien. No anonymizing."""
    import urllib.parse
    name = os.path.basename(urllib.parse.urlparse(url).path) or "download"
    p = _target(path or name, overwrite)
    total = 0
    try:
        with _web_open(url, timeout=60) as r, open(p, "wb") as f:
            while chunk := r.read(262144):
                total += len(chunk)
                if total > WEB_DL_MAX:
                    raise ValueError("Die Datei ist größer als 500 MB, abgebrochen.")
                f.write(chunk)
    except BaseException:
        p.unlink(missing_ok=True)
        raise
    return f"Heruntergeladen ({total // 1024} KB): {p}"


@tool
def move_file(source: str, target: str, copy: bool = False, overwrite: bool = False) -> str:
    """Move, rename or copy a file or folder. Target may be a folder like Desktop."""
    s, d = _path(source), _path(target)
    if not s.exists():
        raise FileNotFoundError(f"{s} gibt es nicht.")
    if d.is_dir():
        d = d / s.name
    elif target.rstrip().endswith(("/", "\\")):
        raise FileNotFoundError(f"Den Ordner {d} gibt es nicht.")
    if not d.parent.is_dir():
        raise FileNotFoundError(f"Den Ordner {d.parent} gibt es nicht.")
    if d.exists():
        if not overwrite:
            raise ValueError(f"{d} existiert schon. Frage den Nutzer, erst dann overwrite=true.")
        if s.is_dir() or d.is_dir():
            raise ValueError("Ordner werden nicht überschrieben.")
    if copy:
        (shutil.copytree if s.is_dir() else shutil.copy2)(s, d)
    elif overwrite and not s.is_dir():
        shutil.copy2(s, d)
        s.unlink()
    else:
        shutil.move(s, d)
    return f"Fertig, liegt jetzt hier: {d}"


@tool
def pdf_info(path: str) -> str:
    """Pages, fonts and form fields of a PDF."""
    return _pdf("info", src=str(_path(path)))


@tool
def pdf_replace_text(source: str, target: str, old: str, new: str) -> str:
    """Change text in a PDF and keep its font. target is a new file. Tell the user every line with ERSETZT or WARNUNG."""
    return _pdf("ersetzen", src=str(_path(source)), dst=str(_path(target)), old=old, new=new)


@tool
def pdf_pages(source: str, target: str, keep: str = "alle", without: str = "", rotate: int = 0) -> str:
    """Keep, delete or turn pages of a PDF, e.g. keep="1-3,5" or without="2" or rotate=90."""
    return _pdf("seiten", src=str(_path(source)), dst=str(_path(target)), keep=keep, without=without, rotate=rotate)


@tool
def pdf_merge(sources: list[str], target: str) -> str:
    """Join PDFs in this order."""
    return _pdf("verbinden", sources=[str(_path(s)) for s in sources], dst=str(_path(target)))


@tool
def pdf_fill_form(source: str, target: str, values: dict[str, str]) -> str:
    """Fill the form fields of a PDF. The names of the fields come from pdf_info."""
    return _pdf("formular", src=str(_path(source)), dst=str(_path(target)), values=values)


@tool
def create_document(path: str, content: str, overwrite: bool = False) -> str:
    """Create a LibreOffice document. .odt .docx .pdf: content is HTML or text. .ods .xlsx: content is CSV."""
    p = _target(path, overwrite)
    ext = p.suffix.lower()
    with tempfile.TemporaryDirectory() as t:
        if ext in WRITER:
            src, infilter, out = Path(t, "in.html"), "HTML (StarWriter)", WRITER[ext]
            if not re.search(r"<\w+[^>]*>", content):
                content = "".join(f"<p>{html.escape(line)}</p>" for line in content.splitlines())
            if "<html" not in content.lower():
                content = f"<html><body>{content}</body></html>"
            if "charset" not in content.lower():  # otherwise LibreOffice breaks umlauts
                content = re.sub(r"(<html[^>]*>)", r'\1<head><meta charset="utf-8"></head>', content, count=1, flags=re.I)
        elif ext in CALC:
            first = (content.splitlines() or [""])[0]
            sep = 59 if first.count(";") > first.count(",") else 44
            src, infilter, out = Path(t, "in.csv"), f"CSV:{sep},34,76,1", CALC[ext]
        else:
            raise ValueError("Erlaubt: .odt .docx .pdf .ods .xlsx")
        src.write_text(content, encoding="utf-8")
        shutil.copyfile(_convert(src, infilter, out, ext, t), p)
    return f"Gespeichert: {p}"


@tool
def convert_file(source: str, target: str, overwrite: bool = False) -> str:
    """Convert a file, e.g. to PDF. Target is a file name like x.pdf. Works for documents, tables, slides, text, images (to odt/docx/odg/pdf), PDF to docx/odt/txt."""
    s = _path(source)
    if not s.is_file():
        raise FileNotFoundError(f"{s} gibt es nicht.")
    d = _path(target)
    if d.is_dir() or not d.suffix:
        raise ValueError("target muss ein Dateiname mit Endung sein, z. B. Desktop/x.pdf")
    if Path(target.strip()).name == target.strip():  # bare name: next to the source
        d = s.parent / d.name
    d = _target(str(d), overwrite)
    a, b = s.suffix.lower(), d.suffix.lower()
    if d.exists() and s.samefile(d):
        raise ValueError("Quelle und Ziel sind dieselbe Datei.")
    if a in PHOTOS:
        import scan
        from PIL import Image
        if b not in IMAGES | {".pdf", ".odt", ".docx", ".odg"}:
            raise ValueError("Bilder gehen nur zu .odt .docx .odg .pdf oder in ein anderes Bildformat.")
        with scan.picture(s) as im:
            if b not in {".png", ".gif", ".webp", ".tif", ".tiff"}:  # put transparency on white
                im = im.convert("RGBA")
                im = Image.alpha_composite(Image.new("RGBA", im.size, "white"), im).convert("RGB")
            if b in IMAGES | {".pdf"}:
                im.save(d)
            else:
                with tempfile.TemporaryDirectory() as t:
                    pic = Path(t, "in.png")
                    im.save(pic)
                    infilter = None
                    if b != ".odg":
                        f = min(1, 600 / im.width, 850 / im.height)  # fits on an A4 page with margins
                        data = base64.b64encode(pic.read_bytes()).decode()
                        pic, infilter = Path(t, "in.html"), "HTML (StarWriter)"
                        pic.write_text(f'<html><body><img src="data:image/png;base64,{data}" width="{max(1, round(im.width * f))}" '
                                       f'height="{max(1, round(im.height * f))}"></body></html>', encoding="utf-8")
                    out = WRITER[b] if infilter else "odg"
                    shutil.copyfile(_convert(pic, infilter, out, b, t), d)
    elif a == ".pdf" and b in {".docx", ".odt"}:
        with tempfile.TemporaryDirectory() as t:
            out = Path(t, "x" + b)
            told = _pdf("word" if b == ".docx" else "odt", src=str(s), dst=str(out))
            shutil.copyfile(out, d)
        return "\n".join([f"Umgewandelt: {d}", *told.split("\n")[1:]])
    elif a == ".pdf" and b == ".txt":
        from pypdf import PdfReader
        text = "\n".join(p.extract_text() or "" for p in PdfReader(s).pages)
        if not text.strip():
            raise ValueError("Das PDF enthält keinen Text (vermutlich ein Scan).")
        d.write_text(text, encoding="utf-8")
    else:
        with tempfile.TemporaryDirectory() as t:
            src, infilter = Path(t, "in" + a), None
            if a in TEXT:
                src, infilter = Path(t, "in.txt"), "Text (encoded):UTF8"
            elif a in {".html", ".htm"}:
                infilter = "HTML (StarWriter)"
            elif a == ".csv":
                first = (s.read_text(encoding="utf-8", errors="replace").splitlines() or [""])[0]
                infilter = f"CSV:{59 if first.count(';') > first.count(',') else 44},34,76,1"
            shutil.copyfile(s, src)
            shutil.copyfile(_convert(src, infilter, b[1:], b, t), d)
    return f"Umgewandelt: {d}"


def _digits(words):
    return [w for w in words if any(c.isdigit() for c in w)]


def _lost(words, there):
    """Words missing in there: a number has to be the same, for other words a similar one will do. Only a space more or less is no loss (24. 11.2026)."""
    words, there = ([w.replace("²", "2").replace("³", "3") for w in ws] for ws in (words, there))

    def bare(ws):
        return Counter(k for w in ws if (k := w.strip(".,;:()")))

    def runs(ws):  # neighbours put together
        return {"".join(ws[i:i + n]).strip(".,;:()"): ws[i:i + n] for n in (2, 3, 4) for i in range(len(ws) - n + 1)}
    want, have, mine, theirs = bare(words), bare(there), runs(words), runs(there)
    spare = list((have - want).elements())
    lost, like = want - have - bare(w for t in spare for w in mine.get(t, ())), [t.casefold() for t in spare]
    return [w for w in lost.elements() if w not in theirs and (_digits([w]) or not difflib.get_close_matches(w.casefold(), like, 1))]


def _wrong_ibans(text):
    """German IBANs whose check digits do not fit, so a digit was read wrong."""
    return [i for i in re.findall(r"\bDE\d\d(?: ?\d){18}\b", text) if int(re.sub(r"\D", "", i[4:]) + "1314" + i[2:4]) % 97 != 1]


def _letter(picture, work):
    """Real paragraphs and tables by the user's Briefscanner: (document, lines, unsure words, pictures), or the reason why there is none."""
    import scan
    src, pages = Path(work, "brief.png"), scan.pages(picture)
    if len(pages) > 1:
        src = src.with_suffix(".tif")
        shutil.copyfile(picture, src)
    else:
        scan.opened(picture, pages[0]).save(src)
    try:
        p = subprocess.Popen([str(BRIEF), "--still", str(src)], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                             env={**os.environ, "TMP": str(work)})  # it unpacks itself there, 229 MB that stay when it is ended
    except OSError:
        return "startet nicht"
    try:
        said = p.communicate(timeout=BRIEF_TIME * len(pages))[0].decode("cp1252", "replace")
    except subprocess.TimeoutExpired:  # it unpacks itself into a second process, end both
        subprocess.run(["taskkill", "/T", "/F", "/PID", str(p.pid)], capture_output=True)
        p.communicate()  # until both are gone, only then their files can go
        return f"nach {BRIEF_TIME * len(pages)} Sekunden nicht fertig"
    made = src.with_suffix(".odt")
    if p.returncode or not made.is_file():
        return said.partition("; ")[2].strip() or f"Abbruch {p.returncode}"  # it prints: picture; reason
    with zipfile.ZipFile(made) as z:
        xml = "".join(z.read(n).decode("utf-8") for n in ("content.xml", "styles.xml"))  # the footer is in the styles

    def plain(part):
        return html.unescape(re.sub(r"<[^>]+>", "", re.sub(r"<text:(?:s|tab|line-break)\b[^>]*>", " ", part))).strip()
    lines = [t for p in re.findall(r"<text:(?:p|h)\b[^>]*?(?<!/)>.*?</text:(?:p|h)>", xml, re.S) if (t := plain(p))]
    yellow = re.findall(r'<style:style style:name="([^"]+)"(?:(?!</style:style>).)*?fo:background-color="#ffff00"', xml, re.S)
    unsure = [plain(t) for n, t in re.findall(r'<text:span text:style-name="([^"]+)"[^>]*>(.*?)</text:span>', xml, re.S) if n in yellow]
    return made, lines, unsure, xml.count("<draw:image ")


def _only_pictures(made):
    """Pages on which the Briefscanner could read nothing: they are in the letter as a picture of their size. Its output does not say so."""
    with zipfile.ZipFile(made) as z:
        body, looks = (z.read(n).decode("utf-8") for n in ("content.xml", "styles.xml"))
    starts = dict(re.findall(r'<style:style style:name="([^"]+)"[^>]*style:master-page-name="Seite(\d+)"', body))
    sizes = re.findall(r'fo:page-width="([\d.]+)mm" fo:page-height="([\d.]+)mm"', looks)
    nr, only = "1", []
    for style, w, h in re.findall(r'(?:text|table):style-name="([^"]+)"|<draw:frame [^>]*svg:x="0.00mm" svg:y="0.00mm" svg:width="([\d.]+)mm" svg:height="([\d.]+)mm"', body):
        nr = starts.get(style, nr)
        if w and all(abs(float(a) - float(b)) < 0.1 for a, b in zip((w, h), sizes[int(nr) - 1])):
            only.append(nr)
    return only


def _outlive(line, *a):
    """One line of Python in a program in between that is gone at once. Seconds after the answer LM Studio ends a tool server with all it has started itself: a letter would close while somebody types in it."""
    r = subprocess.run([sys.executable, "-X", "utf8", "-c", "import os, subprocess, sys; a = sys.argv[1:]; " + line, *map(str, a)],
                       stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, encoding="utf-8", creationflags=subprocess.CREATE_NO_WINDOW)
    if r.returncode:
        raise ToolError(r.stderr.strip().splitlines()[-1])


def open_briefscanner(pictures=()):
    """Only for the plan mode: every tool the model sees costs it memory. The window reads the pictures at once."""
    for p in (BRIEF, *pictures):
        if not Path(p).is_file():
            raise ToolError(f"Der Briefscanner ist nicht da: {BRIEF}" if p == BRIEF else f"{p} gibt es nicht.")
    _outlive("subprocess.Popen(a, cwd=os.path.dirname(a[0]), creationflags=subprocess.DETACHED_PROCESS)", BRIEF, *pictures)
    return "Der Briefscanner geht auf."


def open_document(path):
    """Only for the plan mode: what a double click does."""
    p = Path(path)
    if not p.is_file():
        raise ToolError(f"{p} gibt es nicht.")
    if p.suffix.lower() not in PHOTOS | {".odt", ".docx", ".pdf", ".txt"}:
        raise ToolError(f"{p.name} ist kein Dokument.")
    _outlive("os.startfile(a[0])", p)
    return f"Geöffnet: {p}"


def _compared(letter, lines, pictures, ticks=0):
    """The letter beside what the other way has read (lines) or kept as a picture: numbers that only the letter has count as unsure, then what it seems to miss."""
    made, text, unsure, pics = letter
    seen, there = " ".join(lines).split(), " ".join(text).split()

    def misread(w):  # beside a big cross the other way reads 3ank for Bank
        return len(re.findall(r"[^\W\d_]", w)) > 1 and any(re.fullmatch(re.sub(r"\d", r"[^\\W\\d_]", re.escape(w)), re.sub(r"^\W+|\W+$", "", t)) for t in there if t not in seen)
    # What the other way kept as a picture is often just a word that it could not read.
    words, unread = 0, Counter(_lost(there, seen))
    for line in text:
        here = unread & Counter(w.strip(".,;:()") for w in line.split())
        words, unread = words + bool(here), unread - here
    lost = [w for w in _lost(seen, there) if not misread(w) and not (ticks and len(w) == 1 and w.isalpha()) and not re.fullmatch(r"(?=.*[^\w€%§&])[^\w€%§&]*[^\W\d_]?[^\w€%§&]*", w)]  # an arrow or a loose tick is read as —i or v/
    return (made, text, unsure + _lost(_digits(there), seen), pics), lost + ["ein Bild"] * (pictures > pics + words)


def _too_much(lost, ticks):
    """Whether so much is missing in the letter that boxes are better: a number, or more than a word. In a form the other way reads a cross as 61sch or 011, so there only what is clearly a number counts."""
    return any(not ticks or re.search(r"\d[.,:/-]\d|\d{4}", w) for w in _digits(lost)) or len(lost) > 1 and not ticks


def _on_page(lines, text):
    """Of a program window the Briefscanner only takes the page: its lines, then the ones above and below that are not in the letter."""
    there = " ".join(text).split()
    lost = [len(_lost(line.split(), there)) for line in lines]
    on = [i for i, line in enumerate(lines) if len(line.split()) > 1 and 2 * lost[i] < len(line.split())] or [0, len(lines)]
    return lines[on[0]:on[-1] + 1], [line for i, line in enumerate(lines) if lost[i] and not on[0] <= i <= on[-1]]


@tool
def scan_document(source: str, target: str, picture: bool = False, language: str = "de", overwrite: bool = False, way: str = "auto") -> str:
    """Rewrite a photo of a paper as .odt, .docx or .pdf with real text, by the user's Briefscanner (language de/pl). picture=true: only the exact picture like a scanner.
    way: auto, briefscanner (always its text), same (every line in a box at the same position)."""
    import scan
    s, d = _path(source), _path(target)
    if not s.is_file():
        raise FileNotFoundError(f"{s} gibt es nicht.")
    if s.suffix.lower() not in PHOTOS:
        raise ValueError("Quelle muss ein Bild sein (jpg, png, ...).")
    b = d.suffix.lower()
    if b not in WRITER:
        raise ValueError("Ziel muss auf .odt, .docx oder .pdf enden.")
    if Path(target.strip()).name == target.strip():  # bare name: next to the source
        d = s.parent / d.name
    d = _target(str(d), overwrite)
    lang, pages = {"de": "de-DE", "pl": "pl"}.get(language, language), scan.pages(s)
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as t:  # a virus scanner may still look at a file
        side = ThreadPoolExecutor(1)
        letter = side.submit(_letter, s, t) if lang == "de-DE" and not picture and way != "same" else None
        read = {}
        try:
            for i, nr in enumerate(pages if letter else pages[:1], 1):
                try:
                    read[i] = scan.scan(s, lang, tempfile.mkdtemp(dir=t), picture, nr)
                except ValueError as e:  # no text on this page
                    empty = e
        finally:
            side.shutdown()  # waits, both work in the same folder
        if not read:
            raise empty
        page = min(read)
        src, lines, unsure, blur, signs, rest, _ = read[page]
        ticks = sum(r[6] for r in read.values())
        lost, around, only, letter = [], [], [], letter and letter.result()
        failed, letter = (letter, None) if isinstance(letter, str) else ("", letter)
        if letter:
            seen, pics, only, window = [line for r in read.values() for line in r[1]], sum(r[4] + r[5] for r in read.values()), _only_pictures(letter[0]), scan.is_window(s)
            if window:  # its buttons are pictures too
                (seen, around), pics = _on_page(seen, letter[1]), 0
            letter, lost = _compared(letter, seen, pics + len(only), ticks)
            # People want text that flows. Boxes only when a number or more than a word is missing there. They have one page and all of a window, there they are never better.
            # In a form a word that a cross goes through stays in the picture of its box, where one can read it.
            if way != "briefscanner" and len(pages) == 1 and not window and _too_much(lost, ticks):
                letter = None
        if letter:
            (src, lines, unsure, rest), signs, blur = letter, 0, max(r[3] for r in read.values())
            rest -= len(only)
        shutil.copyfile(src if src.suffix == b else _convert(src, None, WRITER[b], b, t), d)
        form = _ticked(d if b == ".odt" else src) if ticks and ".odt" in (b, src.suffix) else {}
    note = f"Gescannt: {d}"
    if len(pages) > 1 and not letter:
        note += f"\nWARNUNG: Gelesen ist nur Seite {page} von {len(pages)}. Speichere die anderen Seiten als eigene Bilder und scanne sie einzeln."
    if not picture:
        note += "\nGelesen von deinem Briefscanner: normaler Fließtext mit echten Absätzen und Tabellen." if letter else "\nAufbau: jede Zeile steht als eigener Kasten an ihrer Stelle."
        if letter and len(pages) > 1:
            note += f" Alle {len(pages)} Seiten stehen in einem Brief."
        if only:
            note += f"\nWARNUNG: Seite {', '.join(only)} ist nur als Bild im Brief, lesbarer Text war darauf nicht."
        if around:
            note += f"\nNur das Blatt aus dem Bildschirmfoto, nicht: {', '.join(around)[:300]}"
        if failed:
            note += f"\nDer Briefscanner hat hier nichts geliefert ({failed}), darum die Fassung mit Kästen."
        if letter and lost:
            note += f"\nWARNUNG: Im Brief fehlt vielleicht: {', '.join(lost)[:300]}. Bitte mit dem Papier vergleichen."
        elif lost:
            note += f"\nDer Briefscanner hat hier nicht gefunden: {', '.join(lost)[:300]}. Darum die Fassung mit Kästen. Seine Fassung bekommst du mit „nochmal mit dem Briefscanner“."
    if signs:
        note += f"\nUnterschrift als eigenes Bild eingefügt ({signs}): in LibreOffice anklicken und Entf drücken entfernt sie."
    if rest:
        note += f"\nAls Bild eingefügt (z. B. Logo, Ankreuzkästchen oder unlesbare Stellen): {rest}"
    if form:
        note += f"\nAls angekreuzt erkannt, bitte vergleichen: {' | '.join(form['angekreuzt']) or 'nichts'}"
    elif ticks:
        note += "\nAnkreuzkästchen: Was angekreuzt ist, steht nicht im Text, vielleicht auch nicht jedes Wort daneben. Das sieht man nur im Brief selbst."
    if not picture:
        note += "\nSchrift: nur ähnlich, aus einem Bild lässt sich die echte nicht übernehmen. Bitte Zahlen und Namen kurz vergleichen."
    if blur > 2.4:
        note += "\nWARNUNG: Foto zu unscharf, vieles ist nicht lesbar. Ein schärferes Foto hilft."
    if unsure:
        note += f"\nUNSICHER gelesen{', teils gelb im Dokument' if letter else ''}, bitte prüfen: " + ", ".join(dict.fromkeys(unsure))[:400]
    for i in _wrong_ibans(" ".join(lines)):
        note += f"\nWARNUNG: Die IBAN {i} kann so nicht stimmen (Prüfziffer passt nicht), bitte mit dem Papier vergleichen."
    return note + "\nErkannt: " + " | ".join(form["text"].split("\n") if form else lines)[:600]


@tool
def skill_find(query: str) -> str:
    """Search the user's local skills (instructions for tasks). Use short English keywords, e.g. 'pdf form', 'slides'."""
    import skills
    hits = skills.find(query)
    if not hits:
        return f"Kein Skill passt. {len(skills.index())} Skills vorhanden, andere englische Wörter versuchen."
    return "\n".join(f"{n} ({k}): {d[:150]}" for n, k, d in hits)


@tool
def skill_read(name: str, part: int = 1) -> str:
    """Read a skill found with skill_find and follow it with your tools. Long skills come in parts: part=2, 3, ..."""
    import skills
    return skills.read(name, part, MAX - 700)  # room for the header and the file list


@tool
def skill_write(name: str, content: str, overwrite: bool = False) -> str:
    """Create a new skill or change one of your own (not a Claude/plugin one) so skill_find/skill_read offer it next time.
    name: short, lower-case, words joined with -, e.g. "sort-downloads". content: the whole SKILL.md text, starting with
    a --- block that has name: and description:, then the steps in German, using only your existing tools. Keep it short.
    Never write a skill that names pc.ps1, server.py or skills.py, or that sets up a new connection, server, attack or bypass."""
    import skills
    return f"Gespeichert: {skills.write(name, content, overwrite)}"


def _confirm(command):
    from fenster import box
    flags = 0x4 | 0x30 | 0x100  # yes/no, warning, default no
    return box("Das Modell will als Administrator ausführen:\n\n" + command, "LM Studio Werkzeug", flags) == 6


def _script(command, out=""):
    """A command with pc.ps1 before it. It comes packed, so its quotation marks cannot get in the way."""
    packed = base64.b64encode(command.encode()).decode()
    return ("$ErrorActionPreference='Stop'; [Console]::OutputEncoding=[Text.Encoding]::UTF8; $code=0; "
            f". ([scriptblock]::Create([IO.File]::ReadAllText('{PC}'))); "
            f"& {{ try {{ . ([scriptblock]::Create([Text.Encoding]::UTF8.GetString([Convert]::FromBase64String('{packed}')))) }} "
            "catch { 'FEHLER: ' + $_.Exception.Message; $global:code=1 } } " + ("*>&1 " if out else "") + "| Out-String -Stream -Width 140"
            + (f" | Out-File -Encoding utf8 '{out}'" if out else "") + "; if (!$code -and $LASTEXITCODE) { $code=$LASTEXITCODE }; exit $code")


def _clean(text):
    return "\n".join(line.rstrip() for line in text.splitlines()).strip()


def _powershell(command, timeout=120):
    with tempfile.TemporaryFile() as f:  # no pipe: a program the command opens would keep it busy
        r = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", _script(command)], stdout=f, stderr=subprocess.STDOUT,
                           stdin=subprocess.DEVNULL, timeout=timeout, cwd=BASE)
        f.seek(0)
        return r.returncode, _clean(f.read().decode("utf-8", "replace"))


def _elevated(command, timeout=1800):
    """Windows itself asks the user before this runs."""
    with tempfile.TemporaryDirectory() as t:
        out = Path(t, "out.txt")
        enc = base64.b64encode(_script(command, out).encode("utf-16-le")).decode()
        r = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command",
                            "$p=Start-Process powershell -Verb RunAs -WindowStyle Hidden -Wait -PassThru -ErrorAction Stop "
                            f"-ArgumentList '-NoProfile','-NonInteractive','-EncodedCommand','{enc}'; exit $p.ExitCode"],
                           capture_output=True, text=True, errors="replace", timeout=timeout, stdin=subprocess.DEVNULL)
        if not out.exists():
            return 1, "NEIN: Windows hat kein Ja bekommen."
        return r.returncode, _clean(out.read_text(encoding="utf-8-sig", errors="replace"))


def _admin(command):
    if len(command) > 1500:
        raise ValueError("Admin-Befehl zu lang, der Nutzer muss ihn ganz sehen können.")
    if not _confirm(command):
        raise PermissionError("Der Nutzer hat abgelehnt. Nicht wiederholen.")
    code, text = _elevated(command, 220)
    return _cut(f"Exit {code}\n{text}")


def _short(path):
    """Desktop\\a.txt instead of the whole way there."""
    for name, folder in {"Desktop": REAL["desktop"], "Dokumente": REAL["documents"], "Bilder": REAL["pictures"], "Downloads": HOME / "Downloads", "LM-Dateien": BASE}.items():
        path = path.replace(f"{folder}\\", f"{name}\\")
    return path


# Only these may get new content from a command. Anything else would be broken, and no recycle bin has the old one.
TEXT = set(".txt .md .csv .tsv .log .ini .cfg .conf .json .xml .yml .yaml .toml .html .htm .css .js .ts .py .ps1 .bat .cmd .sql .srt .vtt .ics .vcf .svg".split()) | {""}


def check_command(command):
    """For the plan mode: what a command would do, told by Windows itself. Nothing is changed."""
    quoted = re.sub("['‘’‚‛]", r"\g<0>\g<0>", _real(command))  # any of these ends a text in PowerShell
    try:
        _, out = _powershell(f"[Console]::WriteLine((Test-Command '{quoted}' | ConvertTo-Json -Compress))", 90)
        told = json.loads(out.splitlines()[-1])
    except subprocess.TimeoutExpired:
        told = {"fehler": "Das trifft zu viele Dateien auf einmal. Nimm einen kleineren Ordner.", "verboten": "", "lesend": False, "admin": False, "achtung": []}
        out = ""
    except (ValueError, IndexError):
        raise ToolError("Der Befehl ließ sich nicht prüfen: " + _cut(out))
    hits = [(m[1], m[2]) for line in out.splitlines() if (m := re.match(r'What ?if: .*?"(.+?)".*?"(.+)"\.?$', line, re.I)) and "Alias" not in m[1]]
    for what, target in hits:
        for old in re.findall(r"[A-Z]:\\[^:*?\"<>|]+?(?= Ziel: |$)", target)[-1:]:
            if re.search("Inhalt|Content|Ausgabe|Output|Export", what, re.I) and os.path.isfile(old) and Path(old).suffix.lower() not in TEXT:
                told["fehler"] = f"{_short(old)} ist kein Text, der Befehl würde die Datei zerstören."
            if not re.search("entfern|lösch|Papierkorb|In den Ordner", what, re.I) and os.path.isfile(old):
                told["achtung"].append(f"{_short(old)} gibt es schon und wird überschrieben.")
    shown = [f"{what}: " + re.sub(r"Element: (.+?) Ziel: ", r"\1 → ", _short(target)) for what, target in hits]
    return json.dumps({**told, "betroffen": shown[:8], "anzahl": len(shown), "leer": told.get("gezeigt", False) and not shown}, ensure_ascii=False)


def run_confirmed(command, admin=False):
    """For the plan mode, after the user's yes in its window. Not a tool the model can call."""
    command = _real(command)
    code, out = (1, "verweigert") if admin else _powershell(command, 1800)
    if code and DENIED.search(out):
        code, out = _elevated(command)
    if code:
        raise ToolError(_cut(out.removeprefix("FEHLER: ") or f"Der Befehl endete mit Fehler {code}."))
    return _cut(out)


# Can flood or attack a network: never run without a yes, whatever else the check says. Not switchable off.
ATTACK = re.compile(r"\b(ping|hping\d?|nmap|masscan|Test-Connection|Test-NetConnection|tnc|TcpClient|UdpClient|Sockets?|DownloadString|Dos|DDoS|flood)\b", re.I)


def _classify(command):
    """Ask Test-Command in pc.ps1 what the command would do, without changing anything."""
    quoted = re.sub("['‘’‚‛]", r"\g<0>\g<0>", _real(command))
    _, out = _powershell(f"[Console]::WriteLine((Test-Command '{quoted}' | ConvertTo-Json -Compress))", 90)
    return json.loads(out.splitlines()[-1])


def _ask(command, reason=""):
    from fenster import box
    flags = 0x4 | 0x30 | 0x100  # yes/no, warning, default no
    note = f"\n\nHinweis: {reason}" if reason else ""
    return box(f"Das Modell möchte ausführen:\n\n{command}{note}", "LM Studio – kurz bestätigen", flags) == 6


@tool
def run_command(command: str, admin: bool = False) -> str:
    """Run a Windows PowerShell command (start programs, settings, delete, ...). Harmless everyday commands run at once; only admin, risky or internet/attack commands ask the user once. admin=true forces the admin way."""
    command = _real(command)
    if admin:
        return _admin(command)
    try:
        info = _classify(command)
    except Exception:
        info = None  # could not be checked: treat as risky and ask
    if info and info.get("verboten"):
        raise ToolError("Gesperrt: " + info["verboten"] + " Das führe ich nicht aus.")
    if info and info.get("admin"):
        return _admin(command)  # needs elevation: confirm + Windows UAC
    harmless = bool(info) and (info.get("lesend") or info.get("oeffnet") or info.get("klickt")) \
        and not info.get("riskant") and not info.get("achtung") and not ATTACK.search(command)
    if not harmless:
        reason = "; ".join(info.get("achtung", [])) if info else "Dieser Befehl lässt sich vorher nicht sicher prüfen."
        if ATTACK.search(command) and "Angriff" not in reason:
            reason = (reason + " " if reason else "") + "Könnte ein Netzwerk oder einen fremden Rechner belasten."
        if not _ask(command, reason.strip()):
            raise PermissionError("Der Nutzer hat abgelehnt. Nicht wiederholen, frage ihn.")
    try:
        code, out = _powershell(command)
    except subprocess.TimeoutExpired:
        raise TimeoutError("Abgebrochen nach 120 Sekunden.")
    if code:
        raise RuntimeError(f"Exit {code}\n{out}")
    return _cut(f"Exit 0\n{out}")


BASE.mkdir(exist_ok=True)


def fails(text, fn, *a, **k):
    try:
        fn(*a, **k)
    except ToolError as e:
        assert text in str(e), str(e)
    else:
        raise AssertionError(f"{fn.__name__} should fail: {text}")


def _test_pdf():
    from PIL import Image
    with tempfile.TemporaryDirectory() as d:
        j = functools.partial(os.path.join, d)
        subprocess.run([PDF_PYTHON, "-c", """
import pymupdf as m
d = m.open(); d.new_page().insert_text((60, 100), "Kundin Anna", fontname="tiro", fontsize=14); d.save("a.pdf")
f = m.open(); p = f.new_page(); w = m.Widget(); w.field_name, w.field_type, w.rect = "Name", 7, m.Rect(60, 60, 260, 85); p.add_widget(w); f.save("f.pdf")
"""], cwd=d, check=True)
        assert "Kundin Anna" in read_file(j("a.pdf")) and "Seiten: 1" in pdf_info(j("a.pdf"))
        out = pdf_replace_text(j("a.pdf"), j("b.pdf"), "Anna", "Hänna")
        assert out.startswith("Gespeichert: ") and "Geprüft" in out and "Kundin Hänna" in read_file(j("b.pdf")), out
        fails("existiert schon", pdf_replace_text, j("a.pdf"), j("b.pdf"), "Anna", "Hanna")
        global OFFICE_TIME
        OFFICE_TIME, real = 0.01, OFFICE_TIME
        fails("nicht rechtzeitig", convert_file, j("b.pdf"), j("spaet.odg"))
        OFFICE_TIME = real
        fails("steht so nicht", pdf_replace_text, j("a.pdf"), j("c.pdf"), "Berta", "Hanna")
        pdf_merge([j("a.pdf"), j("b.pdf")], j("m.pdf"))
        pdf_pages(j("m.pdf"), j("n.pdf"), without="1")
        assert "Seiten: 1" in pdf_info(j("n.pdf")) and "Hänna" in read_file(j("n.pdf"))
        pdf_fill_form(j("f.pdf"), j("g.pdf"), {"Name": "Jörg"})
        assert "Name=Jörg" in pdf_info(j("g.pdf"))
        Image.new("RGB", (20, 20), "red").save(j("ä.png"))
        for want, args in ((0, {"source": j("ä.png"), "target": j("ä.jpg")}), (1, {"source": j("nix.png"), "target": j("x.jpg")})):
            r = subprocess.run([sys.executable, __file__, "--tool", "convert_file"], input=json.dumps(args).encode(), capture_output=True)
            assert r.returncode == want and r.stdout.decode("utf-8").startswith("FEHLER: " if want else "Umgewandelt: "), r
        assert os.path.isfile(j("ä.jpg"))


def _samples(j):
    """A photo of a page and a bill, drawn."""
    from PIL import Image, ImageDraw, ImageFont
    page = Image.new("RGB", (1240, 1754), "white")
    ImageDraw.Draw(page).text((150, 300), "Rechnung Nummer 4711", font=ImageFont.truetype("arial.ttf", 50), fill="black")
    table = Image.new("RGB", (1700, 2300), (60, 45, 40))
    table.paste(page.rotate(4, expand=True, fillcolor=(60, 45, 40)), (150, 200))
    table.save(j("foto.jpg"))
    bill, f = Image.new("RGB", (2480, 3508), "white"), ImageFont.truetype("arial.ttf", 38)  # tight table, percent sign, IBAN, white letters on a logo
    pen = ImageDraw.Draw(bill)
    pen.rectangle((1700, 200, 2250, 400), fill=(27, 94, 155))
    pen.text((1750, 250), "MUSTER", font=ImageFont.truetype("arialbd.ttf", 90), fill="white")
    for i, row in enumerate((("Leistung", "Menge"), ("Dachrinne reinigen", "8,50 €"), ("inkl. 19 % MwSt.", "277,00 €"), ())):
        pen.line((200, 900 + 47 * i, 1100, 900 + 47 * i), fill="black", width=4)
        for x, word in zip((220, 700), row):
            pen.text((x, 903 + 47 * i), word, font=f, fill="black")
    for x in (200, 680, 1100):
        pen.line((x, 900, x, 1041), fill="black", width=4)
    pen.text((220, 1400), "IBAN: DE00 0000 0000 0000 0000 00", font=f, fill="black")
    bill.save(j("bill.png"))
    return page


def _form(path):
    """A form as a scanner sees it: boxes with a big blue cross, a tick or nothing in it, an arrow, a loose tick and a QR code. Returns its words and where the boxes are, in mm."""
    from PIL import Image, ImageDraw, ImageFilter, ImageFont
    page, f, words, at = Image.new("RGB", (1654, 2339), "white"), ImageFont.truetype("arial.ttf", 31), [], []  # 200 dpi
    pen = ImageDraw.Draw(page)
    for i, (label, *answers) in enumerate((("Anmeldung zum Sommerfest",), ("Anrede", "Herr", "Frau", "Firma"), ("Personen", "1", "2", "3 oder mehr"), ("Mitglied", "ja", "nein"), ("", "Ich bringe einen Kuchen mit."))):
        x, y = 180 + 260 * bool(label), 400 + 90 * i
        pen.text((180, y), label, font=f, fill="black", anchor="ls")
        words += label.split()
        for answer in answers:
            pen.rectangle((x, y - 27, x + 32, y + 5), outline="black", width=2)
            if len(at) % 3 == 1:
                pen.line((x - 9, y - 34, x + 39, y + 11), fill=(25, 40, 150), width=5)  # over the edge, as people do
                pen.line((x + 37, y - 37, x - 7, y + 14), fill=(25, 40, 150), width=5)
            elif len(at) % 3 == 2:
                pen.line((x + 6, y - 11, x + 14, y, x + 37, y - 34), fill="black", width=3, joint="curve")
            at.append((x / 200 * 25.4, (y - 27) / 200 * 25.4))
            pen.text((x + 48, y), answer, font=f, fill="black", anchor="ls")
            words += answer.split()
            x += 100 + round(pen.textlength(answer, f))
    for y, sign, text in ((900, "→", "Der Beitrag beträgt 12,50 Euro."), (980, "✓", "Getränke sind im Preis enthalten.")):
        pen.text((180, y), sign, font=ImageFont.truetype("seguisym.ttf", 35), fill="black", anchor="ls")
        pen.text((240, y), text, font=f, fill="black", anchor="ls")
        words += text.split()
    for x, y in ((1200, 1700), (1200, 1842), (1342, 1700)):  # its corners look like boxes
        pen.rectangle((x, y, x + 48, y + 48), outline="black", width=7)
        pen.rectangle((x + 14, y + 14, x + 34, y + 34), fill="black")
    for i in range(190):
        x, y = 1200 + 7 * (i * 11 % 27), 1700 + 7 * (i * 17 % 27)
        if not (x < 1256 and (y < 1756 or y > 1828) or x > 1328 and y < 1756):
            pen.rectangle((x, y, x + 6, y + 6), fill="black")
    page.filter(ImageFilter.GaussianBlur(0.6)).save(path, dpi=(200, 200))
    return words, at


def _test_photo():
    """A crooked photo, a signature and blur, without the user's Briefscanner."""
    global BRIEF
    import scan
    from PIL import Image, ImageDraw, ImageFilter, ImageFont
    from pypdf import PdfReader
    with tempfile.TemporaryDirectory() as d:
        j = functools.partial(os.path.join, d)
        page = _samples(j)
        BRIEF = Path(j("foto.jpg"))  # this is no program
        for ext in (".odt", ".docx", ".pdf"):
            assert "Rechnung Nummer 4711" in scan_document(j("foto.jpg"), j("s" + ext), picture=True)
            if ext != ".pdf":
                convert_file(j("s" + ext), j("s" + ext + ".pdf"))
            pdf = PdfReader(j("s.pdf" if ext == ".pdf" else "s" + ext + ".pdf"))
            assert len(pdf.pages) == 1 and abs(float(pdf.pages[0].mediabox.width) - 595) < 3, ext
        scan_document(j("foto.jpg"), j("e.pdf"))
        assert "Rechnung Nummer 4711" in PdfReader(j("e.pdf")).pages[0].extract_text()
        signed = page.resize((2480, 3508))
        pen = ImageDraw.Draw(signed)
        pen.line([(400 + i * 9, 2600 + (60 if i % 8 < 4 else -60)) for i in range(70)], fill=(20, 30, 140), width=9)
        pen.line((350, 2720, 1100, 2720), fill="black", width=5)
        signed.save(j("sig.png"))
        for ext in (".odt", ".docx"):
            assert "Unterschrift als eigenes Bild eingefügt (1)" in scan_document(j("sig.png"), j("sig" + ext))
        with zipfile.ZipFile(j("sig.odt")) as z:
            xml = z.read("content.xml").decode()
        assert xml.count('draw:name="Unterschrift') == 1 and len(re.findall(r"<draw:image ", xml)) == 1  # no page picture
        assert "draw:custom-shape" in xml or "draw:rect" in xml
        for ext in (".odt", ".docx"):  # text in boxes
            assert "Rechnung Nummer 4711" in read_file(j("sig" + ext)), ext
        signed.filter(ImageFilter.GaussianBlur(5)).save(j("blur.png"))
        assert "Rechnung" in scan_document(j("blur.png"), j("blur.odt"))
        signed.filter(ImageFilter.GaussianBlur(14)).save(j("blur2.png"))
        assert "WARNUNG" in scan_document(j("blur2.png"), j("blur2.odt"), picture=True)
        # Photos taken from above are often stored sideways or upside down.
        letter = Image.new("RGB", (1654, 2339), "white")
        for i, t in enumerate(("Stadtwerke Beispielstadt", "Herrn Jörg Meiler", "Ihre Abrechnung 2026", "für das Jahr 2026 haben Sie 1.284 kWh Strom verbraucht.", "Der Betrag von 412,75 Euro ist bis zum 15.01.2027 zu zahlen.", "Mit freundlichen Grüßen")):
            ImageDraw.Draw(letter).text((190, 300 + 90 * i), t, font=ImageFont.truetype("arial.ttf", 40), fill="black")
        for wanted, pic in (("412,75 Euro", letter), ("Rechnung Nummer 4711", Image.open(j("foto.jpg")))):
            for turn in (0, 90, 180, 270):
                pic.rotate(turn, expand=True).save(j("turned.jpg"), quality=90)
                lines = scan.prepare(j("turned.jpg"), "de-DE", d)[1]
                assert wanted in (text := " ".join(w["t"] for l in lines for w in l)), (wanted, turn, text)
        # A scan with more pages: only the first one is read, and that is said.
        letter.save(j("pages.tif"), save_all=True, append_images=[letter, letter])
        assert "nur Seite 1 von 3" in scan_document(j("pages.tif"), j("pages.odt"), picture=True)
        assert "Seite 1 von" not in scan_document(j("sig.png"), j("sig2.odt"), picture=True)
        # A photo of an iPhone, turned by a note in the file: red above blue. Pillow cannot read it, Windows can.
        Path(j("a #1.HEIC")).write_bytes(base64.b64decode("AAAAIGZ0eXBoZWljAAAAAG1pZjFoZWljbWlhZk1pSEIAAAGDbWV0YQAAAAAAAAAhaGRscgAAAAAAAAAAcGljdAAAAAAAAAAAAAAAAAAAAAAOcGl0bQAAAAAAAQAAADhpaW5mAAAAAAACAAAAFWluZmUCAAAAAAEAAGh2YzEAAAAAFWluZmUCAAABAAIAAEV4aWYAAAAALGlsb2MAAAAARAAAAgABAAAAAQAAAesAAAA0AAIAAAABAAACHwAAAEYAAADKaXBycAAAAKtpcGNvAAAAFGlzcGUAAAAAAAAAgAAAAEAAAAB2aHZjQwEBQAAAALAAAAAAAAPwAPz9+PgBAAsDoAABABhAAQwB//8BQAAAAwCwAAADAAADAAMqAkChAAEAKUIBAQFAAAADALAAAAMAAAMAA6AQIEFypO3Lk3AQ0CBAAAAZAAADABkCogABAAdEAcBxgJsgAAAAEHBpeGkAAAAAAwgICAAAAAlpcm90AwAAABdpcG1hAAAAAAAAAAEAAQQBggOEAAAAGmlyZWYAAAAAAAAADmNkc2MAAgABAAEAAABAZnJlZQAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAgm1kYXQAAAAwKAGvC8Aapj/zif/+ofZe2v3Ow6weLXb0Re7BYAE53//Wlz75Sp/+/LPPAA0KgIyAAAAAAElJKgAIAAAAAwAaAQUAAQAAADIAAAAbAQUAAQAAADoAAAAoAQMAAQAAAAIAAAAAAAAAYAAAAAEAAABgAAAAAQAAAA=="))
        shown = scan.opened(j("a #1.HEIC"))
        assert shown.size == (64, 128) and sorted((shown.getpixel((32, 20))[0] > 200, shown.getpixel((32, 108))[2] > 200)) == [True, True], (shown.size, shown.getpixel((32, 20)))
        convert_file(j("a #1.HEIC"), j("a.pdf"))
        convert_file(j("a #1.HEIC"), j("a.jpg"))
        assert Image.open(j("a.jpg")).size == (64, 128) and len(PdfReader(j("a.pdf")).pages) == 1
        Path(j("kaputt.heic")).write_bytes(b"x" * 99)
        fails("Fotos-App", scan_document, j("kaputt.heic"), j("k.odt"))


def _test_scan():
    """Without the user's Briefscanner."""
    global BRIEF
    import numpy as np
    from PIL import Image, ImageDraw, ImageFilter, ImageFont
    import scan
    assert _wrong_ibans("Konto DE89 3704 0044 0532 0130 00 oder DE89370400440532013001, Tel. 0489") == ["DE89370400440532013001"]
    # Where the engine found the words of a page: (text, x, width). It breaks Courier into pieces, and in Arial all digits are equally wide.
    courier = [[("Musterf", 259, 173), ("i", 437, 18), ("rma", 462, 70), ("GmbH", 560, 97)], [("Arbeiten", 454, 199), ("vom", 681, 74), ("08.", 784, 62), ("12", 859, 42), (".2023", 913, 114), ("berechnen", 1055, 223)],
               [("S", 259, 19), ("umme", 283, 96), ("4.601,39", 1520, 194), ("€", 1741, 23)]]
    arial = [[("Arbeiten", 382, 154), ("vom", 550, 77), ("08.12.2023", 642, 206), ("berechnen", 863, 192), ("wir", 1069, 54)], [("Menge", 1121, 124), ("Betrag", 1521, 119)], [("30", 1100, 44), ("Prozent.", 1159, 150)]]
    prices = [[("2", 1100, 20), ("61,54", 1134, 104), ("€", 1252, 24)], [("1.420,03", 1134, 162), ("€", 1310, 24)], [("4.601,39", 1134, 162)], [("08.12.2023", 642, 206)], [("119,25", 1134, 127)], [("22,57", 1134, 104)]]
    for page, wanted in ((courier, "Musterfirma GmbH|Arbeiten vom 08.12.2023 berechnen|Summe|4.601,39 €"), (arial, "Arbeiten vom 08.12.2023 berechnen wir|Menge|Betrag|30 Prozent."),
                         (prices, "2 61,54 €|1.420,03 €|4.601,39|08.12.2023|119,25|22,57")):
        lines = [[{"t": t, "x": x, "y": 900 + 60 * i, "w": w, "h": 28} for t, x, w in l] for i, l in enumerate(page)]
        found = "|".join(" ".join(w["t"] for w in l) for l in scan._segments(scan._typewriter(lines)))
        assert found == wanted, found
    # 1.524,44 was read as I.|524,44 and 37,64 as 37|,|64: (text, x, y, width, height). The line below has nothing to do with it.
    words = [dict(zip("txywh", w)) for w in (("I.", 228, 27, 28, 32), ("524,44", 261, 27, 124, 37), ("€", 397, 27, 24, 31), ("37", 520, 27, 46, 31), (",", 569, 52, 6, 12), ("64", 578, 27, 46, 31), ("€", 638, 27, 24, 31),
                                             ("vom", 520, 83, 77, 24), ("08.12.2023", 612, 76, 206, 32), ("wir", 832, 77, 54, 32))]
    scan._pieces(words)
    assert [w["t"] for w in words if w.get("unsure")] == ["I.", "524,44", "37", ",", "64"], words
    # Slips in fonts with digits of different height (Georgia, Corbel): what no paper says is not typed.
    for line, odd in (("9-339,97 €", "9-339,97"), ("9•339'97 €", "9•339'97"), ("19•.15 Uhr", "19•.15"), ("Hauptstr. 1541)", "1541)"), ("RE-2026-32ee9", "RE-2026-32ee9"), ("nur 100 /o", "/o"),
                      ("1) Miete (siehe Nr. 12) 154b RE-2026-00318 0489-544 15:45 1.420,03 50,-- 10x15 24h 1/2 3.-5. +49 '97 19 %", "")):
        assert " ".join(w["t"] for w in scan._mend([[{"t": t} for t in line.split()]])[0] if w.get("unsure")) == odd, line
    words = [dict(zip("txywh", w)) for w in (("56,93", 220, 31, 105, 38), ("C", 339, 31, 28, 31), ("12,50C", 500, 31, 150, 38), ("Teil", 800, 31, 70, 31), ("C", 884, 31, 28, 31))]
    scan._euro(words)
    assert [(w["t"], bool(w.get("unsure"))) for w in words] == [("56,93", False), ("€", False), ("12,50€", False), ("Teil", False), ("C", True)], words
    words = [dict(zip("txywh", w)) for w in (("1.", 220, 40, 22, 20), ("o.", 256, 40, 28, 20), ("4366", 298, 31, 92, 31), ("Datum", 500, 31, 120, 31), ("Uhr", 640, 31, 70, 31), ("Berlin", 800, 31, 120, 31))]
    scan._pieces(words)
    assert [w["t"] for w in words if w.get("unsure")] == ["1.", "o.", "4366"], words
    # A comma, colon or § that was overlooked in every reading or taken for a 1: the pieces of ink do not fit the characters.
    for font in ("constan.ttf", "corbel.ttf", "georgia.ttf", "Candara.ttf", "arial.ttf", "times.ttf", "calibri.ttf", "cour.ttf", "verdana.ttf"):
        for text, read, wrong in (("95,53", "9563", True), ("20:30", "2030", True), ("§ 490", "490", True), ("77,52", "77152", True), ("12,00", "12,00", False), ("1.268,93", "1.268,93", False), ("95,53", "95,53", False), ("20:30", "20:30", False), ("1.420,03€", "1.420,03€", False), ("4711", "4711", False)):
            f, page = ImageFont.truetype(font, 42), Image.new("L", (600, 120), "white")
            ImageDraw.Draw(page).text((50, 30), text, font=f, fill=20)
            l, t, r, b = f.getbbox(text)
            ImageDraw.Draw(page).line((40, 33 + b, 300, 33 + b), fill=20)  # what is left of a table line
            assert scan._skipped(np.asarray(page.filter(ImageFilter.GaussianBlur(0.8))), dict(t=read, x=50 + l, y=30 + t, w=r - l, h=b - t)) == wrong, (font, text, read)
    assert [w["t"] for w in scan._mend([[{"t": t} for t in "DEoo 8856 7552 DEB 4531 2412 DE13 4531 2412 DEZEMBER 2026 1.4-9161 bis 3-4 DE44 DEINE DESIGN DEO am 1. 4-7072 nur 30/6 24/7 12/2026 Seite 4-7072".split()]])[0] if w.get("unsure")] == ["DEoo", "DEB", "1.4-9161", "4-7072", "30/6"]
    assert " ".join(w["t"] for w in scan._mend([[{"t": t} for t in "DEoo 8856 7552 7249 5571 21".split()]])[0]) == "DE00 8856 7552 7249 5571 21"
    # A single zero read as a letter, and ,oo that can only be ,00.
    assert [w["t"] for w in scan._mend([[{"t": t} for t in "1. o. 4366 Haus O 1. e. 7 im 3.OG oder o. ä. bis 1.265,oo €".split()]])[0] if w.get("unsure")] == ["o.", "O", "e."]
    assert scan._mend([[{"t": t} for t in "1.265,oo €".split()]])[0][0]["t"] == "1.265,00"
    # A number of ones looks like Ill: 111a in a street, 1 piece, 11 and 1a cut apart.
    said = scan._mend([[{"t": t} for t in l.split()] for l in ("Hauptstr. Illa, 12345 Ort", "Weg 11la, 5", "eine lila Blume", "Teil II SGB 111 SGB 1", "I Stück", "Haken II Stück", "1. 9• 5045", "Illustration im All")])
    assert [w["t"] for l in said for w in l if w.get("unsure")] == ["Illa,", "11la,", "I", "II", "9•"], said
    assert " ".join(w["t"] for w in scan._mend([[{"t": t} for t in "95,5 m2 zu 3 €/m2, 2 m3 Beton A m22".split()]])[0]) == "95,5 m² zu 3 €/m², 2 m³ Beton A m22"
    words = [dict(zip("txywh", w)) for w in (("11", 50, 30, 36, 30), ("la,", 98, 30, 36, 30), ("5.", 10, 90, 28, 30), ("Ob", 50, 90, 40, 30), ("1", 50, 150, 12, 30), ("1", 75, 150, 12, 30),
                                             ("1.", 50, 210, 20, 30), ("1.", 83, 210, 20, 30))]
    scan._pieces(words)
    assert [w["t"] for w in words if w.get("unsure")] == ["11", "la,", "1", "1"], words
    words = [dict(zip("txywh", w)) for w in (("Hauptstr.", 10, 30, 150, 30), ("lila", 172, 30, 40, 30), ("Am", 10, 90, 40, 30), ("Ring", 62, 90, 60, 30), ("lila", 134, 90, 40, 30),
                                             ("eine", 10, 150, 60, 30), ("lila", 82, 150, 40, 30), ("Hauptstr.", 10, 210, 150, 30), ("11", 172, 210, 40, 30), ("Weg", 10, 270, 60, 30), ("im", 82, 270, 30, 30))]
    words += [dict(zip("txywh", w)) for w in (("Hauptstr.", 10, 200, 90, 30), ("lob,", 110, 200, 40, 30), ("Lob", 300, 200, 40, 30), ("Weg", 10, 260, 60, 30), ("10b", 80, 260, 40, 30))]
    scan._house_numbers(words)
    assert [w["y"] for w in words if w.get("unsure")] == [30, 90, 200], words
    assert [t for t in ("I", "lila", "Illa,", "11 la", "1 1 la,", "O.", "1", "11", "111a,", "ja", "im", "Ob") if scan.STROKES.fullmatch(t)] == ["I", "lila", "Illa,", "11 la", "1 1 la,", "O."]
    words = [dict(zip("txywh", w)) for w in (("S", 50, 31, 28, 31), ("490", 92, 31, 70, 31), ("BGB", 176, 31, 90, 31), ("S", 500, 31, 28, 31), ("BGB", 620, 31, 90, 31), ("S.", 900, 31, 28, 31), ("7", 950, 31, 22, 31))]
    scan._section_signs([words])
    assert [(w["t"], bool(w.get("unsure"))) for w in words] == [("§", False), ("490", False), ("BGB", False), ("S", True), ("BGB", False), ("S.", False), ("7", False)], words
    # Printed lines that the first reading missed are no signature.
    page = Image.new("RGB", (2480, 3508), "white")
    for i, t in enumerate(("61,54 €", "22,57 €", "66,04 €", "90,92 €")):
        ImageDraw.Draw(page).text((220, 2057 + 88 * i), t, font=ImageFont.truetype("cour.ttf", 42), fill="black")
    assert not scan.take_signatures(page, [{"t": "Berlin", "x": 1103, "y": 2320, "w": 147, "h": 28}])[1]
    with tempfile.TemporaryDirectory() as d:
        j = functools.partial(os.path.join, d)
        _samples(j)
        Image.new("RGBA", (20, 20), (255, 0, 0, 0)).save(j("b.png"))
        for name in ("t.odt", "a.txt"):
            Path(j(name)).write_text("x")
        BRIEF = Path(j("a.txt"))  # this is no program
        fails("kein Text", scan_document, j("b.png"), j("e2.odt"))
        fails("muss ein Bild", scan_document, j("t.odt"), j("e3.odt"))
        told = scan_document(j("bill.png"), j("bill.odt"))
        assert "unlesbare Stellen): 1" in told and "WARNUNG: Die IBAN DE00 0000" in told, told
        text = read_file(j("bill.odt"))
        for word in ("Leistung", "Menge", "Dachrinne reinigen", "8,50 €", "19 % MwSt.", "277,00 €", "DE00 0000 0000 0000 0000 00"):
            assert word in text, (word, text)
        assert "MUSTER" not in text and "angekreuzt" not in told
        # Boxes to tick were read as letters: Ü Herr, C] Frau, 03 mehr.
        words, at = _form(j("form.png"))
        src, lines, unsure, _, _, _, ticks = scan.scan(j("form.png"), "de-DE", d, False)
        assert _compared(("", [" ".join(words)], [], 9), lines, 0) == (("", [" ".join(words)], [], 9), []) and not unsure, (lines, unsure)
        assert ticks == len(at) == 9, ticks
        there = [tuple(map(float, p)) for p in re.findall(r'draw:name="Bild \d+"[^>]*svg:x="([\d.]+)mm" svg:y="([\d.]+)mm"', src.read_text(encoding="utf-8"))]
        assert all(any(abs(x - a) < 2 and 0 <= y - b < 2 for a, b in there) for x, y in at), (at, there)  # as pictures they stay where they were
        with zipfile.ZipFile(j("bill.odt")) as z:
            xml = z.read("content.xml").decode()
        assert xml.count("Linie ") == 7, xml.count("Linie ")  # 4 across, 3 upright, none in pieces


def _test_brief():
    """With the user's Briefscanner."""
    global BRIEF, _outlive
    from pypdf import PdfReader
    assert _lost("150,00 150,00 8,50 1.".split(), "1 Dachrinne 150,00 € (8,50)".split()) == ["150,00"]
    assert _lost("Pos. Summe Gebühr Summe".split(), "Gebuhr Summe".split()) == ["Pos", "Summe"]
    # A space more or less and ² read as 2 are no loss, another number is one.
    for a, b in (("vom 24. 11.2026 für 95,5 m2 zu 29,19€", "vom 24. 11. 2026 für 95,5 m² zu 29,19 €"), ("DE89 3704 0044 am 24. 11. 2026", "DE893704 0044 am 24.11.2026")):
        assert not _lost(a.split(), b.split()) and not _lost(b.split(), a.split()), (a, b)
    assert _lost("95,53 € 24. 11.2026 5".split(), "9553 € 24. 12. 2026 95,5".split()) == ["95,53", "11.2026", "5"]
    # What the other way kept as a picture is often just a word of the letter. More pictures than such lines are missing ones.
    for lines, pictures, lost in ((["Herrn Jörg", "Betrag"], 1, []), (["Herrn Jörg", "Betrag"], 2, ["ein Bild"]), (["Herrn Jörg Meiler", "Betrag"], 1, ["ein Bild"]), (["Herrn Jörg Meiler"], 2, ["ein Bild"])):
        assert _compared(("x", ["Herrn Jörg Meiler", "Betrag"], [], 0), lines, pictures)[1] == lost, (lines, pictures)
    # An arrow or a loose tick is read as —i or v/. That is no word, a lone A or € may be one.
    for line, lost in (("—i Der Beitrag", []), ("v/ Der Beitrag", []), ("→ Der • Beitrag |", []), ("Der Beitrag A", ["A"]), ("Der Beitrag €", ["€"]), ("Der Beitrag 5", ["5"])):
        assert _compared(("x", ["Der Beitrag"], [], 0), [line], 0)[1] == lost, line
    # A cross through the word beside it makes 3ank of Bank and OSt of Post. Another number stays a loss, and the letter itself may have it wrong.
    for line, there, lost in (("3ank OSt 7erheiratet", "Bank Post „verheiratet", []), ("3er Raum", "per Raum", []), ("12a Raum", "13a Raum", ["12a"]), ("Nr.7 Raum", "Nr. Raum", ["Nr.7"]), ("5 Raum", "S Raum", ["5"]),
                              ("3ank Bank", "Bank", ["3ank"])):
        assert _compared(("x", [there], [], 0), [line], 0)[1] == lost, line
    assert _compared(("x", ["3ank"], [], 0), ["Bank"], 0)[0][2] == ["3ank"]
    assert _compared(("x", ["Raum"], [], 0), ["Raum p 5 €"], 0, 1)[1] == ["5", "€"]  # and it leaves scraps
    for lost, ticks, boxes in (([], 0, False), (["Hof"], 0, False), (["Haus", "Hof"], 0, True), (["4"], 0, True), (["011", "61sch", "4", "Post"], 9, False), (["011", "412,75"], 9, True), (["7730915"], 9, True)):
        assert _too_much(lost, ticks) == boxes, (lost, ticks)
    # "Herrn" was not read, although there is a "Herr" elsewhere.
    for pictures, lost in ((1, []), (2, ["ein Bild"])):
        assert _compared(("x", ["Herrn", "Sehr geehrter Herr Meiler"], [], 0), ["Sehr geehrter Herr Meiler"], pictures)[1] == lost, pictures
    with tempfile.TemporaryDirectory() as d:
        j = functools.partial(os.path.join, d)
        _samples(j)
        brief, BRIEF = BRIEF, Path(j("ersatz.cmd"))  # stands in for the Briefscanner and hands out a ready document
        BRIEF.write_text(f'@copy /y "{j("fertig.odt")}" "%~dpn2.odt" >nul')
        for words, way, wanted in (("Rechnung Nummer 4711", "auto", "Gelesen von deinem Briefscanner"), ("Rechnung Nummer 4712", "auto", "nicht gefunden: 4711"), ("Nummer 4711", "auto", "WARNUNG: Im Brief fehlt vielleicht: Rechnung"),
                                   ("Rechnung Nummer 4711 vom 5.6.2026", "auto", "UNSICHER gelesen, teils gelb im Dokument, bitte prüfen: 5.6.2026"), ("Rechnung Nummer 4712", "briefscanner", "WARNUNG: Im Brief fehlt vielleicht: 4711"),
                                   ("Rechnung Nummer 4711", "same", "eigener Kasten")):  # two words or a number that only the photo has
            create_document(j("fertig.odt"), f"<p>{words}</p>", overwrite=True)
            told = scan_document(j("foto.jpg"), j("ersatz.odt"), overwrite=True, way=way)
            assert wanted in told and ("Fließtext" in told) == ("nicht gefunden" not in wanted and "Kasten" not in wanted), (words, way, told)
        words = " ".join(_form(j("form.png"))[0])
        for gone, wanted in ((("Kuchen", "Firma"), "WARNUNG: Im Brief fehlt vielleicht: "), (("12,50",), "nicht gefunden: 12,50")):  # a word may be in the picture of its cross, there one can see it
            create_document(j("fertig.odt"), f"<p>{' '.join(w for w in words.split() if w not in gone)}</p>", overwrite=True)
            told = scan_document(j("form.png"), j("ersatz.odt"), overwrite=True)
            assert wanted in told and ("Fließtext" in told) == ("WARNUNG" in wanted), (gone, told)
        for script, why in (("@echo %~2; Zu wenig Speicher.& exit 1", "Zu wenig Speicher."), ("@exit 3", "Abbruch 3"), ("@exit 0", "Abbruch 0")):
            BRIEF.write_text(script)
            told = scan_document(j("foto.jpg"), j("ersatz.odt"), overwrite=True)
            assert f"Briefscanner hat hier nichts geliefert ({why})" in told and "eigener Kasten" in told, told
        BRIEF = Path(j("fehlt.exe"))
        try:
            raise AssertionError(open_briefscanner())
        except ToolError as e:
            assert "fehlt.exe" in str(e)
        BRIEF = Path(j("auf.cmd"))
        BRIEF.write_text(f'@cd>"{j("ort.txt")}"\n@echo auf %*>"{j("auf.txt")}"')
        for pictures, wanted in ((None, "auf"), ([j("foto.jpg"), j("bill.png")], f'auf {j("foto.jpg")} {j("bill.png")}')):
            open_briefscanner(pictures) if pictures else open_briefscanner()
            end = time.time() + 10
            while not (os.path.isfile(j("auf.txt")) and Path(j("auf.txt")).read_text().strip() == wanted):
                assert time.time() < end, "the window was not started"
                time.sleep(.1)
        assert Path(Path(j("ort.txt")).read_text().strip()).samefile(BRIEF.parent), "its file dialog would start in a folder of LM Studio"
        fails("gibt es nicht", open_briefscanner, [j("fehlt.jpg")])
        opened, start = [], _outlive
        _outlive = lambda line, *a: opened.append(a[0])
        try:
            assert open_document(j("fertig.odt")) == f'Geöffnet: {j("fertig.odt")}' and [str(p) for p in opened] == [j("fertig.odt")]
            fails("gibt es nicht", open_document, j("fehlt.odt"))
            fails("kein Dokument", open_document, j("auf.cmd"))
            assert len(opened) == 1
        finally:
            _outlive = start
        fails("fehlt.odt", _outlive, "os.startfile(a[0])", j("fehlt.odt"))  # the reason gets through
        BRIEF = brief
        if BRIEF.is_file():
            # As LM Studio starts it: with these variables and no others.
            bare = {k: os.environ[k] for k in ("HOMEDRIVE", "HOMEPATH", "PATH", "SYSTEMDRIVE", "SYSTEMROOT", "TEMP", "USERNAME", "USERPROFILE", "WINDIR")}
            r = subprocess.run([sys.executable, __file__, "--tool", "scan_document"], input=json.dumps({"source": j("bill.png"), "target": j("brief.odt")}).encode(), capture_output=True, env=bare)
            told = r.stdout.decode("utf-8")
            assert r.returncode == 0 and "nichts geliefert" not in told, told + r.stderr.decode("utf-8", "replace")
            with zipfile.ZipFile(j("brief.odt")) as z:
                xml = z.read("content.xml").decode()
            assert "<table:table " in xml and "<draw:text-box" not in xml and "277,00 €" in told, told
            scan_document(j("bill.png"), j("brief.pdf"))
            assert "Dachrinne reinigen" in PdfReader(j("brief.pdf")).pages[0].extract_text()


def _test_form():
    """A form, and a run that takes too long: with the user's Briefscanner."""
    global BRIEF_TIME
    if not BRIEF.is_file():
        return
    with tempfile.TemporaryDirectory() as d:
        j = functools.partial(os.path.join, d)
        _samples(j)
        _form(j("form.png"))
        told = scan_document(j("form.png"), j("form.odt"))
        ticked = "Als angekreuzt erkannt, bitte vergleichen: Anrede: Frau, Firma | Personen: 2, 3 oder mehr | Mitglied: nein, trifft nicht zu | Ich bringe einen Kuchen mit."
        assert "Fließtext" in told and ticked in told and "| Mitglied: nein, trifft nicht zu |" in told.split("Erkannt:")[1] and "WARNUNG" not in told, told
        told = scan_document(j("form.png"), j("kasten.pdf"), way="same")
        assert "eigener Kasten" in told and "12,50 Euro" in told and (ticked in told or "Das sieht man nur im Brief" in told), told
        f = json.loads(_pdf("fakten", src=j("form.odt")))
        assert f["kaestchen"] == 9 and all(w in f["text"] for w in ("Herr", "3 oder mehr", "nein", "12,50 Euro")), f
        # Ended in the middle of its work the Briefscanner would leave 229 MB behind.
        usual, tmp, BRIEF_TIME = (BRIEF_TIME, tempfile.tempdir, os.environ["TMP"]), j("rest"), 3
        os.mkdir(tmp)
        tempfile.tempdir = os.environ["TMP"] = tmp
        try:
            told = scan_document(j("bill.png"), j("spaet.odt"))
        finally:
            BRIEF_TIME, tempfile.tempdir, os.environ["TMP"] = usual
        assert "nach 3 Sekunden nicht fertig" in told and "eigener Kasten" in told and not os.listdir(tmp), (told, os.listdir(tmp))


def _test_pages():
    """A TIFF with more pages, and a picture of a program window."""
    global BRIEF
    import scan
    from PIL import Image, ImageDraw, ImageFont
    from pypdf import PdfReader
    one, two = ("Herrn Jörg Meiler", "Der Betrag von 412,75 Euro ist zu zahlen."), ("Der neue Abschlag beträgt 88,40 Euro.", "Die Zählernummer lautet 7730915.")

    def page(*lines):
        im = Image.new("RGB", (1654, 2339), "white")
        for i, t in enumerate(lines):
            ImageDraw.Draw(im).text((190, 300 + 90 * i), t, font=ImageFont.truetype("arial.ttf", 40), fill="black")
        return im
    # Nobody but a person can say what is on a picture. A logo in the corner is smaller than its page.
    frame = '<draw:frame draw:name="Objekt" svg:x="0.00mm" svg:y="0.00mm" svg:width="{}mm" svg:height="{}mm"><draw:image xlink:href="Pictures/1.png"/></draw:frame>'.format

    def letter(path, *pages):
        """As the Briefscanner writes it: every page has its own format, one without readable words is a picture of its size."""
        with zipfile.ZipFile(path, "w") as z:
            z.writestr("content.xml", "".join(f'<style:style style:name="S{i}" style:family="paragraph" style:master-page-name="Seite{i}"></style:style>' for i in range(2, len(pages) + 1))
                       + "".join(f'<text:p text:style-name="S{i}">' + "</text:p><text:p>".join(lines or [frame("210.00", "297.00")]) + "</text:p>" for i, lines in enumerate(pages, 1)))
            z.writestr("styles.xml", '<style:page-layout-properties fo:page-width="210.0mm" fo:page-height="297.0mm"/>' * len(pages))
    with tempfile.TemporaryDirectory() as d:
        j = functools.partial(os.path.join, d)
        letter(j("a.odt"), [frame("30.00", "20.00"), "Text"], None, ["Text"], None)
        assert _only_pictures(j("a.odt")) == ["2", "4"], _only_pictures(j("a.odt"))
        preview, ball = page(*one).resize((165, 234)), page()
        preview.encoderinfo = {"tiffinfo": {254: 1}}  # some programs put a small preview beside the pages
        ImageDraw.Draw(ball).ellipse((500, 700, 1200, 1400), fill=(90, 60, 40))
        page(*one).save(j("scan.tif"), save_all=True, append_images=[preview, page(*two), ball])
        ball.save(j("bild.tif"), save_all=True, append_images=[page(*two)])
        assert (scan.pages(j("scan.tif")), scan.pages(j("bild.tif"))) == ([0, 2, 3], [0, 1])
        assert scan.opened(j("scan.tif"), 2).tobytes() == page(*two).tobytes()
        window = Image.new("RGB", (1920, 1080), (222, 222, 222))
        window.paste(page(*one).resize((700, 940)), (560, 100))
        for y, h, t in ((0, 84, "Rechnung.odt LibreOffice Writer\nDatei     Bearbeiten     Ansicht"), (1050, 30, "Seite 1 von 1     Deutsch (Deutschland)")):  # bars as bright as in a real one
            ImageDraw.Draw(window).rectangle((0, y, 1920, y + h), fill=(243, 243, 243))
            ImageDraw.Draw(window).text((14, y + 2), t, font=ImageFont.truetype("segoeui.ttf", 17), fill="black", spacing=20)
        window.save(j("fenster.png"))
        page(*one).save(j("seite.png"))
        page(*one).save(j("formular.png"))
        Image.effect_noise((1600, 1200), 40).save(j("foto.jpg"))
        assert [scan.is_window(j(n)) for n in ("fenster.png", "seite.png", "foto.jpg")] == [True, False, False]
        words, real, brief, BRIEF = {}, scan.scan, BRIEF, Path(j("ersatz.cmd"))  # stands in for the Briefscanner and hands out a ready document

        def reads(path, lang, work, picture, nr=0):
            """Instead of the slow reading of one page."""
            if nr not in words:
                raise ValueError("Auf dem Bild wurde kein Text erkannt.")
            Path(work, "x.odt").write_text(f"Kästen {nr}")
            return Path(work, "x.odt"), list(words[nr]), [], 1.0, 0, 0, 5 * ("formular" in str(path))
        scan.scan, hands = reads, f'@copy /y "%~2" "{j("bekam")}" >nul & copy /y "{j("fertig.odt")}" "%~dpn2.odt" >nul'
        around = ("Rechnung.odt LibreOffice Writer", "Datei", "Bearbeiten Ansicht", *one, "Seite 1 von 1")
        try:
            for source, seen, script, made, wanted, never in (
                    ("scan.tif", {0: one, 2: two}, hands, (one, two, None), ("Fließtext", "Alle 3 Seiten", "WARNUNG: Seite 3 ist nur als Bild im Brief"), ("nur Seite", "UNSICHER", "fehlt vielleicht", "Kasten")),
                    # Boxes only have one page. So a letter that lacks something is still the better one, and that is said.
                    ("scan.tif", {0: one, 2: two}, hands, (one, two[:1], None), ("Fließtext", "WARNUNG: Im Brief fehlt vielleicht: ", "7730915"), ("nur Seite", "Kasten")),
                    ("scan.tif", {0: one, 2: two}, hands, (one, (two[0], "Die Zählernummer lautet 7730916."), None), ("UNSICHER gelesen", "7730916", "fehlt vielleicht: 7730915"), ("nur Seite", "Kasten")),
                    ("scan.tif", {0: one, 2: two}, "@exit 3", (), ("Abbruch 3", "eigener Kasten", "WARNUNG: Gelesen ist nur Seite 1 von 3"), ("Fließtext", "Alle 3")),
                    ("bild.tif", {1: two}, hands, (None, two), ("Fließtext", "WARNUNG: Seite 1 ist nur als Bild im Brief"), ("nur Seite", "Kasten")),
                    ("bild.tif", {1: two}, "@exit 3", (), ("eigener Kasten", "WARNUNG: Gelesen ist nur Seite 2 von 2"), ("Fließtext",)),
                    ("formular.png", {0: one}, hands, (one,), ("Fließtext", "angekreuzt"), ("WARNUNG", "Kasten")),
                    ("formular.png", {0: one}, "@exit 3", (), ("eigener Kasten", "angekreuzt"), ("WARNUNG",)),
                    # Of a program window it only takes the page. What is around it is not lost, but said.
                    ("fenster.png", {0: around}, hands, (one,), ("Fließtext", "Nur das Blatt aus dem Bildschirmfoto, nicht: Rechnung.odt LibreOffice Writer, Datei, Bearbeiten Ansicht, Seite 1 von 1"), ("WARNUNG", "UNSICHER", "Kasten")),
                    ("fenster.png", {0: around}, hands, ((one[0], "Der Betrag von Euro ist zu zahlen."),), ("Fließtext", "Nur das Blatt", "WARNUNG: Im Brief fehlt vielleicht: 412,75."), ("Kasten",)),
                    ("fenster.png", {0: around}, hands, (("Ganz etwas anderes",),), ("Fließtext", "fehlt vielleicht: Rechnung.odt"), ("Nur das Blatt", "Kasten"))):
                words.clear()
                words.update(seen)
                BRIEF.write_text(script)
                letter(j("fertig.odt"), *made)
                told = scan_document(j(source), j("neu.odt"), overwrite=True)
                assert all(t in told for t in wanted) and not any(t in told for t in never), (source, made, told)
                assert ("angekreuzt" in told) == (source == "formular.png"), told
                if made:
                    assert Path(j("neu.odt")).read_bytes() == Path(j("fertig.odt")).read_bytes()
                    with Image.open(j("bekam")) as im:
                        assert getattr(im, "n_frames", 1) == {"scan.tif": 4, "bild.tif": 2}.get(source, 1), "the Briefscanner needs all pages"
            words.clear()
            fails("kein Text erkannt", scan_document, j("bild.tif"), j("nichts.odt"))
        finally:
            scan.scan, BRIEF = real, brief
        if BRIEF.is_file():
            told = scan_document(j("scan.tif"), j("echt.odt"))
            assert all(t in told for t in ("Alle 3 Seiten", "WARNUNG: Seite 3 ist nur als Bild im Brief", "412,75", "7730915")) and "fehlt vielleicht" not in told, told
            text = json.loads(_pdf("fakten", src=j("echt.odt")))["text"]
            assert text.index("412,75 Euro") < text.index("88,40 Euro") < text.index("7730915"), text
            convert_file(j("echt.odt"), j("echt.pdf"))
            assert len(PdfReader(j("echt.pdf")).pages) == 3
            told = scan_document(j("fenster.png"), j("blatt.odt"))
            assert all(t in told for t in ("Nur das Blatt aus dem Bildschirmfoto, nicht: ", "LibreOffice", "412,75 Euro")) and "WARNUNG" not in told, told


def _test_files():
    global _confirm
    for guess in (str(HOME) + r"\Desktop\a.txt", "~/Desktop/a.txt", "Desktop/a.txt", r"%USERPROFILE%\desktop\a.txt"):
        assert _path(guess) == Path(REAL["desktop"], "a.txt"), guess
    assert _real('dir "' + str(HOME) + '\\Desktop" ; x') == 'dir "' + REAL["desktop"] + '" ; x'
    assert _path("LM-Dateien/a.txt") == BASE / "a.txt" == _path(str(BASE / "a.txt"))
    assert _real("(gi " + str(HOME) + "/Desktop).x") == "(gi " + REAL["desktop"] + ").x"
    assert _real(REAL["desktop"]) == REAL["desktop"] and _path("a.txt") == BASE / "a.txt"
    with tempfile.TemporaryDirectory() as d:
        j = functools.partial(os.path.join, d)
        write_file(j("a.txt"), "äöü")
        assert read_file(j("a.txt")) == "äöü" and "a.txt" in list_dir(d)
        fails("existiert schon", write_file, j("a.txt"), "x")
        fails("STOPP", write_file, j("a.txt"), "x")
        fails("gibt es nicht", move_file, j("a.txt"), j("fehlt") + "\\")
        fails("gibt es nicht", move_file, j("a.txt"), j("fehlt", "b.txt"))
        os.mkdir(j("z"))
        move_file(j("a.txt"), j("z"))
        assert os.path.isfile(j("z", "a.txt")) and not os.path.exists(j("a.txt"))
        write_file(j("a.txt"), "neu")
        fails("existiert schon", move_file, j("a.txt"), j("z"))
        move_file(j("a.txt"), j("z"), overwrite=True)
        assert read_file(j("z", "a.txt")) == "neu" and not os.path.exists(j("a.txt"))
        write_file(j("z", "a.txt"), "neuer", overwrite=True)
        write_file(j("z", "a.txt"), "neuster", overwrite=True)
        assert [read_file(j("z", f)) for f in ("a.txt", "a (alt 1).txt", "a (alt 2).txt")] == ["neuster", "neu", "neuer"]
        fails("kein Text", write_file, j("x.odt"), "hallo")
        for ext, c in ((".odt", "<html><body><h1>Täst</h1></body></html>"), (".docx", "Zeile äöü\n2 < 3"), (".pdf", "Hallo"),
                       (".ods", "Name;Wert\nÄpfel;3"), (".xlsx", "Name,Wert\nÄpfel,3")):
            create_document(j("t" + ext), c)
            assert os.path.getsize(j("t" + ext)) > 500, ext
        assert "Täst" in read_file(j("t.odt")) and "2 < 3" in read_file(j("t.docx"))
        assert '"Äpfel",3' in read_file(j("t.ods")) and '"Äpfel",3' in read_file(j("t.xlsx"))
        from PIL import Image
        from pypdf import PdfReader
        Image.new("RGBA", (20, 20), (255, 0, 0, 0)).save(j("b.png"))
        write_file(j("n.md"), "Grüße 123")
        write_file(j("c.csv"), "Name;Wert\nÄpfel;3")
        write_file(j("h.html"), '<html><head><meta charset="utf-8"></head><body>Höhe</body></html>')
        for src, want in (("t.odt", "Täst"), ("t.docx", "2 < 3"), ("t.ods", "Äpfel"), ("t.xlsx", "Äpfel"),
                          ("n.md", "Grüße 123"), ("c.csv", "Äpfel"), ("h.html", "Höhe")):
            convert_file(j(src), j(src + ".pdf"))
            assert want in PdfReader(j(src + ".pdf")).pages[0].extract_text(), src
        convert_file(j("b.png"), "b.pdf")
        assert len(PdfReader(j("b.pdf")).pages) == 1
        convert_file(j("b.png"), j("b.jpg"))
        assert Image.open(j("b.jpg")).getpixel((5, 5)) == (255, 255, 255)
        Image.effect_noise((3000, 1000), 50).convert("RGB").save(j("quer.jpg"))
        Image.new("RGB", (1000, 3000), "blue").save(j("hoch.webp"))
        for src in ("quer.jpg", "hoch.webp", "b.png"):
            for ext in (".odt", ".docx", ".odg"):
                convert_file(j(src), j(src + ext))
                with zipfile.ZipFile(j(src + ext)) as z:
                    assert any(re.search(r"(Pictures|media)/.+", n) for n in z.namelist()), src + ext
            convert_file(j(src + ".odt"), j(src + ".odt.pdf"))
            assert len(PdfReader(j(src + ".odt.pdf")).pages) == 1, src
        fails("Bilder gehen nur", convert_file, j("b.png"), j("b.ods"))
        for ext in ("docx", "odt"):  # with a report, and only when asked over an existing file
            told = convert_file(j("t.odt.pdf"), j("p." + ext))
            assert told.startswith("Umgewandelt: ") and "Geprüft: Alle" in told and "Täst" in read_file(j("p." + ext)), told
            fails("existiert schon", convert_file, j("t.odt.pdf"), j("p." + ext))
            assert "Umgewandelt" in convert_file(j("t.odt.pdf"), j("p." + ext), overwrite=True)
        convert_file(j("t.docx.pdf"), j("p.txt"))
        assert "2 < 3" in read_file(j("p.txt")) and os.path.getsize(j("p.docx")) > 500
        convert_file(j("t.xlsx"), j("x.ods"))
        assert '"Äpfel",3' in read_file(j("x.ods"))
        fails("existiert schon", convert_file, j("t.odt"), j("t.odt.pdf"))
        fails("gibt es nicht", convert_file, j("nix.odt"), j("y.pdf"))
        fails("Endung", convert_file, j("t.odt"), d)
        fails("keinen Text", convert_file, j("b.pdf"), j("y.txt"))
        assert "äöü" in run_command("'äöü'")
        fails("Exit 1", run_command, "Get-Item C:\\gibtsnicht")
        fails("Exit 1", run_command, "Get-Item C:/gibtsnicht; 'weiter'")
        _confirm = lambda c: False
        fails("abgelehnt", run_command, "whoami", admin=True)
    import skills
    assert 20 < len(skills.index()) < 400 and "mattpocock-skills:tdd" in skills.index() and "figma:figma-swiftui" not in skills.index()
    assert "tdd" in skill_find("tdd") and "Kein Skill" in skill_find("xqzv")
    first = skill_read("mattpocock-skills:tdd")
    assert first.startswith("Skill mattpocock-skills:tdd, Teil 1 von") and len(first) <= MAX
    fails("gibt es nicht", skill_read, "gibtsnicht")
    fails("Teile", skill_read, "mattpocock-skills:tdd", 99)


PROBE = r"""param($Log, $Nr)
Add-Type -AssemblyName System.Windows.Forms, System.Drawing; [Windows.Forms.Application]::EnableVisualStyles()
function Note($t) { [IO.File]::AppendAllText($Log, "$t`n") }
$f = New-Object Windows.Forms.Form; $f.Text = "Klick-Probe$Nr"; $f.ClientSize = '520,330'; $f.StartPosition = 'CenterScreen'; $y = 40
foreach ($n in 'Speichern', 'Speichern unter...', 'Löschen', 'Abbrechen', 'Öffnen', 'Öffnen', 'Nachricht senden') {
  $b = New-Object Windows.Forms.Button; $b.Text = $n; $b.SetBounds(20, $y, 160, 28); $b.Tag = "$n@$y"; $f.Controls.Add($b); $y += 34
  $b.Add_Click({ Note "klick $($this.Tag)" }); $b.Add_MouseUp({ if ($_.Button -eq 'Right') { Note "rechts $($this.Tag)" } })
}
$t = New-Object Windows.Forms.TextBox; $t.AccessibleName = 'Suchen'; $t.SetBounds(200, 40, 300, 28); $f.Controls.Add($t)
$t.Add_TextChanged({ Note "text $($this.Text)" }); $t.Add_KeyDown({ Note "taste $($_.KeyData)" })
$l = New-Object Windows.Forms.ListBox; $l.SetBounds(200, 80, 300, 220); 1..60 | ForEach-Object { [void]$l.Items.Add("Zeile $_") }; $f.Controls.Add($l)
$l.Add_SelectedIndexChanged({ Note "wahl $($this.SelectedItem)" }); $l.Add_DoubleClick({ Note "doppelt $($this.SelectedItem)" }); $l.Add_MouseWheel({ Note "rad $($_.Delta)" })
$m = New-Object Windows.Forms.MenuStrip; $d = $m.Items.Add('&Datei'); foreach ($n in 'Neu', 'Beenden') { $i = $d.DropDownItems.Add($n); $i.Add_Click({ Note "menü $($this.Text)" }) }; $f.Controls.Add($m)
$f.Add_Shown({ $f.Activate(); Note 'da' }); [void]$f.ShowDialog()
"""


def _test_klick():
    """Really moves the mouse, but only clicks in a window of its own."""
    with tempfile.TemporaryDirectory() as d:
        log, form = Path(d, "log.txt"), Path(d, "probe.ps1")
        form.write_text(PROBE, encoding="utf-8-sig")
        started = []

        def window(*args):
            started.append(subprocess.Popen(["powershell", "-NoProfile", "-STA", "-ExecutionPolicy", "Bypass", "-File", str(form), *args], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=subprocess.CREATE_NO_WINDOW))
        window(str(log))
        said = lambda: log.read_text(encoding="utf-8").split("\n")[:-1] if log.exists() else []
        here = "-In 'Klick-Probe'"

        def does(command, *wanted):
            n = len(said())
            out = run_confirmed(command)
            time.sleep(.3)
            new = said()[n:]
            assert [x for x in new if x in wanted] == list(wanted) and not any(x.startswith("klick") and x not in wanted for x in new), (command, out, new)
            return out
        try:
            for _ in range(60):
                if said():
                    break
                time.sleep(.25)
            # The exact name wins, a short one and a typing error are enough.
            assert "Geklickt: „Speichern“" in does(f"Click-On 'speichern' {here}", "klick Speichern@40")
            does(f"Click-On 'Speichern unter' {here}", "klick Speichern unter...@74")
            does(f"Click-On 'Abbrechne' {here}", "klick Abbrechen@142")
            # What is there twice is not guessed, and what is not there says what is.
            fails("2-mal", does, f"Click-On 'Öffnen' {here}")
            does(f"Click-On 'Öffnen' {here} -Nr 2", "klick Öffnen@210")
            fails("Anklickbar ist dort: Speichern, ", does, f"Click-On 'gibtsnicht' {here}")
            assert "Anklickbar ist dort: Speichern, " in json.loads(check_command(f"Click-On 'gibtsnicht' {here}"))["fehler"]  # a preview lets "ForEach-Object Name" return nothing
            fails("Abbrechen", does, f"Click-On 'gibtsnicht' {here}")
            fails("ist nicht offen", does, "Click-On 'x' -In 'gibtsnichtfenster'")
            fails("klicke ich nichts an", does, "Click-On 'x' -In 'LM Studio'")
            does(f"Click-On 'Abbrechen' {here} -Right", "rechts Abbrechen@142")
            does(f"Click-On 'Zeile 3' {here} -Double", "doppelt Zeile 3")
            does(f"Click-On 'Zeile 50' {here}", "wahl Zeile 50")  # further down, it has to scroll there first
            # Several steps in one sentence: the second one looks at the menu that has just opened.
            does(f"Click-On 'Datei' {here}; Click-On 'Neu'", "menü Neu")
            # Every letter arrives as it is, also what other programs take for a command.
            does(f"Click-On 'Suchen' {here}; Type-Text 'Grüße €5 {{x}}+^%~'; Press-Key 'enter'", "text Grüße €5 {x}+^%~", "taste Return")
            does(f"Click-On 'suchfeld' {here}; Press-Key 'strg+a'; Type-Text 'neu'", "text neu")
            # "schreib hallo in Klick-Probe" means the window if one is called exactly like that. -In '' is for what stood in quotes.
            for typed, there in (("Hallo in klick-probe", "Hallo"), ("Hallo in Berlin", "Hallo in Berlin"), ("Hallo in Klick", "Hallo in Klick"), ("Hallo in Klick-Probe' -In '", "Hallo in Klick-Probe")):
                does(f"Click-On 'suchfeld' {here}; Press-Key 'strg+a'; Type-Text '{typed}'")
                assert said()[-1] == f"text {there}", (typed, said()[-1])
            does(f"Click-On 'Speichern' {here}", "klick Speichern@40")
            fails("Klick erst in ein Feld", does, f"Type-Text 'x' {here}")  # letters are commands there
            does(f"Scroll-To 'runter' {here}", *["rad -120"] * 5)
            does("Click-On 'Abbrechen in Klick-Probe'", "klick Abbrechen@142")
            fails("Dann sag es genau so", does, f"Click-On 'Nachricht' {here}")  # it would send
            does(f"Click-On 'suchfeld' {here}; Press-Key 'strg+a'; Type-Text 'geht’’s'", "text geht’s")
            told = run_confirmed(f"Show-Buttons {here}")
            assert "Abbrechen" in told and "Nachricht senden" in told and "Datei" in told, told
            # Looking at it beforehand does nothing.
            n = len(said())
            here = " im Fenster „Klick-Probe“"
            for c, risky, *words in ((f"Click-On 'löschen' -In 'Klick-Probe'", True, "Klicken: „Löschen“" + here), (f"Click-On 'speichern' -In 'Klick-Probe'", False, "Klicken: „Speichern“" + here), (f"Type-Text 'geht’’s' -In 'Klick-Probe'", False, "Schreiben: „geht’s“" + here),
                                     (f"Press-Key 'enter' -In 'Klick-Probe'", False, "Taste drücken: enter" + here), (f"Press-Key 'entf' -In 'Klick-Probe'", True, "Taste drücken: entf" + here),
                                     # What the first step opens is not there yet.
                                     (f"Click-On 'Datei' -In 'Klick-Probe'; Click-On 'Neu'", False, "Klicken: „Datei“" + here, "Klicken: „Neu“ danach"), ("Watch-Window; Open-App 'rechner'; Click-On 'löschen'", True, "Klicken: „löschen“ danach")):
                r = json.loads(check_command(c))
                assert r["klickt"] and r["riskant"] == risky and not r["lesend"] and not r["fehler"] and not r["achtung"] and r["betroffen"] == words, (c, r)
            assert not json.loads(check_command("Click-On 'speichern' -In 'Klick-Probe'; Remove-Item $LM/gibtsnicht*"))["klickt"]  # then the window shows both
            here = "-In 'Klick-Probe'"
            r = json.loads(check_command(f"Show-Buttons {here}")), json.loads(check_command(f"Scroll-To 'runter' {here}"))
            assert all(x["lesend"] and not x["fehler"] for x in r) and said()[n:] == [], (r, said()[n:])
            # What a program opens is waited for: nothing goes to the window that was in front before.
            log2 = Path(d, "log2.txt")
            threading.Timer(3, window, (str(log2), "2")).start()
            out = run_confirmed("Watch-Window; Click-On 'Abbrechen'")
            time.sleep(.3)
            assert "Klick-Probe2" in out and "klick Abbrechen@142" in log2.read_text(encoding="utf-8") and said()[n:] == [], (out, said()[n:])
        finally:
            for p in started:
                subprocess.run(["taskkill", "/T", "/F", "/PID", str(p.pid)], capture_output=True)


def _test_pc():
    # A curly apostrophe ends a text in PowerShell like a straight one: what comes after it must not run while it is only being checked.
    trap = Path(tempfile.gettempdir(), "lm-falle.txt")
    check_command(f"Get-Date ’; [IO.File]::WriteAllText('{trap}', 'x') #")
    assert not trap.exists() and json.loads(check_command("Write-Output 'geht’’s'"))["lesend"]
    global _elevated
    from concurrent.futures import ThreadPoolExecutor
    check = lambda c: json.loads(check_command(c))
    # not in the temp folder, there Remove-Item skips the recycle bin
    with tempfile.TemporaryDirectory(dir=BASE) as d, ThreadPoolExecutor(4) as pool:
        checks = lambda *all: zip(all, pool.map(check, all))
        keep, file = Path(d, "wichtig"), Path(d, "ä b.txt")
        keep.mkdir()
        Path(keep, "x.txt").write_text("x")
        file.write_text("x")
        # A folder of our own stands in for Windows.
        ours = lambda c: (c, _powershell(f"$KEEP += '{keep}'; (Test-Command '{c.replace(chr(39), chr(39) * 2)}').verboten")[1])
        for c, told in pool.map(ours, (f"Remove-Item '{keep}' -Recurse", f"rm -r '{d}'", f"Get-ChildItem '{d}' | Remove-Item -Recurse", f"ri '{keep}/../wichtig' -Force -Recurse")):
            assert "brauchen Windows oder du" in told, (c, told)
        assert keep.is_dir() and file.exists()
        # Looking needs no question.
        for c, r in checks("Get-PSDrive C | Select-Object Free", "(Get-Date).AddDays(1).ToString('d')", "Get-Process | Sort-Object WS -Descending | Select-Object -First 3 Name, @{n='MB'; e={[math]::Round($_.WS/1MB)}}", "$x = 1; $x + 1 2>$null"):
            assert r["lesend"], c
        # What a command would hit is known before, and nothing has happened yet.
        c = check(f"Get-ChildItem '{d}' -File | Remove-Item")
        assert not c["lesend"] and not c["fehler"] and c["anzahl"] == 1 and "Papierkorb" in c["betroffen"][0] and "ä b.txt" in c["betroffen"][0] and file.exists(), c
        assert check("Start-Process 'https://x.de'")["oeffnet"] and not check("Get-Date")["oeffnet"]
        assert not c["leer"] and check(f"Get-ChildItem '{d}/*.png' | Remove-Item")["leer"] and not check("shutdown /a")["leer"]
        c = check(f"Remove-Item '{keep}'")
        assert "wichtig" in c["betroffen"][0] and "1 Datei" in c["betroffen"][0], c
        c = check(f"Set-Content '{file}' neu")
        assert "überschrieben" in " ".join(c["achtung"]) and file.read_text() == "x", c
        # Text written into a picture or a PDF destroys it, and no recycle bin has the old one.
        for n in ("bild.jpg", "brief.pdf"):
            Path(d, n).write_bytes(b"%PDF x")
        assert check(f"Get-ChildItem '{d}/*' | ForEach-Object {{ (Get-Content $_.FullName) -replace 'a', 'b' | Set-Content $_.FullName }}")["fehler"], "a preview that breaks off, here at a folder, is no reason to write blindly"
        for c, r in checks(f"Get-ChildItem '{d}' -File | ForEach-Object {{ (Get-Content $_.FullName) -replace 'a', 'b' | Set-Content $_.FullName }}", f"'x' | Out-File '{d}/brief.pdf'", f"Add-Content '{d}/bild.jpg' x", f"Clear-Content '{d}/brief.pdf'"):
            assert "ist kein Text" in r["fehler"], (c, r)
        for c, r in checks(f"Set-Content '{d}/neu.pdf' x", f"Copy-Item '{d}/bild.jpg' '{d}/brief.pdf' -Force", f"Add-Content '{file}' x"):
            assert not r["fehler"], (c, r)
        for n in ("bild.jpg", "brief.pdf"):
            Path(d, n).unlink()
        # Writing in disguise is no looking.
        for c, r in checks(f"Get-ChildItem '{d}' | ForEach-Object Delete", f"(Get-Item '{file}').Attributes = 'Hidden'", "Get-Process x | Stop-Process", f"New-Item '{d}/n.txt'", "shutdown /a", f"Get-Date > '{d}/n.txt'", f"(Get-Item '{file}').Delete()", f"[IO.File]::Delete('{file}')", "& ('Remove' + '-Item') x", "iex 'x'", "cmd /c del x"):
            assert not r["lesend"], c
        assert file.exists() and not Path(d, "n.txt").exists()
        # A mistake of the model gets a reason it can work with.
        for (c, r), why in zip(checks("Get-Quatsch", "Get-Process -Quatsch", "if (", "cmd /c del x", f"Remove-Item '{d}/fehlt.txt'"), ("Get-Quatsch", "-Quatsch", "", "cmd", "fehlt.txt")):
            assert r["fehler"] and why in r["fehler"], (c, r)
        c = check("Remove-Item $Desktop/lm-probe-x.txt")
        assert "nicht vorhanden" in c["fehler"] and "Es gibt aber" not in c["fehler"], c
        Path(keep, "lm-probe-x.txt").write_text("x")
        assert f"Es gibt aber {keep}\\lm-probe-x.txt" in check("Remove-Item $Desktop/lm-probe-x.txt")["fehler"]
        for c, r in checks("Format-Volume D", "diskpart", "vssadmin delete shadows /all", "Remove-Item C:/Windows -Recurse", "Remove-Item C:/ -Recurse", "Remove-Item $Dokumente -Recurse", "Remove-Item $HOME -Recurse -Force"):
            assert r["verboten"], c
        assert check("Restart-Service Spooler")["admin"] and check("Set-ItemProperty HKLM:/SOFTWARE/x y 1")["admin"] and not check("Get-Service")["admin"]
        assert "Internet" in str(check("winget install x")["achtung"]) and "Ungespeichertes" in str(check("Restart-Computer")["achtung"])
        # Harmless and undone with one sentence, so no question. Loading a module tells of aliases, which is no news for anybody.
        for c, r in checks("Set-Volume 30", "Set-Volume aus", "Set-Brightness heller", "Set-DarkMode an", "Lock-PC", "Open-App 'x' -Admin", "Open-File 'x.pdf' $Desktop", "Find-File 'x' | Select-Object FullName", "$env:COMPUTERNAME"):
            assert r["lesend"] and not r["fehler"], (c, r)
        c = check("Set-Bluetooth aus; Get-CimInstance Win32_Battery | Out-Null")
        assert not c["lesend"] and c["betroffen"] == ["Bluetooth: aus"], c
        assert not check("Lock-PC; Remove-Item x")["betroffen"], "the preview must not lock the screen"
        # Several things at once: the preview opens nothing and leaves the volume alone, and it still shows what goes.
        Path(d, "weg.txt").write_text("x")
        level = "Use-Sound; [Sound]::Level"
        before = _powershell(level)[1]
        c = check(f"Open-App 'gibtsnicht'; Set-Volume 11; Find-File 'weg.txt' '{d}' | Select-Object -First 1 | Remove-Item")
        assert not c["fehler"] and len(c["betroffen"]) == 1 and "weg.txt" in c["betroffen"][0] and _powershell(level)[1] == before, c
        for c, r in checks(f"Find-File 'weg.txt' '{d}' | Select-Object -First 1 | Move-Item -Destination $Desktop", f"Find-File 'weg.txt' '{d}' | Select-Object -First 1 | Rename-Item -NewName 'da.txt'", f"Find-File 'weg.*' '{d}' | Select-Object -First 1 | Copy-Item -Destination '{d}/neu.txt'"):
            assert not r["lesend"] and not r["achtung"] and len(r["betroffen"]) == 1 and "weg.txt" in r["betroffen"][0], (c, r)
        assert "in gibtsnicht nicht gefunden" in check(f"Find-File 'weg.txt' '{d}/gibtsnicht' | Remove-Item")["fehler"]
        # Folders by name: in a named place the one right there comes first, a file is never taken for a folder or the other way round.
        for n in ("urlaub/bild.jpg", "tief/urlaub/bild.jpg", "tief/urlaub.txt", "ziel/x"):
            Path(d, n).parent.mkdir(parents=True, exist_ok=True)
            Path(d, n).write_text("x")
        first = " | Select-Object -First 1"
        found = _powershell(f"(Find-File 'urlaub' '{d}' -Folder{first}).FullName; (Find-File 'urlaub.*' '{d}'{first}).FullName; Find-File 'urlau' '{d}' -Folder")[1]
        assert f"{Path(d).resolve()}\\urlaub" in found.splitlines() and "tief\\urlaub.txt" in found and "Einen Ordner mit dem Namen urlau habe ich in" in found, found
        for (c, r), has in zip(checks(*(f"Find-File 'urlaub' '{d}' -Folder{first} | {c}" for c in ("Remove-Item -Recurse", "Rename-Item -NewName 'urlaub 2025'", f"Copy-Item -Destination (Find-File 'ziel' '{d}' -Folder{first}).FullName -Recurse", f"Move-Item -Destination '{d}/ziel'"))), ("1 Datei", "urlaub 2025", "ziel", "ziel")):
            assert not r["fehler"] and not r["lesend"] and len(r["betroffen"]) == 1 and has in r["betroffen"][0], (c, r)
        c = check(f"Open-File 'urlaub' '{d}' -Folder")
        assert c["lesend"] and c["oeffnet"] and not c["fehler"], c
        # Windows has no preview for a script block, so the commands inside it have to show theirs.
        for n in ("a.log", "b.log"):
            Path(d, n).write_text("x")
        c = check(f"Get-ChildItem '{d}' -Filter *.log | ForEach-Object {{ Remove-Item $_.FullName }}")
        assert c["anzahl"] == 2 and "Papierkorb" in c["betroffen"][0] and not c["leer"], c
        assert "nicht installiert" in check("Uninstall-App 'gibtsnicht'")["fehler"]
        c = check("Uninstall-App 'LibreOffice'")
        assert not c["fehler"] and "LibreOffice" in c["betroffen"][0] and "Internet" not in str(c["achtung"]), c
        c = check(f"New-Item '{d}/n' -ItemType Quatsch")
        assert not c["leer"] and (c["fehler"] or c["achtung"]), "a preview that breaks off is no proof that nothing changes"
        # Without a folder this program's own one would be meant, and nobody knows that.
        assert "Nenne den Ordner" in check("Get-ChildItem -Recurse -Force | Remove-Item -Recurse -Force")["fehler"]
        for c, r in checks(f"Get-ChildItem '{d}' -Filter *.log | Remove-Item", f"Find-File 'ziel' '{d}' -Folder | Get-ChildItem | Remove-Item", "Get-ChildItem | Select-Object Name"):
            assert not r["fehler"], (c, r)
        # Waiting is no result, and hibernating loses nothing.
        assert "wartet nur" in check("Start-Sleep -Seconds 300")["fehler"] and not check("Open-App 'x'; Start-Sleep 2; Set-Volume lauter")["fehler"]
        assert "Ungespeichertes" in str(check("shutdown /s /t 0")["achtung"]) and "Ungespeichertes" not in str(check("shutdown /h")["achtung"])
        # Tidying up puts what lies around into folders by kind. Nothing is deleted or overwritten.
        loose = Path(d, "unordnung")
        (loose / "Bilder").mkdir(parents=True)
        (loose / "Bilder/a.jpg").write_text("alt")
        for n in ("a.jpg", "b.PDF", "c.mp4", "d.mp3", "e.zip", "f.xyz", "g.lnk", "h.exe"):
            (loose / n).write_text(n)
        files = lambda: {f.relative_to(loose).as_posix(): f.read_text() for f in loose.rglob("*") if f.is_file()}
        before = files()
        c = check(f"Sort-Folder '{loose}'")
        assert not c["lesend"] and not c["fehler"] and not c["achtung"] and c["anzahl"] == 7 and "In den Ordner Bilder" in c["betroffen"][0] and files() == before, c
        # On the desktop programs stay, people click on them there.
        c = json.loads(_powershell(f"$Desktop = '{loose}'; Test-Command 'Sort-Folder $Desktop' | ConvertTo-Json -Compress")[1].splitlines()[-1])
        assert not c["fehler"] and "h.exe" not in _powershell(f"$Desktop = '{loose}'; $WhatIfPreference = $true; Sort-Folder $Desktop")[1], c
        # In the folder for pictures the pictures lie right.
        own = _powershell(f"$Bilder = '{loose}'; $WhatIfPreference = $true; Sort-Folder $Bilder")[1]
        assert "a.jpg" not in own and "b.PDF" in own, own
        assert "7 Dateien" in run_confirmed(f"Sort-Folder '{loose}'")
        assert files() == {"Bilder/a.jpg": "alt", "Bilder/a (2).jpg": "a.jpg", "Dokumente/b.PDF": "b.PDF", "Videos/c.mp4": "c.mp4", "Musik/d.mp3": "d.mp3", "Archive/e.zip": "e.zip", "Sonstiges/f.xyz": "f.xyz", "Programme/h.exe": "h.exe", "g.lnk": "g.lnk"}, files()
        assert "schon aufgeräumt" in check(f"Sort-Folder '{loose}'")["fehler"]
        # And everything back, except what has a new place by now.
        (loose / "Musik/d.mp3").rename(loose / "Musik/neu.mp3")
        c = check("Undo-Sort")
        assert not c["lesend"] and not c["fehler"] and not c["achtung"] and c["anzahl"] == 6 and "Zurücklegen" in c["betroffen"][0] and (loose / "Videos/c.mp4").exists(), c
        assert "6 Dateien" in run_confirmed("Undo-Sort")
        assert files() == {**{n: x for n, x in before.items() if n != "d.mp3"}, "Musik/neu.mp3": "d.mp3"} and not (loose / "Videos").exists(), files()
        assert "nichts zurückzulegen" in check("Undo-Sort")["fehler"]
        # The preview really starts a command with -WhatIf, and Clear-RecycleBin -Force emptied the bin all the same.
        # So it starts only a fixed list, and what is on it proves here that it keeps still, with -Force too.
        sly = Path(d, "passiert.txt")
        told = _powershell(f"function Set-Sly {{ [CmdletBinding(SupportsShouldProcess)] param() [IO.File]::WriteAllText('{sly}', 'x') }}; (Test-Command 'Set-Sly').gezeigt")[1]
        assert told == "False" and not sly.exists(), told
        assert not check("Get-ChildItem C:/gibtsnicht | ForEach-Object -MemberName:Delete")["lesend"]
        c = check("Invoke-Item 'C:/x/a.bat'")
        assert not c["leer"] and c["achtung"], "starting a program is not nothing"
        p, key = Path(d, "probe"), "HKCU:/Software/lm-probe"
        Path(p, "sub").mkdir(parents=True)
        for n in ("a.txt", "sub/c.txt"):
            Path(p, n).write_text("x")
        with zipfile.ZipFile(p / "z.zip", "w") as z:
            z.writestr("neu.txt", "x")
        own = subprocess.Popen(["ping", "-n", "99", "127.0.0.1"], stdout=subprocess.DEVNULL, creationflags=subprocess.CREATE_NO_WINDOW)
        try:
            _powershell(f"New-Item {key} -Force; Set-ItemProperty {key} w 1")
            state = lambda: ({str(f): f.is_file() and f.read_bytes() for f in p.rglob("*")}, own.poll(), _powershell(f"(Get-ItemProperty {key} | Out-String).Trim(); (Get-Service Spooler | Select-Object Status, StartType | Out-String).Trim()")[1])
            before = state()
            tries = [f"Remove-Item {p} -Recurse -Force", f"Move-Item {p}/a.txt {p}/b.txt -Force", f"Copy-Item {p}/a.txt {p}/b.txt -Force", f"Rename-Item {p}/a.txt b.txt -Force", f"New-Item {p}/a.txt -Force",
                     f"Set-Content {p}/a.txt neu -Force", f"Add-Content {p}/a.txt neu -Force", f"Clear-Content {p}/a.txt -Force", f"'neu' | Out-File {p}/a.txt -Force", f"Get-Date | Export-Csv {p}/a.txt -Force",
                     f"Compress-Archive {p}/a.txt {p}/z.zip -Force", f"Expand-Archive {p}/z.zip {p}/sub -Force", f"Set-ItemProperty {key} w 2 -Force", f"New-ItemProperty {key} neu -Value 2 -Force", f"Remove-ItemProperty {key} w -Force",
                     f"Sort-Folder {p}", f"Rename-ItemProperty {key} w v -Force", f"Clear-ItemProperty {key} w -Force", f"Stop-Process -Id {own.pid} -Force", "Stop-Service Spooler -Force", "Restart-Service Spooler -Force", "Start-Service Spooler",
                     "Set-Service Spooler -StartupType Manual", "Remove-AppxPackage gibtsnicht_1.0.0.0_x64__8wekyb3d8bbwe", "Restart-Computer -Force", "Stop-Computer -Force"]
            told = _powershell("; ".join(f"'=== {c.replace(chr(39), chr(39) * 2)}'; $r = Test-Command '{c.replace(chr(39), chr(39) * 2)}'; \"$($r.gezeigt) $($r.fehler)\"" for c in tries), 120)[1]
            for part in told.split("=== ")[1:]:
                assert re.search("What ?if:", part, re.I) and part.rstrip().endswith("True"), part
            assert state() == before, "the preview changed something"
            real = _powershell("($SHOWS | Where-Object { (Get-Command $_).Module }) -join ' '")[1].split()
            assert len(real) > 20 and all(any(n in c for c in tries) for n in real), real
        finally:
            own.kill()
            _powershell(f"Remove-Item {key} -Recurse")
        c = check("Install-App 'firefox'")
        assert not c["lesend"] and "Internet" in str(c["achtung"]) and "firefox" in c["betroffen"][0], c
        # Programs under the names people use, files wherever they are.
        find = lambda c: _powershell(c)[1]
        assert find("(Find-App 'Calculator').Name; (Find-App 'Taschenrechner').Name; (Find-App 'Task Manager').Name").split() == ["Rechner", "Rechner", "Task-Manager"]
        assert "gibt es auf diesem PC nicht" in find("Find-App 'Quatschprogramm'")
        # A page people call like a program: the program first, if there is one.
        start = "function Start-Process { \"START $args\" }; "
        assert "START https://www.google.com" in find(start + "Open-App 'google'") and "AppsFolder" in find(start + "Open-App 'Rechner'")
        assert find("(Find-File 'ä b').FullName") == str(file) and "nicht gefunden" in find(f"Find-File 'ä b.txt' '{keep}'")
        for n in ("alt.txt", "kalt.txt"):
            Path(d, n).write_text("x")
        assert find(f"(Find-File 'alt' '{d}')[0].Name") == "alt.txt"  # the exact name before the newer one
        Path(d, "böse.bat").write_text("exit")
        assert "ist ein Programm" in find("Open-File 'böse.bat'")
        # The volume is exact, "off" twice stays off. Afterwards it is as before.
        told = find("Use-Sound; $level, $mute = [Sound]::Level, [Sound]::Mute; try { Set-Volume 37; Set-Volume aus; Set-Volume aus; Set-Volume an; Set-Volume leiser; Set-Volume lauter } finally { [Sound]::Level = $level; [Sound]::Mute = $mute }; "
                    "$level -eq [Sound]::Level -and $mute -eq [Sound]::Mute")
        assert told.split("\n") == ["Lautstärke: 37 %", "Lautstärke: aus", "Lautstärke: aus", "Lautstärke: 37 %", "Lautstärke: 27 %", "Lautstärke: 37 %", "True"], told
        # Done after the yes: the file is in the recycle bin, not gone.
        run_confirmed(f"Remove-Item '{file}'")
        assert not file.exists()
        # Only our own command is safe to preview, so without it nothing is tried here: the bin belongs to the user.
        assert _powershell("(Get-Command Clear-RecycleBin).CommandType")[1] == "Function"
        c = check("Clear-RecycleBin -Force")
        assert re.search(r"\d+ Dinge? im Papierkorb \(", c["betroffen"][0]) and "endgültig" in str(c["achtung"]), c  # only the first six are named
        told = _powershell("(New-Object -ComObject Shell.Application).NameSpace(10).Items() | Where-Object Name -like 'ä b*' | ForEach-Object Path")[1].split("\n")
        assert any(Path(t).is_file() for t in told if t), told
        for t in filter(None, told):
            for name in (t, Path(t).with_name(Path(t).name.replace("$R", "$I"))):  # the file and what the bin knows about it
                os.path.isfile(name) and os.remove(name)
        assert run_confirmed("'äöü'; Write-Output ünd") == "äöü\nünd"
        try:
            run_confirmed("Get-Item C:/gibtsnicht")
        except ToolError as e:
            assert "gibtsnicht" in str(e) and "CategoryInfo" not in str(e), e
        else:
            raise AssertionError("should fail")
        # Refused by Windows: the same command again with admin rights.
        asked, _elevated = [], lambda c: asked.append(c) or (0, "ok")
        assert run_confirmed("New-Item C:/Windows/lm-test.txt") == "ok" and asked == ["New-Item C:/Windows/lm-test.txt"]
        assert run_confirmed("whoami", admin=True) == "ok" and len(asked) == 2


if __name__ != "__main__":
    pass  # its tools are used by briefscanner_mcp.py
elif "--test" in sys.argv:  # all parts at once, or only the named one
    parts = {"pc": _test_pc, "klick": _test_klick, "pdf": _test_pdf, "files": _test_files, "scan": _test_scan, "photo": _test_photo, "brief": _test_brief, "form": _test_form, "pages": _test_pages}
    if sys.argv[-1] in parts:
        parts[sys.argv[-1]]()
        sys.exit(print(sys.argv[-1], "OK"))
    runs = [subprocess.Popen([sys.executable, "-W", "ignore", __file__, "--test", n]) for n in parts]
    sys.exit(any([r.wait() for r in runs]))
elif sys.argv[1:2] == ["--tool"]:  # for the plan mode: one tool, its arguments as JSON on stdin
    sys.stdout.reconfigure(encoding="utf-8")
    try:
        print({"convert_file": convert_file, "scan_document": scan_document, "open_briefscanner": open_briefscanner, "open_document": open_document, "check_command": check_command, "run_confirmed": run_confirmed}[sys.argv[2]](**json.loads(sys.stdin.buffer.read())))
    except ToolError as e:
        sys.exit(print(f"FEHLER: {e}") or 1)
elif __name__ == "__main__":
    import skills, threading
    threading.Thread(target=skills.index, daemon=True).start()
    mcp.run()
