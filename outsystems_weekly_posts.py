#!/usr/bin/env python3 -u
"""
OutSystems MVP Weekly Post Generator
Runs every Monday, scrapes OutSystems community + releases,
writes 3 full blog posts in your voice with inline images, pushes to Notion.

Pipeline:
  1. Scrape  — OutSystems blog, product updates, forums → context text
  2. Pool    — RSS + scraping + DuckDuckGo → candidate image pool
  3. Plan    — Claude decides 3 topics + image needs (specific descriptions + search queries)
  4. Resolve — For each image need, find real URL (pool-first → DuckDuckGo)
  5. Draft   — Claude writes each post KNOWING which images are available (exact URLs)
               Adapts text if an image wasn't found — never leaves a broken placeholder
  6. Push    — Notion blocks with pre-resolved images (no post-hoc curation)
  7. Verify  — Playwright checks live Notion page, patches any broken images
"""

import json
import os
import re
import sys
import urllib.request
import urllib.parse
import urllib.error
import string
from datetime import datetime, timezone

# Load .env if present
try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass

# Force unbuffered output so progress prints immediately even when piped
sys.stdout.reconfigure(line_buffering=True)

# ─────────────────────────────────────────────
# CONFIG — fill these in once, never touch again
# ─────────────────────────────────────────────
GEMINI_API_KEY     = os.environ.get("GEMINI_API_KEY", "")
GROQ_API_KEY       = os.environ.get("GROQ_API_KEY", "")
ANTHROPIC_API_KEY  = os.environ.get("ANTHROPIC_API_KEY", "")
NOTION_TOKEN       = os.environ.get("NOTION_TOKEN", "")

# 🔁 Legacy: antigo pipeline de blog (mantido só para compatibilidade pontual).
NOTION_DATABASE_ID = "c07a3e7a-8e3a-4066-b9e6-ebd18450677e"

# 🆕 Meon – Pipeline de Conteúdo (social media)
# Database URL: https://www.notion.so/2dc07f138a99406fab6711cbcf3ea8da
MEON_PIPELINE_DATABASE_ID = "2dc07f138a99406fab6711cbcf3ea8da"

# 🆕 Meon – Clientes (fonte de verdade de marcas) – usado apenas como referência documental;
# o contexto principal das marcas é passado direto no prompt do agente.
# Database URL: https://www.notion.so/c507b1ce424a4c83b16f3acbc6fae7a7
MEON_CLIENTS_META = [
    {
        "nome": "Nó & Nó",
        "website": "https://www.noeno.com.br/",
        "plataformas": ["Instagram"],
        "instagram_handle": "noanobaby",  # opcional: usado para buscar referências do feed real
        "descricao": "Loja online de moda infantil em algodão para bebês e crianças (0–10 anos), com estética minimalista e cores suaves.",
        "tom_voz": "Acolhedor, familiar, delicado; fala com pais e mães de forma próxima, sem jargões técnicos.",
    },
    {
        "nome": "Pequenos Brincantes",
        "website": "https://pequenosbrincantes.com.br/",
        "plataformas": ["Instagram"],
        "instagram_handle": "",  # preencher se tiver perfil público
        "descricao": "Loja de brinquedos educativos artesanais, focados em primeira infância e desenvolvimento sensorial, com selo Inmetro.",
        "tom_voz": "Educativo, afetuoso e inspirador; fala sobre desenvolvimento infantil e brincar com propósito.",
    },
]

# ─────────────────────────────────────────────
# MEON – Especificações de formato (pt-BR) para cada tipo de post
# Usadas pelos agentes para gerar briefs e specs consistentes
# ─────────────────────────────────────────────
MEON_SPECS = {
    "reels": {
        "nome": "Reels",
        "formato": "9:16 (1080x1920 px)",
        "duracao": "15–90 segundos (ideal 30–60s)",
        "specs": [
            "Curto e objetivo — gancho nos primeiros 3 segundos",
            "Dinâmico — cortes rápidos, transições suaves",
            "Áudio: tendência do momento ou voz em off acolhedora",
            "Texto em tela: mínimo, legível em mobile",
            "CTA no final: link na bio, swipe up ou sticker",
            "Área segura: evitar bordas (cortes em alguns dispositivos)",
        ],
    },
    "carousel": {
        "nome": "Carrossel",
        "formato": "1:1 (1080x1080 px) ou 4:5 (1080x1350 px)",
        "duracao": "N/A — 3–10 slides",
        "specs": [
            "Slide 1: gancho visual forte, título ou pergunta",
            "Slides intermediários: conteúdo em ordem lógica",
            "Slide final: CTA + hashtags ou link",
            "Consistência visual: mesma paleta e tipografia em todos",
            "Texto legível em preview (evitar fontes pequenas demais)",
        ],
    },
    "story": {
        "nome": "Story",
        "formato": "9:16 (1080x1920 px)",
        "duracao": "15 segundos por tela (máx. 3–5 telas em sequência)",
        "specs": [
            "Área segura: evitar topo (ícone) e base (barra de navegação)",
            "Texto centralizado ou em zonas seguras",
            "Stickers: enquetes, perguntas, links quando disponível",
            "Sequência: começo → meio → CTA",
            "Transição suave entre telas",
        ],
    },
    "feed": {
        "nome": "Post de Feed",
        "formato": "1:1 (1080x1080) ou 4:5 (1080x1350)",
        "duracao": "N/A",
        "specs": [
            "Imagem única de alta qualidade",
            "Composição que funcione em grid do perfil",
            "Legenda completa com hashtags",
        ],
    },
    "tiktok": {
        "nome": "TikTok",
        "formato": "9:16 (1080x1920 px)",
        "duracao": "15–60 segundos (até 3 min se premium)",
        "specs": [
            "Gancho imediato — primeiros 1–2 segundos",
            "Som: tendência ou original, sincronizado",
            "Cortes dinâmicos, ritmo acelerado",
            "Texto em tela grande e legível",
            "Hashtags no caption (#fyp, #viral + nicho)",
        ],
    },
}

# UNSPLASH disabled — real images only, no stock/generated

# ─────────────────────────────────────────────
# VOICE & STYLE GUIDE
# ─────────────────────────────────────────────
VOICE_GUIDE = """
You are ghostwriting for William Antunes — an OutSystems MVP with 11+ years of experience.
He writes for fellow developers, not marketers. Match his voice EXACTLY:

TONE: Conversational but deeply technical. Friendly senior colleague over coffee, not a professor.
REGISTER: Direct, practical, no fluff. Gets to the point fast but never skips context.
PERSPECTIVE: First person. Strong personal opinions backed by experience. References "11+ years with OutSystems".
ENERGY: Genuinely enthusiastic about knowledge sharing. Rhetorical questions answered immediately: "So, OutSystems UI can help a lot, right?!"

STRUCTURE: Hook → Context → Body (3–5 sections with bold headers) → Analogy → Practical Tips → Closing
LENGTH: 1400–2000 words. Short paragraphs (2–4 sentences). Mix theory with platform-specific examples.
TECHNICAL DEPTH: Always at least one concrete example AND one code/config snippet.

SIGNATURE PHRASES (use naturally):
- "on a daily basis" / "daily basis"
- "right?!" — rhetorical confirmations
- "make sure" — before practical warnings
- "let's get started!" — section transitions
- "As always" — before recommended reading links
- End EVERY post with: "Cheers!!! :)"
- "I hope this article has been useful"
- Real-world analogies ("re-inventing the wheel", "like a SUV vs small car")

ENDINGS: Encouragement + forward-looking statement + 2–3 recommended reading links + "Cheers!!! :)"
AVOID: Corporate buzzwords, "In today's digital landscape", over-polished AI phrasing, long abstract intros.

IMAGE DENSITY (critical — match William's real articles):
- William uses 1 image approximately every 150–200 words — this is the target density.
- A 1600-word article should have 7–9 image placeholders.
- EVERY major technical section that describes a UI element, screen, configuration, or tool action gets a screenshot.
- Think: "if William just told the reader to look at X in the platform, there is a screenshot of X right below."
- Examples: mentions Service Studio layout → screenshot of layout blocks. Mentions Site Properties → screenshot of that screen.
"""

# ─────────────────────────────────────────────
# STEP 1: Scrape OutSystems sources
# ─────────────────────────────────────────────

def fetch_url(url):
    """HTTP GET with browser-like headers, strips HTML for clean Claude input."""
    try:
        headers = {
            "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 Chrome/120.0.0.0 Safari/537.36",
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "en-US,en;q=0.9",
            "Accept-Encoding": "identity",
        }
        req = urllib.request.Request(url, headers=headers)
        with urllib.request.urlopen(req, timeout=20) as resp:
            text = resp.read().decode("utf-8", errors="ignore")
            text = re.sub(r"<script[^>]*>.*?</script>", "", text, flags=re.DOTALL)
            text = re.sub(r"<style[^>]*>.*?</style>",  "", text, flags=re.DOTALL)
            text = re.sub(r"<[^>]+>", " ", text)
            text = re.sub(r"[ \t]{2,}", " ", text)
            text = re.sub(r"\n{3,}", "\n\n", text)
            return text.strip()
    except Exception as e:
        print(f"  ⚠️  Could not fetch {url}: {e}")
        return ""

def get_outsystems_context():
    print("📡 Fetching OutSystems community content...")
    sources = {
        "Product Updates & Releases": "https://www.outsystems.com/product-updates/",
        "OutSystems Blog RSS":        "https://www.outsystems.com/blog/rss-feed/",
        "ODC Release Notes":          "https://success.outsystems.com/support/release_notes/outsystems_developer_cloud_releases/outsystems_developer_cloud/",
        "OutSystems Forums":          "https://www.outsystems.com/forums/",
    }
    combined = ""
    for label, url in sources.items():
        text = fetch_url(url)
        if text:
            combined += f"\n\n=== {label} ===\n{text[:3000]}"
            print(f"  ✅ {label}")
        else:
            combined += f"\n\n=== {label} ===\n[Could not fetch — use your general OutSystems knowledge]"
            print(f"  ⚠️  {label} (using cached knowledge)")
    return combined[:9000]

BROWSER_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/webp,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
    "Accept-Encoding": "identity",
}

BLOCKED_IMAGE_DOMAINS = {
    "embed-ssl.wistia.com",
    "fast.wistia.com",
    "wistia.com",
    # OutSystems uses hotlink protection — their images load from our machine
    # but Notion's servers get blocked. Use DuckDuckGo/public CDN results only.
    "www.outsystems.com",
    "outsystems.com",
    "success.outsystems.com",
}

# Image domains known to be publicly embeddable (Notion can always load these).
# Many of these carry real OutSystems screenshots from community blogs and articles.
RELIABLE_IMAGE_HOSTS = {
    # Social / blogging CDNs — commonly host OutSystems screenshots
    "miro.medium.com",          # Medium articles (OutSystems bloggers use this heavily)
    "cdn-images-1.medium.com",
    "media.licdn.com",          # LinkedIn posts from OutSystems MVPs
    "cdn.hashnode.com",         # Hashnode dev blogs
    "substackcdn.com",          # Substack newsletters
    "res.cloudinary.com",       # dev.to and other platforms
    "i.ytimg.com",              # YouTube video thumbnails (show tool UI)
    # Developer platforms
    "raw.githubusercontent.com",
    "user-images.githubusercontent.com",
    "camo.githubusercontent.com",
    # Generic public CDNs
    "i.imgur.com",
    "upload.wikimedia.org",
    "pbs.twimg.com",
    # Social / moodboard sources
    "i.pinimg.com",
    "s.pinimg.com",
    "cdninstagram.com",
    "fbcdn.net",
    "source.unsplash.com",
    "images.unsplash.com",
    # Known OutSystems community/docs CDNs that don't hotlink-protect
    "community.outsystems.com",  # Community forum images
    "ik.imagekit.io",
    "images.ctfassets.net",
}

_IMAGE_URL_CACHE = {}

def _image_url_is_usable(url):
    """
    Validate URL is a publicly embeddable image that Notion can render.
    Key rule: outsystems.com URLs are blocked (hotlink protection breaks Notion).
    """
    if url in _IMAGE_URL_CACHE:
        return _IMAGE_URL_CACHE[url]
    if not url or not url.startswith("http"):
        _IMAGE_URL_CACHE[url] = False
        return False
    try:
        host = (urllib.parse.urlparse(url).hostname or "").lower()
        if any(host == d or host.endswith("." + d) for d in BLOCKED_IMAGE_DOMAINS):
            _IMAGE_URL_CACHE[url] = False
            return False
        if url.lower().endswith(".svg"):
            _IMAGE_URL_CACHE[url] = False
            return False
        # Fast-accept known reliable hosts
        if any(host == d or host.endswith("." + d) for d in RELIABLE_IMAGE_HOSTS):
            _IMAGE_URL_CACHE[url] = True
            return True
        # For everything else: check content-type (no Referer, simulating Notion)
        req = urllib.request.Request(url, headers={
            "User-Agent": "Mozilla/5.0",
            "Accept": "image/*",
        })
        with urllib.request.urlopen(req, timeout=12) as resp:
            ctype = (resp.headers.get("Content-Type", "") or "").lower()
            if not ctype.startswith("image/"):
                _IMAGE_URL_CACHE[url] = False
                return False
            probe = resp.read(256)
            ok = len(probe) > 0
            _IMAGE_URL_CACHE[url] = ok
            return ok
    except Exception:
        _IMAGE_URL_CACHE[url] = False
        return False

def fetch_raw(url):
    """Fetch raw HTML/XML. Tries urllib first, Playwright as fallback (e.g. for 403)."""
    try:
        req = urllib.request.Request(url, headers=BROWSER_HEADERS)
        with urllib.request.urlopen(req, timeout=20) as resp:
            return resp.read().decode("utf-8", errors="ignore")
    except Exception as e:
        print(f"     ⚠️  urllib {url[:45]}...: {e}")
        return fetch_raw_with_playwright(url)

def fetch_raw_with_playwright(url):
    """Fetch page content using Playwright (bypasses many blocks). Returns empty string on failure."""
    try:
        from playwright.sync_api import sync_playwright
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            page = browser.new_page()
            page.goto(url, wait_until="domcontentloaded", timeout=25000)
            html = page.content()
            browser.close()
            return html
    except Exception as e:
        print(f"     ⚠️  Playwright {url[:45]}...: {e}")
        return ""

def _extract_images_from_html(html, base_url, source, title_hint=""):
    """Extract img src URLs from HTML. Returns list of candidate dicts."""
    out = []
    for m in re.finditer(r'<img[^>]+src=["\']([^"\']+)["\']', html, re.I):
        src = m.group(1).strip()
        if not src or any(x in src.lower() for x in ["pixel", "tracking", "1x1", "spacer", "blank.gif"]):
            continue
        if src.startswith("//"):
            src = "https:" + src
        elif src.startswith("/"):
            base = urllib.parse.urlparse(base_url)
            src = f"{base.scheme}://{base.netloc}" + src
        if not src.startswith("http"):
            continue
        src = src.split("?")[0]
        # Accept common image extensions; CDN URLs without extension are also OK
        ext_ok = any(src.lower().endswith(x) for x in [".png", ".jpg", ".jpeg", ".webp", ".gif"])
        path_ok = "/" in src and any(x in src.lower() for x in ["image", "media", "img", "photo", "static", "cdn"])
        if not (ext_ok or path_ok):
            continue
        if not _image_url_is_usable(src):
            continue
        out.append({
            "url": src,
            "title": title_hint or "OutSystems",
            "article_url": base_url,
            "source": source,
            "context": title_hint or source
        })
    return out

def _rss_to_candidates(raw, base="https://www.outsystems.com"):
    """Parse RSS XML and extract image candidates from items."""
    out = []
    for match in re.finditer(r"<item[^>]*>(.*?)</item>", raw, re.DOTALL):
        item_block = match.group(1)
        link_m = re.search(r"<link[^>]*>([^<]+)</link>", item_block)
        title_m = re.search(r"<title[^>]*>([^<]+)</title>", item_block)
        desc_m = re.search(r"<description[^>]*>([^<]*)</description>", item_block)
        img_m = re.search(r"<image[^>]*>.*?<url[^>]*>([^<]+)</url>", item_block, re.DOTALL)
        if not img_m:
            img_m = re.search(r"<url[^>]*>([^<]+\.(?:png|jpg|jpeg|webp)[^<]*)</url>", item_block)
        if link_m and title_m and img_m:
            path = img_m.group(1).strip().replace("\\_", "_")
            if path.startswith("/"):
                img_url = base + path.split("?")[0]
            else:
                img_url = path.split("?")[0] if "?" in path else path
            if not img_url.startswith("http"):
                img_url = base + ("/" + img_url if not img_url.startswith("/") else img_url)
            title = re.sub(r"<[^>]+>|\\", "", title_m.group(1)).strip()
            link = re.sub(r"<[^>]+>|\\", "", link_m.group(1)).strip()
            desc = (re.sub(r"<[^>]+>|\\", "", desc_m.group(1)).strip()[:200]) if desc_m else title
            if _image_url_is_usable(img_url):
                out.append({"url": img_url, "title": title, "article_url": link, "source": "OutSystems Blog", "context": desc or title})
    return out

def _duckduckgo_images(query, max_results=15):
    """Search DuckDuckGo for images. Returns list of candidate dicts."""
    try:
        try:
            from ddgs import DDGS
        except ImportError:
            from duckduckgo_search import DDGS
        out = []
        for r in DDGS().images(query, max_results=max_results):
            url = r.get("image") or r.get("thumbnail") or ""
            if _image_url_is_usable(url):
                out.append({
                    "url": url,
                    "title": (r.get("title") or query)[:100],
                    "article_url": r.get("url", ""),
                    "source": "DuckDuckGo",
                    "context": (r.get("title") or query)[:200]
                })
        return out
    except ImportError:
        return []
    except Exception:
        return []

def _pinterest_images(query, max_results=12):
    """
    Busca imagens no Pinterest via pinterest-downloader.
    Sem API key, sem configuração. Retorna lista de dicts {url, title, source, context}.
    """
    try:
        from pinterest_downloader import Pinterest
        p = Pinterest()
        results = p.search(query)
        if not results:
            return []
        items = results if isinstance(results, list) else (results.get("results") or results.get("data") or results.get("pins") or [])
        if not isinstance(items, list):
            items = [results] if isinstance(results, dict) else []
        out = []
        for pin in items[:max_results * 2]:
            if not isinstance(pin, dict):
                continue
            img = pin.get("default_image") or pin.get("image")
            imgs = pin.get("images") or {}
            img = img or imgs.get("orig") or imgs.get("736x") or imgs.get("474x")
            title = (pin.get("title") or pin.get("description") or query)[:100]
            if img and _image_url_is_usable(img):
                out.append({
                    "url": img,
                    "title": title,
                    "article_url": pin.get("link") or pin.get("url") or "",
                    "source": "Pinterest",
                    "context": (pin.get("description") or title)[:200]
                })
                if len(out) >= max_results:
                    break
        return out
    except ImportError:
        return []
    except Exception:
        return []

def _pinterest_images_playwright(query, max_results=8):
    """
    Fallback: scrape Pinterest via Playwright quando pinterest-downloader falha.
    Extrai URLs de imagens da página de busca.
    """
    try:
        from playwright.sync_api import sync_playwright
        url = f"https://www.pinterest.com/search/pins/?q={urllib.parse.quote(query)}"
        results = []
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            page = browser.new_page()
            page.set_extra_http_headers({
                "User-Agent": BROWSER_HEADERS["User-Agent"],
                "Accept-Language": "pt-BR,en;q=0.9",
            })
            page.goto(url, wait_until="domcontentloaded", timeout=15000)
            page.wait_for_timeout(2000)
            raw = page.evaluate("""() => {
                const out = [];
                document.querySelectorAll('img[src*="pinimg"], [data-test-id="pinWrapper"] img').forEach(img => {
                    const src = img.src || img.getAttribute('src');
                    if (src && src.includes('pinimg') && src.startsWith('http')) out.push(src);
                });
                return [...new Set(out)].slice(0, 15);
            }""")
            browser.close()
        for u in (raw or []):
            if _image_url_is_usable(u):
                results.append({
                    "url": u,
                    "title": query[:80],
                    "article_url": "",
                    "source": "Pinterest (Playwright)",
                    "context": query[:200]
                })
                if len(results) >= max_results:
                    break
        return results
    except Exception:
        return []

def _unsplash_direct_images(query, max_results=4):
    """
    Gera URLs diretas do Unsplash (sem API key).
    source.unsplash.com/random/?keyword ou /featured/?keyword
    """
    keywords = "+".join(re.findall(r"\w+", query.lower())[:4]) or "lifestyle"
    out = []
    for i in range(max_results):
        # Varia dimensões para evitar cache
        w, h = 800 + (i * 100), 600 + (i * 50)
        url = f"https://source.unsplash.com/{w}x{h}/?{keywords}&sig={i}"
        if _image_url_is_usable(url):
            out.append({
                "url": url,
                "title": query[:80],
                "article_url": "",
                "source": "Unsplash",
                "context": query[:200]
            })
    return out

def _instagram_profile_images(handle, max_results=6):
    """
    Busca imagens do feed público de um perfil Instagram via Instaloader.
    Requer: pip install instaloader
    Sem login para perfis públicos (com moderação de rate limit).
    """
    try:
        import instaloader
        L = instaloader.Instaloader(download_pictures=False, download_videos=False, download_video_thumbnails=False)
        L.context.log.setLevel(50)  # reduz log
        profile = instaloader.Profile.from_username(L.context, handle.strip())
        out = []
        for post in profile.get_posts():
            if len(out) >= max_results:
                break
            if post.typename == "GraphImage" and post.url:
                url = post.url
                if _image_url_is_usable(url):
                    out.append({
                        "url": url,
                        "title": (post.caption or "")[:80] or f"@{handle}",
                        "article_url": f"https://www.instagram.com/p/{post.shortcode}/",
                        "source": "Instagram",
                        "context": (post.caption or "")[:200]
                    })
        return out
    except ImportError:
        return []
    except Exception:
        return []

def _gather_social_images(meta, post_social, max_total=12):
    """
    Agente Coletor: reúne imagens de MÚLTIPLAS fontes para moodboard.
    Fontes: DuckDuckGo, Pinterest, Google, Bing, Unsplash, Instagram (se handle).
    Retorna lista de dicts {url, title, source, context} sem duplicatas.
    """
    nome = meta.get("nome", "")
    desc = (meta.get("descricao") or "")[:80]
    titulo = post_social.get("titulo", "")
    handle = meta.get("instagram_handle", "").strip()

    # Queries focadas em referências visuais de designer (não genéricas)
    is_moda = "Nó" in nome or "noeno" in nome.lower() or "moda" in (desc or "").lower()
    if is_moda:
        pinterest_queries = [
            "moda infantil moodboard",
            "baby fashion flat lay photography",
            "children clothing editorial",
            "algodão infantil fotografia",
        ]
        unsplash_keywords = "baby,cotton,children,fashion,soft,minimal"
    else:
        pinterest_queries = [
            "brinquedos educativos moodboard",
            "educational toys flat lay",
            "baby toys photography",
        ]
        unsplash_keywords = "children,toys,play,educational,wooden"

    seen = set()
    candidates = []

    def add(c_list):
        for c in c_list:
            u = c.get("url", "")
            if u and u not in seen and _image_url_is_usable(u):
                seen.add(u)
                candidates.append(c)

    # 1. Instagram do cliente — fonte mais relevante
    if handle:
        add(_instagram_profile_images(handle, max_results=6))

    # 2. Pinterest — plataforma de moodboard por excelência
    for q in pinterest_queries:
        if len(candidates) >= max_total:
            break
        add(_pinterest_images(q, max_results=4))
    if len(candidates) < 4:
        add(_pinterest_images_playwright(pinterest_queries[0], max_results=4))

    # 3. Unsplash — fotos curadas, qualidade editorial
    if len(candidates) < max_total:
        add(_unsplash_direct_images(unsplash_keywords.replace(",", " "), max_results=4))

    # 4. DDG só como último recurso (evita Google/Bing — muitos screenshots de UI)
    if len(candidates) < 4:
        add(_duckduckgo_images(f"{nome} produto foto" if nome else pinterest_queries[0], max_results=4))

    return candidates[:max_total]

def _verify_social_image(meta, post_social, url):
    """
    Usa visão para checar se uma imagem faz sentido como referência visual
    para a marca + briefing atual de social media.
    """
    brief = (post_social.get("brief_visual") or "")[:900]
    nome  = meta.get("nome", "")
    desc  = meta.get("descricao", "")
    titulo = post_social.get("titulo", "")

    prompt = f"""
Você é um diretor de arte sênior avaliando referências para um moodboard de social media.

MARCA: {nome} — {desc}
POST: {titulo}
BRIEF: {brief}

A imagem é uma referência visual adequada para um designer criar a arte?

APROVE APENAS se:
- Foto de produto, lifestyle, flat lay, textura de tecido, ou editorial que combine com o briefing.
- Estilo que um designer usaria como inspiração (paleta, composição, clima).

REPROVE SEMPRE se:
- Screenshot de app (Instagram, celular, interface).
- Foto pessoal/selfie, rosto em close.
- Imagem abstrata, genérica ou sem relação com o briefing.
- Qualquer coisa que um designer sênior NÃO usaria como referência.

Responda APENAS JSON:
{{"ok": true_or_false, "reason": "uma frase", "better_query": "sugestão de busca ou null"}}
"""

    resp = call_claude_vision(url, prompt, max_tokens=180)
    if not resp:
        # Sem vision → rejeita (qualidade > quantidade)
        return {"ok": False, "reason": "vision indisponível", "better_query": None}
    try:
        return _parse_json_response(resp)
    except Exception:
        ok = "true" in resp.lower() and "false" not in resp.lower()
        return {"ok": ok, "reason": resp[:120], "better_query": None}

def _auto_image_refs_for_social(meta, post_social, max_images=4):
    """
    Agente Coletor + Validador: reúne imagens de múltiplas fontes (Instagram, Pinterest,
    DuckDuckGo, Google, Bing, Unsplash) e opcionalmente filtra com visão.
    As URLs são salvas em `urls_imagens` e viram blocos embed em `push_to_notion`.
    """
    existing = (post_social.get("urls_imagens") or "").strip()
    if existing:
        return post_social

    # Coletor: múltiplas fontes
    candidates = _gather_social_images(meta, post_social, max_total=max_images * 4)
    urls = [c.get("url") for c in candidates if c.get("url")]

    if urls:
        # Validador visual: SEMPRE roda — só imagens aprovadas por um diretor de arte
        aprovadas = []
        better_queries = []

        for u in urls:
            check = _verify_social_image(meta, post_social, u)
            if check.get("ok"):
                aprovadas.append(u)
            else:
                bq = check.get("better_query")
                if bq:
                    better_queries.append(bq)
            if len(aprovadas) >= max_images:
                break

        # Auto-correção: novas buscas com better_query (Pinterest)
        if len(aprovadas) < max_images and better_queries:
            seen = set(urls)
            for q in better_queries[:2]:
                if len(aprovadas) >= max_images:
                    break
                for src in [_pinterest_images]:
                    try:
                        imgs = src(q, max_results=6)
                    except Exception:
                        imgs = []
                    for c in imgs:
                        u = c.get("url") or c.get("image") or c.get("thumbnail") or ""
                        if not u or u in seen or not _image_url_is_usable(u):
                            continue
                        seen.add(u)
                        check = _verify_social_image(meta, post_social, u)
                        if check.get("ok"):
                            aprovadas.append(u)
                            if len(aprovadas) >= max_images:
                                break

        # Sem fallback: preferir 0 imagens a imagens irrelevantes
        if aprovadas:
            post_social["urls_imagens"] = "\n".join(aprovadas)
    return post_social

def _search_images_bing(query, max_results=12):
    """
    Use Playwright to search Bing Images like a real browser would.
    Extracts full-size image URLs from the JSON metadata Bing embeds per result tile.
    Falls back silently if Playwright is unavailable.
    """
    try:
        from playwright.sync_api import sync_playwright
        results = []
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            page = browser.new_page()
            page.set_extra_http_headers({
                "User-Agent": BROWSER_HEADERS["User-Agent"],
                "Accept-Language": "en-US,en;q=0.9",
            })
            page.goto(
                f"https://www.bing.com/images/search?q={urllib.parse.quote(query)}&form=HDRSC2&first=1",
                wait_until="domcontentloaded", timeout=20000
            )
            page.wait_for_timeout(2500)
            raw = page.evaluate("""() => {
                const out = [];
                document.querySelectorAll('a.iusc').forEach(a => {
                    try {
                        const m = JSON.parse(a.getAttribute('m') || '{}');
                        if (m.murl) out.push({url: m.murl, title: m.t || ''});
                    } catch(e) {}
                });
                return out.slice(0, 20);
            }""")
            browser.close()
        for r in raw:
            url = r.get("url", "")
            if url and _image_url_is_usable(url):
                results.append({
                    "url": url,
                    "title": (r.get("title") or query)[:100],
                    "article_url": "",
                    "source": f"Bing: {query[:35]}",
                    "context": r.get("title", query)[:200]
                })
                if len(results) >= max_results:
                    break
        return results
    except Exception:
        return []

def _search_images_google(query, max_results=10):
    """
    Use Playwright to search Google Images like a human would.
    Extracts image URLs from Google's rendered results.
    """
    try:
        from playwright.sync_api import sync_playwright
        results = []
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            page = browser.new_page()
            page.set_extra_http_headers({
                "User-Agent": BROWSER_HEADERS["User-Agent"],
                "Accept-Language": "en-US,en;q=0.9",
            })
            page.goto(
                f"https://www.google.com/search?q={urllib.parse.quote(query)}&tbm=isch&safe=off",
                wait_until="domcontentloaded", timeout=20000
            )
            page.wait_for_timeout(2000)
            # Scroll once to trigger lazy loading
            page.evaluate("window.scrollBy(0, 800)")
            page.wait_for_timeout(1500)
            raw = page.evaluate("""() => {
                const out = [];
                // Google embeds full URLs in data-iurl and data-ou attributes
                document.querySelectorAll('[data-iurl], [data-ou]').forEach(el => {
                    const url = el.getAttribute('data-iurl') || el.getAttribute('data-ou') || '';
                    const alt = el.getAttribute('alt') || el.getAttribute('aria-label') || '';
                    if (url && url.startsWith('http')) out.push({url, title: alt});
                });
                // Fallback: img tags with full-size src
                if (out.length < 5) {
                    document.querySelectorAll('img[src]').forEach(img => {
                        const src = img.src || '';
                        if (src.startsWith('http') && src.length > 80
                            && !src.includes('gstatic.com/images/branding')
                            && !src.includes('google.com/logos')) {
                            out.push({url: src, title: img.alt || ''});
                        }
                    });
                }
                return out.slice(0, 30);
            }""")
            browser.close()
        for r in raw:
            url = r.get("url", "")
            if url and _image_url_is_usable(url):
                results.append({
                    "url": url,
                    "title": (r.get("title") or query)[:100],
                    "article_url": "",
                    "source": f"Google: {query[:35]}",
                    "context": r.get("title", query)[:200]
                })
                if len(results) >= max_results:
                    break
        return results
    except Exception:
        return []

def _image_block(url, caption):
    if not _image_url_is_usable(url):
        raise ValueError(f"Unusable image URL: {url}")
    return {
        "object": "block",
        "type":   "image",
        "image": {
            "type":     "external",
            "external": {"url": url},
            "caption":  [{"type": "text", "text": {"content": (caption or "")[:2000]}}]
        }
    }

def _pick_best_image_for_post(post, candidate_images):
    """Pick best real image by keyword overlap with title/tags/summary."""
    text = " ".join([
        post.get("title", ""),
        post.get("summary", ""),
        " ".join(post.get("topic_tags", [])),
    ]).lower()
    stop = {"the", "and", "for", "with", "that", "this", "from", "into", "your", "outsystems"}
    tokens = [
        t.strip(string.punctuation) for t in text.split()
        if len(t.strip(string.punctuation)) >= 4 and t.strip(string.punctuation) not in stop
    ]
    if not candidate_images:
        return None

    best = None
    best_score = -1
    for c in candidate_images:
        hay = " ".join([
            c.get("title", ""),
            c.get("context", ""),
            c.get("source", ""),
            c.get("article_url", ""),
        ]).lower()
        score = sum(1 for t in tokens if t in hay)
        # Prefer OutSystems-owned sources on tie
        if "outsystems" in hay:
            score += 0.5
        if score > best_score:
            best_score = score
            best = c
    return best

def collect_real_images(context=""):
    """
    Collect real images from multiple sources: RSS, Playwright scraping, DuckDuckGo, AI-suggested queries.
    Returns list of {url, title, article_url, source, context} for the image curation agent.
    """
    print("🖼️  Collecting real images (RSS, Playwright, DuckDuckGo, AI)...")
    candidates = []
    seen_urls = set()

    def add(c_list):
        for c in c_list:
            u = c.get("url", "")
            if u and u not in seen_urls:
                seen_urls.add(u)
                candidates.append(c)

    # 1. OutSystems Blog RSS
    raw = fetch_raw("https://www.outsystems.com/blog/rss-feed/")
    if raw:
        rss_cands = _rss_to_candidates(raw)
        add(rss_cands)
        if rss_cands:
            print(f"     ✅ Blog RSS: {len(rss_cands)} images")

    # 2. Known OutSystems pages with screenshots (Data Fabric, etc.)
    KNOWN_PAGES = [
        "https://www.outsystems.com/product-updates/introducing-odc-data-fabric-connector-for-o11/",
        "https://www.outsystems.com/product-updates/odc-data-fabric/",
        "https://www.outsystems.com/low-code-platform/data-fabric/",
        "https://www.outsystems.com/product-updates/odc-semantic-search-beta/",
        "https://www.outsystems.com/product-updates/agent-guardrails-beta/",
        "https://www.outsystems.com/product-updates/database-event-triggers/",
        "https://www.outsystems.com/product-updates/odc-maintenance-operation-scheduling/",
    ]
    known_count = 0
    for page_url in KNOWN_PAGES:
        page_raw = fetch_raw(page_url)
        if page_raw:
            title_m = re.search(r"<title[^>]*>([^<]+)</title>", page_raw)
            hint = title_m.group(1)[:80] if title_m else page_url.split("/")[-2]
            imgs = _extract_images_from_html(page_raw, page_url, "OutSystems", hint)
            known_count += len(imgs)
            add(imgs)
    if known_count:
        print(f"     ✅ Known pages (Data Fabric, etc.): {known_count} images")

    # 3. Product updates page — scrape img tags
    raw = fetch_raw("https://www.outsystems.com/product-updates/")
    if raw:
        imgs = _extract_images_from_html(raw, "https://www.outsystems.com/product-updates/", "Product Updates")
        add(imgs)
        if imgs:
            print(f"     ✅ Product updates page: {len(imgs)} images")

    # 4. Release detail pages — find links, scrape more for images
    if raw:
        for m in re.finditer(r'href=["\'](/product-updates/[a-z0-9-]+/?)["\']', raw):
            path = m.group(1)
            if path and path != "/product-updates/":
                page_url = "https://www.outsystems.com" + path if path.startswith("/") else path
                page_raw = fetch_raw(page_url)
                if page_raw:
                    title = re.search(r"<title[^>]*>([^<]+)</title>", page_raw)
                    hint = title.group(1)[:80] if title else path
                    imgs = _extract_images_from_html(page_raw, page_url, "Product Update", hint)
                    add(imgs)
                if len(candidates) >= 50:
                    break
    if len([x for x in candidates if x.get("source") == "Product Update"]) > 0:
        print(f"     ✅ Release pages: scraped for images")

    # 5. Success / release notes
    raw = fetch_raw("https://success.outsystems.com/support/release_notes/outsystems_developer_cloud_releases/outsystems_developer_cloud/")
    if raw:
        imgs = _extract_images_from_html(raw, "https://success.outsystems.com/", "ODC Release Notes")
        add(imgs)
        if imgs:
            print(f"     ✅ ODC Release Notes: {len(imgs)} images")

    # 6. DuckDuckGo — generic baseline queries (targeted queries happen in Phase 3/4)
    queries = [
        "OutSystems ODC platform screenshot",
        "OutSystems low-code developer cloud 2025",
        "OutSystems ODC architecture diagram",
        "OutSystems platform integration screenshot",
    ]
    for q in queries:
        if len(candidates) >= 40:
            break
        imgs = _duckduckgo_images(q, max_results=12)
        add(imgs)
        if imgs:
            print(f"     ✅ DuckDuckGo \"{q[:40]}\": +{len(imgs)} images")

    if not candidates:
        print("     ⚠️  No images found from any source.")

    print(f"     📦 Total: {len(candidates)} candidate images")
    return candidates[:50]

# ─────────────────────────────────────────────
# STEP 2: Multi-agent pipeline — Plan → Write → Validate → Review → Fix
# ─────────────────────────────────────────────

# LLM: Gemini (melhor qualidade free) > Groq > Anthropic
GEMINI_MODEL = "gemini-2.5-flash"
GEMINI_PRO_MODEL = "gemini-2.5-pro"
GROQ_MODEL = "llama-3.3-70b-versatile"
CLAUDE_MODEL = "claude-3-5-sonnet-20241022"

def call_claude(prompt, max_tokens=16000):
    """Chama o LLM — prioridade: Gemini > Groq > Anthropic."""
    if GEMINI_API_KEY:
        return _call_gemini(prompt, max_tokens)
    if GROQ_API_KEY:
        return _call_groq(prompt, max_tokens)
    return _call_anthropic(prompt, max_tokens)

def _call_gemini(prompt, max_tokens):
    """Google Gemini — melhor qualidade no tier gratuito. Retry em 503, fallback para 2.0-flash."""
    import time
    for model in [GEMINI_MODEL, "gemini-2.0-flash"]:
        for retry in range(2):
            url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={GEMINI_API_KEY}"
            payload = json.dumps({
                "contents": [{"parts": [{"text": prompt}]}],
                "generationConfig": {"maxOutputTokens": max_tokens, "temperature": 0.7}
            }).encode("utf-8")
            req = urllib.request.Request(url, data=payload, method="POST", headers={"Content-Type": "application/json"})
            try:
                with urllib.request.urlopen(req, timeout=120) as resp:
                    data = json.loads(resp.read())
                    cands = data.get("candidates", [])
                    if not cands:
                        raise Exception("Gemini: nenhum candidato na resposta")
                    parts = cands[0].get("content", {}).get("parts", [])
                    if not parts:
                        raise Exception("Gemini: resposta vazia")
                    return parts[0].get("text", "")
            except urllib.error.HTTPError as e:
                body = e.read().decode("utf-8", errors="ignore")
                if e.code == 503 and retry < 1:
                    time.sleep(3)
                    continue
                if e.code == 503:
                    break
                raise Exception(f"Gemini API HTTP {e.code}: {body[:800]}")
    raise Exception("Gemini: modelo indisponível (503). Tente novamente em alguns minutos.")

def _call_groq(prompt, max_tokens):
    """Usa o pacote oficial groq (pip3 install groq) — evita bloqueio Cloudflare 1010."""
    try:
        from groq import Groq
        client = Groq(api_key=GROQ_API_KEY)
        resp = client.chat.completions.create(
            model=GROQ_MODEL,
            messages=[{"role": "user", "content": prompt}],
            max_tokens=max_tokens,
        )
        return resp.choices[0].message.content
    except ImportError:
        pass
    # Fallback: urllib (pode dar 403 em algumas redes — instale groq para evitar)
    url = "https://api.groq.com/openai/v1/chat/completions"
    payload = json.dumps({
        "model": GROQ_MODEL,
        "max_tokens": max_tokens,
        "messages": [{"role": "user", "content": prompt}]
    }).encode("utf-8")
    req = urllib.request.Request(url, data=payload, method="POST", headers={
        "Content-Type": "application/json",
        "Authorization": f"Bearer {GROQ_API_KEY}",
    })
    try:
        with urllib.request.urlopen(req, timeout=120) as resp:
            data = json.loads(resp.read())
            return data["choices"][0]["message"]["content"]
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", errors="ignore")
        raise Exception(f"Groq API HTTP {e.code}: {body[:800]}")

def _call_anthropic(prompt, max_tokens):
    url = "https://api.anthropic.com/v1/messages"
    payload = json.dumps({
        "model": CLAUDE_MODEL,
        "max_tokens": max_tokens,
        "messages": [{"role": "user", "content": prompt}]
    }).encode("utf-8")
    req = urllib.request.Request(url, data=payload, method="POST", headers={
        "Content-Type": "application/json",
        "x-api-key": ANTHROPIC_API_KEY,
        "anthropic-version": "2023-06-01"
    })
    try:
        with urllib.request.urlopen(req, timeout=180) as resp:
            data = json.loads(resp.read())
            return data["content"][0]["text"]
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", errors="ignore")
        raise Exception(f"Anthropic API HTTP {e.code}: {body[:800]}")

def _call_gemini_vision(b64_data, mime_type, text_prompt, max_tokens):
    """Gemini vision — multimodal nativo."""
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{GEMINI_MODEL}:generateContent?key={GEMINI_API_KEY}"
    payload = json.dumps({
        "contents": [{
            "parts": [
                {"text": text_prompt},
                {"inline_data": {"mime_type": mime_type, "data": b64_data}}
            ]
        }],
        "generationConfig": {"maxOutputTokens": max_tokens, "temperature": 0.2}
    }).encode("utf-8")
    req = urllib.request.Request(url, data=payload, method="POST", headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=45) as resp:
            data = json.loads(resp.read())
            cands = data.get("candidates", [])
            if not cands:
                return None
            parts = cands[0].get("content", {}).get("parts", [])
            if not parts:
                return None
            return parts[0].get("text", "").strip()
    except Exception:
        return None

def call_claude_vision(image_url, text_prompt, max_tokens=300):
    """
    Envia imagem + texto para validação visual.
    Usa Gemini se GEMINI_API_KEY; senão Anthropic.
    """
    try:
        import base64
        if not _image_url_is_usable(image_url):
            return None
        req = urllib.request.Request(image_url, headers=BROWSER_HEADERS)
        with urllib.request.urlopen(req, timeout=12) as resp:
            img_data = resp.read()
            ct = (resp.headers.get("Content-Type", "") or "").lower()
        if len(img_data) > 5_000_000 or len(img_data) < 1000:
            return None
        if   "png"  in ct: mime = "image/png"
        elif "webp" in ct: mime = "image/webp"
        elif "gif"  in ct: mime = "image/gif"
        else:              mime = "image/jpeg"
        b64 = base64.standard_b64encode(img_data).decode("ascii")

        if GEMINI_API_KEY:
            return _call_gemini_vision(b64, mime, text_prompt, max_tokens)

        content = [
            {"type": "text",  "text": text_prompt},
            {"type": "image", "source": {"type": "base64", "media_type": mime, "data": b64}}
        ]
        payload = json.dumps({
            "model": CLAUDE_MODEL,
            "max_tokens": max_tokens,
            "messages": [{"role": "user", "content": content}]
        }).encode("utf-8")
        req = urllib.request.Request("https://api.anthropic.com/v1/messages", data=payload, method="POST", headers={
            "Content-Type": "application/json",
            "x-api-key":    ANTHROPIC_API_KEY,
            "anthropic-version": "2023-06-01"
        })
        with urllib.request.urlopen(req, timeout=40) as resp:
            out = json.loads(resp.read())
        return (out.get("content", [{}])[0].get("text", "") or "").strip()
    except Exception:
        return None

def _parse_json_response(raw):
    """
    Strip markdown fences and parse JSON.
    Includes error recovery for the most common issue: literal newlines inside
    JSON string values (e.g. code snippets Claude puts in paragraph content).
    """
    raw = raw.strip()
    # Strip markdown fences
    if raw.startswith("```"):
        parts = raw.split("```")
        for part in parts[1:]:
            if part.startswith("json"):
                part = part[4:]
            part = part.strip()
            if part:
                raw = part
                break
    raw = raw.strip()

    # Try direct parse
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        pass

    # Recovery: fix unescaped newlines inside JSON string values
    # Replace literal \n within quoted strings with \\n
    try:
        fixed = re.sub(
            r'"((?:[^"\\]|\\.)*)"',
            lambda m: '"' + m.group(1).replace('\n', '\\n').replace('\r', '\\r').replace('\t', '\\t') + '"',
            raw,
            flags=re.DOTALL
        )
        return json.loads(fixed)
    except Exception:
        pass

    # Last resort: find outermost { } or [ ] and try
    for sc, ec in [('{', '}'), ('[', ']')]:
        start = raw.find(sc)
        if start == -1:
            continue
        depth = 0
        for i, ch in enumerate(raw[start:], start):
            if ch == sc:    depth += 1
            elif ch == ec:  depth -= 1
            if depth == 0:
                try:
                    return json.loads(raw[start:i+1])
                except json.JSONDecodeError:
                    # Truncated? Append closing braces
                    snippet = raw[start:i+1]
                    for _ in range(max(0, snippet.count('{') - snippet.count('}'))):
                        snippet += '}'
                    for _ in range(max(0, snippet.count('[') - snippet.count(']'))):
                        snippet += ']'
                    try:
                        return json.loads(snippet)
                    except Exception:
                        pass
                except Exception:
                    pass
                break

    raise ValueError(f"Could not parse JSON from Claude response (first 200 chars): {raw[:200]}")

# ── Agent 1: Planner ────────────────────────────────────────────────────────

def plan_posts(context):
    """
    Agent 1 — Claude decides 3 post topics, angles, and outlines.
    Does NOT pre-decide images: the writer agent decides what visuals are needed
    based on what it actually writes, so images always match content.
    """
    print("🗺️  Agent 1 (Planner): deciding 3 post topics + outlines...")
    week_str = datetime.now().strftime("%B %d, %Y")

    all_failed = context.count("[Could not fetch") >= 3
    if all_failed:
        context_note = f"No live web content available this week ({week_str}). Use your deep OutSystems knowledge for timely topics: ODC adoption, O11→ODC migration, AI agents, performance, integrations."
    else:
        context_note = f"Fresh OutSystems content — week of {week_str}:\n{context[:6000]}"

    prompt = f"""
{VOICE_GUIDE}

You are planning 3 blog posts. Current OutSystems context:

{context_note}

Return a JSON array of exactly 3 post plans. Each plan:

- "title": string — compelling, opinionated title in the MVP's voice
- "angle": one of ["technical-deep-dive", "practical-tip", "opinion-experience"]
- "topic_tags": array from ["Architecture","Performance","Integration","AI / ML","Forge","ODC","O11","Mobile","DevOps"]
- "platform": array from ["OutSystems Community","LinkedIn","X / Twitter"]
- "summary": string — 2-sentence summary for the Notion notes field
- "outline": array of 5–8 strings — ordered section headings/intent

The 3 posts: one technical deep-dive, one practical tip, one opinion/experience.
Return ONLY the JSON array. Start with [ and end with ].
"""

    raw   = call_claude(prompt, max_tokens=4000)
    plans = _parse_json_response(raw)
    print(f"   ✅ Planned {len(plans)} posts")
    return plans

# ── Agent 2: Writer ─────────────────────────────────────────────────────────

def draft_post_with_placeholders(plan, context):
    """
    Agent 2 — Claude writes the full article and decides WHERE each image should go
    and EXACTLY what that image must show. Produces image_placeholder nodes that
    describe the required visual based on what was just written — not decided in advance.
    """
    outline_str = "\n".join(f"  {i}. {s}" for i, s in enumerate(plan.get("outline", [])))

    prompt = f"""
{VOICE_GUIDE}

Write the full blog post for this plan. Return ONLY a JSON object — no markdown, no explanation.

PLAN:
Title: {plan["title"]}
Angle: {plan.get("angle", "")}
Topics: {", ".join(plan.get("topic_tags", []))}
Summary: {plan.get("summary", "")}

OUTLINE (follow this structure):
{outline_str}

CONTEXT (this week's OutSystems news — for factual grounding):
{context[:3000]}

WRITING RULES:
1. 1400–2000 words. Sub-sections, concrete examples, at least one real code or config snippet.
2. First person. Direct. No marketing fluff — William's voice.
3. For code/config examples use a "code" section (NOT inside paragraph text).
4. IMAGE DENSITY — this is critical: William uses ~1 image every 150-200 words.
   A 1600-word article should have 7-9 image_placeholder nodes.
   EVERY paragraph that describes a specific OutSystems UI screen, action, config panel,
   or tool feature MUST be followed immediately by an image_placeholder for a screenshot of that exact thing.
   Think: "I just told the reader to look at X in the platform — there is a screenshot of X right here."
5. Paragraphs max 1500 chars. Split at sentence boundaries. NEVER put newlines inside paragraph content strings.
6. End with a genuine community question + "Cheers!!! :)"

For image_placeholder nodes — write a precise visual brief, like telling a photographer exactly what to shoot:
- "ODC Studio Logic tab showing the [specific server action] flow with [specific node highlighted]"
- "Service Center Site Properties tab listing environment-specific URL configurations"
- "Service Studio module tree with a dedicated Settings module selected"
- "Architecture diagram showing [the exact data flow described in the paragraph above]"

search_queries: 4 targeted strings for Google/Bing image search — VARY the phrasing:
  1. Most specific: "OutSystems ODC Studio Data Fabric connector configuration screenshot"
  2. Source-specific: "OutSystems ODC Data Fabric medium.com blog screenshot"
  3. Broader same topic: "OutSystems Data Fabric external database connection"
  4. Community: "OutSystems community ODC Data Fabric screenshot"
  NEVER use generic queries like "OutSystems platform" — always include the specific feature name.

Return this JSON:
{{
  "title": "...",
  "topic_tags": [...],
  "platform": [...],
  "summary": "...",
  "sections": [
    {{"type": "heading", "content": "..."}},
    {{"type": "paragraph", "content": "Plain text only — no code, no newlines inside this string"}},
    {{"type": "code", "language": "javascript", "content": "// code here, use \\n for line breaks"}},
    {{
      "type": "image_placeholder",
      "description": "Very specific visual brief — what exactly this image must show",
      "search_queries": ["specific query 1", "specific query 2", "specific query 3"],
      "caption": "Proposed caption"
    }},
    ...
  ]
}}
"""
    raw  = call_claude(prompt)
    return _parse_json_response(raw)

# ── Agent 3: Image Validator (vision) ───────────────────────────────────────

def _verify_image_relevance(image_url, adjacent_text, description):
    """
    Single-image vision check — used by the reader/fixer agents.
    Returns {"ok": bool, "reason": str, "better_query": str|None}
    """
    prompt = f"""You are reviewing a single image to place in a technical OutSystems blog post.

THE SURROUNDING ARTICLE TEXT:
{adjacent_text[:700]}

INTENDED VISUAL: {description}

ACCEPT: Real product UI (correct tool), architecture diagrams that match the concept, relevant blog screenshots.
REJECT: Wrong tool (e.g. Service Studio when text is about ODC Studio), marketing banners, stock photos, unrelated content.

Respond with JSON only:
{{"ok": true_or_false, "reason": "one sentence", "better_query": "improved search query if rejected, else null"}}"""

    resp = call_claude_vision(image_url, prompt, max_tokens=200)
    if not resp:
        return {"ok": False, "reason": "Could not load image", "better_query": None}
    try:
        return _parse_json_response(resp)
    except Exception:
        ok = "true" in resp.lower() and "false" not in resp.lower()
        return {"ok": ok, "reason": resp[:100], "better_query": None}

def _batch_select_image(candidates, adjacent_text, description):
    """
    Human-like image selection: download multiple candidates and send them ALL
    to Claude Vision in a SINGLE API call — like a person visually scanning
    Google Images results and picking the best one.

    Returns {"url": ..., "caption": ..., "source": ...}
         or {"url": None, "better_query": "..."} if nothing fits
         or None on failure.
    """
    import base64
    loaded = []
    for c in candidates:
        url = c.get("url", "")
        if not url or not _image_url_is_usable(url):
            continue
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0", "Accept": "image/*,*/*"})
            with urllib.request.urlopen(req, timeout=8) as resp:
                data = resp.read()
                ct   = (resp.headers.get("Content-Type", "") or "").lower()
            if len(data) < 800 or len(data) > 4_000_000:
                continue
            if   "png"  in ct: mt = "image/png"
            elif "webp" in ct: mt = "image/webp"
            elif "gif"  in ct: mt = "image/gif"
            else:              mt = "image/jpeg"
            loaded.append({
                "url": url, "candidate": c,
                "b64": base64.standard_b64encode(data).decode("ascii"),
                "mt":  mt,
            })
        except Exception:
            continue
        if len(loaded) >= 7:
            break

    if not loaded:
        return None

    content = [{"type": "text", "text": f"""You are visually browsing image search results to find the best screenshot/diagram for a technical blog post — exactly as a developer would do on Google Images.

WHAT THIS IMAGE MUST ILLUSTRATE (from the article text surrounding this slot):
{adjacent_text[:700] if adjacent_text else description}

INTENDED VISUAL: {description}

Below are {len(loaded)} candidate images (Image 1 through Image {len(loaded)}).
Scan them as you would scan Google Image search results. Pick the ONE that best directly illustrates the article text above.

ACCEPT: Real product UI screenshot (correct tool), architecture diagram matching the concept, release blog image, documentation screenshot.
REJECT: Wrong tool (Service Studio ≠ ODC Studio), marketing banners, stock photos of people, generic diagrams unrelated to the specific concept, conference promo images.

Respond ONLY with JSON — no explanation outside the JSON:
{{"selected": <1-based index or null if NONE are acceptable>, "reason": "one sentence why you picked it or why none work", "better_query": "a more targeted search query if none work, else null"}}"""}]

    for i, img in enumerate(loaded, 1):
        content.append({"type": "text",  "text": f"--- Image {i} ---"})
        content.append({"type": "image", "source": {"type": "base64", "media_type": img["mt"], "data": img["b64"]}})

    try:
        payload = json.dumps({
            "model": CLAUDE_MODEL,
            "max_tokens": 300,
            "messages": [{"role": "user", "content": content}]
        }).encode("utf-8")
        req = urllib.request.Request("https://api.anthropic.com/v1/messages", data=payload, method="POST", headers={
            "Content-Type": "application/json",
            "x-api-key":    ANTHROPIC_API_KEY,
            "anthropic-version": "2023-06-01"
        })
        with urllib.request.urlopen(req, timeout=60) as resp:
            out = json.loads(resp.read())
        text   = (out.get("content", [{}])[0].get("text", "") or "").strip()
        result = _parse_json_response(text)
        idx    = result.get("selected")
        if idx and 1 <= int(idx) <= len(loaded):
            chosen = loaded[int(idx) - 1]
            return {
                "url":     chosen["url"],
                "caption": chosen["candidate"].get("title", description),
                "source":  chosen["candidate"].get("source", "vision-selected"),
            }
        return {"url": None, "better_query": result.get("better_query")}
    except Exception as e:
        print(f"       ⚠️  Batch vision failed: {e}")
        return None

def _gather_candidates(description, search_queries, pool, n_per_source=10):
    """
    Multi-source image candidate gathering:
      1. Pool keyword match
      2. DuckDuckGo (API, fast)
      3. Bing Images (Playwright real browser)
      4. Google Images (Playwright real browser)
    Combines and deduplicates, returns up to ~40 candidates.
    """
    candidates = []
    seen = set()

    def add(c_list):
        for c in c_list:
            u = c.get("url", "")
            if u and u not in seen and _image_url_is_usable(u):
                seen.add(u)
                candidates.append(c)

    # 1. Pool keyword match
    words = {w for w in description.lower().split() if len(w) > 3}
    for c in pool:
        if sum(1 for w in words if w in (c.get("title","") + c.get("context","")).lower()) >= 2:
            add([c])

    # 2. DuckDuckGo + Bing + Google for each search query
    for q in search_queries[:4]:
        add(_duckduckgo_images(q, max_results=n_per_source))
        add(_search_images_bing(q, max_results=n_per_source))

    # 3. Google for the most specific query only (slower, save for first query)
    if search_queries:
        add(_search_images_google(search_queries[0], max_results=n_per_source))

    return candidates

def resolve_images_in_post(post, pool):
    """
    Agent 3 — Human-like image search + visual batch selection.
    For each image_placeholder:
      - Gather candidates from DuckDuckGo, Bing Images, Google Images (all via Playwright)
      - Send a batch of up to 7 candidates to Claude Vision in ONE call
      - Claude scans them like a human browsing search results and picks the best
      - If none fit, retry with Claude's suggested better query
      - If still nothing, remove the slot (no wrong image ever placed)
    """
    sections = post.get("sections", [])
    resolved = []

    for i, section in enumerate(sections):
        if section.get("type") != "image_placeholder":
            resolved.append(section)
            continue

        description    = section.get("description", "")
        search_queries = section.get("search_queries", [])
        caption        = section.get("caption", description)

        # Adjacent text = what this image must illustrate
        prev_paras = [s.get("content","") for s in sections[max(0,i-3):i]   if s.get("type")=="paragraph"]
        next_paras = [s.get("content","") for s in sections[i+1:i+3]          if s.get("type")=="paragraph"]
        adjacent   = (" ".join(prev_paras)[-500:] + "\n" + " ".join(next_paras)[:250]).strip() or description

        print(f"     🔎 Searching: {description[:60]}")

        # Gather candidates from all sources
        candidates = _gather_candidates(description, search_queries, pool)
        print(f"       📋 {len(candidates)} candidates from DDG + Bing + Google")

        # Batch visual selection — one Claude call for up to 7 images
        result = _batch_select_image(candidates, adjacent, description)
        placed = False

        if result and result.get("url"):
            resolved.append({"type": "image", "url": result["url"], "caption": caption})
            print(f"       ✅ Selected: {result.get('source','')[:40]}")
            placed = True
        elif result and result.get("better_query"):
            # Claude said none fit but suggested a better query — one retry
            bq = result["better_query"]
            print(f"       🔄 Retry with better query: {bq[:50]}")
            more = _gather_candidates(bq, [bq], pool, n_per_source=8)
            result2 = _batch_select_image(more, adjacent, description)
            if result2 and result2.get("url"):
                resolved.append({"type": "image", "url": result2["url"], "caption": caption})
                print(f"       ✅ Selected on retry")
                placed = True

        if not placed:
            print(f"       ⚠️  No suitable image found — slot removed")

    post["sections"] = resolved
    return post

# ── Agent 4: Reader/Reviewer ─────────────────────────────────────────────────

def self_review_post(post):
    """
    Agent 4 — Claude reads the article as a critical developer reader.
    For each image, uses vision to check: does it genuinely illustrate the adjacent text?
    Returns list of issues: [{section_idx, url, reason, better_query}]
    """
    sections = post.get("sections", [])
    issues   = []

    for i, section in enumerate(sections):
        if section.get("type") != "image":
            continue
        url     = section.get("url", "")
        caption = section.get("caption", "")

        prev_text = " ".join(s.get("content","") for s in sections[max(0,i-2):i]   if s.get("type")=="paragraph")[-400:]
        next_text = " ".join(s.get("content","") for s in sections[i+1:i+3]         if s.get("type")=="paragraph")[:300:]
        adjacent  = f"{prev_text}\n{next_text}".strip()

        prompt = f"""You are a developer reading a technical OutSystems blog post.

SURROUNDING ARTICLE TEXT:
{adjacent[:700]}

IMAGE CAPTION: "{caption}"

Does this image genuinely help a developer understand the surrounding text?
APPROVE if: correct tool shown, illustrates the specific concept, adds visual context.
FLAG if: wrong tool (Service Studio ≠ ODC Studio), marketing/promo art, completely off-topic.

JSON only:
{{"ok": true_or_false, "reason": "one sentence", "better_query": "specific Google/Bing search query for a better image, or null if ok"}}"""

        resp = call_claude_vision(url, prompt, max_tokens=200)
        if not resp:
            continue
        try:
            result = _parse_json_response(resp)
        except Exception:
            continue

        if not result.get("ok"):
            issues.append({
                "section_idx":  i,
                "url":          url,
                "adjacent":     adjacent,
                "reason":       result.get("reason", ""),
                "better_query": result.get("better_query")
            })

    return issues

# ── Agent 5: Fixer ────────────────────────────────────────────────────────────

def fix_post_images(post, issues, pool):
    """
    Agent 5 — Replaces images that failed the reader review.
    Uses the same batch-vision approach: gather candidates, let Claude pick visually.
    """
    sections = post.get("sections", [])
    for issue in issues:
        idx          = issue["section_idx"]
        better_query = issue.get("better_query")
        adjacent     = issue.get("adjacent", better_query or "OutSystems")

        print(f"     🔧 Fixing image {idx}: {issue.get('reason','')[:60]}")

        if not better_query:
            sections[idx] = {"type": "_removed"}
            continue

        candidates = _gather_candidates(better_query, [better_query], pool, n_per_source=8)
        result = _batch_select_image(candidates, adjacent, better_query)

        if result and result.get("url"):
            sections[idx] = {"type": "image", "url": result["url"], "caption": result.get("caption", better_query)}
            print(f"       ✅ Replaced: {result['url'][:60]}")
        else:
            print(f"       ⚠️  No replacement found — removing slot")
            sections[idx] = {"type": "_removed"}

    post["sections"] = [s for s in sections if s.get("type") != "_removed"]
    return post

# ── Full pipeline orchestrator ────────────────────────────────────────────────

MAX_REVIEW_ROUNDS = 2

def draft_and_resolve_posts(plans, context, pool):
    """
    Full per-post pipeline:
      Agent 2: Write article with image_placeholder nodes
      Agent 3: For each placeholder, find + visually validate images against adjacent text
      Agent 4: Self-review — read article as a developer, flag image-text mismatches
      Agent 5: Fix flagged images (validated replacement or remove)
      Repeat review+fix up to MAX_REVIEW_ROUNDS times.
    """
    posts = []
    for i, plan in enumerate(plans, 1):
        title = plan.get("title", "")
        print(f"\n   📝 Post {i}: {title[:60]}")

        # Agent 2: Write
        print(f"      ✍️  Agent 2 (Writer): drafting article...")
        try:
            post = draft_post_with_placeholders(plan, context)
        except Exception as e:
            print(f"      ❌ Draft failed: {e}")
            continue

        # Agent 3: Resolve + validate images against actual paragraphs
        print(f"      👁  Agent 3 (Validator): finding + validating images...")
        post = resolve_images_in_post(post, pool)

        sections   = post.get("sections", [])
        word_count = sum(len(s.get("content","").split()) for s in sections if s.get("type")=="paragraph")
        img_count  = sum(1 for s in sections if s.get("type")=="image")
        print(f"      📊 ~{word_count} words, {img_count} validated image(s)")

        # Agent 4 + 5: Self-review loop
        for round_num in range(1, MAX_REVIEW_ROUNDS + 1):
            print(f"      🔍 Agent 4 (Reader review) — round {round_num}...")
            issues = self_review_post(post)
            if not issues:
                print(f"         ✅ All images approved by reader agent")
                break
            print(f"         ⚠️  {len(issues)} issue(s) — Agent 5 (Fixer) replacing...")
            post = fix_post_images(post, issues, pool)

        img_count = sum(1 for s in post.get("sections",[]) if s.get("type")=="image")
        print(f"      ✅ Final: {img_count} image(s) approved")
        posts.append(post)

    return posts

# ─────────────────────────────────────────────
# STEP 5: Build Notion blocks + push
# ─────────────────────────────────────────────

def chunk_text(text, max_len=1800):
    """Split long text at sentence boundaries to stay under Notion's 2000-char limit."""
    chunks = []
    while len(text) > max_len:
        cut = text.rfind(". ", 0, max_len)
        if cut == -1:
            cut = text.rfind(" ", 0, max_len)
        if cut == -1:
            cut = max_len
        else:
            cut += 1
        chunks.append(text[:cut].strip())
        text = text[cut:].strip()
    if text:
        chunks.append(text)
    return chunks

def build_notion_blocks(sections):
    """
    Convert pre-resolved sections into Notion API blocks.
    Images are already embedded as {"type":"image","url":"...","caption":"..."} by Claude.
    """
    blocks      = []
    img_count   = 0
    for section in sections:
        stype   = section.get("type", "paragraph")
        content = section.get("content", "")

        if stype == "heading":
            blocks.append({
                "object": "block",
                "type":   "heading_2",
                "heading_2": {
                    "rich_text": [{"type": "text", "text": {"content": (content or "")[:2000]}}]
                }
            })

        elif stype == "paragraph":
            for chunk in chunk_text(content or ""):
                blocks.append({
                    "object": "block",
                    "type":   "paragraph",
                    "paragraph": {
                        "rich_text": [{"type": "text", "text": {"content": chunk}}]
                    }
                })

        elif stype == "code":
            lang = section.get("language", "plain text").lower()
            # Notion supports specific language names; fall back to plain text
            valid_langs = {"javascript","typescript","python","java","c","c++","c#","html","css","sql","bash","json","yaml","go","rust","kotlin","swift"}
            if lang not in valid_langs:
                lang = "plain text"
            for chunk in chunk_text(content or ""):
                blocks.append({
                    "object": "block",
                    "type":   "code",
                    "code": {
                        "rich_text": [{"type": "text", "text": {"content": chunk}}],
                        "language": lang
                    }
                })

        elif stype == "image":
            url     = section.get("url", "")
            caption = section.get("caption", "")
            if url and _image_url_is_usable(url):
                blocks.append(_image_block(url, caption))
                img_count += 1
                print(f"     🖼️  Image: {caption[:60]}")
            elif url:
                print(f"     ⚠️  Skipped unusable image URL: {url[:70]}")

    if img_count == 0:
        print("     ⚠️  No images placed in this post")

    return blocks

def verify_and_fix_notion_images(notion_page_url, post):
    """
    Use Playwright to open the Notion page and check if images loaded.
    For each broken image, find a replacement via DuckDuckGo and patch the Notion block.
    """
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        print("     ⚠️  Playwright not available — skipping image verification")
        return

    # Extract page_id from URL: https://www.notion.so/Title-{id} or notion.so/{id}
    page_id_m = re.search(r"-([a-f0-9]{32})$|notion\.so/([a-f0-9]{32})$", notion_page_url)
    if not page_id_m:
        return
    raw_id = page_id_m.group(1) or page_id_m.group(2)
    page_id = f"{raw_id[:8]}-{raw_id[8:12]}-{raw_id[12:16]}-{raw_id[16:20]}-{raw_id[20:]}"

    print("     🔍 Playwright checking images in Notion...")
    broken_block_ids = []
    broken_contexts = []

    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            page = browser.new_page()
            page.goto(notion_page_url, wait_until="domcontentloaded", timeout=45000)
            # Wait for images to attempt loading
            page.wait_for_timeout(3000)
            # Check all img tags: naturalWidth == 0 means broken
            broken = page.evaluate("""() => {
                const imgs = document.querySelectorAll('img');
                return Array.from(imgs).filter(i => i.complete && i.naturalWidth === 0 && i.src.startsWith('http'))
                             .map(i => i.src);
            }""")
            browser.close()
            if broken:
                print(f"     ⚠️  {len(broken)} broken image(s) detected")
            else:
                print("     ✅ All images loaded correctly")
                return
    except Exception as e:
        print(f"     ⚠️  Playwright verification failed: {e}")
        return

    if not broken:
        return

    # Find image blocks in Notion and replace broken ones
    try:
        blocks_resp = notion_request("GET", f"/blocks/{page_id}/children?page_size=100")
        blocks = blocks_resp.get("results", [])
    except Exception as e:
        print(f"     ⚠️  Could not list blocks: {e}")
        return

    broken_set = set(broken)
    for block in blocks:
        if block.get("type") != "image":
            continue
        img_data = block.get("image", {})
        block_url = (img_data.get("external") or {}).get("url", "") or (img_data.get("file") or {}).get("url", "")
        if not block_url:
            continue
        # Check if this block's image URL was broken (match by domain/path prefix)
        is_broken = any(
            block_url.startswith(b.split("?")[0]) or b.startswith(block_url.split("?")[0])
            for b in broken_set
        ) or not _image_url_is_usable(block_url)
        if not is_broken:
            continue

        # Find a replacement
        block_id = block["id"]
        query = post.get("title", "OutSystems platform")
        replacement = None
        for q in [query, f"OutSystems ODC {' '.join(post.get('topic_tags', []))[:40]}"]:
            imgs = _duckduckgo_images(q, max_results=10)
            for c in imgs:
                u = c.get("url", "")
                if _image_url_is_usable(u):
                    replacement = c
                    break
            if replacement:
                break

        if replacement:
            try:
                notion_request("PATCH", f"/blocks/{block_id}", {
                    "image": {
                        "type": "external",
                        "external": {"url": replacement["url"]},
                        "caption": [{"type": "text", "text": {"content": replacement.get("title", "")[:2000]}}]
                    }
                })
                print(f"     🔄 Replaced broken image → {replacement.get('title', '')[:50]}")
            except Exception as e:
                print(f"     ⚠️  Could not patch block {block_id}: {e}")
        else:
            print(f"     ⚠️  No replacement found for broken image in: {post.get('title', '')[:40]}")

def notion_request(method, endpoint, payload=None):
    url  = f"https://api.notion.com/v1{endpoint}"
    data = json.dumps(payload).encode("utf-8") if payload else None
    req  = urllib.request.Request(url, data=data, method=method, headers={
        "Authorization":  f"Bearer {NOTION_TOKEN}",
        "Content-Type":   "application/json",
        "Notion-Version": "2022-06-28"
    })
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return json.loads(resp.read())
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", errors="ignore")
        raise Exception(f"HTTP {e.code} — {body[:500]}")

def _notion_prop_text(page, name):
    """
    Extrai texto plano de uma propriedade de página do Notion,
    lidando com os tipos mais comuns usados no pipeline Meon.
    """
    props = page.get("properties", {})
    p = props.get(name, {})
    ptype = p.get("type")

    if ptype == "title":
        return " ".join(t.get("plain_text", "") for t in p.get("title", []))
    if ptype == "rich_text":
        return " ".join(t.get("plain_text", "") for t in p.get("rich_text", []))
    if ptype == "select":
        sel = p.get("select")
        return (sel or {}).get("name", "") if sel else ""
    if ptype == "date":
        d = p.get("date") or {}
        return d.get("start") or ""
    return ""

def load_meon_history_from_notion(max_pages=200):
    """
    Carrega o máximo possível de histórico do banco Meon – Pipeline de Conteúdo,
    para dar contexto ao planner e evitar repetição de temas/ângulos.
    Retorna um texto em pt-BR agrupado por cliente.
    """
    pages = []
    payload = {
        "page_size": 100,
        "sorts": [
            {"property": "Data Publicação", "direction": "descending"}
        ],
    }
    cursor = None

    while len(pages) < max_pages:
        if cursor:
            payload["start_cursor"] = cursor
        try:
            resp = notion_request("POST", f"/databases/{MEON_PIPELINE_DATABASE_ID}/query", payload)
        except Exception as e:
            print(f"⚠️  Não foi possível carregar histórico do Notion: {e}")
            break

        results = resp.get("results", [])
        if not results:
            break
        pages.extend(results)

        if not resp.get("has_more"):
            break
        cursor = resp.get("next_cursor")
        if not cursor:
            break

    if not pages:
        return ""

    por_cliente = {}
    for pg in pages[:max_pages]:
        cliente = _notion_prop_text(pg, "Cliente") or "Desconhecido"
        titulo = _notion_prop_text(pg, "Título") or "Sem título"
        plataforma = _notion_prop_text(pg, "Plataforma") or "Desconhecida"
        data_pub = _notion_prop_text(pg, "Data Publicação") or "sem data"
        status = _notion_prop_text(pg, "Status") or ""

        linha = f"- {data_pub} | {plataforma} | {titulo}"
        if status:
            linha += f" (status: {status})"

        por_cliente.setdefault(cliente, []).append(linha)

    linhas = []
    for cliente, itens in sorted(por_cliente.items()):
        linhas.append(f"{cliente}:")
        # Limita para não explodir o prompt, mas ainda assim captura um bom histórico
        for item in itens[:80]:
            linhas.append(f"  {item}")
        linhas.append("")

    return "\n".join(linhas).strip()

def push_to_notion(post):
    """
    Novo push para o pipeline social da Meon.

    Espera um dicionário `post` já em formato de social media, por exemplo:
    {
        "cliente": "Nó & Nó",
        "plataforma": "Instagram",
        "titulo": "Título do post",
        "copy": "Legenda completa em pt-BR...",
        "brief_visual": "Instruções claras para o designer...",
        "hashtags": "#tag1 #tag2",
        "urls_imagens": "",
        "validador": "Agente Meon",
        "data_publicacao": "2026-03-12",  # opcional; se ausente cai para hoje (UTC)
        "status": "Planejado",
    }
    """
    today_iso = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    data_publicacao = post.get("data_publicacao") or today_iso
    status = post.get("status") or "Planejado"

    def _rt(text):
        if not text:
            return []
        return [{"type": "text", "text": {"content": str(text)[:2000]}}]

    # Constrói blocos filhos que funcionam como um "preview" da arte:
    # primeiro o documento de briefing visual em blocos, depois referências visuais.
    children = []

    brief = (post.get("brief_visual") or "").strip()
    if brief:
        # Heading "Brief Visual"
        children.append({
            "object": "block",
            "type": "heading_2",
            "heading_2": {
                "rich_text": [{"type": "text", "text": {"content": "Brief Visual"}}]
            },
        })
        # Cada linha do briefing vira um bloco — simulando um doc rápido de layout.
        for raw_line in brief.splitlines():
            line = raw_line.rstrip()
            if not line:
                continue
            # Linhas que começam com "-" viram bullet lists, o resto parágrafo.
            if line.lstrip().startswith("-"):
                content = line.lstrip()[1:].strip() or "-"
                children.append({
                    "object": "block",
                    "type": "bulleted_list_item",
                    "bulleted_list_item": {
                        "rich_text": [{"type": "text", "text": {"content": content[:2000]}}],
                    },
                })
            else:
                children.append({
                    "object": "block",
                    "type": "paragraph",
                    "paragraph": {
                        "rich_text": [{"type": "text", "text": {"content": line[:2000]}}],
                    },
                })

    # Em seguida, blocos de referências visuais (imagens/bookmarks) se houver URLs.
    urls_str = post.get("urls_imagens") or ""
    if urls_str:
        # Extrai URLs http/https do campo de texto livre
        for m in re.findall(r"https?://\S+", urls_str):
            url = m.strip().rstrip(".,);]")
            caption = (post.get("titulo") or post.get("cliente") or "")[:80]
            if _image_url_is_usable(url):
                # URL diretamente de imagem → bloco de imagem
                children.append(_image_block(url, caption))
            else:
                # Qualquer outro link (Instagram post, página de produto, etc.)
                # vira um bookmark para referência visual do designer.
                children.append({
                    "object": "block",
                    "type": "bookmark",
                    "bookmark": {
                        "url": url,
                        "caption": [
                            {
                                "type": "text",
                                "text": {"content": caption}
                            }
                        ]
                    }
                })

    payload = {
        "parent": {"database_id": MEON_PIPELINE_DATABASE_ID},
        "properties": {
            "Título":      {"title": _rt(post.get("titulo") or post.get("title") or "Post sem título")},
            "Cliente":     {"rich_text": _rt(post.get("cliente", ""))},
            "Plataforma":  {"select": {"name": post.get("plataforma", "Instagram")}},
            "Status":      {"select": {"name": status}},
            "Copy":        {"rich_text": _rt(post.get("copy", ""))},
            "Brief Visual":{"rich_text": _rt(post.get("brief_visual", ""))},
            "Hashtags":    {"rich_text": _rt(post.get("hashtags", ""))},
            "URLs Imagens":{"rich_text": _rt(post.get("urls_imagens", ""))},
            "Validador":   {"rich_text": _rt(post.get("validador", "Agente Meon Social"))},
            "Data Publicação": {
                "date": {"start": data_publicacao}
            },
        },
    }

    if children:
        payload["children"] = children

    result = notion_request("POST", "/pages", payload)
    return result.get("url", "")

# ─────────────────────────────────────────────
# MAIN
# ─────────────────────────────────────────────

def main():
    """
    Nova função principal: Agência Meon de Social Media.

    Em vez de gerar posts de blog sobre OutSystems, este fluxo:
    - Gera ideias de posts diários para cada cliente configurado em MEON_CLIENTS_META
    - Gera a copy completa, briefing visual e hashtags em pt-BR
    - Cria cards no banco "Meon - Pipeline de Conteúdo" no Notion
    """
    print("\n🚀 Meon – Agente de Social Media")
    print(f"   {datetime.now().strftime('%Y-%m-%d %H:%M')}\n")

    if not GEMINI_API_KEY and not GROQ_API_KEY and not ANTHROPIC_API_KEY:
        print("❌ ERRO: configure GEMINI_API_KEY, GROQ_API_KEY ou ANTHROPIC_API_KEY no .env.")
        return
    if "YOUR_" in NOTION_TOKEN or not NOTION_TOKEN:
        print("❌ ERRO: configure NOTION_TOKEN no .env.")
        return

    # Agente 1 – Planner: define grade de posts do dia para cada cliente
    hoje = datetime.now().strftime("%Y-%m-%d")
    brands_context = []
    for c in MEON_CLIENTS_META:
        brands_context.append(
            f"- {c['nome']} ({', '.join(c['plataformas'])}) | site: {c['website']}\n"
            f"  Descrição: {c['descricao']}\n"
            f"  Tom de voz: {c['tom_voz']}\n"
        )
    brands_text = "\n".join(brands_context)

    # Histórico: antes de gerar novas ideias, preenche o máximo possível
    # de histórico de posts já existentes no Notion, para evitar repetição.
    history_text = load_meon_history_from_notion(max_pages=200)

    planner_prompt = f"""
Você é o diretor de criação e planejamento de uma agência de social media chamada Meon.
Seu trabalho é planejar posts diários para as marcas abaixo, SEM inventar coisas que contradigam o que está descrito.

MARCAS:
{brands_text}

HISTÓRICO RECENTE DE POSTS POR MARCA (resumido, vindo do Notion):
{history_text if history_text else '[Sem histórico encontrado ainda – considere que hoje pode ser o primeiro dia.]'}

Hoje é {hoje}. Planeje posts focados em awareness, desejo e vendas suaves, sempre respeitando o tom de voz de cada marca.

Regras:
- Responder SEMPRE em pt-BR.
- Saída deve ser APENAS um array JSON.
- Para cada marca, crie de 1 a 3 posts para hoje (máximo 4 no total para não ficar pesado).
- Plataformas possíveis: ["Instagram", "TikTok", "LinkedIn", "Facebook"] mas escolha só as que fazem sentido por marca (Nó & Nó e Pequenos Brincantes hoje usam prioritariamente Instagram).

Cada item do array deve ter:
- "cliente": nome exato da marca
- "plataforma": uma string, ex: "Instagram"
- "tipo": "feed", "reels" ou "story"
- "objetivo": "awareness", "consideração" ou "venda"
- "titulo": título interno do post (não precisa aparecer para o público)
- "angulo": frase curta que resuma o ângulo criativo do post
"""

    try:
        raw_plan = call_claude(planner_prompt, max_tokens=3000)
        planos = _parse_json_response(raw_plan)
    except Exception as e:
        print(f"❌ Falha ao planejar posts: {e}")
        return

    if not planos:
        print("❌ Planner não retornou nenhum post.")
        return

    print(f"📋 Planner gerou {len(planos)} ideias de posts.\n")

    # Agente 2 – Redator/Designer: para cada plano, gerar copy, briefing visual e hashtags
    posts_final = []
    for i, plano in enumerate(planos, 1):
        cliente = plano.get("cliente", "")
        plataforma = plano.get("plataforma", "Instagram")
        tipo = plano.get("tipo", "feed")
        objetivo = plano.get("objetivo", "awareness")
        titulo = plano.get("titulo") or plano.get("title") or f"Post {i}"
        angulo = plano.get("angulo", "")

        # encontrar metadados da marca
        meta = next((c for c in MEON_CLIENTS_META if c["nome"].lower() == cliente.lower()), None)
        if not meta:
            # se não encontrar, pula – melhor do que inventar demais
            print(f"   ⚠️ Pulando plano {i} – cliente desconhecido: {cliente!r}")
            continue

        spec = MEON_SPECS.get(tipo.lower(), MEON_SPECS.get("feed", {}))
        spec_text = ""
        if spec:
            spec_text = f"""
ESPECIFICAÇÕES DO FORMATO ({spec.get('nome', tipo)}):
- Formato: {spec.get('formato', 'N/A')}
- Duração: {spec.get('duracao', 'N/A')}
- Regras: {chr(10).join('- ' + s for s in spec.get('specs', []))}
"""

        writer_prompt = f"""
Você é um diretor de criação + redator sênior de social media em uma agência chamada Meon.
Responda SEMPRE em pt-BR e APENAS com um objeto JSON.

MARCA:
- Nome: {meta['nome']}
- Site: {meta['website']}
- Descrição: {meta['descricao']}
- Tom de voz: {meta['tom_voz']}
- Plataformas principais: {', '.join(meta['plataformas'])}

PLANO DE POST:
- Plataforma: {plataforma}
- Tipo: {tipo}
- Objetivo: {objetivo}
- Título interno: {titulo}
- Ângulo: {angulo}
{spec_text}

TAREFA:
Escreva a legenda completa do post e o briefing visual para o designer, evitando qualquer menção explícita a que foi gerado por IA.
Respeite totalmente o tom de voz e o posicionamento da marca.

REGRAS DE SAÍDA (JSON):
CRÍTICO: use \\n para quebras de linha dentro de strings (ex: "linha1\\nlinha2"). NUNCA use newline literal — isso quebra o JSON.
{{
  "cliente": string,
  "plataforma": string,
  "titulo": string,
  "copy": "legenda completa, quebras de linha com \\n (ex: 'Olá!\\n\\nConfira...')",
  "brief_visual": "briefing visual, seções com \\n (LAYOUT GERAL:, ELEMENTOS VISUAIS:, etc.). Use \\n entre linhas, nunca newline literal.",
  "hashtags": "lista de hashtags em uma única string, em minúsculas, começando com # e separadas por espaço, focadas em {meta['nome']}",
  "urls_imagens": "",
  "validador": "Agente Meon Social",
  "data_publicacao": "{hoje}",
  "status": "Planejado"
}}

Não coloque comentários fora do JSON. A resposta inteira deve ser SOMENTE esse objeto JSON.
"""

        try:
            raw_post = call_claude(writer_prompt, max_tokens=4000)
            post_json = _parse_json_response(raw_post)
        except Exception as e:
            print(f"   ❌ Falha ao escrever post {i} ({cliente}): {e}")
            continue

        # Normaliza e empurra para o pipeline Meon
        post_social = {
            "cliente": post_json.get("cliente") or meta["nome"],
            "plataforma": post_json.get("plataforma") or plataforma,
            "titulo": post_json.get("titulo") or titulo,
            "copy": post_json.get("copy", ""),
            "brief_visual": post_json.get("brief_visual", ""),
            "hashtags": post_json.get("hashtags", ""),
            "urls_imagens": post_json.get("urls_imagens", ""),
            "validador": post_json.get("validador", "Agente Meon Social"),
            "data_publicacao": post_json.get("data_publicacao") or hoje,
            "status": post_json.get("status") or "Planejado",
        }

        # Agente Coletor + Validador: imagens de Instagram, Pinterest, DDG, Google, Bing, Unsplash
        print(f"   🖼️ Coletando referências visuais (Instagram, Pinterest, DDG, Google, Bing, Unsplash)...")
        post_social = _auto_image_refs_for_social(meta, post_social, max_images=4)
        n_imgs = len([u for u in (post_social.get("urls_imagens") or "").strip().splitlines() if u.strip()])
        if n_imgs:
            print(f"      ✅ {n_imgs} imagem(ns) para moodboard")

        try:
            print(f"   📝 Criando card no Notion: {post_social['cliente']} – {post_social['plataforma']} – {post_social['titulo']}")
            notion_url = push_to_notion(post_social)
            if notion_url:
                print(f"      ✅ Notion: {notion_url}")
            posts_final.append(post_social)
        except Exception as e:
            print(f"      ❌ Falha ao enviar para Notion: {e}")

    if not posts_final:
        print("\n❌ Nenhum post foi criado no Notion.")
    else:
        print(f"\n✅ {len(posts_final)} posts criados no banco 'Meon - Pipeline de Conteúdo' no Notion.\n")

if __name__ == "__main__":
    main()


























