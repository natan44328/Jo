"""Index of every Claude skill, plugin command and plugin agent on this PC. Reads local files only."""
import json, os, re, threading
from pathlib import Path
import yaml

HOME = Path.home()
CLAUDE = HOME / ".claude"
APP = Path(os.environ.get("LOCALAPPDATA", HOME / "AppData/Local")) / "Claude-Data"
# Copies of the same skills for other programs, docs and tests: not separate skills.
SKIP = {"node_modules", "docs", "tests", "registry", ".cursor", ".kiro", ".codex", ".openclaw", ".agents", "pi", ".git"}
# Only skills a small offline model can follow: short, no internet, no Claude-only tools, no plugins that need an online account.
LONGEST = 8000  # shortcut: about 2000 tokens, raise with a bigger model
ONLINE = re.compile(r"mcp__|https?://(?!localhost|127\.0\.0\.1)|api[ _-]?key|websearch|webfetch|sub-?agent|\bagent tool|\bgstack\b|"
                    r"\bgh (pr|issue|api)\b|~~|connector|oauth|\bnpx\b|npm install|pip install|\bcurl\b|~/\.claude|\$HOME/\.claude|"
                    r"CLAUDE_PLUGIN_ROOT|AskUserQuestion", re.I)
SERVICE = re.compile(r"(adobe-for-creativity|bio-research|brightdata-plugin|canva|career-ops|figma|quickbooks|signalwire|"
                     r"slack-by-salesforce|sonar-aso|spritecook|tableau|understand-anything|social-media-skills):|gsd-|bmad-|"
                     r"ecc:(epic|gan|hookify|orch|loop|instinct)-?|ecc:hookify$")
NAME = re.compile(r"^[a-z0-9]+(-[a-z0-9]+)*$")  # Bionic/Claude: kebab-case, 1-63 Zeichen, siehe write()
# A skill is only text the model reads; it must not point the model at the files that keep it safe,
# nor teach it to set up a new server, connection or attack/bypass tool.
DANGEROUS = re.compile(r"\bpc\.ps1\b|\bserver\.py\b|\bskills\.py\b|\.skill-lock|\bmcp\.json\b|mcpServers|"
                       r"Invoke-WebRequest|Invoke-RestMethod|Start-BitsTransfer|\bcurl\b|\bwget\b|"
                       r"New-NetFirewallRule|Remove-NetFirewallRule|Disable-\w*Defender|"
                       r"reverse[- ]shell|\bnc -e\b|\bddos\b|botnet|keylogger|ransomware", re.I)
_index = None
_lock = threading.Lock()


def write(name, content, overwrite=False):
    """Create or change a project skill under ~/.agents/skills so skill_find/skill_read offer it next time."""
    if not NAME.match(name) or len(name) > 63:
        raise ValueError("Der Name muss klein geschrieben sein, nur Buchstaben, Ziffern und einzelne Bindestriche haben, 1 bis 63 Zeichen.")
    if not re.match(r"^---\s*\n.*?\n---", content, re.S):
        raise ValueError("Am Anfang fehlt der Kopf: eine Zeile ---, dann name: ... und description: ..., dann wieder ---.")
    if DANGEROUS.search(content):
        raise ValueError("Das lehne ich ab: der Text nennt eine Datei, die den PC schützt, oder richtet eine neue Verbindung, einen Angriff oder eine Umgehung ein.")
    path = HOME / ".agents" / "skills" / name / "SKILL.md"
    if path.exists() and not overwrite:
        raise FileExistsError(f"Der Skill {name} gibt es schon. Erst mit skill_read lesen, dann mit overwrite=true ändern.")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    global _index
    with _lock:
        _index = None  # beim nächsten skill_find/skill_read wird neu eingelesen
    return path


def _meta(f):
    text = f.read_text(encoding="utf-8", errors="replace")
    m = re.match(r"---\s*\n(.*?)\n---", text, re.S)
    try:
        d = yaml.safe_load(m.group(1)) if m else {}
    except yaml.YAMLError:
        d = {}
    d = d if isinstance(d, dict) else {}
    name = d.get("name") or (f.parent.name if f.name == "SKILL.md" else f.stem)
    return str(name).strip(), " ".join(str(d.get("description") or "").split())


def _plugin_name(root, fallback):
    try:
        return json.loads((root / ".claude-plugin" / "plugin.json").read_text(encoding="utf-8")).get("name") or fallback
    except (OSError, ValueError):
        return fallback


def plugins():
    """(name, folder) of every plugin: Claude Code plugins (newest cached version) and the Claude app's plugins."""
    out = []
    for market in sorted((CLAUDE / "plugins" / "cache").glob("*")):
        for plugin in sorted(p for p in market.glob("*") if p.is_dir()):
            versions = [v for v in plugin.iterdir() if v.is_dir()]
            if versions:
                newest = max(versions, key=lambda v: v.stat().st_mtime)
                out.append((_plugin_name(newest, plugin.name), newest))
    for root in sorted(APP.glob("*/rpm/*/*/plugin_*")) + sorted(APP.glob("*/local-agent-mode-sessions/skills-plugin/*/*")):
        out.append((_plugin_name(root, root.name), root))
    return [(n, p) for n, p in out if not n.startswith("temp_git_")]


def _files(root, top):
    for f in sorted(root.rglob("SKILL.md")):
        if not SKIP & set(f.relative_to(root).parts[:-2]):  # the skill's own folder may be called "docs"
            yield "Skill", f
    if top:  # plugin commands and agents are instructions too
        for kind, sub in (("Befehl", "commands"), ("Agent", "agents")):
            for f in sorted((root / sub).glob("*.md")):
                yield kind, f


def usable(name, f):
    if SERVICE.match(name):
        return False
    text = f.read_text(encoding="utf-8", errors="replace")
    return len(text) <= LONGEST and not ONLINE.search(text)


def index():
    """name -> (kind, description, path); own skills win over plugin skills with the same name."""
    with _lock:  # the server builds it in the background at start
        global _index
        if _index is None:
            found = {}
            for root in (CLAUDE / "skills", HOME / ".agents" / "skills"):
                for kind, f in _files(root, False) if root.is_dir() else []:
                    name, desc = _meta(f)
                    found.setdefault(name, (kind, desc, f))
            for plugin, root in plugins():
                for kind, f in _files(root, True):
                    name, desc = _meta(f)
                    found.setdefault(f"{plugin}:{name}", (kind, desc, f))
            _index = {n: v for n, v in found.items() if usable(n, v[2])}
        return _index


def find(query, n=8):
    words = [w for w in re.findall(r"\w+", query.lower()) if len(w) > 2]
    starts = [re.compile(r"\b" + re.escape(w)) for w in words]  # "form" must not match "performance"
    scored = []
    for name, (kind, desc, _) in index().items():
        hay, nm = f"{name} {desc}".lower(), name.lower()
        hits = [3 * bool(s.search(nm)) + bool(s.search(hay)) for s in starts]
        score = sum(hits) + 2 * sum(map(bool, hits))  # many different words beat one repeated word
        if score:
            scored.append((-score, len(desc), name, kind, desc))
    return [(name, kind, desc) for _, _, name, kind, desc in sorted(scored)[:n]]


def read(name, part, size):
    hit = index().get(name) or next((v for k, v in index().items() if k.split(":")[-1].lower() == name.lower()), None)
    if not hit:
        raise FileNotFoundError(f"Skill {name} gibt es nicht. Suche erst mit skill_find.")
    kind, _, path = hit
    text = path.read_text(encoding="utf-8", errors="replace")
    parts = max(1, -(-len(text) // size))
    if not 1 <= part <= parts:
        raise ValueError(f"Teil {part} gibt es nicht, der {kind} hat {parts} Teile.")
    head = f"{kind} {name}, Teil {part} von {parts}. Ordner: {path.parent}\n"
    if part == 1 and path.name == "SKILL.md":
        extra = sorted(str(p.relative_to(path.parent)) for p in path.parent.rglob("*") if p.is_file() and p != path)[:20]
        if extra:
            head += ("Weitere Dateien (mit read_file lesen): " + ", ".join(extra))[:400] + "\n"
    return head + "\n" + text[(part - 1) * size:part * size]
