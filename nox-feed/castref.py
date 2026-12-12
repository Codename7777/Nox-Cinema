"""castref：消化前给片子备一份「认人」的底——演员表、每位演员一两张照片、台词词表。

12/6 看《柔道龙虎榜》，Gemini 把古天乐、郭富城认反好几回（只有一张文字演员表，它没见过脸）；
Scribe 把「姿三四郎」听成「慈善四郎」（片子里的专有名词它不认得）。所以消化前先做三件事：

1. 演员表：给了 --cast / --cast-file 就用给的；没给就从维基自己凑（英文维基 Cast 段的顺序≈挂名顺序，
   取前 8 位），再让 Gemini 读中文维基简介，配上中文角色名（「司徒宝（Sze-to Bo）」）。
2. 照片：每位演员用 Wikidata 的人物主照（P18，压到 512 宽），存在消化包 cast_photos/ 里，清单 cast_photos.json。
   想换、想多给一张：把图放进 cast_photos/，文件名以演员名开头（如「古天乐.jpg」「古天乐_2.jpg」），它优先用这些。
   消化时每一分钟都连照片一起给 Gemini，每张前面一句「这是 古天乐，演 司徒宝」。
3. 词表（keyterms）：角色名、Gemini 从简介里列的专有名词（人名、绰号、地名、招式、作品名……）、
   简介里书名号/引号里的词，再加消化包里 terms.txt 或 --terms 给的。交给 Scribe 偏向这些词。

维基走公开接口（Wikidata / Wikipedia / Commons），不要钥匙；Gemini 走 Nox-Sensory 的 ask。网不通就少做一点，不拦消化。
"""
import hashlib
import json
import os
import re
import shutil
import subprocess
import time
import urllib.error
import urllib.parse
import urllib.request

UA = "NoxCinema/1.0 (home film notes; low volume)"
WD = "https://www.wikidata.org/w/api.php"
LANGS = "zh-hans|zh-cn|zh|zh-hk|zh-hant|zh-tw|en|ja"
FILM_TYPES = {"Q11424", "Q24869", "Q506240", "Q202866", "Q229390", "Q1259759", "Q24862", "Q17123180"}
MAX_CAST = 8
PHOTOS_PER_ACTOR = 2
PHOTO_WIDTH = 512


def _get(url, params=None, timeout=30, raw=False, tries=4):
    if params:
        url += "?" + urllib.parse.urlencode(params)
    last = None
    for i in range(tries):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": UA})
            with urllib.request.urlopen(req, timeout=timeout) as r:
                data = r.read()
            return data if raw else json.loads(data)
        except urllib.error.HTTPError as e:
            last = e
            if e.code not in (429, 500, 502, 503, 504):
                break
            time.sleep(float(e.headers.get("Retry-After") or 0) or 5 * (i + 1))
        except (urllib.error.URLError, OSError, ValueError) as e:
            last = e
            time.sleep(1.5 * (i + 1))
    raise OSError(f"{url[:80]}…：{type(last).__name__}")


def _wd(**params):
    return _get(WD, {"format": "json", **params})


def _wiki(lang, **params):
    return _get(f"https://{lang}.wikipedia.org/w/api.php", {"format": "json", "formatversion": "2", **params})


def entities(qids, props="labels|aliases|claims|sitelinks"):
    out = {}
    qids = [q for q in qids if q]
    for i in range(0, len(qids), 50):
        d = _wd(action="wbgetentities", ids="|".join(qids[i:i + 50]), props=props, languages=LANGS)
        out.update(d.get("entities") or {})
    return out


def claim_ids(ent, prop):
    out = []
    for s in (ent.get("claims") or {}).get(prop) or []:
        v = ((s.get("mainsnak") or {}).get("datavalue") or {}).get("value")
        if isinstance(v, dict) and v.get("id"):
            out.append(v["id"])
        elif isinstance(v, str):
            out.append(v)
    return out


def names(ent):
    """一个实体所有语言的名字和别名。"""
    out = [v["value"] for v in (ent.get("labels") or {}).values()]
    for vs in (ent.get("aliases") or {}).values():
        out += [v["value"] for v in vs]
    return out


def zh_label(ent):
    labels = ent.get("labels") or {}
    for lang in ("zh-hans", "zh-cn", "zh", "zh-hk", "zh-hant", "zh-tw"):
        if lang in labels:
            return labels[lang]["value"]
    return None


def en_label(ent):
    return ((ent.get("labels") or {}).get("en") or {}).get("value")


def norm(name):
    return re.sub(r"[\s\-·•・.'’,，()（）]", "", (name or "").lower())


# ---------- 找片子 ----------

def clean_title(title):
    t = re.sub(r"\.(mkv|mp4|mov|avi|m4v)$", "", title or "", flags=re.I)
    t = re.sub(r"[\[(（【].*?[\])）】]", " ", t)
    t = re.sub(r"\b(w(ith)?\.? ?subs?|1080p|720p|2160p|4k|bluray|web-?dl|x26[45]|hevc)\b", " ", t, flags=re.I)
    t = re.sub(r"\b(19|20)\d{2}\b", " ", t)
    return re.sub(r"\s+", " ", t.replace(".", " ").replace("_", " ")).strip()


def find_film(title, hint=None):
    """片名（或 --film 给的中文名 / Q 号）→ Wikidata 上那部电影的 Q 号；找不到 None。"""
    if hint and re.fullmatch(r"Q\d+", hint.strip()):
        return hint.strip()
    seen = []
    for q in [x for x in (hint, clean_title(title), title) if x]:
        for lang in ("zh", "en"):
            try:
                hits = _wd(action="wbsearchentities", search=q, language=lang, uselang=lang, type="item", limit=10)
            except OSError:
                continue
            for h in hits.get("search") or []:
                if h["id"] not in seen:
                    seen.append(h["id"])
        if seen:
            break
    if not seen:
        return None
    ents = entities(seen[:20], props="claims")
    for q in seen[:20]:
        if FILM_TYPES & set(claim_ids(ents.get(q) or {}, "P31")):
            return q
    return None


# ---------- 演员表 ----------

def _strip_wiki(text):
    t = re.sub(r"<ref[^>]*/>|<ref[^>]*>.*?</ref>", "", text or "", flags=re.S)
    t = re.sub(r"\{\{[^{}]*\}\}", "", t)
    t = re.sub(r"\[\[(?:[^\]|]*\|)?([^\]]*)\]\]", r"\1", t)
    t = re.sub(r"'{2,}|<[^>]+>", "", t)
    return re.sub(r"\s+", " ", t).strip(" ,;:–-")


def en_cast(enwiki_title):
    """英文维基 Cast 段 → [(演员链接标题 或 None, 演员名, 角色)]，按文中顺序。"""
    d = _wiki("en", action="parse", page=enwiki_title, prop="wikitext", redirects=1)
    text = (d.get("parse") or {}).get("wikitext") or ""
    m = re.search(r"^==+\s*(?:Main )?(?:Cast|Starring|Voice cast|Cast and characters)[^=\n]*==+\s*$(.*?)(?=^==[^=])",
                  text, re.M | re.S | re.I)
    if not m:
        return []
    out = []
    for line in m.group(1).splitlines():
        line = line.strip()
        if not line.startswith("*") or line.startswith("**"):
            continue
        body = line.lstrip("* ").strip()
        link = re.match(r"\[\[([^\]|]+)(?:\|([^\]]+))?\]\]\s*(.*)", body)
        if link:
            target, shown, rest = link.group(1).strip(), (link.group(2) or link.group(1)).strip(), link.group(3)
        else:
            target, shown, rest = None, re.split(r"\s+as\s+|\s+[–-]\s+|:", body, maxsplit=1)[0].strip(), body
        role = re.sub(r"^.*?\s+as\s+|^\s*[–\-:,]\s*", "", " " + rest, count=1) if re.search(r"\sas\s|^\s*[–\-:,]", " " + rest) else ""
        out.append((target, _strip_wiki(shown), _strip_wiki(role)))
    return out


def zh_story(zhwiki_title):
    """中文维基正文（简体），拿来配中文角色名、捞专有名词。"""
    if not zhwiki_title:
        return ""
    d = _wiki("zh", action="query", titles=zhwiki_title, prop="extracts", explaintext=1, redirects=1, variant="zh-cn")
    pages = (d.get("query") or {}).get("pages") or []
    return (pages[0].get("extract") if pages else "") or ""


def en_story(enwiki_title):
    """英文维基正文开头一段（剧情），中文维基没有时给词表用。"""
    if not enwiki_title:
        return ""
    d = _wiki("en", action="query", titles=enwiki_title, prop="extracts", explaintext=1, redirects=1)
    pages = (d.get("query") or {}).get("pages") or []
    return ((pages[0].get("extract") if pages else "") or "")[:6000]


SENSORY = os.environ.get("NOX_SENSORY_BIN") or os.path.expanduser("~/Nox-Sensory/.venv/bin/cove-sensory-mcp")
NAMES_PROMPT = """下面是一部电影的演员表和维基百科简介。请帮我做两件事，只回 JSON：
1. roles：演员表里每位演员在片中角色的中文名（简体，按简介里的写法；简介里没有就按常见译名；实在不知道就不写这一位）。键用演员表里的演员名。
2. terms：片中对白里可能会说到的专有名词，给语音转写做词表：人名（含简称、绰号、昵称）、地名、店名、组织、作品名、招式、特殊术语；
   片子致敬或提到的作品，连那部作品里的主要人物名也列上（如片中提到《教父》，就列「教父」「维托·柯里昂」）。
   中文片写简体中文；外语片写原文，常见中文译名也可以一起给。每个词 2–20 个字，最多 60 个，不要普通词，不要演员名。

只返回：{{"roles": {{"演员": "角色中文名"}}, "terms": ["…"]}}

演员表（演员 = 角色）：
{cast}

简介：
{story}"""


def llm_names(cast, story, log=print):
    """让 Gemini 读简介：配中文角色名、列专有名词。失败就返回空的，不拦。"""
    if not story and not cast:
        return {}, []
    prompt = NAMES_PROMPT.format(cast="\n".join(f"- {c['actor']} = {c.get('role') or '?'}" for c in cast) or "（没有）",
                                 story=(story or "（没有）")[:9000])
    try:
        r = subprocess.run([SENSORY, "ask", "-", "--json", "--temperature", "0.1",
                            "--model", os.environ.get("NOX_SENSE_MODEL") or "gemini-flash-latest"],
                           input=prompt, capture_output=True, text=True, timeout=180,
                           env={**os.environ, "NOX_RELAY_KEY": os.environ.get("NOX_RELAY_KEY") or "nox-relay-placeholder"})
        m = re.search(r"\{.*\}", r.stdout, re.S)
        d = json.loads(m.group(0)) if r.returncode == 0 and m else {}
    except (OSError, ValueError, subprocess.TimeoutExpired) as e:
        log(f"Gemini 没帮上忙（{type(e).__name__}），词表只用演员表和书名号。")
        return {}, []
    roles = {k: v for k, v in (d.get("roles") or {}).items() if isinstance(v, str) and v.strip()}
    terms = [t for t in d.get("terms") or [] if isinstance(t, str)]
    return roles, terms


def auto_cast(film_ent, story=""):
    """没给演员表时自己凑：[{role, actor, qid}]，最多 MAX_CAST 位。"""
    rows = []
    links = film_ent.get("sitelinks") or {}
    if "enwiki" in links:
        try:
            rows = en_cast(links["enwiki"]["title"])
        except OSError:
            rows = []
    qid_of = {}
    titles = [t for t, _, _ in rows if t]
    for i in range(0, len(titles), 50):
        try:
            d = _wd(action="wbgetentities", sites="enwiki", titles="|".join(titles[i:i + 50]), props="sitelinks",
                    sitefilter="enwiki")
        except OSError:
            break
        for q, e in (d.get("entities") or {}).items():
            t = ((e.get("sitelinks") or {}).get("enwiki") or {}).get("title")
            if t and q.startswith("Q"):
                qid_of[t] = q
    cast = [{"actor": shown, "role": role, "qid": qid_of.get(t) or qid_of.get((t or "").replace("_", " "))}
            for t, shown, role in rows if shown][:MAX_CAST]
    if not cast:   # 没有英文维基演员段：用 Wikidata 的出演者（P161），没有角色名
        cast = [{"actor": None, "role": "", "qid": q} for q in claim_ids(film_ent, "P161")[:MAX_CAST]]
    try:
        ents = entities([c["qid"] for c in cast], props="labels|aliases|claims")
    except OSError:
        ents = {}
    for c in cast:
        e = ents.get(c["qid"] or "") or {}
        zh = zh_label(e)
        if zh:
            c["actor"] = zh if not c["actor"] or re.search(r"[\u4e00-\u9fff]", zh) else c["actor"]
        c["actor"] = c["actor"] or en_label(e) or c["qid"]
    return cast


def add_zh_roles(cast, roles):
    """auto_cast 凑出来的英文角色名前面配上中文名：「司徒宝（Sze-to Bo）」。"""
    for c in cast:
        zr = (roles.get(c["actor"]) or "").strip()
        if zr and c["role"] and zr not in c["role"]:
            c["role"] = f"{zr}（{c['role']}）"
        elif zr and not c["role"]:
            c["role"] = zr


def match_actors(cast, film_ent):
    """给定演员表里的演员名 → Q 号：先在这部片子的出演者里对名字，对不上再全库搜人。"""
    try:
        stars = entities(claim_ids(film_ent, "P161"), props="labels|aliases") if film_ent else {}
    except OSError:
        stars = {}
    by_name = {}
    for q, e in stars.items():
        for n in names(e):
            by_name.setdefault(norm(n), q)
    out = []
    for role, actor in cast:
        q = by_name.get(norm(actor))
        if not q and actor:
            for lang in ("zh", "en"):
                try:
                    hits = (_wd(action="wbsearchentities", search=actor, language=lang, type="item", limit=5)
                            .get("search") or [])
                except OSError:
                    hits = []
                ids = [h["id"] for h in hits]
                try:
                    humans = entities(ids, props="claims") if ids else {}
                except OSError:
                    humans = {}
                q = next((i for i in ids if "Q5" in claim_ids(humans.get(i) or {}, "P31")), None)
                if q:
                    break
        out.append({"role": role, "actor": actor, "qid": q})
    return out


# ---------- 照片 ----------

def _sniff(data):
    if data[:3] == b"\xff\xd8\xff":
        return ".jpg"
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return ".png"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return ".webp"
    return None


def commons_thumb(filename, out_base):
    url = "https://commons.wikimedia.org/wiki/Special:FilePath/" + urllib.parse.quote(filename.replace(" ", "_"))
    data = _get(url, {"width": PHOTO_WIDTH}, raw=True, timeout=60)
    ext = _sniff(data)
    if not ext or len(data) < 3000:
        return None
    path = out_base + ext
    with open(path, "wb") as f:
        f.write(data)
    return shrink(path)


def shrink(path, width=PHOTO_WIDTH):
    """Commons 现在只给固定几档缩略图（常是 960 宽）；压到 512 宽，省模型的图块。"""
    out = os.path.splitext(path)[0] + ".jpg"
    tmp = out + ".tmp.jpg"
    ff = shutil.which("ffmpeg") or os.path.expanduser("~/.local/bin/ffmpeg")
    r = subprocess.run([ff, "-nostdin", "-hide_banner", "-loglevel", "error", "-i", path,
                        "-vf", f"scale='min({width},iw)':-2", "-q:v", "3", "-y", tmp], capture_output=True, timeout=60)
    if r.returncode == 0 and os.path.exists(tmp):
        os.replace(tmp, out)
        if out != path:
            os.remove(path)
        return out
    return path


def _safe(name):
    return re.sub(r"[\\/:*?\"<>|\s]+", "_", name or "x")[:40]


def own_photos(photo_dir, actor):
    """我自己放进 cast_photos/ 的图（文件名以演员名开头）。"""
    if not os.path.isdir(photo_dir) or not actor:
        return []
    return sorted(os.path.join(photo_dir, f) for f in os.listdir(photo_dir)
                  if f.startswith(_safe(actor)) and re.search(r"\.(jpe?g|png|webp)$", f, re.I))


def fetch_photos(cast, photo_dir, log=print):
    os.makedirs(photo_dir, exist_ok=True)
    ents = entities([c["qid"] for c in cast], props="labels|aliases|claims")
    for i, c in enumerate(cast):
        mine = own_photos(photo_dir, c["actor"])
        if mine:
            c["photos"], c["photo_source"] = mine[:PHOTOS_PER_ACTOR], "own"
            continue
        e = ents.get(c.get("qid") or "") or {}
        # 只用 Wikidata 的 P18（人物主照，基本都是清楚的单人照）。Commons 分类里按文件名挑过一回，
        # 挑出来一张公交车广告，不要了；想多给一张就自己放进 cast_photos/。
        files = claim_ids(e, "P18")
        got = []
        for j, fn in enumerate(files[:PHOTOS_PER_ACTOR]):
            try:
                p = commons_thumb(fn, os.path.join(photo_dir, f"wd{i:02d}_{_safe(c['actor'])}_{j + 1}"))
            except OSError:
                p = None
            if p:
                got.append(p)
        c["photos"], c["photo_source"] = got, "wikidata"
        log(f"  {c['actor']}（{c['role'] or '角色未知'}）：{len(got)} 张照片" + ("" if got else "——没找到，这位只能靠文字认"))
    return cast


# ---------- 词表 ----------

BAD = re.compile(r"[<>{}\[\]\\]")
DESCRIPTOR = re.compile(r"(高手|老板|冠军|老大|女孩|男孩|经纪人|父亲|母亲|师父|医生|警察|手|者|员)$")


def is_name(part):
    """角色栏里哪些片段像名字：2–4 个汉字（不带「的」、不是「酒吧老板」这类身份），或每个词都大写开头的英文。"""
    if re.fullmatch(r"[一-鿿·]{2,4}", part):
        return "的" not in part and not DESCRIPTOR.search(part)
    words = part.split()
    return 1 <= len(words) <= 4 and all(re.fullmatch(r"[A-Z][\w\-.]*", w) for w in words)


def keyterms(cast, story="", extra=(), llm_terms=()):
    """给 Scribe 的词：角色名（中英都要）、剧情里书名号/引号里的词、「X（Y饰）」的角色、额外给的。≤100 条。"""
    out = []

    def add(t):
        t = re.sub(r"\s+", " ", (t or "").strip(" ，,。;；:：、"))
        if 2 <= len(t) < 50 and len(t.split()) <= 5 and not BAD.search(t) and t not in out:
            out.append(t)

    for t in extra:
        add(t)
    for c in cast:
        for part in re.split(r"[（()）/／,，;；、]", c.get("role") or ""):
            part = part.strip()
            if is_name(part):
                add(part)
    for t in llm_terms:
        add(t)
    for rx in (r"《([^》]{2,12})》", r"“([^”]{2,10})”", r"「([^」]{2,10})」"):
        for t in re.findall(rx, story or ""):
            add(t)
    return out[:100]


# ---------- 入口 ----------

def prepare(ddir, title, cast_pairs, film_hint=None, extra_terms=(), refresh=False, photos=True, log=print):
    """→ {"film": Q号, "cast": [{role, actor, qid, photos}], "keyterms": [...]}，同时写 cast_photos.json。

    cast_pairs：给定的 [(角色, 演员)]；空就自己凑。上次做过（cast_photos.json 在、照片都还在、演员表没变）就直接用。
    """
    manifest = os.path.join(ddir, "cast_photos.json")
    photo_dir = os.path.join(ddir, "cast_photos")
    sig = hashlib.sha1(json.dumps([cast_pairs, film_hint, list(extra_terms), photos], ensure_ascii=False)
                       .encode()).hexdigest()[:12]
    if not refresh and os.path.exists(manifest):
        with open(manifest, encoding="utf-8") as f:
            old = json.load(f)
        if old.get("sig") == sig and all(os.path.exists(p) for c in old.get("cast") or [] for p in c.get("photos") or []):
            for c in old.get("cast") or []:   # 后来自己放进去的照片也算上
                mine = own_photos(photo_dir, c.get("actor"))
                if mine:
                    c["photos"] = mine[:PHOTOS_PER_ACTOR]
            return old
    film = None
    film_ent = {}
    story = ""
    try:
        film = find_film(title, film_hint)
        if film:
            film_ent = entities([film]).get(film) or {}
            links = film_ent.get("sitelinks") or {}
            story = zh_story((links.get("zhwiki") or {}).get("title")) or \
                en_story((links.get("enwiki") or {}).get("title"))
            log(f"维基上对上了：{zh_label(film_ent) or ''} {en_label(film_ent) or ''}（{film}）")
        else:
            log(f"维基上没对上「{title}」这部片子（可以 --film 给中文名或 Q 号）。")
    except OSError as e:
        log(f"维基没连上（{e}），演员照片和词表从简。")
    if cast_pairs:
        cast = match_actors(cast_pairs, film_ent) if film_ent or photos else \
            [{"role": r, "actor": a, "qid": None} for r, a in cast_pairs]
    elif film_ent:
        cast = auto_cast(film_ent)
        roles, llm_terms = llm_names(cast, story, log=log)
        add_zh_roles(cast, roles)
        log("没给演员表，从维基凑了一份：" + "；".join(f"{c['role'] or '?'}={c['actor']}" for c in cast))
    else:
        cast = []
    if cast_pairs or not film_ent:
        roles, llm_terms = llm_names(cast, story, log=log)
    if photos and cast:
        try:
            fetch_photos(cast, photo_dir, log=log)
        except OSError as e:
            log(f"演员照片没拿到（{e}）。")
    for c in cast:
        c.setdefault("photos", [])
    terms_file = os.path.join(ddir, "terms.txt")
    extra = list(extra_terms)
    if os.path.exists(terms_file):
        with open(terms_file, encoding="utf-8") as f:
            extra += [x.strip() for x in re.split(r"[\n,，;；]", f.read()) if x.strip() and not x.startswith("#")]
    out = {"sig": sig, "film": film, "cast": cast, "keyterms": keyterms(cast, story, extra, llm_terms)}
    with open(manifest, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=1)
    return out


def refs_spec(ref):
    """给 Nox-Sensory ask --refs 的清单：每张照片一句「这是 X，演 Y」。"""
    refs = []
    for c in ref.get("cast") or []:
        for p in c.get("photos") or []:
            label = f"这是 {c['actor']}" + (f"，演 {c['role']}" if c.get("role") else "") + "："
            refs.append({"path": p, "label": label})
    return {"intro": "下面是这部片子主要演员的参照照片（演员本人的照片，拍摄年份不同，年龄、发型、胡子、妆容可能和片中不一样）。"
                     "认人时对照五官和脸型：",
            "refs": refs}
