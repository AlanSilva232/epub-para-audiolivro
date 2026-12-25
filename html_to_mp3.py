#!/usr/bin/env python3
"""
Conversor interativo HTML -> Audiolivro MP3 usando as vozes neurais do Microsoft Edge (edge-tts).
Detecta os livros HTML na pasta output/ e salva o .mp3 na mesma pasta de cada livro.
"""

import asyncio
import hashlib
import html.parser
import os
import random
import re
import shutil
import struct
import sys
import threading
import time

try:
    import edge_tts
    HAS_EDGE_TTS = True
except ImportError:
    HAS_EDGE_TTS = False

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
OUTPUT_DIR = os.path.join(BASE_DIR, "output")

CURATED_VOICES = [
    {"id": "pt-BR-ThalitaMultilingualNeural", "label": "Thalita — Português (Brasil, natural)", "lang": "pt-BR"},
    {"id": "pt-BR-FranciscaNeural", "label": "Francisca — Português (Brasil, feminina)", "lang": "pt-BR"},
    {"id": "pt-BR-AntonioNeural", "label": "Antonio — Português (Brasil, masculino)", "lang": "pt-BR"},
    {"id": "pt-BR-GiovannaNeural", "label": "Giovanna — Português (Brasil, feminina)", "lang": "pt-BR"},
    {"id": "pt-BR-HumbertoNeural", "label": "Humberto — Português (Brasil, masculino)", "lang": "pt-BR"},
    {"id": "pt-PT-RaquelNeural", "label": "Raquel — Português (Portugal, feminina)", "lang": "pt-PT"},
    {"id": "pt-PT-DuarteNeural", "label": "Duarte — Português (Portugal, masculino)", "lang": "pt-PT"},
    {"id": "en-US-AvaMultilingualNeural", "label": "Ava — Inglês (EUA, feminina)", "lang": "en-US"},
    {"id": "en-US-AndrewMultilingualNeural", "label": "Andrew — Inglês (EUA, masculino)", "lang": "en-US"},
    {"id": "es-ES-ElviraNeural", "label": "Elvira — Espanhol (feminina)", "lang": "es-ES"},
    {"id": "es-ES-AlvaroNeural", "label": "Alvaro — Espanhol (masculino)", "lang": "es-ES"},
    {"id": "fr-FR-DeniseNeural", "label": "Denise — Francês (feminina)", "lang": "fr-FR"},
]

SPEED_OPTIONS = [
    ("0.85x", "-15%"),
    ("1.0x (normal)", "+0%"),
    ("1.1x", "+10%"),
    ("1.25x", "+25%"),
    ("1.5x", "+50%"),
]


class BookHtmlTextExtractor(html.parser.HTMLParser):
    """Extract clean paragraphs, title, and lang from a book HTML file (ignoring scripts/styles/buttons)."""

    BLOCK_TAGS = {"p", "h1", "h2", "h3", "h4", "h5", "h6", "blockquote", "li", "section", "div", "br", "hr"}
    SKIP_TAGS = {"script", "style", "button", "svg", "nav", "aside", "noscript"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.lang = "pt-BR"
        self.title = ""
        self._in_title = False
        self._in_main = False
        self._has_main = False
        self._in_body = False
        self._skip_depth = 0
        self._buf = []
        self._body_paragraphs = []
        self._main_paragraphs = []

    def _flush(self):
        text = re.sub(r"\s+", " ", "".join(self._buf)).strip()
        self._buf = []
        if not text:
            return
        if self._in_main:
            self._main_paragraphs.append(text)
        if self._in_body:
            self._body_paragraphs.append(text)

    def handle_starttag(self, tag, attrs):
        tag = tag.lower()
        attr_map = dict(attrs)
        if tag == "html" and attr_map.get("lang"):
            self.lang = attr_map["lang"].strip()
        elif tag == "title":
            self._in_title = True
        elif tag == "body":
            self._in_body = True
        elif tag == "main":
            self._has_main = True
            self._in_main = True
        elif tag in self.SKIP_TAGS:
            self._skip_depth += 1
        elif tag in self.BLOCK_TAGS and self._skip_depth == 0:
            self._flush()

    def handle_endtag(self, tag):
        tag = tag.lower()
        if tag == "title":
            self._in_title = False
        elif tag == "main":
            self._flush()
            self._in_main = False
        elif tag == "body":
            self._flush()
            self._in_body = False
        elif tag in self.SKIP_TAGS:
            if self._skip_depth > 0:
                self._skip_depth -= 1
        elif tag in self.BLOCK_TAGS and self._skip_depth == 0:
            self._flush()

    def handle_data(self, data):
        if self._in_title:
            self.title += data
            return
        if self._skip_depth > 0 or not self._in_body:
            return
        self._buf.append(data)

    @property
    def paragraphs(self):
        return self._main_paragraphs if self._has_main else self._body_paragraphs


def parse_html_book_file(html_path: str) -> dict:
    with open(html_path, "r", encoding="utf-8", errors="replace") as f:
        raw = f.read()
    parser = BookHtmlTextExtractor()
    parser.feed(raw)
    parser.close()
    paragraphs = parser.paragraphs
    word_count = sum(len(p.split()) for p in paragraphs)
    stem = os.path.splitext(os.path.basename(html_path))[0]
    title = re.sub(r"\s+", " ", parser.title).strip() or stem
    return {
        "title": title,
        "lang": parser.lang or "pt-BR",
        "paragraphs": paragraphs,
        "wordCount": word_count,
    }


def discover_html_books() -> list:
    """Scan output/<Book>/*.html (and loose output/*.html) and return metadata for each book."""
    os.makedirs(OUTPUT_DIR, exist_ok=True)
    found = []

    for entry in sorted(os.listdir(OUTPUT_DIR), key=lambda s: s.lower()):
        full = os.path.join(OUTPUT_DIR, entry)
        if os.path.isdir(full):
            html_files = sorted(f for f in os.listdir(full) if f.lower().endswith((".html", ".htm")))
            for hf in html_files:
                hpath = os.path.join(full, hf)
                stem = os.path.splitext(hf)[0]
                mpath = os.path.join(full, stem + ".mp3")
                found.append((entry, hpath, mpath))
        elif os.path.isfile(full) and entry.lower().endswith((".html", ".htm")):
            stem = os.path.splitext(entry)[0]
            mpath = os.path.join(OUTPUT_DIR, stem + ".mp3")
            found.append((stem, full, mpath))

    books = []
    for folder_label, hpath, mpath in found:
        try:
            info = parse_html_book_file(hpath)
        except Exception:
            info = {"title": folder_label, "lang": "pt-BR", "paragraphs": [], "wordCount": 0}
        books.append({
            "folder": folder_label,
            "title": info["title"],
            "lang": info["lang"],
            "wordCount": info["wordCount"],
            "htmlPath": hpath,
            "mp3Path": mpath,
            "relHtmlPath": os.path.relpath(hpath, BASE_DIR),
            "relMp3Path": os.path.relpath(mpath, BASE_DIR),
            "hasMp3": os.path.exists(mpath),
            "mp3Size": os.path.getsize(mpath) if os.path.exists(mpath) else 0,
            "hasCache": os.path.isdir(os.path.join(os.path.dirname(mpath), ".mp3_cache")),
        })
    return books


def build_id3v2_tag(title: str, artist: str) -> bytes:
    """Create a minimal valid ID3v2.3 header (UTF-16 with BOM) so media players show book title & author."""
    frames = []
    for frame_id, text in ((b"TIT2", title), (b"TPE1", artist)):
        text = (text or "").strip()
        if not text:
            continue
        payload = b"\x01" + text.encode("utf-16")
        frames.append(frame_id + struct.pack(">I", len(payload)) + b"\x00\x00" + payload)

    if not frames:
        return b""

    body = b"".join(frames)
    size = len(body)
    syncsafe = bytes([
        (size >> 21) & 0x7F,
        (size >> 14) & 0x7F,
        (size >> 7) & 0x7F,
        size & 0x7F,
    ])
    return b"ID3\x03\x00\x00" + syncsafe + body


def split_into_chunks(paragraphs, max_chars: int = 3800):
    """Group paragraphs into TTS chunks without breaking sentences."""
    chunks = []
    buf = []
    buf_len = 0

    def flush():
        nonlocal buf, buf_len
        if buf:
            text = "\n\n".join(buf).strip()
            if text:
                chunks.append(text)
            buf = []
            buf_len = 0

    for raw in paragraphs:
        p = re.sub(r"\s+", " ", str(raw or "")).strip()
        if not p:
            continue

        if len(p) > max_chars:
            flush()
            sentences = re.split(r"(?<=[.!?…])\s+", p)
            s_buf = []
            s_len = 0
            for s in sentences:
                s = s.strip()
                if not s:
                    continue
                if s_len + len(s) + 1 > max_chars and s_buf:
                    chunks.append(" ".join(s_buf))
                    s_buf = []
                    s_len = 0
                while len(s) > max_chars:
                    cut = s.rfind(" ", 0, max_chars)
                    if cut <= 0:
                        cut = max_chars
                    chunks.append(s[:cut].strip())
                    s = s[cut:].strip()
                if s:
                    s_buf.append(s)
                    s_len += len(s) + 1
            if s_buf:
                chunks.append(" ".join(s_buf))
            continue

        if buf_len + len(p) + 2 > max_chars and buf:
            flush()

        buf.append(p)
        buf_len += len(p) + 2

    flush()
    return chunks


class AdaptiveLimiter:
    """Adaptive concurrency limiter: starts fast, backs off on rate-limit errors, ramps up on steady success."""

    def __init__(self, start: int = 10, minimum: int = 3, maximum: int = 12):
        self.limit = start
        self.minimum = minimum
        self.maximum = maximum
        self.in_flight = 0
        self.ok_streak = 0
        self._cond = asyncio.Condition()

    async def acquire(self):
        async with self._cond:
            while self.in_flight >= self.limit:
                await self._cond.wait()
            self.in_flight += 1

    async def release(self):
        async with self._cond:
            self.in_flight = max(0, self.in_flight - 1)
            self._cond.notify_all()

    async def report_success(self):
        async with self._cond:
            self.ok_streak += 1
            if self.ok_streak >= 8 and self.limit < self.maximum:
                self.limit += 1
                self.ok_streak = 0
                self._cond.notify_all()

    async def report_error(self):
        async with self._cond:
            self.ok_streak = 0
            if self.limit > self.minimum:
                self.limit = max(self.minimum, self.limit - 3)


def chunk_cache_key(voice: str, rate: str, text: str) -> str:
    return hashlib.sha256(f"{voice}|{rate}|{text}".encode("utf-8")).hexdigest()[:20]


async def synthesize_chunk(text: str, voice: str, rate: str, cancel_event: threading.Event, on_retry=None) -> bytes:
    """Synthesize one text chunk via edge-tts with automatic retries and adaptive backoff."""
    last_err = None
    for attempt in range(5):
        if cancel_event.is_set():
            return b""
        try:
            comm = edge_tts.Communicate(text=text, voice=voice, rate=rate)
            audio_parts = []
            async for msg in comm.stream():
                if cancel_event.is_set():
                    return b""
                if msg["type"] == "audio":
                    audio_parts.append(msg["data"])
            data = b"".join(audio_parts)
            if data:
                return data
            last_err = RuntimeError("Nenhum dado de áudio retornado para este trecho.")
        except Exception as exc:
            last_err = exc
        if on_retry:
            await on_retry()
        delay = (1.3 * (attempt + 1)) + random.uniform(0.1, 0.7)
        await asyncio.sleep(delay)
    raise RuntimeError(f"Falha ao gerar áudio após várias tentativas: {last_err}")


async def generate_mp3_file_async(
    chunks: list,
    out_path: str,
    title: str,
    author: str,
    voice: str,
    rate: str,
    cancel_event: threading.Event,
    on_progress=None,
) -> int:
    """Synthesize all chunks with adaptive concurrency + per-chunk disk cache for instant resume."""
    book_dir = os.path.dirname(out_path)
    os.makedirs(book_dir, exist_ok=True)
    cache_dir = os.path.join(book_dir, ".mp3_cache")
    os.makedirs(cache_dir, exist_ok=True)

    total = len(chunks)
    results = [b""] * total
    pending = []
    done_count = 0
    generated_now = 0

    for idx, chunk_text in enumerate(chunks):
        cfile = os.path.join(cache_dir, chunk_cache_key(voice, rate, chunk_text) + ".mp3")
        if os.path.isfile(cfile) and os.path.getsize(cfile) > 0:
            try:
                with open(cfile, "rb") as f:
                    results[idx] = f.read()
                done_count += 1
                continue
            except OSError:
                pass
        pending.append((idx, chunk_text, cfile))

    limiter = AdaptiveLimiter(start=10, minimum=3, maximum=12)
    start_time = time.time()

    if on_progress:
        pct = min(99, int((done_count / total) * 100)) if total else 0
        on_progress(done_count, total, pct, 0, limiter.limit, done_count)

    async def worker(idx: int, chunk_text: str, cfile: str):
        nonlocal done_count, generated_now
        await limiter.acquire()
        try:
            if cancel_event.is_set():
                return
            data = await synthesize_chunk(chunk_text, voice, rate, cancel_event, on_retry=limiter.report_error)
            if cancel_event.is_set() or not data:
                return

            tmp_cfile = cfile + ".tmp"
            try:
                with open(tmp_cfile, "wb") as cf:
                    cf.write(data)
                os.replace(tmp_cfile, cfile)
            except OSError:
                pass

            results[idx] = data
            done_count += 1
            generated_now += 1
            await limiter.report_success()

            elapsed = max(0.1, time.time() - start_time)
            remaining = total - done_count
            eta = int((elapsed / generated_now) * remaining) if generated_now > 0 else 0
            pct = min(99, int((done_count / total) * 100))
            if on_progress:
                on_progress(done_count, total, pct, eta, limiter.limit, done_count - generated_now)
        finally:
            await limiter.release()

    if pending:
        tasks = [asyncio.create_task(worker(idx, txt, cfile)) for idx, txt, cfile in pending]
        await asyncio.gather(*tasks)

    if cancel_event.is_set():
        return 0

    tmp_path = out_path + ".tmp"
    try:
        with open(tmp_path, "wb") as out:
            id3 = build_id3v2_tag(title, author)
            if id3:
                out.write(id3)
            for part in results:
                if part:
                    out.write(part)
        os.replace(tmp_path, out_path)
    except Exception:
        if os.path.exists(tmp_path):
            try:
                os.remove(tmp_path)
            except OSError:
                pass
        raise

    shutil.rmtree(cache_dir, ignore_errors=True)
    if on_progress:
        on_progress(total, total, 100, 0, limiter.limit, done_count - generated_now)
    return os.path.getsize(out_path)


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


def default_voice_index_for_lang(lang: str) -> int:
    l = (lang or "").lower()
    for idx, v in enumerate(CURATED_VOICES):
        if v["lang"].lower() == l:
            return idx
    if l.startswith("pt"):
        return 0
    if l.startswith("en"):
        return 7
    if l.startswith("es"):
        return 9
    if l.startswith("fr"):
        return 11
    return 0


def convert_book_cli(book: dict):
    if not HAS_EDGE_TTS:
        print("\n[ERRO] edge-tts nao instalado! Rode: python -m pip install edge-tts")
        input("Pressione Enter para voltar...")
        return

    parsed = parse_html_book_file(book["htmlPath"])
    chunks = split_into_chunks(parsed["paragraphs"])
    if not chunks:
        print("\n[ERRO] Nenhum texto legivel encontrado nesse HTML.")
        input("Pressione Enter para voltar...")
        return

    def_v_idx = default_voice_index_for_lang(parsed["lang"])

    print()
    print("=" * 64)
    print(f"  Livro:  {parsed['title']}")
    print(f"  Idioma: {parsed['lang']}  |  {parsed['wordCount']:,} palavras ({len(chunks)} trechos)".replace(",", "."))
    print("=" * 64)
    print(f"\nEscolha a voz [Enter = {def_v_idx + 1}]:")
    for i, v in enumerate(CURATED_VOICES, 1):
        mark = " (padrao)" if (i - 1) == def_v_idx else ""
        print(f"  [{i:2d}] {v['label']}{mark}")

    v_in = input(f"\nVoz [1-{len(CURATED_VOICES)}]: ").strip()
    if v_in.isdigit() and 1 <= int(v_in) <= len(CURATED_VOICES):
        voice = CURATED_VOICES[int(v_in) - 1]
    else:
        voice = CURATED_VOICES[def_v_idx]

    print("\nEscolha a velocidade [Enter = 2 (1.0x)]:")
    print("  " + "   ".join(f"[{i}] {lbl}" for i, (lbl, _) in enumerate(SPEED_OPTIONS, 1)))
    s_in = input("\nVelocidade [1-5]: ").strip()
    if s_in.isdigit() and 1 <= int(s_in) <= len(SPEED_OPTIONS):
        speed_label, rate = SPEED_OPTIONS[int(s_in) - 1]
    else:
        speed_label, rate = SPEED_OPTIONS[1]

    print(f"\nGerando audiolivro MP3 com {voice['label']} ({speed_label})...")
    print("Pressione Ctrl+C para cancelar (o progresso fica salvo para retomar).\n")

    if os.name == "nt":
        os.system("")

    cancel_ev = threading.Event()
    stop_ticker = threading.Event()
    bar_lock = threading.Lock()
    start_ts = time.time()
    spinner_frames = "|/-\\"
    state = {
        "done": 0,
        "total": len(chunks),
        "pct": 0,
        "eta": 0,
        "conc": 10,
        "resumed": 0,
        "announced_resume": False,
        "spin": 0,
    }

    def fmt_clock(secs: int) -> str:
        secs = max(0, int(secs))
        h, rem = divmod(secs, 3600)
        m, s = divmod(rem, 60)
        return f"{h:02d}:{m:02d}:{s:02d}" if h else f"{m:02d}:{s:02d}"

    def draw_bar(final: bool = False):
        width = 30
        pct = 100 if final else state["pct"]
        filled = int(round((pct / 100) * width))
        bar_filled = "\x1b[92m" + ("█" * filled) + "\x1b[0m"
        bar_empty = "\x1b[90m" + ("░" * (width - filled)) + "\x1b[0m"
        elapsed = fmt_clock(int(time.time() - start_ts))

        if final:
            icon = "\x1b[92mOK\x1b[0m"
            tail = f"tempo: {elapsed}"
        else:
            icon = "\x1b[96m" + spinner_frames[state["spin"] % len(spinner_frames)] + "\x1b[0m"
            state["spin"] += 1
            if state["done"] > state["resumed"] and state["eta"] > 0:
                eta_str = f"falta ~{fmt_clock(state['eta'])}"
            elif state["done"] >= state["total"]:
                eta_str = "montando MP3..."
            else:
                eta_str = "calculando..."
            tail = f"{state['conc']}x | {elapsed} | {eta_str}"

        line = (
            f"\r  {icon} [{bar_filled}{bar_empty}] "
            f"\x1b[96m{pct:3d}%\x1b[0m  {state['done']}/{state['total']} trechos | {tail}\x1b[K"
        )
        sys.stdout.write(line)
        sys.stdout.flush()

    def on_progress(done, total, pct, eta, concurrency=0, resumed=0):
        with bar_lock:
            state["done"] = done
            state["total"] = total
            state["pct"] = pct
            state["eta"] = eta
            if concurrency:
                state["conc"] = concurrency
            state["resumed"] = resumed
            if resumed > 0 and not state["announced_resume"]:
                state["announced_resume"] = True
                sys.stdout.write(f"\r  Retomando do cache: {resumed}/{total} trechos ja prontos!\x1b[K\n")
            draw_bar(final=(pct >= 100))

    def ticker_loop():
        while not stop_ticker.wait(0.35):
            if cancel_ev.is_set():
                break
            with bar_lock:
                if state["pct"] < 100:
                    draw_bar(final=False)

    with bar_lock:
        draw_bar(final=False)
    ticker = threading.Thread(target=ticker_loop, daemon=True)
    ticker.start()

    try:
        size_bytes = asyncio.run(
            generate_mp3_file_async(
                chunks=chunks,
                out_path=book["mp3Path"],
                title=parsed["title"],
                author="",
                voice=voice["id"],
                rate=rate,
                cancel_event=cancel_ev,
                on_progress=on_progress,
            )
        )
        stop_ticker.set()
        ticker.join(timeout=1.0)
        print()
        if cancel_ev.is_set():
            print("\nConversao cancelada (trechos prontos ficaram salvos no cache).")
        else:
            print(f"\n[PRONTO] Audiolivro salvo em:")
            print(f"  {book['relMp3Path']}  ({format_size(size_bytes)})")
    except KeyboardInterrupt:
        cancel_ev.set()
        stop_ticker.set()
        print("\n\nConversao cancelada pelo usuario (voce pode retomar depois).")
    except Exception as exc:
        stop_ticker.set()
        print(f"\n\n[ERRO] Falha ao gerar MP3: {exc}")

    input("\nPressione Enter para voltar ao menu...")


def run_cli():
    os.makedirs(OUTPUT_DIR, exist_ok=True)
    while True:
        os.system("cls" if os.name == "nt" else "clear")
        books = discover_html_books()

        print("=" * 64)
        print("  2. CONVERTER HTML -> AUDIOLIVRO MP3 (Vozes do Edge)")
        print("=" * 64)
        print(f"  Pasta dos livros: {OUTPUT_DIR}")
        print("-" * 64)

        if books:
            print("  Livros HTML detectados em output/:")
            print()
            for idx, b in enumerate(books, 1):
                if b["hasMp3"]:
                    status = f"[MP3 pronto - {format_size(b['mp3Size'])}]"
                elif b.get("hasCache"):
                    status = "[em andamento - retomavel]"
                else:
                    status = "[sem MP3]"
                dur = format_duration(b["wordCount"]) if b["wordCount"] else ""
                extra = f"({b['wordCount']:,} palavras, {dur})".replace(",", ".") if b["wordCount"] else ""
                print(f"   [{idx}] {b['title']}")
                print(f"       {b['relHtmlPath']}  {extra}  {status}")
            print()
        else:
            print("  Nenhum livro HTML encontrado em output/ ainda.")
            print("  Rode primeiro o 1-epub-para-html.bat para converter um livro!")
            print()

        print("-" * 64)
        print("  [O] Abrir pasta output/ no Windows Explorer")
        print("  [R] Atualizar lista de livros")
        print("  [0] Sair")
        print("=" * 64)

        try:
            choice = input("\nEscolha o numero do livro para gerar MP3 (ou O/R/0): ").strip()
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

        if not choice.isdigit():
            continue

        idx = int(choice) - 1
        if idx < 0 or idx >= len(books):
            print("\nNumero invalido.")
            time.sleep(1.0)
            continue

        convert_book_cli(books[idx])


if __name__ == "__main__":
    run_cli()
