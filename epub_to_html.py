#!/usr/bin/env python3
"""
Conversor interativo EPUB -> HTML Limpo (otimizado para leitura em voz alta no Edge e para gerar MP3).
Lê os arquivos .epub da pasta livros/ e salva cada livro em output/<Título>/<Título>.html.
"""

import html as html_lib
import io
import json
import os
import posixpath
import re
import sys
import time
import urllib.parse
import warnings
import webbrowser
import zipfile
from bs4 import BeautifulSoup, NavigableString, Tag, XMLParsedAsHTMLWarning

warnings.filterwarnings("ignore", category=XMLParsedAsHTMLWarning)

try:
    import numpy as np
    from PIL import Image, ImageDraw, ImageFont
    HAS_VISUAL_OCR = True
except ImportError:
    HAS_VISUAL_OCR = False

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
LIVROS_DIR = os.path.join(BASE_DIR, "livros")
OUTPUT_DIR = os.path.join(BASE_DIR, "output")

# ============================================================
# Helpers: paths, decoding, safe names
# ============================================================
def normalize_zip_path(p: str) -> str:
    return str(p or "").replace("\\", "/").lstrip("/").lstrip("./")


def safe_unquote(s: str) -> str:
    try:
        return urllib.parse.unquote(s)
    except Exception:
        return s


def resolve_epub_path(base_dir: str, rel_path: str) -> str:
    clean = safe_unquote(str(rel_path or "").split("#")[0].split("?")[0]).replace("\\", "/")
    if not clean:
        return ""
    if clean.startswith("/"):
        combined = clean.lstrip("/")
    else:
        combined = posixpath.join(base_dir, clean) if base_dir else clean
    norm = posixpath.normpath(combined).replace("\\", "/")
    return "" if norm == "." else norm.lstrip("/")


def decode_smart(data: bytes) -> str:
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        return data.decode("cp1252", errors="replace")


def safe_book_name(title: str) -> str:
    cleaned = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "", str(title or "livro"))
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" .")[:90].strip(" .")
    if cleaned.upper() in {
        "CON", "PRN", "AUX", "NUL",
        *(f"COM{i}" for i in range(1, 10)),
        *(f"LPT{i}" for i in range(1, 10)),
    }:
        cleaned = f"livro_{cleaned}"
    return cleaned or "livro"


def clean_filename_title(filename: str) -> str:
    stem = os.path.splitext(os.path.basename(filename))[0]
    stem = re.sub(r"\s*\([^)]*(?:z-lib|1lib|z-library|annas|oceanofpdf)[^)]*\)", "", stem, flags=re.I)
    return re.sub(r"\s+", " ", stem).strip() or "livro"


def format_size(n: int) -> str:
    if n < 1024:
        return f"{n} B"
    if n < 1024 * 1024:
        return f"{n / 1024:.1f} KB"
    return f"{n / (1024 * 1024):.1f} MB"


def format_duration(words: int) -> str:
    mins = max(1, round(words / 170))
    if mins >= 60:
        return f"~{mins // 60}h {mins % 60:02d}min"
    return f"~{mins} min"


class EpubArchive:
    def __init__(self, epub_path: str):
        self.zf = zipfile.ZipFile(epub_path, "r")
        self.by_norm = {}
        self.by_lower = {}
        for info in self.zf.infolist():
            norm = normalize_zip_path(info.filename)
            self.by_norm[norm] = info.filename
            self.by_lower[norm.lower()] = info.filename

    def close(self):
        self.zf.close()

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()

    def list_paths(self):
        return list(self.by_norm.keys())

    def get_bytes(self, path: str):
        norm = normalize_zip_path(path)
        real = self.by_norm.get(norm) or self.by_lower.get(norm.lower())
        if not real:
            return None
        return self.zf.read(real)

    def get_text(self, path: str):
        data = self.get_bytes(path)
        return decode_smart(data) if data is not None else None


# ============================================================
# Language detection
# ============================================================
def normalize_lang_tag(raw: str) -> str:
    s = str(raw or "").strip().lower().replace("_", "-")
    if not s or s == "und":
        return ""
    if s == "pt" or s.startswith("pt-br"):
        return "pt-BR"
    if s == "pt-pt":
        return "pt-PT"
    if s == "en" or s.startswith("en-us"):
        return "en-US"
    if s.startswith("en-gb"):
        return "en-GB"
    if s.startswith("en"):
        return "en-US"
    if s == "es" or s.startswith("es-"):
        return "es-ES"
    if s == "fr" or s.startswith("fr-"):
        return "fr-FR"
    return raw.strip()


def detect_language(sample_text: str, meta_lang: str) -> str:
    words = re.findall(r"[a-zà-öø-ÿ]+", (sample_text or "").lower()[:18000])
    if len(words) < 40:
        return normalize_lang_tag(meta_lang) or "pt-BR"

    sets = {
        "pt-BR": {"que", "não", "nao", "para", "uma", "com", "por", "mais", "como", "mas", "foi", "você", "voce", "ele", "ela", "seu", "sua", "dos", "das", "isso", "está", "esta", "então", "entao", "também", "tambem", "muito"},
        "en-US": {"the", "and", "that", "with", "for", "was", "this", "have", "from", "they", "would", "there", "their", "what", "about", "which", "when", "were", "been", "into"},
        "es-ES": {"que", "los", "las", "una", "por", "para", "con", "pero", "como", "más", "mas", "muy", "todo", "esta", "había", "habia", "cuando", "sobre", "también", "tambien", "sin"},
        "fr-FR": {"les", "des", "une", "dans", "pour", "que", "qui", "pas", "sur", "plus", "avec", "tout", "mais", "nous", "vous", "elle", "était", "cette", "comme"},
    }
    scores = {k: 0 for k in sets}
    for w in words:
        for lang, vocab in sets.items():
            if w in vocab:
                scores[lang] += 1
        if "ão" in w or "õe" in w or w in ("você", "não", "então"):
            scores["pt-BR"] += 2

    best_lang = max(scores, key=scores.get)
    best_score = scores[best_lang]
    norm_meta = normalize_lang_tag(meta_lang)
    if norm_meta and norm_meta[:2].lower() == best_lang[:2].lower():
        return norm_meta
    if best_score >= 12:
        return best_lang
    return norm_meta or "pt-BR"


# ============================================================
# Editorial / Front-matter / Back-matter Clutter Detector
# ============================================================
EDITORIAL_GUIDE_TYPES = {
    "cover", "title-page", "copyright-page", "colophon", "toc", "loi", "lot",
    "other.titlepage", "other.halftitlepage", "other.copyright", "other.colophon",
}
EDITORIAL_EPUB_TYPES = {
    "cover", "titlepage", "halftitlepage", "copyright-page", "colophon", "imprint",
    "toc", "landmarks", "loi", "lot", "other-credits", "doc-colophon", "doc-credit", "doc-toc",
}
EDITORIAL_NAME_RE = re.compile(
    r"(?:^|[-_ /])(cover|capa|contracapa|backcover|title[-_]?page|folha[-_]?(?:de[-_]?)?rosto|rosto|"
    r"half[-_]?title|frontispicio|copyright|colophon|colofao|creditos?|ficha(?:[-_]?catalografica|[-_]?tecnica)?|"
    r"catalografica|imprint|legal|direitos|expediente|cip|toc|nav|sumario|indice|contents|"
    r"outros[-_]?livros|other[-_]?books|also[-_]?by|alsoby|newsletter|adcard|promo|marketing|catalogo|"
    r"sobre[-_]?a[-_]?editora)(?:$|[-_ .0-9])",
    re.I,
)
CREDIT_FIELD_PATTERNS = [
    re.compile(r"t[íi]tulo original\s*:", re.I),
    re.compile(r"tradu[çc][ãa]o\s*:", re.I),
    re.compile(r"revis[ãa]o\s*:", re.I),
    re.compile(r"pagina[çc][ãa]o\s*:", re.I),
    re.compile(r"diagrama[çc][ãa]o\s*:", re.I),
    re.compile(r"projeto gr[áa]fico\s*:", re.I),
    re.compile(r"prepara[çc][ãa]o(?:\s+de\s+texto)?\s*:", re.I),
    re.compile(r"(?:imagens?\s+de\s+)?capa\s*:", re.I),
    re.compile(r"impress[ãa]o(?:\s+e\s+acabamento)?\s*:", re.I),
    re.compile(r"editora[çc][ãa]o(?:\s+eletr[ôo]nica)?\s*:", re.I),
    re.compile(r"autor[ae]?\s*:", re.I),
    re.compile(r"t[íi]tulo\s*:", re.I),
    re.compile(r"produ[çc][ãa]o(?:\s+editorial)?\s*:", re.I),
]


def score_copyright_text(raw_text: str) -> int:
    text = re.sub(r"\s+", " ", str(raw_text or "")).strip()
    if not text:
        return 0
    score = 0
    if re.search(r"©|\bcopyright\b", text, re.I):
        score += 2
    if re.search(r"todos os direitos reservados|direitos desta edi[çc][ãa]o|all rights reserved|reservados todos os direitos", text, re.I):
        score += 3
    if re.search(r"nenhuma parte deste livro|no part of this (?:book|publication)|reproduzida em qualquer forma|sem permiss[ãa]o por escrito|sem autoriza[çc][ãa]o pr[ée]via", text, re.I):
        score += 3
    if re.search(r"\bisbn\b|dep[óo]sito legal|cataloga[çc][ãa]o na publica[çc][ãa]o|ficha catalogr[áa]fica|\bcip\b|c[âa]mara brasileira do livro|biblioteca nacional", text, re.I):
        score += 3
    if re.search(r"obra de fic[çc][ãa]o|work of fiction|qualquer semelhan[çc]a com pessoas reais|any resemblance to actual persons|mera coincid[êe]ncia", text, re.I):
        score += 2
    if re.search(r"\b(?:www\.|https?://|[a-z0-9._%+-]+@[a-z0-9.-]+\.[a-z]{2,})\b", text, re.I):
        score += 1
    if re.search(r"\b\d+[.ªº]?\s*edi[çc][ãa]o\b|impresso no brasil|impresso em portugal|printed in|solu[çc][õo]es gr[áa]ficas|edi[çc][ãa]o publicada por acordo|agency,?\s*llc", text, re.I):
        score += 1

    hits = sum(1 for pat in CREDIT_FIELD_PATTERNS if pat.search(text))
    score += min(8, hits * 2)
    return score


def normalize_for_compare(s: str) -> str:
    import unicodedata
    nfkd = unicodedata.normalize("NFD", str(s or ""))
    no_acc = "".join(ch for ch in nfkd if unicodedata.category(ch) != "Mn")
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9\s]", " ", no_acc.lower())).strip()


def get_semantic_types(tag) -> set:
    if not isinstance(tag, Tag):
        return set()
    vals = []
    for k, v in tag.attrs.items():
        lk = k.lower()
        if lk in ("epub:type", "role") or lk.endswith(":type"):
            vals.append(" ".join(v) if isinstance(v, list) else str(v))
    return set(" ".join(vals).lower().split())


def is_editorial_section(body: Tag, href: str, item_id: str, guide_type: str, index: int, total_spine: int, title: str, author: str) -> bool:
    plain = re.sub(r"\s+", " ", body.get_text(" ", strip=True)).strip()
    words = plain.split() if plain else []
    word_count = len(words)

    if word_count > 900:
        return False

    if guide_type and guide_type.lower() in EDITORIAL_GUIDE_TYPES:
        return True

    first_child = next((c for c in body.children if isinstance(c, Tag)), None)
    for el in (body, first_child):
        if el is not None and (get_semantic_types(el) & EDITORIAL_EPUB_TYPES):
            return True

    stem = os.path.splitext(os.path.basename(href or ""))[0]
    if EDITORIAL_NAME_RE.search(stem) or EDITORIAL_NAME_RE.search(item_id or ""):
        return True

    if score_copyright_text(plain) >= 4:
        return True

    if 0 < word_count < 600:
        first_head_el = body.find(["h1", "h2", "h3", "p"])
        first_head = first_head_el.get_text(" ", strip=True) if first_head_el else ""
        is_toc_heading = bool(re.match(r"^(sum[áa]rio|[íi]ndice|table of contents|contents)$", first_head, re.I))
        link_len = sum(len(a.get_text(" ", strip=True)) for a in body.find_all("a"))
        if is_toc_heading and (link_len > len(plain) * 0.45 or word_count < 250):
            return True
        if len(plain) > 40 and link_len > len(plain) * 0.72 and (index < 6 or index >= total_spine - 3):
            return True

    if index < 6 and 0 < word_count <= 35:
        title_tokens = {w for w in normalize_for_compare(f"{title} {author}").split() if len(w) > 1}
        boilerplate = {
            "editora", "edicoes", "edicao", "traducao", "traduzido", "por", "de", "da", "do", "das", "dos",
            "um", "uma", "o", "a", "os", "as", "e", "em", "romance", "thriller", "ficcao", "livro", "livros",
            "bestseller", "best", "seller", "internacional", "mundial", "autor", "autora", "volume", "vol",
            "www", "com", "br", "pt", "org", "net", "alma", "intrinseca", "rocco", "planeta", "arqueiro", "companhia",
        }
        leftover = [
            w for w in normalize_for_compare(plain).split()
            if len(w) > 1 and not w.isdigit() and w not in title_tokens and w not in boilerplate
        ]
        if len(leftover) <= 2:
            return True

    if (index < 5 or index >= total_spine - 5) and word_count < 450:
        has_promo = bool(re.search(
            r"outros livros d[aeo] autor|obras d[aeo] autor|tamb[ée]m publicado|also by|other books by|"
            r"conhe[çc]a outros t[íi]tulos|siga-?nos nas redes|cadastre-?se|newsletter|sobre a editora|"
            r"visite o nosso site|visite nosso site|agradece a sua escolha|por dentro dos nossos lan[çc]amentos|"
            r"nossos lan[çc]amentos|saiba mais sobre|editora arqueiro",
            plain,
            re.I,
        ))
        looks_like_story = bool(re.search(r"\b(pr[óo]logo|ep[íi]logo|cap[íi]tulo\s*1|chapter\s*1)\b", plain, re.I))
        if has_promo and not looks_like_story:
            return True

    return False


# ============================================================
# Drop-Cap (Capitular) Recognition Engine
# ============================================================
COMMON_WORDS = set((
    "tudo todos todo toda todas também talvez tempo tinha tenho tentei tentou tentar tornou trouxe trás "
    "quando quem que quase qual quais qualquer quero queria quis "
    "como com cada certo certa começou começar contou chegou chegar casa caso céu cidade coração corpo coisa coisas "
    "naquele naquela naqueles naquelas nada não nem ninguém noite nunca nosso nossa neste nesta nesse nessa num numa nome natural "
    "era eram então eles elas ele ela eu este esta estes estas esse essa esses essas estava estavam estou estão entre enquanto embora existem existe existir "
    "havia hoje houve homem homens hora horas história histórias há "
    "mas mais muito muita muitos muitas mesmo mesma meu minha meus minhas meio menos mundo manhã momento mulher morrer morte "
    "depois desde durante dentro disse dizia dizer dois duas dela dele desta deste dessa desse dia dias deus diante deixa deixou "
    "para pelo pela pelos pelas pode podia poder por porque porém pouco pouca primeiro primeira parecia parece passou pensar pensou penso pessoa pessoas palavra palavras país pai porta "
    "antes agora ainda assim aqui ali além algo alguém algum alguma alguns algumas apenas apesar após através até aquele aquela aquilo amor ano anos água alma "
    "sobre sempre sem ser seria seu sua seus suas sim só sob segundo segunda sendo seja sabia sei senti sentia sentido silêncio sol sonho sombra "
    "uma uns umas um último última único única universo "
    "foi fora foram faz fazia fez ficou fiquei finalmente frente falar falou falta feliz fim "
    "vida vez vezes você vocês voltei voltou voltar veio vim viu ver vivia viver verdade vento voz "
    "já jamais junto juntos jovem janela logo lá longe lugar luz livro livros lembro lembrava "
    "olhou olhei olhar onde ontem outro outra outros outras ou olhos ouvido "
    "bem bom boa bastante brilho busca branco grande grandes gente guerra gosta gostava "
    "isso isto ia iam imagino início instante ideia idade realmente razão repente rua rosto qualidade questão quarto "
    "em as os no na nos nas do da dos das ao aos à às "
    "the there they this that then them their these those though through time too two "
    "when what where while with without would were was way well which who why will "
    "once one only over out our own other old off after again against all almost alone along already also although always and another any around "
    "before behind being below beneath beside between beyond both but because for from first few find found "
    "had has have her here him his how into its just like long little look made many more most much must might morning man men "
    "never new next night not now nothing people perhaps place said same she should since some still such something someone "
    "under until upon very you your yet years"
).split())

VALID_INITIAL_CLUSTERS = {
    "bl", "br", "ch", "cl", "cr", "dr", "fl", "fr", "gl", "gr", "gu", "lh", "nh",
    "pl", "pr", "qu", "tr", "vr", "ps", "pn",
    "sc", "sh", "sk", "sl", "sm", "sn", "sp", "st", "sw", "th", "tw", "wh", "wr", "ph", "kn", "gn",
}
VOWELS = set("aeiouáéíóúâêôãõàüy")
ONE_LETTER_WORDS = {"a", "à", "o", "e", "é", "i", "y"}
BLOCK_TAGS = {"p", "div", "li", "blockquote", "h1", "h2", "h3", "h4", "h5", "h6", "figure", "section", "article", "td", "th"}


def extract_letter_from_alt(alt: str):
    s = str(alt or "").strip()
    if not s or len(s) > 3:
        return None
    m = re.match(r'^([“"‘\'«—–\-]?)([A-Za-zÀ-ÖØ-öø-ÿ])$', s)
    return (m.group(1) + m.group(2).upper()) if m else None


def extract_letter_from_filename(src: str):
    fname = safe_unquote(str(src or "").split("/")[-1]).split("?")[0].split("#")[0]
    stem = os.path.splitext(fname)[0].strip()
    if not stem:
        return None
    if re.match(r"^[A-Za-zÀ-ÖØ-öø-ÿ]$", stem):
        return stem.upper()
    m = re.match(r"^(?:cap(?:itular)?|drop(?:cap)?|dc|ini(?:cial)?|letra|letter|fig[_-]?cap|cap\d+|ch\d+)[-_ ]([A-Za-zÀ-ÖØ-öø-ÿ])$", stem, re.I)
    if m:
        return m.group(1).upper()
    m = re.match(r"^(?:capitular|dropcap|inicial|letra|letter)([A-Za-zÀ-ÖØ-öø-ÿ])$", stem, re.I)
    if m:
        return m.group(1).upper()
    m = re.match(r"^([A-Za-zÀ-ÖØ-öø-ÿ])[-_](?:cap(?:itular)?|drop(?:cap)?|dc|ini(?:cial)?|letra|letter|cinza|gray|grey|black|preto|cor|serif|bold|italic|\d+)$", stem, re.I)
    if m:
        return m.group(1).upper()
    return None


def has_dropcap_class(tag: Tag) -> bool:
    for node in (tag, tag.parent):
        if not isinstance(node, Tag):
            continue
        cls = " ".join(node.get("class") or []) if isinstance(node.get("class"), list) else str(node.get("class") or "")
        nid = str(node.get("id") or "")
        if re.search(r"(capitular|drop[-_]?cap|inicial|first[-_]?letter|letra[-_]?cap|\bcap\b)", (cls + " " + nid).lower()):
            return True
    return False


def should_join_without_space(letter: str, next_word: str, had_whitespace: bool) -> bool:
    if not next_word or not had_whitespace:
        return True
    clean_l = re.sub(r'^[“"‘\'«—–\-]+', "", letter).lower()
    frag = next_word.lower()
    if clean_l not in ONE_LETTER_WORDS:
        return True
    if (clean_l + frag) in COMMON_WORDS and frag not in COMMON_WORDS:
        return True
    if len(frag) == 1 and frag not in ONE_LETTER_WORDS:
        return True
    if re.match(r"^(nt|nd|mb|mp|st|sc|sp|lg|lh|nh|rr|ss|x|z|ct|pt)", frag):
        return True
    return False


def score_candidate_context(letter_upper: str, next_word: str) -> float:
    if not next_word:
        return 0.0
    l = letter_upper.lower()
    frag = next_word.lower()
    if (l + frag) in COMMON_WORDS:
        return 0.24
    c0, c1 = l, frag[0]
    v0, v1 = (c0 in VOWELS), (c1 in VOWELS)
    if v0 != v1:
        return 0.05
    if v0 and v1:
        return 0.02
    if (c0 + c1) in VALID_INITIAL_CLUSTERS:
        return 0.05
    return -0.20


_VISUAL_TEMPLATES = None
_GRID = 24


def _extract_ink_features(rgba_arr):
    h, w, _ = rgba_arr.shape
    if h < 4 or w < 4:
        return None
    border = np.concatenate([
        rgba_arr[0, :, :], rgba_arr[-1, :, :],
        rgba_arr[:, 0, :], rgba_arr[:, -1, :],
    ], axis=0).astype(np.float32)
    bg = border.mean(axis=0)

    if bg[3] < 128:
        ink = rgba_arr[:, :, 3].astype(np.float32)
    else:
        diff = rgba_arr[:, :, :3].astype(np.float32) - bg[:3]
        ink = np.sqrt((diff * diff).sum(axis=2))

    max_ink = float(ink.max())
    if max_ink < 8.0:
        return None

    thresh = max_ink * 0.28
    mask = ink >= thresh
    ys, xs = np.where(mask)
    if len(xs) == 0 or len(ys) == 0:
        return None

    x0, x1 = int(xs.min()), int(xs.max())
    y0, y1 = int(ys.min()), int(ys.max())
    cw, ch = x1 - x0 + 1, y1 - y0 + 1
    if cw < 2 or ch < 2:
        return None

    crop = np.where(mask[y0:y1 + 1, x0:x1 + 1], np.clip(ink[y0:y1 + 1, x0:x1 + 1] / max_ink, 0.0, 1.0), 0.0)
    pil_crop = Image.fromarray((crop * 255).astype(np.uint8), mode="L").resize((_GRID, _GRID), Image.Resampling.BILINEAR)
    vec = np.asarray(pil_crop, dtype=np.float32).reshape(-1) / 255.0
    norm = float(np.linalg.norm(vec))
    if norm == 0.0:
        return None
    vec /= norm
    return vec, (cw / ch)


def _get_visual_templates():
    global _VISUAL_TEMPLATES
    if _VISUAL_TEMPLATES is not None:
        return _VISUAL_TEMPLATES
    if not HAS_VISUAL_OCR:
        _VISUAL_TEMPLATES = []
        return _VISUAL_TEMPLATES

    font_paths = [
        r"C:\Windows\Fonts\georgia.ttf",
        r"C:\Windows\Fonts\georgiai.ttf",
        r"C:\Windows\Fonts\times.ttf",
        r"C:\Windows\Fonts\timesbd.ttf",
        r"C:\Windows\Fonts\arial.ttf",
    ]
    fonts = []
    for fp in font_paths:
        if os.path.isfile(fp):
            try:
                fonts.append(ImageFont.truetype(fp, 52))
            except Exception:
                pass
    if not fonts:
        fonts.append(ImageFont.load_default())

    templates = []
    chars = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz"
    for ch in chars:
        upper = ch.upper()
        for font in fonts:
            im = Image.new("RGBA", (80, 80), (255, 255, 255, 0))
            draw = ImageDraw.Draw(im)
            draw.text((40, 40), ch, fill=(0, 0, 0, 255), font=font, anchor="mm")
            feat = _extract_ink_features(np.asarray(im))
            if feat is not None:
                templates.append((upper, feat[0], feat[1]))

    _VISUAL_TEMPLATES = templates
    return templates


def recognize_dropcap_visually(img_bytes: bytes, next_word: str):
    if not HAS_VISUAL_OCR or not img_bytes:
        return None
    try:
        im = Image.open(io.BytesIO(img_bytes)).convert("RGBA")
        im.thumbnail((256, 256))
        feat = _extract_ink_features(np.asarray(im))
        if feat is None:
            return None
        vec, aspect = feat
        templates = _get_visual_templates()
        if not templates:
            return None

        best_vis = {}
        for letter, t_vec, t_asp in templates:
            dot = float(np.dot(vec, t_vec))
            ar_sim = min(aspect, t_asp) / max(aspect, t_asp)
            vis = 0.80 * dot + 0.20 * ar_sim
            if letter not in best_vis or vis > best_vis[letter]:
                best_vis[letter] = vis

        best_letter = max(best_vis, key=lambda l: best_vis[l] + score_candidate_context(l, next_word))
        return best_letter
    except Exception:
        return None


# ============================================================
# DOM Helpers for Drop-Cap Detection & Cleaning
# ============================================================
def find_block_container(tag: Tag, stop_at: Tag) -> Tag:
    cur = tag.parent
    while isinstance(cur, Tag) and cur is not stop_at:
        if (cur.name or "").lower() in BLOCK_TAGS:
            return cur
        cur = cur.parent
    return stop_at


def get_text_before_in_container(container: Tag, target: Tag) -> str:
    parts = []
    found = False

    def walk(node):
        nonlocal found
        if found:
            return
        if node is target:
            found = True
            return
        if isinstance(node, NavigableString):
            parts.append(str(node))
        elif isinstance(node, Tag):
            for c in node.children:
                walk(c)

    walk(container)
    return "".join(parts)


def get_following_text_info(container: Tag, target: Tag):
    seen = False
    had_ws = False
    first_non_ws = None
    all_after = []

    def walk(node):
        nonlocal seen, had_ws, first_non_ws
        if node is target:
            seen = True
            return
        if seen and isinstance(node, NavigableString):
            val = str(node)
            all_after.append(val)
            if first_non_ws is None:
                if val.strip() == "":
                    if len(val) > 0:
                        had_ws = True
                else:
                    if val[:1].isspace():
                        had_ws = True
                    first_non_ws = node
        elif isinstance(node, Tag):
            for c in node.children:
                walk(c)

    walk(container)
    trimmed = "".join(all_after).replace("\u00a0", " ").lstrip()
    m = re.match(r"^([A-Za-zÀ-ÖØ-öø-ÿ]+)", trimmed)
    return {
        "had_ws": had_ws,
        "first_non_ws": first_non_ws,
        "trimmed": trimmed,
        "first_word": m.group(1) if m else "",
    }


def next_non_empty_sibling(tag: Tag):
    cur = tag.find_next_sibling()
    while cur is not None:
        if isinstance(cur, Tag):
            txt = re.sub(r"[\s\u00a0]+", "", cur.get_text())
            if txt or cur.find("img"):
                return cur
        cur = cur.find_next_sibling()
    return None


def first_non_empty_text_node(tag: Tag):
    for desc in tag.descendants:
        if isinstance(desc, NavigableString) and str(desc).strip():
            return desc
    return None


def clean_tag_tree(body: Tag):
    """Strip noise attributes, unwrap bare <span>s, remove soft hyphens and empty tags."""
    skip_tags = {"script", "style", "link", "meta", "title", "noscript", "iframe", "object", "embed", "svg"}
    keep_attrs = {"id", "href", "src", "alt", "colspan", "rowspan", "target", "rel", "start"}

    for el in list(body.find_all(skip_tags)):
        el.decompose()

    # Remove soft hyphens from text nodes
    for node in list(body.descendants):
        if isinstance(node, NavigableString) and "\u00ad" in str(node):
            node.replace_with(str(node).replace("\u00ad", ""))

    # Clean attributes & unwrap bare spans so split words (drop-cap + rest) merge cleanly
    for el in list(body.find_all(True)):
        if el.decomposed:
            continue
        tag_name = (el.name or "").lower()
        if tag_name == "span" and not el.get("id"):
            el.unwrap()
            continue
        el.attrs = {k: v for k, v in el.attrs.items() if k.lower() in keep_attrs and v}

    # Prune empty elements bottom-up
    keep_void = {"img", "br", "hr"}
    for el in reversed(list(body.find_all(True))):
        if el.decomposed or (el.name or "").lower() in keep_void:
            continue
        if el.find(["img", "hr"]):
            continue
        txt = re.sub(r"[\s\u00a0\u200b]+", "", el.get_text())
        if not txt:
            el.decompose()


# ============================================================
# Main EPUB -> Clean HTML Converter
# ============================================================
def read_epub_quick_meta(epub_path: str) -> dict:
    """Quickly read title & author from an EPUB for menu display."""
    fallback = clean_filename_title(epub_path)
    try:
        with EpubArchive(epub_path) as epub:
            opf_path = ""
            c_xml = epub.get_text("META-INF/container.xml")
            if c_xml:
                csoup = BeautifulSoup(c_xml, "xml")
                rf = csoup.find("rootfile")
                if rf and rf.get("full-path"):
                    opf_path = normalize_zip_path(safe_unquote(rf["full-path"]))
            if not opf_path:
                opf_path = next((p for p in epub.list_paths() if p.lower().endswith(".opf")), "")
            if opf_path:
                opf_xml = epub.get_text(opf_path)
                if opf_xml:
                    osoup = BeautifulSoup(opf_xml, "xml")
                    t_el = osoup.find(re.compile(r"(?:^|:)title$", re.I))
                    c_el = osoup.find(re.compile(r"(?:^|:)creator$", re.I))
                    title = re.sub(r"\s+", " ", t_el.get_text(strip=True)) if t_el else fallback
                    author = re.sub(r"\s+", " ", c_el.get_text(strip=True)) if c_el else ""
                    return {"title": title or fallback, "author": author}
    except Exception:
        pass
    return {"title": fallback, "author": ""}


def build_clean_book_html(title: str, lang: str, sections_html: list, total_words: int) -> str:
    storage_key = f"livro_pos_{urllib.parse.quote(title[:80], safe='')}_{total_words}"
    joined_sections = "\n\n".join(sections_html)
    safe_title = html_lib.escape(title)
    safe_lang = html_lib.escape(lang or "pt-BR")

    return f"""<!DOCTYPE html>
<html lang="{safe_lang}">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  <title>{safe_title}</title>
  <style>
    body {{
      max-width: 720px;
      margin: 0 auto;
      padding: 40px 20px 80px;
      font-family: Georgia, Cambria, "Times New Roman", serif;
      font-size: 20px;
      line-height: 1.75;
      color: #1f1d1a;
      background: #fbf9f5;
    }}
    @media (prefers-color-scheme: dark) {{
      body {{ color: #e8e3db; background: #161514; }}
      a {{ color: #6cd4ba; }}
      #btnBack {{ background: #26231f; color: #f3efe8; border-color: #3e3932; }}
    }}
    section {{ margin-bottom: 3em; }}
    h1, h2, h3, h4, h5, h6 {{ line-height: 1.3; margin: 1.5em 0 0.6em; }}
    p {{ margin: 0 0 1em; overflow-wrap: break-word; }}
    blockquote {{ margin: 1.2em 0; padding-left: 1.2em; border-left: 3px solid currentColor; opacity: 0.85; font-style: italic; }}
    img {{ max-width: 100%; height: auto; display: block; margin: 1.2em auto; }}
    hr {{ border: none; border-top: 1px solid currentColor; opacity: 0.2; margin: 2em auto; width: 40%; }}
    .reading-spot {{
      border-radius: 6px;
      background: rgba(29, 91, 76, 0.16);
      box-shadow: 0 0 0 6px rgba(29, 91, 76, 0.16);
      transition: background 1.2s ease, box-shadow 1.2s ease;
    }}
    #btnBack {{
      display: none;
      position: fixed;
      right: 20px;
      bottom: 20px;
      z-index: 99;
      width: 44px;
      height: 44px;
      padding: 0;
      border-radius: 50%;
      border: 1px solid #d9d2c5;
      background: #ffffff;
      color: #1f1d1a;
      box-shadow: 0 4px 14px rgba(0, 0, 0, 0.14);
      cursor: pointer;
      align-items: center;
      justify-content: center;
      opacity: 0.82;
      transition: opacity 0.18s ease, transform 0.15s ease;
    }}
    #btnBack.show {{ display: inline-flex; }}
    #btnBack:hover {{ opacity: 1; transform: translateY(-1px); }}
    @media print {{ #btnBack {{ display: none !important; }} }}
  </style>
</head>
<body>
  <main>
{joined_sections}
  </main>
  <button type="button" id="btnBack" aria-hidden="true" tabindex="-1" title="Voltar para onde estava lendo">
    <svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="m19 21-7-4-7 4V5a2 2 0 0 1 2-2h10a2 2 0 0 1 2 2v16z"/></svg>
  </button>
  <script>
    (() => {{
      const KEY = {json.dumps(storage_key)};
      const btn = document.getElementById('btnBack');
      const blocks = Array.from(document.querySelectorAll('main p, main h1, main h2, main h3, main h4, main h5, main h6, main blockquote, main li'));
      if (!blocks.length || !btn) return;

      let savedIdx = -1;
      try {{
        const raw = localStorage.getItem(KEY);
        if (raw !== null) {{
          const n = parseInt(raw, 10);
          if (!Number.isNaN(n) && n >= 0 && n < blocks.length) savedIdx = n;
        }}
      }} catch {{}}

      let unlocked = savedIdx <= 0;
      let highlightTimer = null;

      function updateBtn() {{
        btn.classList.toggle('show', savedIdx >= 0);
      }}

      function savePos(idx) {{
        if (idx < 0 || idx >= blocks.length) return;
        savedIdx = idx;
        try {{ localStorage.setItem(KEY, String(idx)); }} catch {{}}
        updateBtn();
      }}

      function getCurrentVisibleIdx() {{
        for (let i = 0; i < blocks.length; i++) {{
          const r = blocks[i].getBoundingClientRect();
          if (r.bottom > 80) return i;
        }}
        return blocks.length - 1;
      }}

      function markFromEvent(e) {{
        const el = e.target && e.target.closest ? e.target.closest('main p, main h1, main h2, main h3, main h4, main h5, main h6, main blockquote, main li') : null;
        if (!el) return;
        const idx = blocks.indexOf(el);
        if (idx >= 0) {{
          unlocked = true;
          savePos(idx);
        }}
      }}

      document.addEventListener('contextmenu', markFromEvent);
      document.addEventListener('click', (e) => {{
        if (e.target.closest && e.target.closest('#btnBack')) return;
        markFromEvent(e);
      }});

      let scrollTimer = null;
      window.addEventListener('scroll', () => {{
        clearTimeout(scrollTimer);
        scrollTimer = setTimeout(() => {{
          if (!unlocked) {{
            if (window.scrollY > 250) unlocked = true;
            else return;
          }}
          const cur = getCurrentVisibleIdx();
          if (cur > savedIdx || savedIdx < 0) savePos(cur);
        }}, 800);
      }}, {{ passive: true }});

      btn.addEventListener('click', () => {{
        if (savedIdx < 0 || !blocks[savedIdx]) return;
        unlocked = true;
        const el = blocks[savedIdx];
        el.scrollIntoView({{ behavior: 'smooth', block: 'center' }});
        el.classList.add('reading-spot');
        clearTimeout(highlightTimer);
        highlightTimer = setTimeout(() => el.classList.remove('reading-spot'), 2400);
      }});

      updateBtn();
    }})();
  </script>
</body>
</html>"""


def convert_epub_file(epub_path: str, output_root: str = OUTPUT_DIR) -> dict:
    """Convert an EPUB file into a clean standalone HTML saved at output/<Title>/<Title>.html."""
    with EpubArchive(epub_path) as epub:
        opf_path = ""
        c_xml = epub.get_text("META-INF/container.xml")
        if c_xml:
            csoup = BeautifulSoup(c_xml, "xml")
            rf = csoup.find("rootfile")
            if rf and rf.get("full-path"):
                opf_path = normalize_zip_path(safe_unquote(rf["full-path"]))
        if not opf_path:
            opf_path = next((p for p in epub.list_paths() if p.lower().endswith(".opf")), "")
        if not opf_path:
            raise RuntimeError("Arquivo .opf não encontrado dentro do EPUB.")

        opf_xml = epub.get_text(opf_path)
        if not opf_xml:
            raise RuntimeError(f"Falha ao ler pacote OPF: {opf_path}")

        osoup = BeautifulSoup(opf_xml, "xml")
        opf_dir = posixpath.dirname(opf_path)

        t_els = osoup.find_all(re.compile(r"(?:^|:)title$", re.I))
        c_els = osoup.find_all(re.compile(r"(?:^|:)creator$", re.I))
        l_els = osoup.find_all(re.compile(r"(?:^|:)language$", re.I))

        title = next((re.sub(r"\s+", " ", e.get_text(strip=True)) for e in t_els if e.get_text(strip=True)), "")
        if not title:
            title = clean_filename_title(epub_path)
        author = ", ".join(re.sub(r"\s+", " ", e.get_text(strip=True)) for e in c_els if e.get_text(strip=True))
        meta_lang = next((e.get_text(strip=True) for e in l_els if e.get_text(strip=True)), "")

        manifest = {}
        for item in osoup.find_all("item"):
            iid = item.get("id") or ""
            href = resolve_epub_path(opf_dir, item.get("href") or "")
            props = set((item.get("properties") or "").lower().split())
            manifest[iid] = {"id": iid, "href": href, "mediaType": (item.get("media-type") or "").lower(), "props": props}

        spine_items = []
        for ref in osoup.find_all("itemref"):
            it = manifest.get(ref.get("idref") or "")
            if it and it["href"]:
                spine_items.append(it)
        if not spine_items:
            raise RuntimeError("Nenhum capítulo encontrado no spine do EPUB.")

        spine_index_by_path = {it["href"].lower(): idx + 1 for idx, it in enumerate(spine_items)}

        guide_type_by_path = {}
        for ref in osoup.find_all("reference"):
            gt = (ref.get("type") or "").lower()
            gh = resolve_epub_path(opf_dir, ref.get("href") or "")
            if gt and gh:
                guide_type_by_path[gh.lower()] = gt

        sections_html = []
        dropcaps_log = []
        skipped_editorial = 0
        total_words = 0
        lang_sample = []
        lang_sample_len = 0

        for i, item in enumerate(spine_items):
            cap_num = i + 1
            raw_html = epub.get_text(item["href"])
            if not raw_html:
                continue

            soup = BeautifulSoup(raw_html, "lxml")
            body = soup.body or soup
            chapter_dir = posixpath.dirname(item["href"])

            # 1. Skip editorial front/back matter
            if len(spine_items) > 1:
                gtype = guide_type_by_path.get(item["href"].lower(), "")
                if is_editorial_section(body, item["href"], item["id"], gtype, i, len(spine_items), title, author):
                    skipped_editorial += 1
                    continue

            # 2. Remove scripts, styles, pagebreaks, hidden elements, inline editorial blocks
            for el in list(body.find_all(["script", "style", "link", "meta", "title", "noscript", "iframe", "object", "embed"])):
                el.decompose()

            for el in list(body.find_all(True)):
                if el.decomposed:
                    continue
                sem = get_semantic_types(el)
                cls = " ".join(el.get("class") or []) if isinstance(el.get("class"), list) else str(el.get("class") or "")
                cls_low = cls.lower()
                if "pagebreak" in sem or "doc-pagebreak" in sem or re.search(r"\b(pagebreak|page-break|page-number|pagenum)\b", cls_low):
                    el.decompose()
                    continue
                if (sem & {"copyright-page", "colophon", "imprint", "doc-colophon", "doc-credit"}) or re.search(
                    r"\b(copyright|colophon|colofao|ficha[-_]?catalografica|creditos|credits)\b", cls_low
                ):
                    if len(el.get_text(" ", strip=True).split()) < 500:
                        el.decompose()
                        continue
                style_attr = str(el.get("style") or "").lower()
                if re.search(r"display\s*:\s*none|visibility\s*:\s*hidden", style_attr) or el.has_attr("hidden"):
                    el.decompose()

            # Strip inline copyright paragraphs dumped before first heading in early chapters
            if i < 4:
                first_h = body.find(["h1", "h2"])
                if first_h and first_h.parent is body:
                    pre_nodes = []
                    pre_text = []
                    for sib in list(body.children):
                        if sib is first_h:
                            break
                        if isinstance(sib, Tag):
                            pre_nodes.append(sib)
                            pre_text.append(sib.get_text(" ", strip=True))
                    joined_pre = " ".join(pre_text)
                    if pre_nodes and len(joined_pre.split()) < 450 and score_copyright_text(joined_pre) >= 6:
                        for n in pre_nodes:
                            n.decompose()

            # 3. Convert SVG <image> wrappers to <img> before drop-cap detection
            for svg in list(body.find_all("svg")):
                img_el = svg.find("image")
                if img_el:
                    href = img_el.get("xlink:href") or img_el.get("href") or ""
                    if href:
                        new_img = soup.new_tag("img", src=href, alt=svg.get("aria-label") or "")
                        svg.replace_with(new_img)
                    else:
                        svg.decompose()
                else:
                    svg.decompose()

            # 4. Detect & convert drop-cap (capitular) images to text
            for img in list(body.find_all("img")):
                if img.decomposed:
                    continue
                raw_src = img.get("src") or ""
                alt_letter = extract_letter_from_alt(img.get("alt") or img.get("title") or "")
                file_letter = extract_letter_from_filename(raw_src)
                class_hint = has_dropcap_class(img)

                block = find_block_container(img, body)
                text_before = re.sub(r"[\s\u00a0]+", "", get_text_before_in_container(block, img))
                after_info = get_following_text_info(block, img)

                is_inline_start = (
                    block is not body
                    and bool(re.match(r'^[“"‘\'«—–\-]*$', text_before))
                    and len(after_info["trimmed"]) > 0
                )

                mode = None
                target_p = None
                next_word = ""
                had_ws = False
                preview_tail = ""

                if is_inline_start:
                    fw = after_info["first_word"]
                    starts_lower = bool(re.match(r"^[a-zà-öø-ÿ]", fw))
                    starts_upper = bool(re.match(r"^[A-ZÀ-ÖØ-Þ]{2,}", fw))
                    if starts_lower or alt_letter or file_letter or class_hint or (not after_info["had_ws"] and (fw or starts_upper)):
                        mode = "inline"
                        next_word = fw
                        had_ws = after_info["had_ws"]
                        preview_tail = after_info["trimmed"][:55]
                elif block is not body and not text_before and not after_info["trimmed"]:
                    nxt = next_non_empty_sibling(block)
                    if nxt is not None:
                        nxt_text = re.sub(r"[\s\u00a0]+", " ", nxt.get_text()).lstrip()
                        m = re.match(r"^([A-Za-zÀ-ÖØ-öø-ÿ]+)", nxt_text)
                        fw = m.group(1) if m else ""
                        if re.match(r"^[a-zà-öø-ÿ]", fw) or ((alt_letter or file_letter or class_hint) and fw):
                            mode = "preceding-block"
                            target_p = nxt
                            next_word = fw
                            had_ws = True
                            preview_tail = nxt_text[:55]

                if not mode:
                    continue

                # Skip social-media / website icons sitting next to URLs or handles (e.g. alihazelwood.com, @author)
                if re.match(r"^(?:https?://|www\.|@|[a-z0-9-]+\.(?:com|br|pt|org|net)\b)", preview_tail, re.I):
                    continue

                letter = alt_letter or file_letter
                if not letter and raw_src and not raw_src.startswith("data:"):
                    resolved_img = resolve_epub_path(chapter_dir, raw_src)
                    img_bytes = epub.get_bytes(resolved_img) if resolved_img else None
                    if img_bytes:
                        letter = recognize_dropcap_visually(img_bytes, next_word)
                if not letter:
                    continue

                join_no_space = should_join_without_space(letter, next_word, had_ws)
                replacement = letter + ("" if join_no_space else " ")

                if mode == "inline":
                    if join_no_space:
                        sib = img.next_sibling
                        while isinstance(sib, NavigableString) and str(sib).strip() == "":
                            nxt_sib = sib.next_sibling
                            sib.extract()
                            sib = nxt_sib
                        fnw = after_info["first_non_ws"]
                        if fnw is not None and str(fnw)[:1].isspace():
                            fnw.replace_with(str(fnw).lstrip())
                    img.replace_with(NavigableString(replacement))
                elif mode == "preceding-block" and target_p is not None:
                    ft = first_non_empty_text_node(target_p)
                    if ft is not None:
                        ft.replace_with(replacement + str(ft).lstrip(" \t\r\n\u00a0"))
                    else:
                        target_p.insert(0, NavigableString(replacement))
                    img.decompose()

                dropcaps_log.append(f"{replacement}{preview_tail}")

            # 5. Remove all remaining (non-drop-cap) images for clean book-only HTML
            for img in list(body.find_all("img")):
                img.decompose()

            # 6. Prefix IDs & rewrite internal links
            for el in body.find_all(attrs={"id": True}):
                el["id"] = f"c{cap_num}-{el['id']}"

            for a in body.find_all("a", href=True):
                href = (a.get("href") or "").strip()
                if not href:
                    continue
                if re.match(r"^(https?:|mailto:)", href, re.I):
                    a["target"] = "_blank"
                    a["rel"] = "noopener noreferrer"
                elif href.startswith("#"):
                    a["href"] = f"#c{cap_num}-{href[1:]}"
                else:
                    parts = href.split("#", 1)
                    tpath = resolve_epub_path(chapter_dir, parts[0])
                    tcap = spine_index_by_path.get(tpath.lower())
                    if tcap:
                        a["href"] = f"#c{tcap}-{parts[1]}" if len(parts) == 2 else f"#cap-{tcap}"
                    else:
                        del a["href"]

            # 7. Final DOM cleanup
            clean_tag_tree(body)

            plain = re.sub(r"\s+", " ", body.get_text(" ", strip=True)).strip()
            if not plain:
                continue

            total_words += len(plain.split())
            if lang_sample_len < 18000 and len(plain) > 40:
                lang_sample.append(plain)
                lang_sample_len += len(plain)

            inner = "".join(str(c) for c in body.contents).strip()
            if inner:
                sections_html.append(f'    <section id="cap-{cap_num}">\n{inner}\n    </section>')

        if not sections_html:
            raise RuntimeError("Não encontrei texto legível neste EPUB (pode estar protegido por DRM).")

        final_lang = detect_language(" ".join(lang_sample), meta_lang)
        html_out = build_clean_book_html(title, final_lang, sections_html, total_words)

        folder_name = safe_book_name(title)
        book_dir = os.path.join(output_root, folder_name)
        os.makedirs(book_dir, exist_ok=True)
        html_path = os.path.join(book_dir, folder_name + ".html")
        with open(html_path, "w", encoding="utf-8") as f:
            f.write(html_out)

        return {
            "title": title,
            "author": author,
            "lang": final_lang,
            "totalWords": total_words,
            "skippedEditorial": skipped_editorial,
            "dropCaps": dropcaps_log,
            "htmlPath": html_path,
            "relHtmlPath": os.path.relpath(html_path, BASE_DIR),
            "sizeBytes": os.path.getsize(html_path),
        }


# ============================================================
# Interactive CLI Menu (1-epub-para-html.bat)
# ============================================================
def discover_epubs() -> list:
    os.makedirs(LIVROS_DIR, exist_ok=True)
    os.makedirs(OUTPUT_DIR, exist_ok=True)
    epubs = []
    for root, _, files in os.walk(LIVROS_DIR):
        for fn in sorted(files, key=lambda s: s.lower()):
            if fn.lower().endswith(".epub"):
                full = os.path.join(root, fn)
                meta = read_epub_quick_meta(full)
                folder = safe_book_name(meta["title"])
                out_html = os.path.join(OUTPUT_DIR, folder, folder + ".html")
                epubs.append({
                    "path": full,
                    "filename": fn,
                    "title": meta["title"],
                    "author": meta["author"],
                    "size": os.path.getsize(full),
                    "hasHtml": os.path.isfile(out_html),
                    "outRel": os.path.relpath(out_html, BASE_DIR),
                })
    return epubs


def run_cli():
    while True:
        os.system("cls" if os.name == "nt" else "clear")
        epubs = discover_epubs()

        print("=" * 64)
        print("  1. CONVERTER EPUB -> HTML LIMPO")
        print("=" * 64)
        print(f"  Pasta de entrada: {LIVROS_DIR}")
        print(f"  Pasta de saida:   {OUTPUT_DIR}")
        print("-" * 64)

        if epubs:
            print("  Arquivos .epub encontrados em livros/:")
            print()
            for idx, b in enumerate(epubs, 1):
                status = "[HTML pronto]" if b["hasHtml"] else "[nao convertido]"
                author_str = f" — {b['author']}" if b["author"] else ""
                print(f"   [{idx}] {b['title']}{author_str}")
                print(f"       {b['filename']} ({format_size(b['size'])})  {status}")
            print()
        else:
            print("  Nenhum arquivo .epub encontrado na pasta livros/!")
            print(f"  Coloque seus arquivos .epub em: {LIVROS_DIR}")
            print()

        print("-" * 64)
        print("  [T] Converter TODOS os livros ainda nao convertidos")
        print("  [O] Abrir pasta output/ no Windows Explorer")
        print("  [R] Atualizar lista")
        print("  [0] Sair")
        print("=" * 64)

        try:
            choice = input("\nEscolha o numero do livro (ou T/O/R/0): ").strip()
        except (EOFError, KeyboardInterrupt):
            return

        low = choice.lower()
        if low in ("0", "q", "sair"):
            return
        if low in ("", "r"):
            continue
        if low == "o":
            if os.name == "nt":
                os.startfile(OUTPUT_DIR)
            continue

        if low == "t":
            targets = [b for b in epubs if not b["hasHtml"]]
            if not targets:
                print("\nTodos os livros de livros/ ja estao convertidos em output/!")
                input("Pressione Enter para continuar...")
                continue
            print()
            for b in targets:
                print(f"Convertendo: {b['title']}...")
                try:
                    res = convert_epub_file(b["path"])
                    print(f"  [OK] {res['relHtmlPath']} ({res['totalWords']:,} palavras, voz: {res['lang']})".replace(",", "."))
                except Exception as exc:
                    print(f"  [ERRO] {b['filename']}: {exc}")
            input("\nPronto! Pressione Enter para voltar ao menu...")
            continue

        if not choice.isdigit():
            continue
        idx = int(choice) - 1
        if idx < 0 or idx >= len(epubs):
            print("\nNumero invalido.")
            time.sleep(1.0)
            continue

        chosen = epubs[idx]
        print(f"\nConvertendo '{chosen['title']}'...")
        try:
            res = convert_epub_file(chosen["path"])
            print()
            print("=" * 64)
            print("  [PRONTO] HTML limpo criado com sucesso!")
            print(f"  Salvo em:   {res['relHtmlPath']} ({format_size(res['sizeBytes'])})")
            print(f"  Palavras:   {res['totalWords']:,} ({format_duration(res['totalWords'])} de audio)".replace(",", "."))
            print(f"  Idioma:     {res['lang']}")
            if res["skippedEditorial"]:
                print(f"  Limpeza:    {res['skippedEditorial']} paginas editoriais/creditos removidas")
            if res["dropCaps"]:
                print(f"  Capitulares: {len(res['dropCaps'])} letras em imagem -> texto:")
                for sample in res["dropCaps"][:5]:
                    print(f"               • {sample}...")
                if len(res["dropCaps"]) > 5:
                    print(f"               (+ {len(res['dropCaps']) - 5} outras)")
            print("=" * 64)
            ans = input("\nAbrir o HTML no navegador agora? [s/N]: ").strip().lower()
            if ans in ("s", "sim", "y"):
                webbrowser.open("file:///" + res["htmlPath"].replace("\\", "/"))
        except Exception as exc:
            print(f"\n[ERRO] Falha ao converter: {exc}")
            input("\nPressione Enter para voltar ao menu...")


if __name__ == "__main__":
    run_cli()
